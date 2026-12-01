"""Calendari AICA HTML. Nessuna data completata usando l'orologio del crawler."""

import hashlib
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from vinnioi.interventions import ValidationStatus, digest
from vinnioi.municipalities import lookup, normalize
from vinnioi.source_http import allowed_page
from vinnioi.water_models import CalendarResult, Turnation

# Stati che la fonte scrive nella cella al posto di un orario: riportati, non interpretati.
DECLARED_STATES = {"rinviato", "sospeso", "turno in corso", "aperto da ieri", "turno ridotto"}


WEEKDAYS = {"lun": 0, "mar": 1, "mer": 2, "gio": 3, "ven": 4, "sab": 5, "dom": 6}
LABEL = re.compile(r"^(lun|mar|mer|gio|ven|sab|dom)[a-z]*\.?\s+(\d{1,2})$")
WEEK_WINDOW_DAYS = 21
MIN_WEEK_LABELS = 5


def propose_week(labels: list[str], acquired_at: datetime) -> list[date] | None:
    """Date coerenti con una sequenza "giorno della settimana + numero", se univoche.

    È una proposta, non un dato della fonte: serve una sola settimana, vicina alla
    consultazione, in cui ogni etichetta coincide per giorno della settimana e numero in
    giorni consecutivi. Sequenze corte, ambigue o incoerenti non producono nulla.
    """
    parsed = [LABEL.match(normalize(label)) for label in labels]
    if len(parsed) < MIN_WEEK_LABELS or not all(parsed):
        return None
    wanted = [(WEEKDAYS[m[1]], int(m[2])) for m in parsed]
    today = acquired_at.astimezone(ZoneInfo("Europe/Rome")).date()
    starts = []
    for offset in range(-WEEK_WINDOW_DAYS, WEEK_WINDOW_DAYS + 1):
        start = today + timedelta(days=offset)
        days = [start + timedelta(days=i) for i in range(len(wanted))]
        if all((d.weekday(), d.day) == w for d, w in zip(days, wanted, strict=True)):
            starts.append(days)
    return starts[0] if len(starts) == 1 else None


def _iso(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def parse_calendar(
    content: bytes, *, source_url: str, acquired_at: datetime, data_origin="real"
) -> CalendarResult:
    if not allowed_page(source_url, "aica_turnations"):
        raise ValueError("URL calendario non qualificato")
    version = hashlib.sha256(content).hexdigest()
    result = CalendarResult(version=version, source_url=source_url, acquired_at=acquired_at)
    soup = BeautifulSoup(content, "html.parser")
    blocks = soup.select(".turni-comune-blocco")
    if not blocks:
        result.errors.append("calendar_layout_not_recognized")
    seen = set()
    week: dict[str, date] = {}  # Etichetta normalizzata -> data proposta, unica nella pagina.
    week_conflict = False
    incomplete_blocks = set()
    block_rows: list[tuple[int, int]] = []
    for block_index, block in enumerate(blocks):
        errors_before, rows_before = len(result.errors), len(result.rows)
        title = block.select_one(".turni-titolo-comune")
        name = title.get_text(" ", strip=True) if title else None
        municipality = lookup(name)
        district = None
        if municipality is None and name and " – " in name:
            base, district = name.split(" – ", 1)
            municipality = lookup(base)  # Sottozone con comune esplicito, mai reti sovracomunali.

        valid_from = _iso(block.get("data-valid-from"))
        valid_until = _iso(block.get("data-valid-until"))
        tables = block.select("table.turni-tabella")
        if not tables:
            result.errors.append("municipality_without_tables")
        for table_index, table in enumerate(tables):
            parent = table.find_parent(class_="turni-serbatoio")
            header = parent.find("h3") if parent else None
            reservoir = header.get_text(" ", strip=True) if header else None
            headers = table.select("thead th")
            if len(headers) < 3 or [h.get_text(" ", strip=True) for h in headers[:2]] != [
                "Zona",
                "Vie servite",
            ]:
                result.errors.append("calendar_header_mismatch")
                continue
            labels = [h.get_text(" ", strip=True) for h in headers[2:]]
            proposal = None
            if not any(
                _iso(h.get("data-date")) or _iso(label)
                for h, label in zip(headers[2:], labels, strict=True)
            ):
                proposal = propose_week(labels, acquired_at)
            proposed = dict(zip(labels, proposal, strict=True)) if proposal else {}
            for label, day in proposed.items():
                if week.setdefault(normalize(label), day) != day:
                    week_conflict = True
            for row_index, physical in enumerate(table.select("tbody tr")):
                cells = physical.find_all("td", recursive=False)
                if len(cells) != len(headers):
                    result.errors.append("calendar_column_mismatch")
                    continue
                zone, streets = (c.get_text(" ", strip=True) for c in cells[:2])
                for column_index, (heading, cell) in enumerate(
                    zip(headers[2:], cells[2:], strict=True)
                ):
                    label = heading.get_text(" ", strip=True)
                    full_date = _iso(heading.get("data-date")) or _iso(label)
                    original = cell.get_text(" ", strip=True) or None
                    time_slot = (
                        original
                        if original
                        and re.fullmatch(
                            r"(?:[01]?\d|2[0-3]):[0-5]\d(?:\s*[-–]\s*(?:[01]?\d|2[0-3]):[0-5]\d)?|H24",
                            original,
                        )
                        else None
                    )
                    issues = []
                    if municipality is None:
                        issues.append("unknown_municipality")
                    proposed_date = None if full_date else proposed.get(label)
                    if full_date is None:
                        issues.append(
                            "calendar_week_requires_confirmation"
                            if proposed_date
                            else "calendar_date_incomplete"
                        )
                    if not zone:
                        issues.append("incomplete_calendar_location")
                    if (
                        original
                        and time_slot is None
                        and original.casefold() not in DECLARED_STATES
                    ):
                        issues.append("unknown_calendar_value")
                    if valid_from and valid_until and valid_until < valid_from:
                        issues.append("invalid_calendar_validity")
                    if full_date and (
                        (valid_from and full_date < valid_from)
                        or (valid_until and full_date > valid_until)
                    ):
                        issues.append("date_outside_validity")
                    identity = [
                        source_url,
                        name,
                        reservoir,
                        # Senza zona le righe si distinguono per le vie servite dichiarate.
                        zone or digest(["no-zone", streets]),
                        # Con una data dichiarata o proposta lo slot è lo stesso tra una
                        # versione e l'altra della pagina; senza, resta legato alla versione.
                        str(full_date or proposed_date or label),
                        None if full_date or proposed_date else version,
                    ]
                    identifier = digest(identity)
                    if identifier in seen:
                        result.errors.append("duplicate_calendar_slot")
                        identifier = digest(
                            [identifier, block_index, table_index, row_index, column_index]
                        )
                    seen.add(identifier)
                    result.rows.append(
                        Turnation(
                            turnation_id=identifier,
                            source_url=source_url,
                            calendar_version=version,
                            municipality=municipality["municipality"] if municipality else name,
                            municipality_istat_code=municipality["municipality_istat_code"]
                            if municipality
                            else None,
                            municipality_original=name,
                            district=district,
                            source_locator=f"{block_index}:{table_index}:{row_index}:{column_index}",
                            reservoir=reservoir,
                            zone=zone or None,
                            street_description=streets or None,
                            date=full_date,
                            proposed_date=proposed_date,
                            date_basis="declared" if full_date else None,
                            date_label_original=label,
                            time_slot=time_slot,
                            value_original=original,
                            valid_from=valid_from,
                            valid_until=valid_until,
                            notes=original if original and time_slot is None else None,
                            acquired_at=acquired_at,
                            issues=issues,
                            data_origin=data_origin,
                            validation_status=ValidationStatus.REVIEW
                            if issues
                            else ValidationStatus.VALIDATED,
                        )
                    )
        block_rows.append((rows_before, len(result.rows)))
        if len(result.errors) > errors_before:
            incomplete_blocks.add(block_index)
    # Ogni comune ha il proprio foglio: un errore blocca quel foglio, non gli altri.
    # Il calendario nel suo insieme resta comunque incompleto: nessuna assenza dedotta.
    for block_index, (start, end) in enumerate(block_rows):
        if block_index in incomplete_blocks:
            for row in result.rows[start:end]:
                row.issues = sorted(set(row.issues) | {"calendar_incomplete"})
                row.validation_status = ValidationStatus.REVIEW
    proposals = [row for row in result.rows if row.proposed_date]
    if week_conflict:
        # Tabelle della stessa pagina che indicano settimane diverse: nessuna proposta.
        result.errors.append("calendar_week_conflict")
        for row in proposals:
            row.proposed_date = None
            row.issues = sorted(
                (set(row.issues) - {"calendar_week_requires_confirmation"})
                | {"calendar_date_incomplete"}
            )
    elif proposals:
        result.proposed_week_start = min(week.values())
        result.proposed_week_end = max(week.values())
        result.week_signature = digest(
            [str(source_url), sorted((label, day.isoformat()) for label, day in week.items())]
        )
        for row in proposals:
            row.week_signature = result.week_signature
    result.complete = bool(result.rows) and not result.errors
    return result
