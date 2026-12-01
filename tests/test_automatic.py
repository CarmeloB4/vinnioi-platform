"""Esercizio automatico: run tolleranti, settimana confermata da regola, pubblicazione
senza revisione umana solo con interruttore per canale. Contenuti sintetici, rete assente."""

import json
import sys
from datetime import UTC, datetime, timedelta

import pytest
from vinnioi.archive import Archive, encode
from vinnioi.calendar_review import pending_calendar_weeks
from vinnioi.frontend_data import frontend_preview
from vinnioi.object_storage import LocalObjects, sha256
from vinnioi.ops_cli import candidate_from_database, main, private_status
from vinnioi.production import run_pipeline
from vinnioi.publication import (
    AUTOMATIC_ACTOR,
    NothingToPublish,
    PublicationReview,
    publish_candidate,
    verify_release,
)
from vinnioi.store import Store
from vinnioi.synthetic import synthetic_pdf, synthetic_row
from vinnioi.synthetic_water import article, calendar

AT = datetime(2026, 12, 1, 9, tzinfo=UTC)
KEY = b"offline-key-only-for-synthetic-test-000000000"
NEWS = "https://www.aicaonline.it/comunicazioni/"
TURNS = "https://www.aicaonline.it/turni-idrici-2/"
PDF = "https://www.aicaonline.it/interventi_programmati/interventi_{}.pdf"
WEEK = ["Dom 29", "Lun 30", "Mar 1", "Mer 2", "Gio 3", "Ven 4", "Sab 5", "Dom 6"]
CHANNELS = ("aica", "aica_communications", "aica_turnations", "siciliacque_notices")


def registry(*, automatic=(), channels=CHANNELS):
    value = dict(
        acquisition_approved=True,
        retention_approved=True,
        processing_approved=True,
        redistribution_approved=True,
        pdf_parser_verified=True,
        reviewed_by="revisore-fittizio",
        checked_on="2026-11-20",
        valid_until="2099-12-31",
        evidence_sha256="a" * 64,
        evidence_url="https://example.org/condizioni-test",
        license_url="https://example.org/test",
        attribution="Attribuzione solo per test offline",
    )
    return {
        channel: value | {"automatic_publication_approved": channel in automatic}
        for channel in channels
    }


def week_page(labels=WEEK, *, extra_block=""):
    heads = "".join(f"<th>{label}</th>" for label in labels)
    cells = "".join(f"<td>{'8:00' if i == 3 else ''}</td>" for i in range(len(labels)))
    return (
        '<main><p>FIXTURE SINTETICA</p><div class="turni-comune-blocco">'
        '<h2 class="turni-titolo-comune">Agrigento</h2><div class="turni-serbatoio">'
        '<h3>Serbatoio sintetico</h3><table class="turni-tabella"><thead><tr><th>Zona</th>'
        f"<th>Vie servite</th>{heads}</tr></thead><tbody><tr><td>ZONA TEST 1</td>"
        f"<td>VIA SINTETICA</td>{cells}</tr></tbody></table></div></div>{extra_block}</main>"
    ).encode()


def notice(text, slug):
    return (f"{NEWS}{slug}/", None, article("Avviso sintetico " + slug, [text]))


def run(storage, reg, channel, inputs, *, run_id, at=AT, initialize=False):
    return run_pipeline(
        storage, reg, channel=channel, run_id=run_id, observed_at=at, inputs=inputs,
        initialize=initialize,
    )  # fmt: skip


@pytest.fixture
def archive(tmp_path):
    return LocalObjects(tmp_path / "private")


def restored(archive, tmp_path, name="peek"):
    with Archive(archive).transaction() as opened:
        return Store(opened.restore_head(tmp_path / name))


# --- Run tolleranti -----------------------------------------------------------------------


def test_one_unreadable_pdf_does_not_stop_the_other_municipalities(archive, tmp_path):
    good = synthetic_pdf([[synthetic_row()]], municipality="Licata")
    broken = synthetic_pdf([[synthetic_row()]], municipality="Agrigento", total=9)
    run(
        archive,
        registry(),
        "aica",
        [(PDF.format("licata"), "Licata", good), (PDF.format("agrigento"), "Agrigento", broken)],
        run_id="pdf-1",
        initialize=True,
    )
    status = private_status(archive)
    assert status["snapshot_count"] == 1 and status["last_attempt"]["status"] == "needs_review"
    assert status["last_attempt"]["parsing_errors"] >= 1
    store = restored(archive, tmp_path)
    try:
        validated = [r["municipality"] for r in store.records()]
    finally:
        store.close()
    assert validated == ["Licata"]
    # Tutti illeggibili: il run fallisce e l'head resta dov'era.
    with pytest.raises(ValueError, match="Errori di parsing"):
        run(
            archive,
            registry(),
            "aica",
            [(PDF.format("agrigento"), "Agrigento", broken)],
            run_id="pdf-2",
            at=AT + timedelta(hours=1),
        )
    assert private_status(archive)["snapshot_count"] == 1


def test_one_malformed_article_is_recorded_and_the_rest_is_kept(archive, tmp_path):
    malformed = (f"{NEWS}rotto/", None, b"<html><body><p>senza struttura</p></body></html>")
    fine = notice("Un guasto alla rete idrica interessa il comune di Licata.", "guasto")
    run(
        archive, registry(), "aica_communications", [malformed, fine], run_id="n-1", initialize=True
    )
    status = private_status(archive)
    assert status["snapshot_count"] == 1 and status["last_attempt"]["parsing_errors"] == 1
    store = restored(archive, tmp_path)
    try:
        assert store.connection.execute("SELECT count(*) FROM water_events").fetchone()[0] == 1
    finally:
        store.close()
    with pytest.raises(ValueError, match="Errori di parsing"):
        run(
            archive, registry(), "aica_communications", [malformed], run_id="n-2",
            at=AT + timedelta(hours=1),
        )  # fmt: skip


def test_sheet_errors_are_tolerated_but_an_unknown_calendar_layout_is_fatal(archive):
    duplicate = calendar(municipality="Licata", duplicate=True).decode()
    block = duplicate[duplicate.index('<div class="turni-comune-blocco"') : -len("</main>")]
    run(
        archive, registry(), "aica_turnations", [(TURNS, None, week_page(extra_block=block))],
        run_id="t-1", initialize=True,
    )  # fmt: skip
    assert private_status(archive)["last_attempt"]["status"] == "needs_review"
    with pytest.raises(ValueError, match="Errori di parsing"):
        run(
            archive, registry(), "aica_turnations", [(TURNS, None, b"<main>nuovo layout</main>")],
            run_id="t-2", at=AT + timedelta(hours=1),
        )  # fmt: skip
    assert private_status(archive)["snapshot_count"] == 1


# --- Settimana confermata da regola ---------------------------------------------------------


def turnation_state(archive, tmp_path, name):
    store = restored(archive, tmp_path, name)
    try:
        dated = store.connection.execute(
            "SELECT count(*) FROM water_turnations WHERE calendar_date IS NOT NULL"
        ).fetchone()[0]
        decisions = store.connection.execute(
            "SELECT actor, decision FROM calendar_week_decisions"
        ).fetchall()
        return dated, decisions, pending_calendar_weeks(store.connection)
    finally:
        store.close()


def test_week_is_confirmed_by_rule_only_with_the_switch_and_inside_the_week(archive, tmp_path):
    page = [(TURNS, None, week_page())]
    # Interruttore spento: la settimana resta in attesa di una persona.
    run(archive, registry(), "aica_turnations", page, run_id="w-1", initialize=True)
    dated, decisions, pending = turnation_state(archive, tmp_path, "a")
    assert (dated, decisions, len(pending)) == (0, [], 1)
    # Interruttore acceso e consultazione dentro la settimana proposta: conferma automatica.
    later = AT + timedelta(hours=1)
    reg = registry(automatic=("aica_turnations",))
    run(archive, reg, "aica_turnations", page, run_id="w-2", at=later)
    dated, decisions, pending = turnation_state(archive, tmp_path, "b")
    assert dated == 8 and decisions == [(AUTOMATIC_ACTOR, "approve")] and not pending
    assert private_status(archive)["open_quarantine_records"] == 0


def test_week_outside_the_acquisition_day_still_waits_for_a_person(archive, tmp_path):
    # Proposta univoca ma la consultazione (20 novembre) cade prima della settimana.
    early = datetime(2026, 11, 20, 9, tzinfo=UTC)
    reg = registry(automatic=("aica_turnations",))
    run(
        archive, reg, "aica_turnations", [(TURNS, None, week_page())], run_id="w-1", at=early,
        initialize=True,
    )  # fmt: skip
    dated, decisions, pending = turnation_state(archive, tmp_path, "a")
    assert (dated, decisions) == (0, []) and pending[0]["week_start"] == "2026-11-29"


# --- Candidato e gateway automatici -----------------------------------------------------------


def mixed_history(archive, reg):
    run(
        archive,
        reg,
        "aica_communications",
        [
            notice("Un guasto alla rete idrica interessa il comune di Licata.", "validato"),
            notice("Un guasto interessa la rete di adduzione.", "da-rivedere"),
        ],
        run_id="h-1",
        initialize=True,
    )
    run(
        archive, reg, "aica_turnations", [(TURNS, None, week_page())], run_id="h-2",
        at=AT + timedelta(hours=1),
    )  # fmt: skip


def test_publishable_view_excludes_and_counts_records_in_review(archive, tmp_path):
    mixed_history(archive, registry())
    store = restored(archive, tmp_path)
    try:
        full = frontend_preview(store)
        partial = frontend_preview(store, publishable_only=True)
    finally:
        store.close()
    assert (len(full.recent_events), len(full.turnations)) == (2, 8)
    assert (len(partial.recent_events), len(partial.turnations)) == (1, 0)
    assert partial.recent_events[0]["validation_status"] == "validated"
    assert partial.last_update["review_records"] == 9 and partial.last_update["status"] == "partial"
    entities = {(t["entity_type"], t["entity_id"]) for t in partial.timeline}
    assert entities == {("water_event", partial.recent_events[0]["event_id"])}
    assert partial.publication_approved is False


def candidate(archive, tmp_path, name="c"):
    with Archive(archive).transaction() as opened:
        head = opened.state["head"]
        database = opened.restore_head(tmp_path / name)
    return candidate_from_database(database, automatic=True), head


def test_automatic_publication_needs_the_switch_on_every_channel_present(archive, tmp_path):
    mixed_history(archive, registry())
    data, head = candidate(archive, tmp_path)
    for reg in (registry(), registry(automatic=("aica",))):
        with pytest.raises(PermissionError, match="automatica non approvata"):
            publish_candidate(data, reg, None, key=KEY, backup_id=head)
    reg = registry(automatic=("aica_communications",))
    dataset, authorization = publish_candidate(data, reg, None, key=KEY, backup_id=head)
    manifest = verify_release(dataset, authorization, KEY)
    assert manifest["review_mode"] == "automatic" and manifest["approved_by"] == AUTOMATIC_ACTOR
    # Nessuna persona ha letto il candidato: il manifest non lo afferma.
    assert manifest["privacy_reviewed"] is False and manifest["facts_reviewed"] is False
    assert "personal_data_patterns" in manifest["automatic_checks"]
    published = json.loads(dataset)
    assert len(published["recent_events"]) == 1 and published["last_update"]["review_records"] == 9
    # Senza i permessi di riuso l'interruttore automatico non basta.
    revoked = registry(automatic=("aica_communications",))
    revoked["aica_communications"]["redistribution_approved"] = False
    with pytest.raises(PermissionError):
        publish_candidate(data, revoked, None, key=KEY, backup_id=head)


def test_manifest_cannot_claim_a_human_review_it_did_not_have(archive, tmp_path):
    from vinnioi.publication import sign_manifest

    mixed_history(archive, registry())
    data, head = candidate(archive, tmp_path)
    reg = registry(automatic=("aica_communications",))
    dataset, authorization = publish_candidate(data, reg, None, key=KEY, backup_id=head)

    def resigned(**changes):
        manifest = json.loads(authorization) | changes
        manifest.pop("signature")
        manifest["signature"] = sign_manifest(manifest, KEY)
        return encode(manifest)

    with pytest.raises(ValueError, match="incoerente"):
        verify_release(dataset, resigned(privacy_reviewed=True, facts_reviewed=True), KEY)
    with pytest.raises(ValueError, match="autore non previsto"):
        verify_release(dataset, resigned(approved_by="qualcun-altro"), KEY)
    # Un dataset parziale non passa come revisionato da una persona.
    with pytest.raises(ValueError, match="non approvabile"):
        verify_release(
            dataset,
            resigned(review_mode="human", privacy_reviewed=True, facts_reviewed=True),
            KEY,
        )
    forged = json.loads(authorization) | {"review_mode": "human"}
    with pytest.raises(ValueError, match="Firma"):
        verify_release(dataset, encode(forged), KEY)


def test_human_review_path_is_unchanged_and_still_blocks_on_records_in_review(archive, tmp_path):
    mixed_history(archive, registry())
    with Archive(archive).transaction() as opened:
        database = opened.restore_head(tmp_path / "strict")
    with pytest.raises(ValueError):
        candidate_from_database(database)
    data, head = candidate(archive, tmp_path)
    reg = registry()
    review = PublicationReview(
        candidate_sha256=sha256(data),
        backup_id=head,
        registry_sha256=sha256(encode(reg)),
        actor="revisore-test",
        reviewed_at=datetime.now(UTC),
        privacy_reviewed=True,
        facts_reviewed=True,
        approved=True,
        reason="Verifica esclusiva su fixture offline",
    )
    with pytest.raises(ValueError, match="non approvabile"):
        publish_candidate(data, reg, review, key=KEY, backup_id=head)


def test_nothing_publishable_is_an_outcome_not_a_failure(archive, tmp_path):
    reg = registry(automatic=CHANNELS)
    run(
        archive, reg, "aica_communications",
        [notice("Un guasto interessa la rete di adduzione.", "da-rivedere")],
        run_id="h-1", initialize=True,
    )  # fmt: skip
    data, head = candidate(archive, tmp_path)
    with pytest.raises(NothingToPublish):
        publish_candidate(data, reg, None, key=KEY, backup_id=head)


def test_managed_cli_runs_the_automatic_cycle_end_to_end(archive, tmp_path, monkeypatch, capsys):
    reg = registry(automatic=CHANNELS)
    mixed_history(archive, reg)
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
        return capsys.readouterr().out.strip()

    release = command("auto-publish")
    assert len(release) == 64
    # Nessun dato di contesto nello storico: senza indicatori non c'è nulla da pubblicare,
    # ed è un esito dichiarato, non un errore. Con gli indicatori esce una release propria.
    assert command("auto-publish-context", "--without-indicators") == "nothing-to-publish"
    assert len(command("auto-publish-context")) == 64
    command("fetch-publication", "--output", str(tmp_path / "out"))
    context = json.loads((tmp_path / "out/context.json").read_bytes())
    assert context["indicators"]["basis"]["validated_events"] == 1 and not context["reservoirs"]
    dataset = json.loads((tmp_path / "out/dataset.json").read_bytes())
    manifest = json.loads((tmp_path / "out/authorization.json").read_bytes())
    # Settimana confermata da regola: evento validato e otto turni datati, uno escluso.
    assert (len(dataset["recent_events"]), len(dataset["turnations"])) == (1, 8)
    assert {t["date"] for t in dataset["turnations"]} >= {"2026-11-29", "2026-12-06"}
    assert dataset["last_update"]["review_records"] == 1
    assert manifest["review_mode"] == "automatic"
    assert set(manifest["channels"]) == {"aica_communications", "aica_turnations"}
    # Interruttore spento su un canale presente: il ciclo successivo non pubblica.
    registry_path.write_text(
        registry_path.read_text().replace(
            "automatic_publication_approved = true", "automatic_publication_approved = false"
        )
    )
    with pytest.raises(SystemExit) as result:
        command("auto-publish")
    assert result.value.code == 2
