"""Phase 6: fonti di contesto e indicatori, solo fixture sintetiche e nessuna rete reale."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import ValidationError
from vinnioi.archive import encode
from vinnioi.context_cli import acquire_reservoir_tables, load_manifest
from vinnioi.context_data import context_preview, publish_context, validate_context_candidate
from vinnioi.context_sources import (
    ContextFetcher,
    allowed_context_url,
    context_channel_for_url,
    discover_reservoir_tables,
)
from vinnioi.context_store import ingest_context
from vinnioi.curated import load_climate, load_ordinances, load_population
from vinnioi.datasets import export_datasets
from vinnioi.frontend_data import frontend_preview
from vinnioi.indicators import compute_indicators
from vinnioi.investments import parse_opencoesione_csv
from vinnioi.object_storage import sha256
from vinnioi.publication import PublicationReview
from vinnioi.reservoirs import parse_reservoir_table
from vinnioi.store import Store
from vinnioi.synthetic import synthetic_pdf, synthetic_row
from vinnioi.synthetic_context import (
    CLIMATE_URL,
    CSV_HEADER,
    ORDINANCE_HOST,
    ORDINANCE_URL,
    PROJECTS_URL,
    REGISTRY,
    RESERVOIR_URL,
    RESERVOIRS,
    climate_record,
    ordinance_record,
    population_record,
    project_row,
    synthetic_projects_csv,
    synthetic_reservoir_pdf,
)
from vinnioi.table_parser import parse_interventions

AT = datetime(2026, 11, 20, 12, tzinfo=UTC)
PAGE = "https://www.regione.sicilia.it/la-regione-informa/pubblicati-dati-invasi-mese-novembre-2026"
KEY = b"k" * 32
BACKUP = "00000000-0000-4000-8000-000000000000"


def table(content=None, *, at=AT, origin="synthetic", url=RESERVOIR_URL):
    return parse_reservoir_table(
        content or synthetic_reservoir_pdf(), source_url=url, acquired_at=at, data_origin=origin
    )


def projects(rows=None, *, origin="synthetic", **kwargs):
    return parse_opencoesione_csv(
        synthetic_projects_csv(rows),
        source_url=PROJECTS_URL,
        acquired_at=AT,
        data_origin=origin,
        **kwargs,
    )


@pytest.fixture
def store(tmp_path):
    value = Store(tmp_path / "history.duckdb")
    yield value
    value.close()


def approved(channel_host=None, **extra):
    value = dict(
        acquisition_approved=True,
        retention_approved=True,
        processing_approved=True,
        redistribution_approved=True,
        reviewed_by="revisore-sintetico",
        evidence_sha256="a" * 64,
        evidence_url="https://example.org/condizioni",
        checked_on="2026-11-01",
        valid_until="2027-11-01",
        license_url="https://example.org/licenza",
        attribution="Fonte sintetica",
    )
    return value | extra


# --- Invasi -----------------------------------------------------------------------------


def test_reservoir_table_keeps_declared_values_and_reference_date():
    result = table(synthetic_reservoir_pdf(footnote_row=1))
    assert result.complete and not result.errors
    assert result.reference_date.isoformat() == "2026-11-01"
    assert result.declared_total_mcm == pytest.approx(24.7)
    first, second, _ = result.rows
    assert (first.volume_mcm, first.previous_month_volume_mcm, first.capacity_mcm) == (
        12.5,
        10.0,
        20.0,
    )
    assert first.usage_original == "POTABILE FIXTURE"
    assert second.has_footnote and "(*)" not in second.label_original
    assert {row.validation_status for row in result.rows} == {"validated"}
    assert all(row.volume_basis == "gross_declared" for row in result.rows)


@pytest.mark.parametrize(
    "kwargs,error",
    [
        (dict(title=False), "unknown_layout:title"),
        (dict(month="BRUMAIO"), "unknown_layout:title"),
        (dict(day="31", month="FEBBRAIO"), "invalid_reference_date"),
        (dict(year=2027), "reference_date_after_acquisition"),
    ],
)
def test_reservoir_unknown_title_or_date_yields_no_rows(kwargs, error):
    result = table(synthetic_reservoir_pdf(**kwargs))
    assert result.errors == [error] and not result.rows and not result.complete


def test_reservoir_totals_mismatch_blocks_validation():
    result = table(synthetic_reservoir_pdf(totals=(99.0, 21.55, 3.15, 17.25)))
    assert "totals_mismatch" in result.errors and not result.complete
    assert {row.validation_status for row in result.rows} == {"needs_review"}


def test_reservoir_missing_totals_gap_and_unparsed_rows_are_errors():
    assert "missing_totals" in table(synthetic_reservoir_pdf(totals=())).errors
    gap = [RESERVOIRS[0], ("3", *RESERVOIRS[1][1:])]
    assert "row_sequence_gap" in table(synthetic_reservoir_pdf(gap)).errors
    undeclared = [RESERVOIRS[0], ("2", "INVASO SINTETICO BETA", None, 8.2, 8.45, 9.0, "FIXTURE")]
    result = table(synthetic_reservoir_pdf([*undeclared, RESERVOIRS[2]]))
    assert "unparsed_row:2" in result.errors and len(result.rows) == 2


def test_reservoir_row_inconsistency_stays_in_review_without_correction():
    above = [("1", "INVASO SINTETICO ALFA", 5.00, 12.50, 10.00, 6.25, "FIXTURE")]
    row = table(synthetic_reservoir_pdf(above)).rows[0]
    assert row.issues == ["volume_above_capacity"] and row.validation_status == "needs_review"
    assert row.volume_mcm == 12.5  # Il valore dichiarato non viene ritoccato.


def test_reservoir_rejects_non_pdf_and_duplicate_labels():
    with pytest.raises(ValueError, match="PDF"):
        table(b"<html>non un pdf</html>")
    duplicate = [RESERVOIRS[0], ("2", *RESERVOIRS[0][1:])]
    assert "duplicate_or_empty_label:2" in table(synthetic_reservoir_pdf(duplicate)).errors


# --- Allowlist e connettore ----------------------------------------------------------------


@pytest.mark.parametrize(
    "url,channel,expected",
    [
        (RESERVOIR_URL, "regione_invasi", True),
        (PAGE, "regione_invasi", True),
        (RESERVOIR_URL + "?x=1", "regione_invasi", False),
        (RESERVOIR_URL.replace("https", "http"), "regione_invasi", False),
        ("https://www.regione.sicilia.it/note-legali", "regione_invasi", False),
        ("https://www.regione.sicilia.it/system/files/2026-11/../x.pdf", "regione_invasi", False),
        ("https://evil.example/system/files/2026-11/volumi_invasi.pdf", "regione_invasi", False),
        (PROJECTS_URL, "opencoesione_projects", True),
        ("https://opencoesione.gov.it/it/api/progetti/", "opencoesione_projects", False),
        (CLIMATE_URL, "sias_climate", True),
        (ORDINANCE_URL, "ordinances_084021", False),
    ],
)
def test_context_allowlist(url, channel, expected):
    assert allowed_context_url(url, channel) is expected


def test_ordinance_host_comes_only_from_the_municipal_registry_entry():
    assert allowed_context_url(ORDINANCE_URL, "ordinances_084021", REGISTRY)
    assert not allowed_context_url(ORDINANCE_URL, "ordinances_084001", REGISTRY)
    assert context_channel_for_url(ORDINANCE_URL, REGISTRY) == "ordinances_084021"
    with pytest.raises(PermissionError):
        context_channel_for_url(ORDINANCE_URL, {})
    with pytest.raises(PermissionError):
        context_channel_for_url("https://www.aicaonline.it/comunicazioni/", REGISTRY)


def test_discovery_takes_only_tabular_attachments():
    html = (
        f'<a href="{RESERVOIR_URL}">Prospetto</a>'
        '<a href="/system/files/2026-11/0__2026.11.01_C_Grafici_volumi_invasi.pdf">Grafico</a>'
        '<a href="https://evil.example/Tabella_volumi_invasi.pdf">Altro</a>'
    )
    assert discover_reservoir_tables(html, page_url=PAGE) == [RESERVOIR_URL]
    with pytest.raises(ValueError, match="markup"):
        discover_reservoir_tables("<p>vuoto</p>", page_url=PAGE)


def test_acquisition_is_blocked_before_any_request_without_permissions():
    def handler(request):
        raise AssertionError("Nessuna richiesta deve partire senza permessi")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(PermissionError):
        acquire_reservoir_tables(PAGE, {"regione_invasi": {}}, client=client)
    with pytest.raises(PermissionError):
        ContextFetcher(client, channel="regione_invasi", approved=False)
    with pytest.raises(ValueError, match="connettore"):
        ContextFetcher(client, channel="sias_climate", approved=True)


def test_authorized_acquisition_respects_robots_and_allowlist(monkeypatch):
    monkeypatch.setattr("vinnioi.transport.time.sleep", lambda _: None)
    pdf = synthetic_reservoir_pdf()
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /admin/\n")
        if str(request.url) == PAGE:
            return httpx.Response(200, text=f'<a href="{RESERVOIR_URL}">Prospetto</a>')
        return httpx.Response(200, content=pdf)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    unverified = {"regione_invasi": approved()}
    now = datetime(2026, 11, 20, 12, tzinfo=UTC)
    with pytest.raises(PermissionError, match="parser PDF"):
        acquire_reservoir_tables(PAGE, unverified, client=client, now=now)
    assert seen == []
    registry = {"regione_invasi": approved(pdf_parser_verified=True)}
    tables = acquire_reservoir_tables(PAGE, registry, client=client, now=now)
    assert len(tables) == 1 and tables[0].complete and tables[0].rows[0].data_origin == "real"
    assert seen == ["https://www.regione.sicilia.it/robots.txt", PAGE, RESERVOIR_URL]
    blocked = httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, text="User-agent: *\nDisallow: /\n")
        )
    )
    with pytest.raises(PermissionError, match="robots"):
        acquire_reservoir_tables(PAGE, registry, client=blocked, now=now)


# --- Investimenti ---------------------------------------------------------------------------


def test_opencoesione_rows_are_scoped_to_agrigento_and_keep_source_wording():
    result = projects(
        [
            project_row(),
            project_row("FUORI", COD_COMUNE="19082053"),
            project_row("MULTI", COD_COMUNE="19084001:::19082053:::19084021"),
            project_row("ALTROTEMA", OC_TEMA_SINTETICO="Trasporti"),
        ],
        themes={"Ambiente"},
    )
    assert result["outside_scope"] == 1 and result["filtered_by_theme"] == 1
    first, multi = result["projects"]
    assert first.public_cost_eur == 1_250_000.5 and first.payments_eur == 250_000.0
    assert first.declared_status == "In corso" and first.start_date.isoformat() == "2025-01-15"
    assert first.actual_end_date is None and first.validation_status == "validated"
    assert multi.municipality_istat_codes == ["084001", "084021"]
    assert str(first.project_url).endswith("/it/dati/progetti/fixture1/")


def test_opencoesione_unknown_layout_fails_closed():
    header = [c for c in CSV_HEADER if c != "TOT_PAGAMENTI"]
    with pytest.raises(ValueError, match="TOT_PAGAMENTI"):
        parse_opencoesione_csv(
            synthetic_projects_csv(header=header), source_url=PROJECTS_URL, acquired_at=AT
        )
    with pytest.raises(ValueError, match="UTF-8"):
        parse_opencoesione_csv(b"\xff\xfe\x00", source_url=PROJECTS_URL, acquired_at=AT)


def test_opencoesione_doubtful_values_go_to_review_not_guessed():
    result = projects(
        [
            project_row("A", OC_FINANZ_TOT_PUB_NETTO="mille"),
            project_row("B", TOT_PAGAMENTI="9999999,00"),
            project_row("C", OC_DATA_INIZIO_PROGETTO="2025-01-15"),
            project_row("D", CUP="X00X00000000001:::X00X00000000002"),
            project_row("E", OC_LINK="https://evil.example/progetto/"),
            project_row("A"),
        ]
    )
    by_id = {p.source_project_id: p for p in result["projects"]}
    assert by_id["A"].public_cost_eur is None
    assert by_id["A"].issues == ["invalid_amount:OC_FINANZ_TOT_PUB_NETTO"]
    assert by_id["B"].issues == ["payments_exceed_cost"]
    assert by_id["C"].start_date is None and by_id["C"].validation_status == "needs_review"
    assert by_id["D"].cup is None and by_id["D"].issues == ["cup_not_single"]
    assert by_id["E"].project_url is None and by_id["E"].validation_status == "validated"
    assert result["errors"] == ["duplicate_or_missing_id:7"]


# --- Registri curati --------------------------------------------------------------------------


def test_climate_registry_validates_measures_period_and_station():
    row = load_climate([climate_record()], acquired_at=AT, data_origin="synthetic")[0]
    assert row.station_key == "stazione-sintetica-alfa" and row.validation_status == "validated"
    with pytest.raises(ValidationError):
        load_climate(
            [climate_record(precipitation_mm=None, mean_temperature_c=None)], acquired_at=AT
        )
    with pytest.raises(ValueError, match="successivo"):
        load_climate([climate_record("2026-12")], acquired_at=AT)
    with pytest.raises(ValueError, match="duplicata"):
        load_climate([climate_record(), climate_record()], acquired_at=AT)
    with pytest.raises(ValueError, match="Comune"):
        load_climate([climate_record(municipality_istat_code="084999")], acquired_at=AT)
    other = load_climate(
        [climate_record(source_url="https://meteo.example/dati/")], acquired_at=AT
    )[0]
    assert other.issues == ["publisher_host_unqualified"]
    assert other.validation_status == "needs_review"


def test_ordinances_need_qualified_host_and_explicit_revocation():
    rows = load_ordinances(
        [
            ordinance_record(),
            ordinance_record(
                act_number="FIXTURE-2",
                issued_on="2026-11-18",
                kind="revoca",
                title="Revoca sintetica dell'ordinanza",
                revokes={"act_number": "FIXTURE-1", "issued_on": "2026-11-10"},
            ),
        ],
        acquired_at=AT,
        registry=REGISTRY,
        data_origin="synthetic",
    )
    assert rows[1].revokes_ordinance_id == rows[0].ordinance_id
    assert all(r.validation_status == "validated" and r.health_judgement is False for r in rows)
    unqualified = load_ordinances([ordinance_record()], acquired_at=AT, registry={})[0]
    assert unqualified.issues == ["publisher_host_unqualified"]
    personal = load_ordinances(
        [ordinance_record(scope_note="Chiamare 0922 123456 per informazioni")],
        acquired_at=AT,
        registry=REGISTRY,
    )[0]
    assert "possible_personal_data" in personal.issues
    with pytest.raises(ValidationError):
        load_ordinances([ordinance_record(kind="revoca")], acquired_at=AT, registry=REGISTRY)
    with pytest.raises(ValueError, match="dopo la consultazione"):
        load_ordinances(
            [ordinance_record(issued_on="2026-12-01")], acquired_at=AT, registry=REGISTRY
        )
    with pytest.raises(ValueError, match="duplicata"):
        load_ordinances([ordinance_record(), ordinance_record()], acquired_at=AT, registry=REGISTRY)


def test_population_rejects_duplicates_and_unknown_municipalities():
    assert load_population([population_record()])[0].residents == 10_000
    with pytest.raises(ValueError):
        load_population([population_record(), population_record()])
    with pytest.raises(ValueError):
        load_population([population_record("084999")])


# --- Storico ----------------------------------------------------------------------------------


def test_context_history_is_append_only_and_tracks_changes(store):
    first = ingest_context(
        store, reservoir_tables=[table()], observed_at=AT, run_id="r1", data_origin="synthetic"
    )
    assert first["changes"] == {"new": 3} and first["review_records"] == 0
    later = AT + timedelta(days=1)
    position, label, capacity, now, *rest = RESERVOIRS[0]
    changed = [(position, label, capacity, now + 1, *rest), *RESERVOIRS[1:]]
    second = ingest_context(
        store,
        reservoir_tables=[table(synthetic_reservoir_pdf(changed), at=later)],
        observed_at=later,
        run_id="r2",
        data_origin="synthetic",
    )
    assert second["changes"] == {"changed": 1, "known": 2}
    counts = store.connection.execute("""SELECT
        (SELECT count(*) FROM context_records), (SELECT count(*) FROM context_observations)
    """).fetchone()
    assert counts == (3, 6)
    # Replay idempotente; run fuori ordine o con input diversi rifiutati.
    assert (
        ingest_context(
            store, reservoir_tables=[table()], observed_at=AT, run_id="r1", data_origin="synthetic"
        )
        == first
    )
    with pytest.raises(ValueError, match="Replay"):
        ingest_context(store, observed_at=AT, run_id="r1", data_origin="synthetic")
    with pytest.raises(ValueError, match="fuori ordine"):
        ingest_context(store, reservoir_tables=[table()], observed_at=AT, data_origin="synthetic")


def test_context_never_mixes_origins_or_touches_operational_runs(store):
    ingest_context(store, reservoir_tables=[table()], observed_at=AT, data_origin="synthetic")
    with pytest.raises(ValueError, match="mescolare"):
        ingest_context(
            store, reservoir_tables=[table(origin="real")], observed_at=AT + timedelta(1)
        )
    with pytest.raises(ValueError, match="Origine incoerente"):
        ingest_context(
            store,
            reservoir_tables=[table(origin="real")],
            observed_at=AT + timedelta(1),
            data_origin="synthetic",
        )
    assert store.connection.execute("SELECT count(*) FROM ingestion_runs").fetchone()[0] == 0
    assert store.connection.execute("SELECT version FROM schema_version").fetchone()[0] == 3
    assert frontend_preview(store).last_update["status"] == "no_data"


def test_context_rejects_provenance_outside_allowlist_and_future_acquisition(store):
    with pytest.raises(ValueError, match="allowlist"):
        ingest_context(
            store,
            reservoir_tables=[table(url="https://www.regione.sicilia.it/note-legali")],
            observed_at=AT,
            data_origin="synthetic",
        )
    with pytest.raises(ValueError, match="precedente"):
        ingest_context(
            store,
            reservoir_tables=[table(at=AT)],
            observed_at=AT - timedelta(hours=1),
            data_origin="synthetic",
        )
    failed = store.connection.execute("SELECT status FROM context_runs").fetchall()
    assert failed == [("failed",)]
    assert store.connection.execute("SELECT count(*) FROM context_records").fetchone()[0] == 0


def test_parse_errors_reach_the_quality_report_and_block_candidates(store):
    broken = table(synthetic_reservoir_pdf(totals=(99.0, 21.55, 3.15, 17.25)), origin="real")
    report = ingest_context(store, reservoir_tables=[broken], observed_at=AT)
    assert report["errors"] == 1 and report["review_records"] == 3
    preview = context_preview(store, include_indicators=False)
    assert not preview.reservoirs and preview.quality.excluded_needs_review == 3
    with pytest.raises(ValueError, match="errori"):
        validate_context_candidate(preview.model_dump(mode="json"), {})


def test_exports_include_context_tables(store, tmp_path):
    ingest_context(store, reservoir_tables=[table()], observed_at=AT, data_origin="synthetic")
    snapshot = export_datasets(store, tmp_path / "exports")
    manifest = json.loads((snapshot / "manifest.json").read_text())
    assert manifest["datasets"]["context_records"] == 3
    assert (snapshot / "context_observations.parquet").is_file()


# --- Indicatori -------------------------------------------------------------------------------


def full_scenario(store, origin="synthetic"):
    pdf = "https://www.aicaonline.it/interventi_programmati/interventi_licata.pdf"
    before = AT - timedelta(days=1)
    rows = [
        synthetic_row(address="VIA TEST SINTETICA 1"),
        synthetic_row("2026_2", position="2", address="VIA TEST SINTETICA 1"),
        synthetic_row("2026_3", position="3", address="VIA ALTRA SINTETICA 5"),
    ]
    technical = parse_interventions(
        synthetic_pdf([rows], municipality="Licata"),
        source_url=pdf,
        municipality="Licata",
        observed_at=before,
        extracted_at=before,
        data_origin=origin,
    )
    store.ingest(
        [(pdf, "Licata", technical.rows[0].document_hash, technical)],
        observed_at=before,
        data_origin=origin,
    )
    return ingest_context(
        store,
        reservoir_tables=[table(origin=origin)],
        projects=projects(
            [project_row(), project_row("P2", COD_COMUNE="19084001:::19084021")], origin=origin
        )["projects"],
        climate=load_climate([climate_record()], acquired_at=AT, data_origin=origin),
        ordinances=load_ordinances(
            [
                ordinance_record(),
                ordinance_record(act_number="FIXTURE-3", issued_on="2026-11-12", kind="altro"),
                ordinance_record(
                    act_number="FIXTURE-2",
                    issued_on="2026-11-18",
                    kind="revoca",
                    title="Revoca sintetica dell'ordinanza",
                    revokes={"act_number": "FIXTURE-1", "issued_on": "2026-11-10"},
                ),
            ],
            acquired_at=AT,
            registry=REGISTRY,
            data_origin=origin,
        ),
        population=load_population([population_record()], data_origin=origin),
        observed_at=AT,
        data_origin=origin,
        registry=REGISTRY,
    )


def test_indicators_count_sources_without_judging_the_service(store):
    full_scenario(store)
    result = compute_indicators(store)
    by_code = {row["municipality_istat_code"]: row for row in result["municipal"]}
    licata, agrigento = by_code["084021"], by_code["084001"]
    assert len(result["municipal"]) == 43
    assert licata["technical_interventions"] == 3
    assert licata["interventions_per_1000_residents"] == 0.3
    assert licata["recurring_locations"] == 1
    assert licata["investment_projects"] == 2 and licata["investment_public_cost_eur"] == 2500001.0
    assert licata["ordinances"] == 3 and licata["ordinances_without_known_revocation"] == 1
    # Nessuna data di ripristino dichiarata: nessun tempo viene stimato.
    assert licata["median_days_to_restoration"] is None
    assert licata["documented_restoration_times"] == 0
    # Senza popolazione il tasso resta nullo, non zero.
    assert agrigento["interventions_per_1000_residents"] is None
    assert agrigento["investment_projects"] == 1
    series = result["reservoir_series"]
    assert series == [
        dict(
            reference_date="2026-11-01",
            reservoirs=3,
            volume_mcm=24.7,
            capacity_mcm=65.5,
            previous_year_volume_mcm=17.25,
            fill_ratio=0.377,
        )
    ]
    assert result["basis"]["population_municipalities"] == 1
    assert "service_status" not in json.dumps(result) and result["caveats"]
    text = json.dumps(result)
    assert "VIA TEST" not in text  # Gli indirizzi restano fuori dagli indicatori.


def test_records_in_review_are_excluded_from_indicators_and_preview(store):
    doubtful = projects([project_row(TOT_PAGAMENTI="9999999,00")])["projects"]
    ingest_context(store, projects=doubtful, observed_at=AT, data_origin="synthetic")
    assert compute_indicators(store)["basis"]["investment_projects"] == 0
    preview = context_preview(store)
    assert not preview.investments and preview.quality.excluded_needs_review == 1


# --- Anteprima e gateway ------------------------------------------------------------------------


def registry_for(*channels):
    registry = {name: approved() for name in channels}
    for name in channels:
        if name.startswith("ordinances_"):
            registry[name]["host"] = ORDINANCE_HOST
    return registry


def review_for(candidate, registry, **overrides):
    return PublicationReview(
        **dict(
            candidate_sha256=sha256(candidate),
            backup_id=BACKUP,
            registry_sha256=sha256(encode(registry)),
            actor="revisore-sintetico",
            reviewed_at=datetime.now(UTC),
            privacy_reviewed=True,
            facts_reviewed=True,
            approved=True,
            reason="Verifica sintetica del candidato di contesto",
        )
        | overrides
    )


def real_candidate(store, **kwargs):
    full_scenario(store, origin="real")
    return encode(context_preview(store, **kwargs).model_dump(mode="json"))


CONTEXT_CHANNELS = ("regione_invasi", "sias_climate", "opencoesione_projects", "ordinances_084021")


def test_preview_is_minimized_and_never_self_approved(store):
    full_scenario(store)
    preview = context_preview(store)
    assert preview.publication_approved is False and preview.data_origin == "synthetic"
    assert (len(preview.reservoirs), len(preview.climate)) == (3, 1)
    assert (len(preview.investments), len(preview.ordinances)) == (2, 3)
    assert preview.indicator_channels == ["aica"]
    raw = preview.model_dump_json()
    for private in ("document_hash", "curated_by", "acquired_at", "issues"):
        assert private not in raw
    with pytest.raises(ValueError, match="reale"):
        validate_context_candidate(preview.model_dump(mode="json"), registry_for())


def test_gateway_publishes_only_with_every_channel_qualified(store):
    candidate = real_candidate(store, include_indicators=False)
    registry = registry_for(*CONTEXT_CHANNELS)
    dataset, authorization = publish_context(
        candidate, registry, review_for(candidate, registry), key=KEY, backup_id=BACKUP
    )
    published, manifest = json.loads(dataset), json.loads(authorization)
    assert published["publication_approved"] is True and published["indicators"] is None
    assert manifest["dataset_kind"] == "context" and manifest["dataset_sha256"] == sha256(dataset)
    assert set(manifest["channels"]) == set(CONTEXT_CHANNELS)
    assert manifest["channels"]["regione_invasi"]["attribution"] == "Fonte sintetica"
    assert manifest["channels"]["ordinances_084021"]["host"] == ORDINANCE_HOST
    assert "host" not in manifest["channels"]["regione_invasi"]
    for missing in CONTEXT_CHANNELS:
        partial = registry_for(*(c for c in CONTEXT_CHANNELS if c != missing))
        if missing.startswith("ordinances_"):
            partial[missing] = {"host": ORDINANCE_HOST}
        with pytest.raises(PermissionError):
            publish_context(
                candidate, partial, review_for(candidate, partial), key=KEY, backup_id=BACKUP
            )


def test_indicators_inherit_operational_channel_permissions(store):
    candidate = real_candidate(store)
    registry = registry_for(*CONTEXT_CHANNELS)
    with pytest.raises(PermissionError):
        publish_context(
            candidate, registry, review_for(candidate, registry), key=KEY, backup_id=BACKUP
        )
    registry = registry_for(*CONTEXT_CHANNELS, "aica")
    dataset, authorization = publish_context(
        candidate, registry, review_for(candidate, registry), key=KEY, backup_id=BACKUP
    )
    assert "aica" in json.loads(authorization)["channels"]
    assert json.loads(dataset)["indicators"]["basis"]["validated_interventions"] == 3


def test_gateway_binds_review_to_candidate_registry_and_time(store):
    candidate = real_candidate(store, include_indicators=False)
    registry = registry_for(*CONTEXT_CHANNELS)
    good = review_for(candidate, registry)
    with pytest.raises(ValueError, match="non corrispondente"):
        publish_context(candidate + b" ", registry, good, key=KEY, backup_id=BACKUP)
    with pytest.raises(ValueError, match="non corrispondente"):
        publish_context(candidate, registry, good, key=KEY, backup_id=BACKUP.replace("0", "1", 1))
    changed = registry | {"regione_invasi": approved(attribution="Altro")}
    with pytest.raises(ValueError, match="non corrispondente"):
        publish_context(candidate, changed, good, key=KEY, backup_id=BACKUP)
    early = review_for(candidate, registry, reviewed_at=AT - timedelta(days=1))
    with pytest.raises(ValueError, match="precedente"):
        publish_context(candidate, registry, early, key=KEY, backup_id=BACKUP)
    with pytest.raises(ValueError, match="HMAC"):
        publish_context(candidate, registry, good, key=b"corta", backup_id=BACKUP)
    expired = registry | {"sias_climate": approved(valid_until="2026-11-02")}
    with pytest.raises(PermissionError, match="scaduta"):
        publish_context(
            candidate, expired, review_for(candidate, expired), key=KEY, backup_id=BACKUP
        )


@pytest.mark.parametrize(
    "mutate,message",
    [
        (lambda d: d["reservoirs"][0].update(source_url=PROJECTS_URL), "Canale non coerente"),
        (lambda d: d["climate"][0].update(period="2099-01"), "futuro"),
        (lambda d: d["ordinances"][0].update(issued_on="2099-01-01"), "futura"),
        (lambda d: d["investments"][0].update(municipality_istat_codes=["084999"]), "Comune"),
        (lambda d: d["investments"][0].update(title="Scrivere a mario@example.org"), "personali"),
        (lambda d: d["reservoirs"].append(d["reservoirs"][0]), "duplicato"),
        (
            lambda d: d.update(ordinances=[o for o in d["ordinances"] if o["kind"] == "revoca"]),
            "Revoca",
        ),
        (lambda d: d.update(indicator_channels=["aica"]), "senza indicatori"),
        (lambda d: d.update(generated_at="2099-01-01T00:00:00Z"), "futura"),
        (lambda d: d["reservoirs"][0].update(source_url="https://evil.example/x"), "Provenienza"),
    ],
)
def test_candidate_validation_fails_closed(store, mutate, message):
    data = json.loads(real_candidate(store, include_indicators=False))
    mutate(data)
    with pytest.raises((ValueError, PermissionError), match=message):
        validate_context_candidate(data, registry_for(*CONTEXT_CHANNELS))


def test_candidate_rejects_unknown_fields_and_empty_dataset(store):
    data = json.loads(real_candidate(store, include_indicators=False))
    data["reservoirs"][0]["document_hash"] = "a" * 64
    with pytest.raises(ValidationError):
        validate_context_candidate(data, registry_for(*CONTEXT_CHANNELS))
    empty = dict(
        generated_at="2026-11-20T12:00:00Z",
        data_origin="real",
        quality=dict(last_success_at=None, review_records=0, errors=0, excluded_needs_review=0),
    )
    with pytest.raises(ValueError, match="vuoto"):
        validate_context_candidate(empty, {})


# --- Manifest locale --------------------------------------------------------------------------


def test_local_manifest_loads_every_section_offline(tmp_path, store):
    (tmp_path / "invasi.pdf").write_bytes(synthetic_reservoir_pdf())
    (tmp_path / "progetti.csv").write_bytes(synthetic_projects_csv())
    manifest = dict(
        reservoir_tables=[dict(path="invasi.pdf", source_url=RESERVOIR_URL)],
        projects=[dict(path="progetti.csv", source_url=PROJECTS_URL, themes=["Ambiente"])],
        climate=[climate_record()],
        ordinances=[ordinance_record()],
        population=[population_record()],
    )
    batch = load_manifest(manifest, tmp_path, at=AT, origin="synthetic", registry=REGISTRY)
    report = ingest_context(
        store, observed_at=AT, data_origin="synthetic", registry=REGISTRY, **batch
    )
    assert report["records"] == dict(
        reservoir_reading=3, climate_observation=1, investment_project=1, municipal_ordinance=1
    )
    assert report["population_rows"] == 1 and report["errors"] == 0
    with pytest.raises(ValueError, match="sconosciute"):
        load_manifest({"altro": []}, tmp_path, at=AT, origin="synthetic", registry=REGISTRY)
