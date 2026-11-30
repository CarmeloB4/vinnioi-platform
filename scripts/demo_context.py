"""Scenario Phase 6 sintetico: invasi, clima, progetti, ordinanze e indicatori.

Con --fixture rigenera anche la fixture dimostrativa del portale. Nessuna fonte reale.
"""

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from vinnioi.archive import encode
from vinnioi.context_data import context_preview
from vinnioi.context_store import ingest_context
from vinnioi.curated import load_climate, load_ordinances, load_population
from vinnioi.events import parse_article
from vinnioi.integration_store import ingest_integration
from vinnioi.investments import parse_opencoesione_csv
from vinnioi.reservoirs import parse_reservoir_table
from vinnioi.store import Store
from vinnioi.synthetic import synthetic_pdf, synthetic_row
from vinnioi.synthetic_context import (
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
from vinnioi.synthetic_water import article
from vinnioi.table_parser import parse_interventions

PDF = "https://www.aicaonline.it/interventi_programmati/interventi_licata.pdf"
PREVIOUS = (
    "https://www.regione.sicilia.it/system/files/2026-10/0__2026.10.01_A_Tabella_volumi_invasi.pdf"
)


def scenario(store):
    at = datetime(2026, 11, 20, 12, tzinfo=UTC)
    technical = parse_interventions(
        synthetic_pdf(
            [[synthetic_row(), synthetic_row("2026_2", position="2")]], municipality="Licata"
        ),
        source_url=PDF,
        municipality="Licata",
        observed_at=at - timedelta(days=1),
        extracted_at=at - timedelta(days=1),
        data_origin="synthetic",
    )
    store.ingest(
        [(PDF, "Licata", technical.rows[0].document_hash, technical)],
        observed_at=at - timedelta(days=1),
        data_origin="synthetic",
    )
    event = parse_article(
        article("Guasto sintetico a Licata", ["Un guasto interessa il comune di Licata."]),
        source_id="aica",
        source_url="https://www.aicaonline.it/comunicazioni/fixture-sintetica/",
        acquired_at=at,
        data_origin="synthetic",
    )
    ingest_integration(store, events=[event], calendars=[], observed_at=at, data_origin="synthetic")
    # Mese precedente coerente con la colonna "mese precedente" del prospetto successivo.
    before = [
        (position, label, capacity, previous, previous - 0.5, last_year - 0.4, usage)
        for position, label, capacity, _now, previous, last_year, usage in RESERVOIRS
    ]
    reports = []
    for month, url, rows, day in (
        ("OTTOBRE", PREVIOUS, before, at - timedelta(days=30)),
        ("NOVEMBRE", RESERVOIR_URL, RESERVOIRS, at),
    ):
        table = parse_reservoir_table(
            synthetic_reservoir_pdf(rows, month=month),
            source_url=url,
            acquired_at=day,
            data_origin="synthetic",
        )
        extra = {}
        if month == "NOVEMBRE":
            projects = parse_opencoesione_csv(
                synthetic_projects_csv(
                    [
                        project_row(),
                        project_row(
                            "FIXTURE2",
                            CUP="X00X00000000002",
                            OC_TITOLO_PROGETTO="Progetto sintetico per un serbatoio comunale",
                            COD_COMUNE="19084001:::19084021",
                            OC_FINANZ_TOT_PUB_NETTO="480000,00",
                            TOT_PAGAMENTI="480000,00",
                            OC_STATO_PROGETTO="Concluso",
                            OC_DATA_FINE_PROGETTO_EFFETTIVA="20260630",
                        ),
                    ]
                ),
                source_url=PROJECTS_URL,
                acquired_at=day,
                data_origin="synthetic",
            )
            extra = dict(
                projects=projects["projects"],
                climate=load_climate(
                    [
                        climate_record("2026-09", precipitation_mm=12.2, mean_temperature_c=24.6),
                        climate_record("2026-10"),
                        climate_record(
                            "2026-10",
                            station="Stazione sintetica Beta",
                            municipality_istat_code="084041",
                            precipitation_mm=58.0,
                            mean_temperature_c=None,
                            estimated_by_source=True,
                        ),
                    ],
                    acquired_at=day,
                    data_origin="synthetic",
                ),
                ordinances=load_ordinances(
                    [
                        ordinance_record(),
                        ordinance_record(
                            act_number="FIXTURE-2",
                            issued_on="2026-11-18",
                            kind="revoca",
                            title="Revoca sintetica dell'ordinanza dimostrativa",
                            scope_note=None,
                            revokes={"act_number": "FIXTURE-1", "issued_on": "2026-11-10"},
                        ),
                    ],
                    acquired_at=day,
                    registry=REGISTRY,
                    data_origin="synthetic",
                ),
                population=load_population(
                    [population_record(), population_record("084001", 50_000)],
                    data_origin="synthetic",
                ),
            )
        reports.append(
            ingest_context(
                store,
                reservoir_tables=[table],
                observed_at=day,
                run_id=f"synthetic-context-{month.lower()}",
                data_origin="synthetic",
                registry=REGISTRY,
                **extra,
            )
        )
    return reports


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("data/demo-context"))
    parser.add_argument("--fixture", type=Path, help="Percorso della fixture web da rigenerare")
    args = parser.parse_args()
    database = args.output / "history.duckdb"
    if database.exists():
        parser.error("Usare una directory nuova; nessuno storico viene cancellato")
    store = Store(database)
    try:
        reports = scenario(store)
        preview = context_preview(store).model_dump(mode="json")
    finally:
        store.close()
    (args.output / "context.synthetic.json").write_bytes(encode(preview))
    if args.fixture:
        # Timestamp fisso: la fixture versionata non cambia a ogni rigenerazione.
        preview["generated_at"] = "2026-11-30T12:00:00Z"
        args.fixture.write_text(json.dumps(preview, ensure_ascii=False, indent=2) + "\n")
    summary = dict(
        data_origin="synthetic",
        reports=reports,
        sections={
            k: len(preview[k]) for k in ("reservoirs", "climate", "investments", "ordinances")
        },
        indicator_basis=preview["indicators"]["basis"],
        publication_approved=False,
    )
    (args.output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
