"""Fixture di contesto interamente inventate: invasi, progetti, clima e ordinanze fittizi.

I nomi dei comuni sono voci dell'anagrafica ISTAT e non indicano fatti reali.
Nessun contenuto di Regione Siciliana, SIAS, OpenCoesione o di un Comune è riprodotto.
"""

import pymupdf

RESERVOIR_URL = (
    "https://www.regione.sicilia.it/system/files/2026-11/0__2026.11.01_A_Tabella_volumi_invasi.pdf"
)
CLIMATE_URL = "https://www.sias.regione.sicilia.it/fixture-sintetica/"
PROJECTS_URL = "https://opencoesione.gov.it/it/opendata/fixture-sintetica.csv"
ORDINANCE_HOST = "albo.comune-sintetico.example"
ORDINANCE_URL = f"https://{ORDINANCE_HOST}/atti/fixture-sintetica/"
REGISTRY = {"ordinances_084021": {"host": ORDINANCE_HOST}}

# (posizione, diga e corso d'acqua, capacità, mese, mese precedente, anno precedente, uso)
RESERVOIRS = [
    ("1", "INVASO SINTETICO ALFA TORRENTE TEST", 20.00, 12.50, 10.00, 6.25, "POTABILE FIXTURE"),
    ("2", "INVASO SINTETICO BETA (Prova) RIO TEST", 35.50, 8.20, 8.45, 9.00, "IRR. FIXTURE"),
    ("3", "INVASO SINTETICO GAMMA FIUME TEST", 10.00, 4.00, 3.10, 2.00, "IRR. - POT. FIXTURE"),
]


def _it(value: float | None) -> str:
    if value is None:
        return "n.d."
    return f"{value:.2f}".replace(".", ",")


def synthetic_reservoir_pdf(
    rows=RESERVOIRS,
    *,
    day="1°",
    month="NOVEMBRE",
    year=2026,
    totals: tuple[float, float, float, float] | None = None,
    title=True,
    footnote_row: int | None = None,
) -> bytes:
    if totals is None:
        current = sum(r[3] for r in rows)
        previous = sum(r[4] for r in rows)
        totals = (current, previous, current - previous, sum(r[5] for r in rows))
    columns = [40, 62, 330, 400, 470, 540, 610, 680]
    with pymupdf.open() as document:
        page = document.new_page(width=842, height=595)
        page.insert_text((40, 24), "FIXTURE SINTETICA - NON SONO DATI REALI", fontsize=9)
        if title:
            page.insert_text(
                (40, 44),
                f"PROSPETTO VOLUMI INVASATI NELLE DIGHE DELLA SICILIA AL {day} {month} {year}",
                fontsize=11,
            )
        for index, (position, label, capacity, now, before, last_year, usage) in enumerate(rows):
            if footnote_row == index:
                label += " (*)"
            cells = [position, label, *map(_it, (capacity, now, before, now - before, last_year))]
            for x, text in zip(columns, [*cells, usage], strict=True):
                page.insert_text((x, 90 + index * 18), text, fontsize=8)
        if totals:
            y = 90 + len(rows) * 18
            page.insert_text((62, y), "TOTALI", fontsize=8)
            for x, value in zip(columns[3:7], totals, strict=True):
                page.insert_text((x, y), _it(value), fontsize=8)
        return document.tobytes(no_new_id=True)


CSV_HEADER = [
    "COD_LOCALE_PROGETTO",
    "CUP",
    "OC_TITOLO_PROGETTO",
    "OC_LINK",
    "OC_DESCR_CICLO",
    "OC_TEMA_SINTETICO",
    "COD_COMUNE",
    "OC_FINANZ_TOT_PUB_NETTO",
    "TOT_PAGAMENTI",
    "OC_STATO_PROGETTO",
    "OC_DATA_INIZIO_PROGETTO",
    "OC_DATA_FINE_PROGETTO_PREVISTA",
    "OC_DATA_FINE_PROGETTO_EFFETTIVA",
    "DATA_AGGIORNAMENTO",
]


def project_row(identifier="FIXTURE1", **overrides) -> dict:
    row = dict(
        COD_LOCALE_PROGETTO=identifier,
        CUP="X00X00000000001",
        OC_TITOLO_PROGETTO="Progetto sintetico di rifacimento rete idrica",
        OC_LINK=f"https://opencoesione.gov.it/it/dati/progetti/{identifier.lower()}/",
        OC_DESCR_CICLO="Ciclo di programmazione sintetico",
        OC_TEMA_SINTETICO="Ambiente",
        COD_COMUNE="19084021",
        OC_FINANZ_TOT_PUB_NETTO="1.250.000,50",
        TOT_PAGAMENTI="250000,00",
        OC_STATO_PROGETTO="In corso",
        OC_DATA_INIZIO_PROGETTO="20250115",
        OC_DATA_FINE_PROGETTO_PREVISTA="20271231",
        OC_DATA_FINE_PROGETTO_EFFETTIVA="",
        DATA_AGGIORNAMENTO="20260831",
    )
    return row | overrides


def synthetic_projects_csv(rows: list[dict] | None = None, *, header=None) -> bytes:
    header = header or CSV_HEADER
    rows = [project_row()] if rows is None else rows
    lines = [";".join(header)]
    lines += [";".join(str(row.get(column, "")) for column in header) for row in rows]
    return ("﻿" + "\n".join(lines) + "\n").encode()


def climate_record(period="2026-10", **overrides) -> dict:
    return (
        dict(
            station="Stazione sintetica Alfa",
            municipality_istat_code="084001",
            period=period,
            precipitation_mm=42.4,
            mean_temperature_c=19.1,
            source_url=CLIMATE_URL,
            document_hash="c" * 64,
        )
        | overrides
    )


def ordinance_record(**overrides) -> dict:
    return (
        dict(
            municipality_istat_code="084021",
            act_number="FIXTURE-1",
            issued_on="2026-11-10",
            kind="divieto_uso_potabile",
            title="Ordinanza sintetica dimostrativa sull'uso dell'acqua",
            scope_note="Zona di test inventata",
            curated_by="revisore-sintetico",
            source_url=ORDINANCE_URL,
            document_hash="d" * 64,
        )
        | overrides
    )


def population_record(code="084021", residents=10_000) -> dict:
    return dict(
        municipality_istat_code=code,
        residents=residents,
        reference_date="2026-01-01",
        source_url="https://www.istat.it/fixture-sintetica/",
        document_hash="e" * 64,
    )
