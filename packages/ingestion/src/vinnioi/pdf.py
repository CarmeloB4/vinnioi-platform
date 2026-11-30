"""Unico punto di accesso al motore PDF: pdfplumber (MIT) su pdfminer.six (MIT).

I parser lavorano su parole con coordinate e celle geometriche, non su un motore
specifico: sostituirlo significa cambiare soltanto questo modulo.
"""

import hashlib
import io
from contextlib import contextmanager
from datetime import UTC, datetime

import pdfplumber
from pdfminer.pdfexceptions import PDFException
from pdfminer.psexceptions import PSException
from pdfplumber.utils.exceptions import PdfminerException

from vinnioi.models import PDFText

# Errori del motore su PDF corrotti, cifrati o troncati: sempre un rifiuto, mai un parziale.
PDF_ERRORS = (PdfminerException, PDFException, PSException, ValueError, RuntimeError)


@contextmanager
def open_pdf(content: bytes, *, max_pages: int = 100, max_bytes: int = 20_000_000):
    if not content.startswith(b"%PDF-") or len(content) > max_bytes:
        raise ValueError("Il contenuto non è un PDF o supera la dimensione ammessa")
    try:
        document = pdfplumber.open(io.BytesIO(content))
    except PDF_ERRORS as error:
        raise ValueError("PDF illeggibile o cifrato") from error
    try:
        if not 0 < len(document.pages) <= max_pages:
            raise ValueError("PDF vuoto o troppo esteso")
        yield document
    finally:
        document.close()


def page_words(page) -> list[tuple[float, float, float, float, str]]:
    """Parole come (x0, alto, x1, basso, testo), origine in alto a sinistra."""
    # Ordine del contenuto, non ordinamento per posizione: il testo che sborda da una
    # cella non deve fondersi con quello della cella accanto.
    return [
        (word["x0"], word["top"], word["x1"], word["bottom"], word["text"])
        for word in page.extract_words(keep_blank_chars=False, use_text_flow=True)
    ]


def page_text(page) -> str:
    return page.extract_text() or ""


def extract_pdf(content: bytes, max_pages: int = 100) -> PDFText:
    try:
        with open_pdf(content, max_pages=max_pages) as document:
            pages = [page_text(page).strip() for page in document.pages]
    except PDF_ERRORS as error:
        raise ValueError("PDF illeggibile, cifrato o troppo esteso") from error
    if not any(pages):
        raise ValueError("PDF senza testo: necessaria revisione/OCR, nessun evento generato")
    return PDFText(
        pages=pages,
        content_sha256=hashlib.sha256(content).hexdigest(),
        extracted_at=datetime.now(UTC),
    )
