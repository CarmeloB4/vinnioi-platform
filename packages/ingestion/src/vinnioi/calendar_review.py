"""Conferma umana della settimana dei calendari: una decisione per settimana, append-only.

La pagina dei turni non pubblica mese né anno. Il parser propone le date dalla sequenza
"giorno della settimana + numero"; restano proposte finché una persona non conferma la
settimana. La conferma vale per quella firma (etichette e date proposte), quindi anche
per le versioni successive della stessa pagina nella stessa settimana.
"""

import json
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from vinnioi.interventions import ValidationStatus, digest
from vinnioi.store import _insert
from vinnioi.water_models import CalendarWeekDecision, Turnation

CONFIRMATION = "calendar_week_requires_confirmation"
AUTOMATIC_ACTOR = "automatic-policy-v1"


def initialize_calendar_review(connection):
    connection.execute("""CREATE TABLE IF NOT EXISTS calendar_week_decisions(
        decision_id VARCHAR PRIMARY KEY, week_signature VARCHAR NOT NULL,
        week_start DATE NOT NULL, week_end DATE NOT NULL, decision VARCHAR NOT NULL,
        actor VARCHAR NOT NULL, reason VARCHAR NOT NULL, decided_at TIMESTAMPTZ NOT NULL)""")


def confirmed_weeks(connection) -> set[str]:
    initialize_calendar_review(connection)
    rows = connection.execute(
        "SELECT week_signature FROM calendar_week_decisions WHERE decision='approve'"
    ).fetchall()
    return {row[0] for row in rows}


def confirm(row: Turnation) -> Turnation:
    """Applica una settimana già confermata: la data proposta diventa la data del turno."""
    row.date = row.proposed_date
    row.date_basis = "confirmed_week"
    row.issues = sorted(set(row.issues) - {CONFIRMATION})
    if row.valid_from and row.valid_until and not row.valid_from <= row.date <= row.valid_until:
        row.issues = sorted({*row.issues, "date_outside_validity"})
    row.validation_status = ValidationStatus.REVIEW if row.issues else ValidationStatus.VALIDATED
    return row


def confirm_automatically(connection, calendar) -> bool:
    """Conferma senza una persona solo se la consultazione cade nella settimana proposta.

    È lo stesso criterio con cui la pagina della fonte evidenzia "oggi". Una settimana
    proposta che non contiene il giorno di consultazione, o già decisa, resta com'è.
    """
    if not calendar.week_signature or not calendar.proposed_week_start:
        return False
    if connection.execute(
        "SELECT 1 FROM calendar_week_decisions WHERE week_signature=?", [calendar.week_signature]
    ).fetchone():
        return False
    today = calendar.acquired_at.astimezone(ZoneInfo("Europe/Rome")).date()
    if not calendar.proposed_week_start <= today <= calendar.proposed_week_end:
        return False
    decision = dict(
        week_signature=calendar.week_signature,
        week_start=calendar.proposed_week_start,
        week_end=calendar.proposed_week_end,
        decision="approve",
        actor=AUTOMATIC_ACTOR,
        reason="La data di consultazione cade nella settimana proposta",
        decided_at=calendar.acquired_at,
    )
    _insert(
        connection,
        "calendar_week_decisions",
        dict(decision_id=digest({k: str(v) for k, v in decision.items()}), **decision),
    )
    return True


def apply_confirmed_weeks(connection, calendars, *, automatic: bool = False) -> None:
    """Prima di salvare un calendario: le settimane già confermate non si richiedono di nuovo."""
    initialize_calendar_review(connection)
    if automatic:
        for calendar in calendars:
            confirm_automatically(connection, calendar)
    approved = confirmed_weeks(connection)
    for calendar in calendars:
        for row in calendar.rows:
            if row.week_signature in approved and row.proposed_date and row.date is None:
                confirm(row)


def pending_calendar_weeks(connection) -> list[dict]:
    initialize_calendar_review(connection)
    decided = {
        row[0]
        for row in connection.execute(
            "SELECT week_signature FROM calendar_week_decisions"
        ).fetchall()
    }
    weeks: dict[str, dict] = {}
    for (raw,) in connection.execute("SELECT payload FROM water_turnations").fetchall():
        row = json.loads(raw)
        signature = row.get("week_signature")
        if not signature or signature in decided or not row.get("proposed_date"):
            continue
        week = weeks.setdefault(
            signature,
            dict(
                week_signature=signature,
                source_url=row["source_url"],
                week_start=row["proposed_date"],
                week_end=row["proposed_date"],
                cells=0,
                labels={},
            ),
        )
        week["week_start"] = min(week["week_start"], row["proposed_date"])
        week["week_end"] = max(week["week_end"], row["proposed_date"])
        week["cells"] += 1
        week["labels"][row["date_label_original"]] = row["proposed_date"]
    for week in weeks.values():
        week["labels"] = dict(sorted(week["labels"].items(), key=lambda item: item[1]))
    return sorted(weeks.values(), key=lambda week: week["week_start"])


def apply_calendar_week(store, decision: CalendarWeekDecision, *, now=None) -> str:
    connection = store.connection
    initialize_calendar_review(connection)
    if decision.decided_at > (now or datetime.now(UTC)):
        raise ValueError("Decisione futura")
    identifier = digest(decision.model_dump(mode="json"))
    if connection.execute(
        "SELECT 1 FROM calendar_week_decisions WHERE decision_id=?", [identifier]
    ).fetchone():
        return identifier
    if connection.execute(
        "SELECT 1 FROM calendar_week_decisions WHERE week_signature=?",
        [decision.week_signature],
    ).fetchone():
        raise ValueError("Settimana già decisa: le decisioni sono append-only")
    pending = {w["week_signature"]: w for w in pending_calendar_weeks(connection)}
    week = pending.get(decision.week_signature)
    if week is None:
        raise ValueError("Nessuna settimana proposta con questa firma")
    if (decision.week_start.isoformat(), decision.week_end.isoformat()) != (
        week["week_start"],
        week["week_end"],
    ):
        # La persona conferma la proposta del parser: non può indicare un'altra settimana.
        raise ValueError("Settimana diversa da quella proposta")
    connection.execute("BEGIN TRANSACTION")
    try:
        _insert(
            connection,
            "calendar_week_decisions",
            dict(decision_id=identifier, **decision.model_dump(mode="json")),
        )
        if decision.decision == "approve":
            for identity, raw in connection.execute(
                "SELECT turnation_id, payload FROM water_turnations"
            ).fetchall():
                payload = json.loads(raw)
                if payload.get("week_signature") != decision.week_signature:
                    continue
                if not payload.get("proposed_date") or payload.get("date"):
                    continue
                row = confirm(Turnation.model_validate(payload))
                # Le osservazioni storiche conservano il payload originale senza data.
                connection.execute(
                    """UPDATE water_turnations SET payload=?, calendar_date=?,
                       validation_status=? WHERE turnation_id=?""",
                    [
                        json.dumps(row.model_dump(mode="json")),
                        row.date,
                        row.validation_status,
                        identity,
                    ],
                )
        connection.execute("COMMIT")
    except Exception:
        connection.execute("ROLLBACK")
        raise
    return identifier
