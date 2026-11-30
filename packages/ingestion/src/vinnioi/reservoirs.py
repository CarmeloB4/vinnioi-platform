"""Prospetto mensile dei volumi invasati: righe dichiarate, mai disponibilità dedotta.

Layout `adb_prospetto_v1`: numero, diga e corso d'acqua, capacità, volume del mese,
volume del mese precedente, scarto, volume dell'anno precedente, utilizzazione/gestore.
Numeri con virgola decimale in Mmc. Il parser si ferma davanti a layout diversi.
"""

import hashlib
import re
import unicodedata
from datetime import date, datetime

import pymupdf

from vinnioi.context_models import ReservoirReading, ReservoirTable
from vinnioi.interventions import ValidationStatus, digest

MONTHS = {
    name: index
    for index, name in enumerate(
        "GENNAIO FEBBRAIO MARZO APRILE MAGGIO GIUGNO LUGLIO AGOSTO SETTEMBRE "
        "OTTOBRE NOVEMBRE DICEMBRE".split(),
        start=1,
    )
}
NUMBER = r"-?\d{1,4},\d{1,2}"
TITLE = re.compile(
    r"PROSPETTO\s+VOLUMI\s+INVASATI.*?\bAL\s+(\d{1,2})\s*[°ºo]?\s+([A-Z]+)\s+(\d{4})", re.S
)
ROW = re.compile(
    rf"^(?P<position>\d{{1,2}})\s+(?P<label>[^\d\s].*?)\s+(?P<values>{NUMBER}(?:\s+{NUMBER}){{4}})"
    r"(?:\s+(?P<usage>\D.*))?$"
)
TOTAL = re.compile(rf"^TOTALI\s+(?P<values>{NUMBER}(?:\s+{NUMBER}){{3}})\b")
CANDIDATE = re.compile(r"^\d{1,2}\s+[A-ZÀ-Ý(]")


def slug(value: str) -> str:
    plain = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")


def _number(value: str) -> float:
    return float(value.replace(",", "."))


def _lines(content: bytes, max_pages: int = 6) -> list[str]:
    """Ricompone le righe per baseline: le celle di una tabella non seguono l'ordine del testo."""
    if not content.startswith(b"%PDF-"):
        raise ValueError("Il contenuto non è un PDF")
    with pymupdf.open(stream=content, filetype="pdf") as document:
        if document.is_encrypted or len(document) > max_pages:
            raise ValueError("PDF cifrato o troppo esteso per un prospetto mensile")
        lines = []
        for page in document:
            rows: dict[int, list[tuple[float, str]]] = {}
            for x0, _y0, _x1, y1, word, *_ in page.get_text("words"):
                rows.setdefault(round(y1 / 3), []).append((x0, word))
            lines += [" ".join(w for _, w in sorted(rows[key])) for key in sorted(rows)]
    if not lines:
        raise ValueError("PDF senza testo: necessaria revisione/OCR, nessuna lettura generata")
    return lines


def parse_reservoir_table(
    content: bytes, *, source_url: str, acquired_at: datetime, data_origin: str = "real"
) -> ReservoirTable:
    sha = hashlib.sha256(content).hexdigest()
    result = ReservoirTable(document_hash=sha, source_url=source_url, acquired_at=acquired_at)
    lines = _lines(content)
    title = TITLE.search(" ".join(lines).upper())
    if not title or title.group(2) not in MONTHS:
        result.errors.append("unknown_layout:title")
        return result
    try:
        reference = date(int(title.group(3)), MONTHS[title.group(2)], int(title.group(1)))
    except ValueError:
        result.errors.append("invalid_reference_date")
        return result
    if reference > acquired_at.date():
        # Una data futura indica un titolo letto male: nessuna riga viene accettata.
        result.errors.append("reference_date_after_acquisition")
        return result
    result.reference_date = reference
    positions, totals = [], None
    for line in lines:
        total = TOTAL.match(line.upper())
        if total:
            totals = [_number(v) for v in total.group("values").split()]
            continue
        match = ROW.match(line)
        if not match:
            if CANDIDATE.match(line):
                result.errors.append(f"unparsed_row:{line.split()[0]}")
            continue
        capacity, current, previous, delta, last_year = (
            _number(v) for v in match.group("values").split()
        )
        label = match.group("label")
        footnote = "(*)" in label
        label = " ".join(label.replace("(*)", " ").split())
        issues = []
        if abs(current - previous - delta) > 0.011:
            issues.append("delta_mismatch")
        if min(capacity, current, previous, last_year) < 0:
            result.errors.append(f"negative_volume:{match.group('position')}")
            continue
        if capacity and current > capacity * 1.05:
            issues.append("volume_above_capacity")
        key = slug(label)
        if not key or any(row.reservoir_key == key for row in result.rows):
            result.errors.append(f"duplicate_or_empty_label:{match.group('position')}")
            continue
        positions.append(int(match.group("position")))
        result.rows.append(
            ReservoirReading(
                reading_id=digest(["regione_adb", key, reference]),
                reservoir_key=key,
                label_original=label,
                reference_date=reference,
                capacity_mcm=capacity,
                volume_mcm=current,
                previous_month_volume_mcm=previous,
                previous_year_volume_mcm=last_year,
                usage_original=(match.group("usage") or "").strip() or None,
                has_footnote=footnote,
                source_url=source_url,
                document_hash=sha,
                acquired_at=acquired_at,
                issues=issues,
                data_origin=data_origin,
            )
        )
    if not result.rows:
        result.errors.append("unknown_layout:no_rows")
        return result
    if positions != list(range(1, len(positions) + 1)):
        result.errors.append("row_sequence_gap")
    if totals is None:
        result.errors.append("missing_totals")
    else:
        result.declared_total_mcm = totals[0]
        sums = (
            sum(r.volume_mcm for r in result.rows),
            sum(r.previous_month_volume_mcm for r in result.rows),
            None,
            sum(r.previous_year_volume_mcm for r in result.rows),
        )
        # Tolleranza: arrotondamento a due decimali su ogni riga del prospetto.
        tolerance = 0.005 * len(result.rows) + 0.011
        if any(s is not None and abs(s - t) > tolerance for s, t in zip(sums, totals, strict=True)):
            result.errors.append("totals_mismatch")
    result.complete = not result.errors
    for row in result.rows:
        if result.complete and not row.issues:
            row.validation_status = ValidationStatus.VALIDATED
    return result
