"""Confronto una tantum tra il vecchio motore (PyMuPDF) e pdfplumber sugli stessi PDF.

PyMuPDF non è una dipendenza del progetto: installarlo solo per questa esecuzione.

    uv run --with "pymupdf>=1.26,<2" python scripts/compare_pdf_engines.py --input DIR

DIR è una directory creata da `vinnioi-sample collect`. L'output riporta conteggi e
nomi dei campi che differiscono, mai i valori: indirizzi e testi restano in locale.
"""

import argparse
import io
import json
from contextlib import contextmanager, redirect_stdout
from datetime import datetime
from pathlib import Path

import vinnioi.table_parser as table_parser
from vinnioi.table_parser import parse_interventions

FIELDS = (
    "source_intervention_id",
    "address",
    "intervention_type",
    "network_type",
    "reported_status",
    "page_number",
    "row_number",
    "issues",
    "validation_status",
)


class _Row:
    def __init__(self, cells):
        self.cells = cells


class _Table:
    def __init__(self, table):
        self.rows = [_Row(row.cells) for row in table.rows]


class _Page:
    def __init__(self, page):
        self.page = page

    def find_tables(self):
        return [_Table(table) for table in self.page.find_tables().tables]


class _Document:
    def __init__(self, document):
        self.pages = [_Page(page) for page in document]


@contextmanager
def _open_legacy(content, **_):
    import pymupdf

    if not content.startswith(b"%PDF-") or len(content) > 20_000_000:
        raise ValueError("Contenuto non PDF o oltre 20 MB")
    with pymupdf.open(stream=content, filetype="pdf") as document:
        if document.is_encrypted or not 0 < len(document) <= 100:
            raise ValueError("PDF cifrato, vuoto o oltre 100 pagine")
        yield _Document(document)


def _legacy(content, **kwargs):
    """Stesse regole del parser, con parole e celle lette come faceva PyMuPDF."""
    current = (table_parser.open_pdf, table_parser.page_text, table_parser.page_words)
    table_parser.open_pdf = _open_legacy
    table_parser.page_text = lambda page: page.page.get_text()
    table_parser.page_words = lambda page: [w[:5] for w in page.page.get_text("words")]
    try:
        # PyMuPDF scrive avvisi su stdout: non devono finire nel rapporto JSON.
        with redirect_stdout(io.StringIO()):
            return parse_interventions(content, **kwargs)
    finally:
        table_parser.open_pdf, table_parser.page_text, table_parser.page_words = current


def compare(folder: Path) -> list[dict]:
    manifest = json.loads((folder / "samples.json").read_text())
    at = datetime.fromisoformat(manifest["collected_at"])
    results = []
    for sample in manifest["samples"]:
        if sample["channel"] != "aica":
            continue
        content = (folder / sample["file"]).read_bytes()
        kwargs = dict(source_url=sample["url"], municipality=sample["municipality"], observed_at=at)
        new, old = parse_interventions(content, **kwargs), _legacy(content, **kwargs)
        differing = {}
        for index, (a, b) in enumerate(zip(new.rows, old.rows, strict=False)):
            for field in FIELDS:
                if getattr(a, field) != getattr(b, field):
                    differing.setdefault(field, []).append(index)
        results.append(
            dict(
                sample=sample["sha256"][:12],
                rows_pdfplumber=len(new.rows),
                rows_pymupdf=len(old.rows),
                expected_rows=new.expected_rows,
                errors_pdfplumber=new.errors,
                errors_pymupdf=old.errors,
                identical=len(new.rows) == len(old.rows)
                and not differing
                and new.errors == old.errors,
                differing_fields={k: len(v) for k, v in differing.items()},
                first_differing_rows={k: v[:5] for k, v in differing.items()},
            )
        )
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    print(json.dumps(compare(parser.parse_args().input.expanduser().resolve()), indent=2))
