"""Persistenza Phase 6: tabelle additive, run separati dallo storico operativo.

I run di contesto non entrano in ingestion_runs: un prospetto degli invasi da rivedere
non deve bloccare né alterare lo stato di aggiornamento degli eventi di servizio.
"""

import json
from datetime import datetime
from uuid import uuid4

from vinnioi.aica import document_id
from vinnioi.context_models import (
    ClimateObservation,
    InvestmentProject,
    MunicipalOrdinance,
    Population,
    ReservoirTable,
)
from vinnioi.context_sources import SOURCE_NAMES, allowed_context_url
from vinnioi.interventions import digest
from vinnioi.store import _insert

KINDS = ("reservoir_reading", "climate_observation", "investment_project", "municipal_ordinance")
VOLATILE = {"acquired_at", "document_hash", "source_url"}


def initialize_context(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS context_schema_version(version INTEGER PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS context_runs(
            run_id VARCHAR PRIMARY KEY, fingerprint VARCHAR NOT NULL,
            observed_at TIMESTAMPTZ NOT NULL, status VARCHAR NOT NULL,
            data_origin VARCHAR NOT NULL, error VARCHAR, report JSON);
        CREATE TABLE IF NOT EXISTS context_records(
            kind VARCHAR NOT NULL, record_id VARCHAR NOT NULL, source_id VARCHAR NOT NULL,
            channel VARCHAR NOT NULL, reference_date DATE, validation_status VARCHAR NOT NULL,
            first_seen_at TIMESTAMPTZ NOT NULL, last_seen_at TIMESTAMPTZ NOT NULL,
            payload JSON NOT NULL, PRIMARY KEY(kind, record_id));
        CREATE TABLE IF NOT EXISTS context_observations(
            observation_id VARCHAR PRIMARY KEY, kind VARCHAR NOT NULL,
            record_id VARCHAR NOT NULL, document_id VARCHAR NOT NULL, run_id VARCHAR NOT NULL,
            observed_at TIMESTAMPTZ NOT NULL, change_type VARCHAR NOT NULL,
            payload JSON NOT NULL);
        CREATE TABLE IF NOT EXISTS population(
            municipality_istat_code VARCHAR PRIMARY KEY, residents INTEGER NOT NULL,
            reference_date DATE NOT NULL, source_url VARCHAR NOT NULL,
            document_hash VARCHAR NOT NULL, data_origin VARCHAR NOT NULL);
    """)
    if not connection.execute("SELECT version FROM context_schema_version").fetchall():
        connection.execute("INSERT INTO context_schema_version VALUES (1)")
    for source_id, name in SOURCE_NAMES.items():
        connection.execute(
            "INSERT INTO sources VALUES (?, ?, NULL, false, false) ON CONFLICT DO NOTHING",
            [source_id, name],
        )


def _origins(connection) -> set[str]:
    rows = connection.execute("""SELECT data_origin FROM ingestion_runs
        UNION SELECT data_origin FROM context_runs
        UNION SELECT data_origin FROM population""").fetchall()
    return {row[0] for row in rows}


def _channel(kind, row, registry):
    if kind == "reservoir_reading":
        channel = "regione_invasi"
    elif kind == "climate_observation":
        channel = "sias_climate"
    elif kind == "investment_project":
        channel = "opencoesione_projects"
    else:
        channel = f"ordinances_{row.municipality_istat_code}"
    qualified = allowed_context_url(str(row.source_url), channel, registry)
    if not qualified and "publisher_host_unqualified" not in row.issues:
        # Solo i registri curati possono restare in revisione con editore non qualificato.
        raise ValueError("Provenienza fuori allowlist del canale di contesto")
    return channel


def ingest_context(
    store,
    *,
    reservoir_tables: list[ReservoirTable] | None = None,
    climate: list[ClimateObservation] | None = None,
    projects: list[InvestmentProject] | None = None,
    ordinances: list[MunicipalOrdinance] | None = None,
    population: list[Population] | None = None,
    input_errors: list[str] | None = None,
    observed_at: datetime,
    run_id: str | None = None,
    data_origin: str = "real",
    registry: dict | None = None,
) -> dict:
    connection = store.connection
    initialize_context(connection)
    tables = reservoir_tables or []
    batches = {
        "reservoir_reading": [row for table in tables for row in table.rows],
        "climate_observation": climate or [],
        "investment_project": projects or [],
        "municipal_ordinance": ordinances or [],
    }
    population = population or []
    input_errors = [*(input_errors or []), *(e for table in tables for e in table.errors)]
    everything = [row for rows in batches.values() for row in rows]
    if observed_at.tzinfo is None or data_origin not in {"real", "synthetic"}:
        raise ValueError("Timestamp e origine non validi")
    if any(row.data_origin != data_origin for row in [*everything, *population]):
        raise ValueError("Origine incoerente nel batch")
    if _origins(connection) - {data_origin}:
        raise ValueError("Non mescolare dati reali e sintetici")
    if any(row.acquired_at > observed_at for row in everything):
        raise ValueError("Osservazione precedente all'acquisizione")
    identifiers = {
        "reservoir_reading": "reading_id",
        "climate_observation": "observation_id",
        "investment_project": "project_id",
        "municipal_ordinance": "ordinance_id",
    }
    for kind, rows in batches.items():
        keys = [getattr(row, identifiers[kind]) for row in rows]
        if len(set(keys)) != len(keys):
            raise ValueError("Record duplicato nello stesso batch")
    run_id = run_id or str(uuid4())
    fingerprint = digest(
        [
            observed_at,
            data_origin,
            {k: [r.model_dump(mode="json") for r in v] for k, v in batches.items()},
            [p.model_dump(mode="json") for p in population],
            input_errors,
        ]
    )
    previous = connection.execute(
        "SELECT fingerprint, status, report FROM context_runs WHERE run_id=?", [run_id]
    ).fetchone()
    if previous:
        if previous[:2] != (fingerprint, "completed"):
            raise ValueError("Replay incoerente o run non completato")
        return json.loads(previous[2])
    last = connection.execute(
        "SELECT max(observed_at) FROM context_runs WHERE status='completed'"
    ).fetchone()[0]
    if last and observed_at <= last:
        raise ValueError("Run fuori ordine")
    _insert(
        connection,
        "context_runs",
        dict(
            run_id=run_id,
            fingerprint=fingerprint,
            observed_at=observed_at,
            status="running",
            data_origin=data_origin,
        ),
    )
    try:
        connection.execute("BEGIN TRANSACTION")
        changes = {}
        for kind, rows in batches.items():
            for row in rows:
                channel = _channel(kind, row, registry)
                record_id = getattr(row, identifiers[kind])
                change = _store(connection, kind, record_id, row, run_id, observed_at, channel)
                changes[change] = changes.get(change, 0) + 1
        for row in population:
            connection.execute(
                "DELETE FROM population WHERE municipality_istat_code=?",
                [row.municipality_istat_code],
            )
            _insert(connection, "population", row.model_dump(mode="json"))
        report = dict(
            run_id=run_id,
            data_origin=data_origin,
            records={kind: len(rows) for kind, rows in batches.items()},
            population_rows=len(population),
            changes=changes,
            review_records=sum(r.validation_status == "needs_review" for r in everything),
            errors=len(input_errors),
            input_errors=input_errors,
            publication_approved=False,
        )
        connection.execute(
            "UPDATE context_runs SET status='completed', report=? WHERE run_id=?",
            [json.dumps(report), run_id],
        )
        connection.execute("COMMIT")
        return report
    except Exception as error:
        connection.execute("ROLLBACK")
        connection.execute(
            "UPDATE context_runs SET status='failed', error=? WHERE run_id=?",
            [type(error).__name__, run_id],
        )
        raise


def _store(connection, kind, record_id, row, run_id, at, channel):
    payload = row.model_dump(mode="json")
    doc_id = document_id(str(row.source_url), row.document_hash)
    connection.execute(
        """INSERT INTO source_documents VALUES
        (?, ?, ?, ?, NULL, ?, NULL, ?, ?, true) ON CONFLICT DO NOTHING""",
        [
            doc_id,
            row.source_id,
            str(row.source_url),
            row.document_hash,
            row.acquired_at,
            row.parser_version,
            kind,
        ],
    )
    old = connection.execute(
        "SELECT first_seen_at, payload FROM context_records WHERE kind=? AND record_id=?",
        [kind, record_id],
    ).fetchone()

    def content(value):
        return {k: v for k, v in value.items() if k not in VOLATILE}

    change = (
        "new"
        if old is None
        else "known"
        if content(json.loads(old[1])) == content(payload)
        else "changed"
    )
    # La proiezione corrente è sostituita; ogni versione osservata resta nello storico.
    connection.execute(
        "DELETE FROM context_records WHERE kind=? AND record_id=?", [kind, record_id]
    )
    _insert(
        connection,
        "context_records",
        dict(
            kind=kind,
            record_id=record_id,
            source_id=row.source_id,
            channel=channel,
            reference_date=getattr(row, "reference_date", None)
            or getattr(row, "issued_on", None)
            or getattr(row, "data_reference_date", None),
            validation_status=row.validation_status,
            first_seen_at=old[0] if old else row.acquired_at,
            last_seen_at=at,
            payload=payload,
        ),
    )
    _insert(
        connection,
        "context_observations",
        dict(
            observation_id=digest([run_id, doc_id, kind, record_id]),
            kind=kind,
            record_id=record_id,
            document_id=doc_id,
            run_id=run_id,
            observed_at=at,
            change_type=change,
            payload=payload,
        ),
    )
    return change


def context_rows(connection, kind: str, *, validated_only: bool = True) -> list[dict]:
    if kind not in KINDS:
        raise ValueError("Tipo di record di contesto sconosciuto")
    query = "SELECT payload, channel FROM context_records WHERE kind=?"
    if validated_only:
        query += " AND validation_status='validated'"
    return [
        json.loads(raw) | {"channel": channel}
        for raw, channel in connection.execute(query + " ORDER BY record_id", [kind]).fetchall()
    ]
