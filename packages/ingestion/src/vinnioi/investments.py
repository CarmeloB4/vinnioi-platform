"""Progetti OpenCoesione sul territorio agrigentino: finanziamenti dichiarati, non lavori eseguiti.

Legge il CSV dei progetti (separatore `;`, valori multipli separati da `:::`).
Colonne mancanti o layout diverso fermano l'elaborazione: nessun campo viene indovinato.
"""

import csv
import hashlib
import io
import re
from datetime import date, datetime

from pydantic import ValidationError

from vinnioi.context_models import InvestmentProject
from vinnioi.context_sources import allowed_context_url
from vinnioi.interventions import ValidationStatus, digest
from vinnioi.municipalities import municipalities

REQUIRED = {
    "COD_LOCALE_PROGETTO",
    "OC_TITOLO_PROGETTO",
    "COD_COMUNE",
    "OC_FINANZ_TOT_PUB_NETTO",
    "TOT_PAGAMENTI",
    "OC_STATO_PROGETTO",
}
MAX_ROWS = 200_000


def _amount(value: str | None) -> float | None:
    value = (value or "").strip()
    if not value:
        return None
    if not re.fullmatch(r"\d{1,3}(?:\.\d{3})*(?:,\d+)?|\d+(?:[.,]\d+)?", value):
        raise ValueError("importo")
    if "," in value:
        value = value.replace(".", "").replace(",", ".")
    return float(value)


def _date(value: str | None) -> date | None:
    value = (value or "").strip()
    if not value:
        return None
    return datetime.strptime(value, "%Y%m%d").date()


def parse_opencoesione_csv(
    content: bytes,
    *,
    source_url: str,
    acquired_at: datetime,
    data_origin: str = "real",
    themes: set[str] | None = None,
) -> dict:
    """themes: diciture esatte di OC_TEMA_SINTETICO da includere; None non filtra."""
    sha = hashlib.sha256(content).hexdigest()
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError("CSV non UTF-8: layout da riqualificare") from error
    reader = csv.DictReader(io.StringIO(text), delimiter=";")
    missing = REQUIRED - set(reader.fieldnames or [])
    if missing:
        raise ValueError("Tracciato OpenCoesione non riconosciuto: " + ", ".join(sorted(missing)))
    known = {m["municipality_istat_code"] for m in municipalities()}
    projects, errors, outside, filtered, seen = [], [], 0, 0, set()
    for number, row in enumerate(reader, start=2):
        if number > MAX_ROWS:
            raise ValueError("CSV oltre il limite di righe consentito")
        identifier = (row["COD_LOCALE_PROGETTO"] or "").strip()
        # Il codice può includere il prefisso regionale: contano le ultime sei cifre.
        codes = sorted(
            {
                c.strip()[-6:]
                for c in (row["COD_COMUNE"] or "").split(":::")
                if c.strip()[-6:] in known
            }
        )
        if not codes:
            outside += 1
            continue
        theme = (row.get("OC_TEMA_SINTETICO") or "").strip() or None
        if themes is not None and theme not in themes:
            filtered += 1
            continue
        if not identifier or identifier in seen:
            errors.append(f"duplicate_or_missing_id:{number}")
            continue
        seen.add(identifier)
        issues, values = [], {}
        for field, column in (
            ("public_cost_eur", "OC_FINANZ_TOT_PUB_NETTO"),
            ("payments_eur", "TOT_PAGAMENTI"),
        ):
            try:
                values[field] = _amount(row[column])
            except ValueError:
                values[field] = None
                issues.append(f"invalid_amount:{column}")
        for field, column in (
            ("start_date", "OC_DATA_INIZIO_PROGETTO"),
            ("planned_end_date", "OC_DATA_FINE_PROGETTO_PREVISTA"),
            ("actual_end_date", "OC_DATA_FINE_PROGETTO_EFFETTIVA"),
            ("data_reference_date", "DATA_AGGIORNAMENTO"),
        ):
            try:
                values[field] = _date(row.get(column))
            except ValueError:
                values[field] = None
                issues.append(f"invalid_date:{column}")
        if (
            values["public_cost_eur"] is not None
            and values["payments_eur"] is not None
            and values["payments_eur"] > values["public_cost_eur"] * 1.001
        ):
            issues.append("payments_exceed_cost")
        cup = (row.get("CUP") or "").strip().upper() or None
        if cup and (":::" in cup or not re.fullmatch(r"[A-Z0-9]{15}", cup)):
            # Più CUP o formato inatteso: il progetto resta, il codice non viene scelto a caso.
            cup = None
            issues.append("cup_not_single")
        link = (row.get("OC_LINK") or "").strip()
        try:
            projects.append(
                InvestmentProject(
                    project_id=digest(["opencoesione", identifier]),
                    source_project_id=identifier,
                    cup=cup,
                    title=" ".join((row["OC_TITOLO_PROGETTO"] or "").split()),
                    theme_original=theme,
                    programming_cycle=(row.get("OC_DESCR_CICLO") or "").strip() or None,
                    municipality_istat_codes=codes,
                    declared_status=(row["OC_STATO_PROGETTO"] or "").strip() or None,
                    project_url=(
                        link if allowed_context_url(link, "opencoesione_projects") else None
                    ),
                    source_url=source_url,
                    document_hash=sha,
                    acquired_at=acquired_at,
                    issues=issues,
                    validation_status=(
                        ValidationStatus.REVIEW if issues else ValidationStatus.VALIDATED
                    ),
                    data_origin=data_origin,
                    **values,
                )
            )
        except ValidationError:
            errors.append(f"invalid_row:{number}")
    return dict(
        projects=projects,
        errors=errors,
        outside_scope=outside,
        filtered_by_theme=filtered,
        document_hash=sha,
        source_url=source_url,
    )
