"""Fixture generate: TUTTI gli interventi sono inventati a scopo di test.

I nomi dei comuni sono voci dell'anagrafica ISTAT; non indicano eventi reali.
Nessun contenuto AICA è copiato nelle fixture.
"""

from vinnioi.minipdf import Page, build

HEADER = ["Pos.", "Cod. Intervento", "Indirizzo", "Tipo / Rete", "Stato", "Impatto"]


def synthetic_pdf(
    pages: list[list[list[str]]],
    *,
    municipality="Agrigento",
    total: int | None = None,
    header: list[str] | None = None,
    title: bool = True,
) -> bytes:
    if total is None:
        total = sum(bool(row[0]) for page in pages for row in page)
    document = []
    for page_number, rows in enumerate(pages):
        page = Page(width=842, height=595)
        page.text(40, 24, "FIXTURE SINTETICA - NON SONO DATI REALI", 9)
        if title:
            page.text(40, 42, f"Interventi - {municipality.upper()}", 12)
        if page_number == 0:
            page.text(40, 60, f"Totale interventi: {total}", 9)
            page.text(40, 75, "Generato il: 01/01/2026 alle 10:00:00", 9)
        boundaries = [40, 82, 195, 436, 575, 669, 800]
        for index, row in enumerate([header or HEADER, *rows]):
            top = 100 + index * 38
            for column, value in enumerate(row):
                left = boundaries[column]
                page.rect(left, top, boundaries[column + 1], top + 38)
                for line, text in enumerate(value.split("\n")):
                    page.text(left + 4, top + 12 + line * 11, text, 8)
        document.append(page)
    return build(document)


def synthetic_row(
    identifier="2026_1",
    *,
    position="1",
    address="VIA TEST SINTETICA 1",
    status="PIANIFICATO",
    network="IDRICA",
) -> list[str]:
    return [position, identifier, address, f"Idrico leggero\n{network}", status, "Zona di test"]
