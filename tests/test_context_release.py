"""Contesto in archivio, revisione e release: storage emulato, nessuna fonte reale."""

import json
import sys
from datetime import UTC, datetime, timedelta

import boto3
import httpx
import pytest
from moto import mock_aws
from vinnioi.archive import Archive, encode
from vinnioi.context_data import context_preview, publish_context, verify_context_release
from vinnioi.context_models import ContextReviewDecision
from vinnioi.context_store import (
    apply_context_review,
    ingest_context,
    pending_context_reviews,
)
from vinnioi.investments import parse_opencoesione_csv
from vinnioi.object_storage import LocalObjects, S3Objects, sha256
from vinnioi.ops_cli import (
    context_candidate_from_database,
    fetch_context_release,
    main,
    private_status,
    stage_context_release,
)
from vinnioi.production import run_context_pipeline, run_pipeline
from vinnioi.publication import PublicationReview
from vinnioi.reservoirs import parse_reservoir_table
from vinnioi.store import Store
from vinnioi.synthetic_context import (
    ORDINANCE_HOST,
    PROJECTS_URL,
    RESERVOIR_URL,
    RESERVOIRS,
    climate_record,
    ordinance_record,
    population_record,
    project_row,
    synthetic_projects_csv,
    synthetic_reservoir_pdf,
)
from vinnioi.synthetic_water import article

AT = datetime(2026, 11, 20, 12, tzinfo=UTC)
KEY = b"offline-key-only-for-synthetic-test-000000000"
PAGE = "https://www.regione.sicilia.it/la-regione-informa/pubblicati-dati-invasi-mese-novembre-2026"
CHANNELS = ("regione_invasi", "sias_climate", "opencoesione_projects", "ordinances_084021")


@pytest.fixture(params=["local", "s3"])
def objects(request, tmp_path):
    if request.param == "local":
        yield LocalObjects(tmp_path / "objects")
    else:
        with mock_aws():
            client = boto3.client("s3", region_name="us-east-1")
            client.create_bucket(Bucket="offline-vinnioi-private")
            yield S3Objects(client, "offline-vinnioi-private", "private/synthetic")


def registry(*channels):
    value = dict(
        acquisition_approved=True,
        retention_approved=True,
        processing_approved=True,
        redistribution_approved=True,
        reviewed_by="revisore-fittizio",
        checked_on="2026-11-20",
        valid_until="2099-12-31",
        evidence_sha256="a" * 64,
        evidence_url="https://example.org/condizioni-test",
        license_url="https://example.org/test",
        attribution="Attribuzione solo per test offline",
    )
    result = {channel: dict(value) for channel in channels}
    for channel in channels:
        if channel.startswith("ordinances_"):
            result[channel]["host"] = ORDINANCE_HOST
    return result


def write_manifest(folder, *, pdf=None, projects=None, ordinances=None, climate=True):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "invasi.pdf").write_bytes(pdf or synthetic_reservoir_pdf())
    (folder / "progetti.csv").write_bytes(synthetic_projects_csv(projects))
    manifest = dict(
        reservoir_tables=[dict(path="invasi.pdf", source_url=RESERVOIR_URL)],
        projects=[dict(path="progetti.csv", source_url=PROJECTS_URL)],
        climate=[climate_record()] if climate else [],
        ordinances=[ordinance_record()] if ordinances is None else ordinances,
        population=[population_record()],
    )
    (folder / "manifest.json").write_text(json.dumps(manifest))
    return folder / "manifest.json"


def synthetic_run(objects, manifest, *, run_id="context-1", at=AT, initialize=True):
    return run_context_pipeline(
        objects,
        registry("ordinances_084021"),
        run_id=run_id,
        manifest=manifest,
        observed_at=at,
        initialize=initialize,
        synthetic=True,
    )


# --- Archivio ---------------------------------------------------------------------------


def test_context_run_commits_to_archive_and_is_idempotent(objects, tmp_path):
    manifest = write_manifest(tmp_path / "in")
    first = synthetic_run(objects, manifest)
    assert synthetic_run(objects, manifest) == first
    status = private_status(objects)
    assert status["snapshot_count"] == 1 and status["origin"] == "synthetic"
    assert status["context_last_success_at"] and status["open_context_review_records"] == 0
    assert status["last_attempt"]["status"] == "completed"
    # Stesso run id con file diversi: rifiutato senza toccare l'head.
    changed = write_manifest(tmp_path / "other", climate=False)
    with pytest.raises(ValueError, match="riusato"):
        synthetic_run(objects, changed)
    with Archive(objects).transaction() as archive:
        assert archive.state["head"] == first
        store = Store(archive.restore_head(tmp_path / "restored"))
        try:
            counts = dict(
                store.connection.execute(
                    "SELECT kind, count(*) FROM context_records GROUP BY 1"
                ).fetchall()
            )
        finally:
            store.close()
    assert counts == dict(
        reservoir_reading=3, climate_observation=1, investment_project=1, municipal_ordinance=1
    )


def test_context_and_operational_runs_share_one_history(objects, tmp_path):
    run_pipeline(
        objects,
        {},
        channel="aica_communications",
        run_id="operational-1",
        observed_at=AT - timedelta(days=1),
        inputs=[
            (
                "https://www.aicaonline.it/comunicazioni/fixture-sintetica/",
                None,
                article("Avviso sintetico", ["Un guasto interessa il comune di Licata."]),
            )
        ],
        initialize=True,
        synthetic=True,
    )
    head = synthetic_run(objects, write_manifest(tmp_path / "in"), initialize=False)
    with Archive(objects).transaction() as archive:
        assert archive.state["head"] == head and len(archive.state["snapshots"]) == 2
        store = Store(archive.restore_head(tmp_path / "restored"))
        try:
            assert store.connection.execute("SELECT count(*) FROM water_events").fetchone()[0] == 1
            assert context_preview(store).indicator_channels == ["aica_communications"]
        finally:
            store.close()


def test_incoherent_table_or_empty_archive_never_moves_head(objects, tmp_path):
    with pytest.raises(ValueError, match="inizializzazione"):
        synthetic_run(objects, write_manifest(tmp_path / "a"), initialize=False)
    first = synthetic_run(objects, write_manifest(tmp_path / "a"))
    broken = write_manifest(
        tmp_path / "b", pdf=synthetic_reservoir_pdf(totals=(99.0, 21.55, 3.15, 17.25))
    )
    with pytest.raises(ValueError, match="Errori di parsing"):
        synthetic_run(objects, broken, run_id="context-2", at=AT + timedelta(days=1))
    status = private_status(objects)
    assert status["snapshot_count"] == 1 and status["last_attempt"]["status"] == "failed"
    with Archive(objects).transaction() as archive:
        assert archive.state["head"] == first


def test_real_runs_need_every_channel_permission_before_retention(tmp_path):
    archive = LocalObjects(tmp_path / "private")

    def refuse(request):
        raise AssertionError("Nessuna richiesta senza permessi")

    client = httpx.Client(transport=httpx.MockTransport(refuse))
    with pytest.raises(PermissionError):
        run_context_pipeline(archive, {}, run_id="r", reservoir_page=PAGE, client=client)
    # Rifiuto prima del lock: l'archivio non viene nemmeno inizializzato.
    assert archive.read_version("control.json") is None
    manifest = write_manifest(tmp_path / "in")
    for missing in CHANNELS:
        partial = registry(*(c for c in CHANNELS if c != missing))
        if missing.startswith("ordinances_"):
            partial[missing] = {"host": ORDINANCE_HOST}
        with pytest.raises(PermissionError):
            run_context_pipeline(
                archive, partial, run_id=f"no-{missing}", manifest=manifest, observed_at=AT,
                initialize=True,
            )  # fmt: skip
    assert private_status(archive)["snapshot_count"] == 0
    # Albo non dichiarato nel registro: nessuna conservazione remota del record.
    with pytest.raises(PermissionError):
        run_context_pipeline(
            archive,
            registry("regione_invasi", "sias_climate", "opencoesione_projects"),
            run_id="unqualified",
            manifest=manifest,
            observed_at=AT,
            initialize=True,
        )
    with pytest.raises(ValueError, match="oppure"):
        run_context_pipeline(archive, {}, run_id="r", reservoir_page=PAGE, manifest=manifest)
    with pytest.raises(ValueError, match="offline"):
        run_context_pipeline(archive, {}, run_id="r", reservoir_page=PAGE, synthetic=True)


# --- Revisione --------------------------------------------------------------------------


@pytest.fixture
def store(tmp_path):
    value = Store(tmp_path / "history.duckdb")
    yield value
    value.close()


def doubtful_projects(at=AT, **overrides):
    rows = [project_row("DUBBIO", TOT_PAGAMENTI="9999999,00", **overrides), project_row("OK")]
    return parse_opencoesione_csv(
        synthetic_projects_csv(rows), source_url=PROJECTS_URL, acquired_at=at
    )["projects"]


def decision(pending, **overrides):
    return ContextReviewDecision(
        **dict(
            kind=pending["kind"],
            record_id=pending["record_id"],
            content_sha256=pending["content_sha256"],
            decision="approve",
            actor="revisore-test",
            reason="Importi confrontati con la scheda sintetica",
            decided_at=datetime.now(UTC),
        )
        | overrides
    )


def test_approval_is_bound_to_content_and_survives_identical_reingestion(store):
    ingest_context(store, projects=doubtful_projects(), observed_at=AT)
    (pending,) = pending_context_reviews(store.connection)
    assert pending["issues"] == ["payments_exceed_cost"] and pending["approvable"]
    assert len(context_preview(store, include_indicators=False).investments) == 1
    apply_context_review(store, decision(pending))
    assert not pending_context_reviews(store.connection)
    assert len(context_preview(store, include_indicators=False).investments) == 2
    # Il payload conserva il dubbio originale: l'approvazione non riscrive la fonte.
    raw = store.connection.execute(
        "SELECT payload FROM context_records WHERE record_id=?", [pending["record_id"]]
    ).fetchone()[0]
    assert json.loads(raw)["issues"] == ["payments_exceed_cost"]
    later = AT + timedelta(days=1)
    ingest_context(store, projects=doubtful_projects(later), observed_at=later)
    assert not pending_context_reviews(store.connection)
    # Contenuto cambiato: la vecchia decisione non vale più.
    changed = AT + timedelta(days=2)
    ingest_context(
        store,
        projects=doubtful_projects(changed, OC_TITOLO_PROGETTO="Titolo sintetico modificato"),
        observed_at=changed,
    )
    (again,) = pending_context_reviews(store.connection)
    assert again["content_sha256"] != pending["content_sha256"]
    assert len(context_preview(store, include_indicators=False).investments) == 1


def test_review_decisions_are_append_only_and_fail_closed(store):
    ingest_context(store, projects=doubtful_projects(), observed_at=AT)
    (pending,) = pending_context_reviews(store.connection)
    with pytest.raises(ValueError, match="altra versione"):
        apply_context_review(store, decision(pending, content_sha256="f" * 64))
    with pytest.raises(ValueError, match="inesistente"):
        apply_context_review(store, decision(pending, record_id="f" * 64))
    with pytest.raises(ValueError, match="futura"):
        apply_context_review(
            store, decision(pending, decided_at=datetime.now(UTC) + timedelta(hours=1))
        )
    rejected = decision(pending, decision="reject", reason="Importi non verificabili sulla fonte")
    first = apply_context_review(store, rejected)
    assert apply_context_review(store, rejected) == first  # Replay idempotente.
    assert not pending_context_reviews(store.connection)
    assert len(context_preview(store, include_indicators=False).investments) == 1
    with pytest.raises(ValueError, match="append-only"):
        apply_context_review(store, decision(pending))
    count = store.connection.execute("SELECT count(*) FROM context_review_decisions").fetchone()
    assert count == (1,)


def test_document_level_and_publisher_doubts_cannot_be_approved(store):
    table = parse_reservoir_table(
        synthetic_reservoir_pdf(RESERVOIRS, totals=(99.0, 21.55, 3.15, 17.25)),
        source_url=RESERVOIR_URL,
        acquired_at=AT,
    )
    ingest_context(store, reservoir_tables=[table], observed_at=AT)
    pending = pending_context_reviews(store.connection)
    assert len(pending) == 3 and not any(p["approvable"] for p in pending)
    with pytest.raises(PermissionError, match="singolo record"):
        apply_context_review(store, decision(pending[0]))
    assert len(pending_context_reviews(store.connection)) == 3


def test_schema_one_databases_gain_content_hashes_without_losing_rows(tmp_path):
    path = tmp_path / "history.duckdb"
    store = Store(path)
    ingest_context(store, projects=doubtful_projects(), observed_at=AT)
    expected = pending_context_reviews(store.connection)
    store.connection.execute("UPDATE context_records SET content_sha256=NULL")
    store.connection.execute("UPDATE context_schema_version SET version=1")
    store.close()
    store = Store(path)
    try:
        assert store.connection.execute(
            "SELECT version FROM context_schema_version"
        ).fetchall() == [(2,)]
        assert pending_context_reviews(store.connection) == expected
        store.connection.execute("UPDATE context_schema_version SET version=9")
    finally:
        store.close()
    with pytest.raises(ValueError, match="non supportata"):
        Store(path)


# --- Release ----------------------------------------------------------------------------


def published(tmp_path, *, include_indicators=False):
    store = Store(tmp_path / "source.duckdb")
    try:
        from vinnioi.context_cli import load_manifest

        reg = registry(*CHANNELS)
        manifest = write_manifest(tmp_path / "in")
        batch = load_manifest(
            json.loads(manifest.read_text()), manifest.parent, at=AT, origin="real", registry=reg
        )
        ingest_context(store, observed_at=AT, registry=reg, **batch)
    finally:
        store.close()
    candidate = context_candidate_from_database(
        tmp_path / "source.duckdb", reg, include_indicators=include_indicators
    )
    backup = "11111111-1111-1111-1111-111111111111"
    review = PublicationReview(
        candidate_sha256=sha256(candidate),
        backup_id=backup,
        registry_sha256=sha256(encode(reg)),
        actor="revisore-test",
        reviewed_at=datetime.now(UTC),
        privacy_reviewed=True,
        facts_reviewed=True,
        approved=True,
        reason="Verifica esclusiva su fixture offline",
    )
    return (*publish_context(candidate, reg, review, key=KEY, backup_id=backup), reg)


def test_context_release_is_verified_staged_and_fetched_separately(tmp_path):
    data, approval, reg = published(tmp_path)
    assert verify_context_release(data, approval, KEY)["dataset_kind"] == "context"
    bucket = LocalObjects(tmp_path / "publications")
    identifier = stage_context_release(bucket, data, approval, KEY)
    assert stage_context_release(bucket, data, approval, KEY) == identifier
    # Nessuna interferenza con il puntatore della release operativa.
    assert bucket.read_version("release.json") is None
    assert fetch_context_release(bucket, tmp_path / "out", KEY, registry=reg) == identifier
    assert (tmp_path / "out/context.json").read_bytes() == data
    with pytest.raises(PermissionError, match="Qualificazione cambiata"):
        fetch_context_release(bucket, tmp_path / "revoked", KEY, registry=registry(*CHANNELS[:-1]))
    assert not (tmp_path / "revoked").exists()


def test_context_release_rejects_tampering_wrong_kind_and_expiry(tmp_path):
    data, approval, _ = published(tmp_path)
    with pytest.raises(ValueError, match="Hash"):
        verify_context_release(data + b" ", approval, KEY)
    with pytest.raises(ValueError, match="Firma"):
        verify_context_release(data, approval, b"another-key-that-is-at-least-32-bytes")
    forged = json.loads(approval)
    forged["channels"].pop("sias_climate")
    with pytest.raises(ValueError, match="Firma"):
        verify_context_release(data, encode(forged), KEY)
    with pytest.raises(PermissionError, match="scaduta"):
        verify_context_release(data, approval, KEY, now=datetime(2100, 1, 1, tzinfo=UTC))
    with pytest.raises(ValueError, match="futura"):
        verify_context_release(data, approval, KEY, now=AT)
    # Un manifest operativo, anche firmato con la stessa chiave, non autorizza il contesto.
    from vinnioi.publication import sign_manifest

    operational = json.loads(approval)
    operational.pop("signature")
    operational.pop("dataset_kind")
    operational["signature"] = sign_manifest(operational, KEY)
    with pytest.raises(ValueError, match="contesto"):
        verify_context_release(data, encode(operational), KEY)


def test_candidate_refuses_synthetic_history_and_open_reviews(tmp_path):
    store = Store(tmp_path / "synthetic.duckdb")
    try:
        table = parse_reservoir_table(
            synthetic_reservoir_pdf(),
            source_url=RESERVOIR_URL,
            acquired_at=AT,
            data_origin="synthetic",
        )
        ingest_context(store, reservoir_tables=[table], observed_at=AT, data_origin="synthetic")
    finally:
        store.close()
    with pytest.raises(ValueError, match="storico reale"):
        context_candidate_from_database(tmp_path / "synthetic.duckdb", registry(*CHANNELS))
    store = Store(tmp_path / "review.duckdb")
    try:
        ingest_context(store, projects=doubtful_projects(), observed_at=AT)
    finally:
        store.close()
    with pytest.raises(ValueError, match="revisionare"):
        context_candidate_from_database(tmp_path / "review.duckdb", registry(*CHANNELS))


def test_managed_cli_review_candidate_publication_and_revocation(tmp_path, monkeypatch):
    archive = LocalObjects(tmp_path / "private")
    reg = registry(*CHANNELS)
    # Simulazione offline del ramo real: contenuti dichiaratamente sintetici.
    manifest = write_manifest(
        tmp_path / "in",
        projects=[project_row(), project_row("DUBBIO", TOT_PAGAMENTI="9999999,00")],
    )
    run_context_pipeline(
        archive, reg, run_id="offline-real", manifest=manifest, observed_at=AT, initialize=True
    )
    assert private_status(archive)["open_context_review_records"] == 1
    registry_path = tmp_path / "sources.toml"
    registry_path.write_text(
        "\n".join(
            f"[{channel}]\n" + "\n".join(f"{k} = {json.dumps(v)}" for k, v in value.items())
            for channel, value in reg.items()
        )
    )
    monkeypatch.setenv("VINNIOI_STORAGE_ROOT", str(tmp_path / "private"))
    monkeypatch.setenv("VINNIOI_PUBLICATION_ROOT", str(tmp_path / "publications"))
    monkeypatch.setenv("VINNIOI_PUBLICATION_HMAC_KEY", KEY.decode())

    def command(*args):
        monkeypatch.setattr(sys, "argv", ["vinnioi-ops", "--registry", str(registry_path), *args])
        main()

    # Con un record ancora da revisionare il candidato non si prepara.
    with pytest.raises(SystemExit):
        command("prepare-context-publication", "--output", str(tmp_path / "early"))
    assert not (tmp_path / "early").exists()
    with Archive(archive).transaction() as opened:
        store = Store(opened.restore_head(tmp_path / "peek"))
        try:
            (pending,) = pending_context_reviews(store.connection)
        finally:
            store.close()
    decision_path = tmp_path / "decision.json"
    decision_path.write_text(decision(pending).model_dump_json())
    command("review-context", "--decision", str(decision_path), "--run-id", "review-1")
    assert private_status(archive)["open_context_review_records"] == 0
    command(
        "prepare-context-publication", "--output", str(tmp_path / "candidate"),
        "--without-indicators",
    )  # fmt: skip
    template = json.loads((tmp_path / "candidate/review.template.json").read_bytes())
    template.update(
        actor="revisore-test",
        reviewed_at=datetime.now(UTC).isoformat(),
        privacy_reviewed=True,
        facts_reviewed=True,
        approved=True,
        reason="Verificato esclusivamente contenuto sintetico in test offline",
    )
    review_path = tmp_path / "review.json"
    review_path.write_bytes(encode(template))
    command(
        "publish-context", "--candidate-sha256", template["candidate_sha256"],
        "--review", str(review_path),
    )  # fmt: skip
    command("fetch-publication", "--output", str(tmp_path / "downloaded"))
    downloaded = sorted(p.name for p in (tmp_path / "downloaded").iterdir())
    # Solo contesto pubblicato: nessun dataset operativo viene inventato.
    assert downloaded == ["context.authorization.json", "context.json"]
    context = json.loads((tmp_path / "downloaded/context.json").read_bytes())
    assert context["publication_approved"] is True and len(context["investments"]) == 2
    assert context["indicators"] is None
    registry_path.write_text(
        registry_path.read_text().replace(
            "redistribution_approved = true", "redistribution_approved = false", 1
        )
    )
    with pytest.raises(SystemExit) as result:
        command("fetch-publication", "--output", str(tmp_path / "revoked"))
    assert result.value.code == 2 and not (tmp_path / "revoked").exists()
