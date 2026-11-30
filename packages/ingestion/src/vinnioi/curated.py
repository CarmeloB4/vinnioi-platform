"""Registri curati a mano: clima, ordinanze comunali e popolazione residente.

Per queste fonti non esiste un connettore qualificato: una persona trascrive il dato
dall'atto o dal bollettino ufficiale, indicando URL e hash del documento consultato.
"""

import re
from datetime import datetime

from vinnioi.context_models import ClimateObservation, MunicipalOrdinance, Population
from vinnioi.context_sources import allowed_context_url
from vinnioi.interventions import ValidationStatus, digest
from vinnioi.municipalities import municipalities
from vinnioi.reservoirs import slug

# Stesso criterio conservativo del publication gateway: email, codice fiscale, telefono.
PII = re.compile(
    r"[\w.+-]+@[\w.-]+\.[a-z]{2,}|\b[A-Z]{6}\d{2}[A-Z]\d{2}[A-Z]\d{3}[A-Z]\b|"
    r"\b(?:\+39\s*)?\d[\d .-]{7,}\d\b",
    re.I,
)


def _known():
    return {m["municipality_istat_code"] for m in municipalities()}


def load_climate(records: list[dict], *, acquired_at: datetime, data_origin: str = "real"):
    rows, seen = [], set()
    for raw in records:
        station = " ".join(str(raw["station"]).split())
        key = slug(station)
        identifier = digest(["sias", key, raw["period"]])
        if identifier in seen:
            raise ValueError("Osservazione climatica duplicata nel registro")
        seen.add(identifier)
        issues = []
        if not allowed_context_url(str(raw["source_url"]), "sias_climate"):
            issues.append("publisher_host_unqualified")
        code = raw.get("municipality_istat_code")
        if code is not None and code not in _known():
            raise ValueError("Comune della stazione non riconosciuto")
        if raw["period"] > acquired_at.strftime("%Y-%m"):
            raise ValueError("Periodo climatico successivo alla consultazione")
        rows.append(
            ClimateObservation(
                observation_id=identifier,
                station=station,
                station_key=key,
                acquired_at=acquired_at,
                data_origin=data_origin,
                issues=issues,
                validation_status=(
                    ValidationStatus.REVIEW if issues else ValidationStatus.VALIDATED
                ),
                **{k: v for k, v in raw.items() if k != "station"},
            )
        )
    return rows


def load_ordinances(
    records: list[dict],
    *,
    acquired_at: datetime,
    registry: dict | None = None,
    data_origin: str = "real",
):
    rows, by_reference = [], {}
    for raw in records:
        code = raw["municipality_istat_code"]
        if code not in _known():
            raise ValueError("Comune dell'ordinanza non riconosciuto")
        identifier = digest(["comune", code, raw["act_number"], raw["issued_on"]])
        if identifier in by_reference:
            raise ValueError("Ordinanza duplicata nel registro")
        issues = []
        if not allowed_context_url(str(raw["source_url"]), f"ordinances_{code}", registry):
            issues.append("publisher_host_unqualified")
        if any(PII.search(raw.get(field) or "") for field in ("title", "scope_note")):
            issues.append("possible_personal_data")
        revokes = raw.get("revokes")
        row = MunicipalOrdinance(
            ordinance_id=identifier,
            acquired_at=acquired_at,
            data_origin=data_origin,
            issues=issues,
            **{k: v for k, v in raw.items() if k != "revokes"},
            revokes_ordinance_id=(
                digest(["comune", code, revokes["act_number"], revokes["issued_on"]])
                if revokes
                else None
            ),
        )
        if row.issued_on > acquired_at.date():
            raise ValueError("Ordinanza datata dopo la consultazione")
        by_reference[identifier] = row
        rows.append(row)
    for row in rows:
        row.validation_status = (
            ValidationStatus.REVIEW if row.issues else ValidationStatus.VALIDATED
        )
    return rows


def load_population(records: list[dict], *, data_origin: str = "real"):
    rows = [Population(data_origin=data_origin, **raw) for raw in records]
    codes = [row.municipality_istat_code for row in rows]
    if len(set(codes)) != len(codes) or set(codes) - _known():
        raise ValueError("Popolazione con comuni duplicati o sconosciuti")
    return rows
