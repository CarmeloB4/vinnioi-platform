"""Pipeline incrementale privata: ripristino, acquisizione limitata e commit verificato."""

import json
import logging
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import httpx

from vinnioi.aica import INDEX_URL, discover
from vinnioi.archive import Archive, encode
from vinnioi.context_cli import acquire_reservoir_tables, load_manifest
from vinnioi.context_store import ingest_context, pending_context_reviews
from vinnioi.datasets import export_datasets
from vinnioi.events import discover_articles, parse_article
from vinnioi.integration_cli import INDEXES
from vinnioi.integration_store import ingest_integration
from vinnioi.object_storage import sha256
from vinnioi.permissions import require_permissions
from vinnioi.source_http import CHANNELS, PageFetcher
from vinnioi.store import Store
from vinnioi.table_parser import parse_interventions
from vinnioi.transport import Fetcher
from vinnioi.turnations import parse_calendar

logger = logging.getLogger("vinnioi.production")


class RetryRead:
    def _get(self, url, limit):
        for attempt in range(3):
            try:
                return super()._get(url, limit)
            except httpx.HTTPStatusError as error:
                if error.response.status_code not in {500, 502, 503, 504} or attempt == 2:
                    raise
            except httpx.TransportError:
                if attempt == 2:
                    raise
        raise RuntimeError("Retry esauriti")


class ProductionPageFetcher(RetryRead, PageFetcher):
    pass


class ProductionPDFFetcher(RetryRead, Fetcher):
    pass


def acquire(channel, registry, *, client=None, limit=1):
    require_permissions(registry, channel, ["acquisition", "retention", "processing"])
    if channel == "aica" and registry[channel].get("pdf_parser_verified") is not True:
        # Il motore PDF è cambiato: serve un confronto umano su campioni reali autorizzati.
        raise PermissionError("Verifica del parser PDF su campioni reali necessaria")
    if limit not in range(1, 6):
        raise ValueError("Acquisizione limitata a 1-5 documenti per run")
    if channel != "aica" and channel not in CHANNELS:
        raise ValueError("Nessun connettore di produzione qualificato per questo canale")
    with httpx.Client() if client is None else _borrow(client) as session:
        if channel == "aica":
            fetcher = ProductionPDFFetcher(session, approved=True)
            documents = discover(fetcher.fetch(INDEX_URL).decode("utf-8"))[:limit]
            return [(doc.url, doc.comune, fetcher.fetch(doc.url)) for doc in documents]
        fetcher = ProductionPageFetcher(session, channel=channel, approved=True)
        index = INDEXES[channel]
        content = fetcher.fetch(index)
        if channel == "aica_turnations":
            return [(index, None, content)]
        urls = discover_articles(content.decode("utf-8"), index_url=index, channel=channel)[:limit]
        if not urls:
            raise ValueError("Indice senza articoli qualificati: non è un successo vuoto")
        return [(url, None, fetcher.fetch(url)) for url in urls]


class _borrow:
    def __init__(self, client):
        self.client = client

    def __enter__(self):
        return self.client

    def __exit__(self, *args):
        return False


def open_review_count(connection):
    technical = connection.execute("""SELECT count(*) FROM review_records r
        WHERE NOT EXISTS (SELECT 1 FROM review_decisions d
                          WHERE d.review_id=r.review_id)""").fetchone()[0]
    return technical + sum(
        connection.execute(
            f"SELECT count(*) FROM {table} WHERE validation_status='needs_review'"
        ).fetchone()[0]
        for table in ("water_events", "water_turnations")
    )


def run_pipeline(
    storage,
    registry,
    *,
    channel,
    run_id,
    initialize=False,
    client=None,
    inputs=None,
    observed_at=None,
    synthetic=False,
):
    """inputs è solo un punto di iniezione offline; la CLI non espone input sintetici remoti."""
    if not run_id or len(run_id) > 128:
        raise ValueError("Run id obbligatorio e limitato a 128 caratteri")
    if not synthetic:
        require_permissions(registry, channel, ["acquisition", "retention", "processing"])
    elif inputs is None:
        raise ValueError("Demo solo offline")
    origin = "synthetic" if synthetic else "real"
    archive = Archive(storage)
    with archive.transaction(), tempfile.TemporaryDirectory(prefix="vinnioi-run-") as root:
        if archive.state.get("origin", origin) != origin:
            raise ValueError("Origine archivio incoerente")
        # Una riesecuzione di un run remoto completato non acquisisce nuovamente la fonte.
        run_key = sha256(run_id.encode())
        fingerprint = sha256(
            encode(
                {
                    "channel": channel,
                    "registry": registry,
                    "origin": origin,
                    "inputs": [[url, name, sha256(body)] for url, name, body in inputs]
                    if inputs
                    else None,
                    "observed_at": observed_at.isoformat() if observed_at else None,
                }
            )
        )
        if previous := archive.state["runs"].get(run_key):
            if previous["fingerprint"] != fingerprint:
                raise ValueError("Run id riusato con input differente")
            archive.verify(previous["backup_id"])
            return previous["backup_id"]
        errors, quarantine, fatal = 0, 0, False
        try:
            logger.info(
                json.dumps({"stage": "restore", "status": "started", "run_id_hash": run_key})
            )
            database = archive.restore_head(Path(root) / "restored")
            if database is None:
                if not initialize:
                    raise ValueError(
                        "Archivio vuoto: prima inizializzazione esplicita obbligatoria"
                    )
                database = Path(root) / "history.duckdb"
            logger.info(
                json.dumps({"stage": "acquisition", "status": "started", "run_id_hash": run_key})
            )
            documents = inputs if inputs is not None else acquire(channel, registry, client=client)
            if not documents:
                raise ValueError("Nessun documento acquisito")
            at = observed_at or datetime.now(UTC)
            if at.tzinfo is None or at > datetime.now(UTC):
                raise ValueError("Tempo osservazione non valido")
            logger.info(
                json.dumps(
                    {"stage": "parsing_history", "status": "started", "run_id_hash": run_key}
                )
            )
            store = Store(database)
            try:
                if channel == "aica":
                    parsed = [
                        (
                            url,
                            name,
                            sha256(body),
                            parse_interventions(
                                body,
                                source_url=url,
                                municipality=name,
                                observed_at=at,
                                data_origin=origin,
                            ),
                        )
                        for url, name, body in documents
                    ]
                    report = store.ingest(parsed, observed_at=at, run_id=run_id, data_origin=origin)
                    # Un PDF illeggibile non ferma gli altri comuni; nessuno leggibile sì.
                    fatal = not any(result.complete for *_, result in parsed)
                else:
                    events, calendars, input_errors = [], [], []
                    for url, _, body in documents:
                        if channel == "aica_turnations":
                            calendars.append(
                                parse_calendar(
                                    body, source_url=url, acquired_at=at, data_origin=origin
                                )
                            )
                        else:
                            try:
                                event = parse_article(
                                    body,
                                    source_id=CHANNELS[channel][0],
                                    source_url=url,
                                    acquired_at=at,
                                    data_origin=origin,
                                )
                            except ValueError as error:
                                # Un articolo con struttura inattesa non ferma gli altri.
                                input_errors.append(
                                    dict(document=sha256(body), error=type(error).__name__)
                                )
                                continue
                            if event:
                                events.append(event)
                    report = ingest_integration(
                        store,
                        events=events,
                        calendars=calendars,
                        observed_at=at,
                        run_id=run_id,
                        data_origin=origin,
                        input_errors=input_errors,
                        automatic_weeks=registry.get(channel, {}).get(
                            "automatic_publication_approved"
                        )
                        is True,
                    )
                    # Fatale: pagina dei turni non riconosciuta o con settimane in conflitto,
                    # oppure nessun articolo leggibile. Errori di un solo foglio no.
                    fatal = any(
                        not calendar.rows
                        or {"calendar_layout_not_recognized", "calendar_week_conflict"}
                        & set(calendar.errors)
                        for calendar in calendars
                    ) or (bool(input_errors) and len(input_errors) == len(documents))
                snapshot = export_datasets(store, Path(root) / "exports")
                source_observed = store.connection.execute("""SELECT max(observed_at) FROM (
                    SELECT observed_at FROM intervention_observations UNION ALL
                    SELECT observed_at FROM event_observations UNION ALL
                    SELECT observed_at FROM turnation_observations)""").fetchone()[0]
                errors, quarantine = report["errors"], report["review_records"]
                open_reviews = open_review_count(store.connection)
            finally:
                store.close()
            if fatal:
                archive.record_attempt(status="failed", errors=errors, quarantine=quarantine)
                raise ValueError("Errori di parsing: ultimo snapshot valido invariato")
            logger.info(
                json.dumps({"stage": "backup", "status": "started", "run_id_hash": run_key})
            )
            identifier = archive.commit(database, snapshot, run_id, fingerprint, origin=origin)
            archive.state["open_quarantine_records"] = open_reviews
            archive.state["last_success_at"] = datetime.now(UTC).isoformat()
            archive.state["last_source_observed_at"] = (
                source_observed.isoformat() if source_observed else None
            )
            archive.record_attempt(
                status="needs_review" if quarantine or errors else "completed",
                errors=errors,
                quarantine=quarantine,
            )
            logger.info(
                json.dumps(
                    {
                        "stage": "backup_verified",
                        "status": "needs_review" if quarantine else "completed",
                        "run_id_hash": run_key,
                    }
                )
            )
            return identifier
        except Exception as error:
            archive.record_attempt(
                status="failed",
                errors=errors or int(isinstance(error, ValueError)),
                quarantine=quarantine,
                unreachable=int(isinstance(error, httpx.HTTPError)),
            )
            logger.error(
                json.dumps(
                    {
                        "stage": "pipeline",
                        "status": "failed",
                        "error_type": type(error).__name__,
                        "run_id_hash": run_key,
                    }
                )
            )
            raise


CONTEXT_USES = ["acquisition", "retention", "processing"]


def context_channels(batch) -> set[str]:
    channels = set()
    if any(table.rows for table in batch.get("reservoir_tables", [])):
        channels.add("regione_invasi")
    if batch.get("climate"):
        channels.add("sias_climate")
    if batch.get("projects"):
        channels.add("opencoesione_projects")
    channels |= {f"ordinances_{row.municipality_istat_code}" for row in batch.get("ordinances", [])}
    return channels


def open_context_review_count(connection):
    return len(pending_context_reviews(connection))


def run_context_pipeline(
    storage,
    registry,
    *,
    run_id,
    reservoir_page=None,
    manifest=None,
    initialize=False,
    client=None,
    observed_at=None,
    synthetic=False,
):
    """Contesto nello stesso archivio transazionale: una sola origine, un solo head.

    reservoir_page acquisisce il comunicato mensile; manifest è un percorso locale con
    file già legittimamente disponibili all'operatore. Mai entrambi nello stesso run.
    """
    if not run_id or len(run_id) > 128:
        raise ValueError("Run id obbligatorio e limitato a 128 caratteri")
    if (reservoir_page is None) == (manifest is None):
        raise ValueError("Indicare il comunicato sugli invasi oppure un manifest locale")
    if synthetic and manifest is None:
        raise ValueError("Demo solo offline")
    origin = "synthetic" if synthetic else "real"
    if reservoir_page is not None:
        # Prima di lock, restore e rete: senza permessi non parte nulla.
        require_permissions(registry, "regione_invasi", CONTEXT_USES)
        inputs = reservoir_page
    else:
        files = sorted(p for p in manifest.parent.rglob("*") if p.is_file())
        inputs = [[str(p.relative_to(manifest.parent)), sha256(p.read_bytes())] for p in files]
    archive = Archive(storage)
    with archive.transaction(), tempfile.TemporaryDirectory(prefix="vinnioi-context-") as root:
        if archive.state.get("origin", origin) != origin:
            raise ValueError("Origine archivio incoerente")
        run_key = sha256(run_id.encode())
        fingerprint = sha256(
            encode(
                {
                    "kind": "context",
                    "registry": registry,
                    "origin": origin,
                    "inputs": inputs,
                    "observed_at": observed_at.isoformat() if observed_at else None,
                }
            )
        )
        if previous := archive.state["runs"].get(run_key):
            if previous["fingerprint"] != fingerprint:
                raise ValueError("Run id riusato con input differente")
            archive.verify(previous["backup_id"])
            return previous["backup_id"]
        errors, quarantine = 0, 0
        try:
            database = archive.restore_head(Path(root) / "restored")
            if database is None:
                if not initialize:
                    raise ValueError(
                        "Archivio vuoto: prima inizializzazione esplicita obbligatoria"
                    )
                database = Path(root) / "history.duckdb"
            at = observed_at or datetime.now(UTC)
            if at.tzinfo is None or at > datetime.now(UTC):
                raise ValueError("Tempo osservazione non valido")
            if reservoir_page is not None:
                batch = dict(
                    reservoir_tables=acquire_reservoir_tables(
                        reservoir_page, registry, client=client, now=at
                    )
                )
            else:
                batch = load_manifest(
                    json.loads(manifest.read_text()),
                    manifest.parent,
                    at=at,
                    origin=origin,
                    registry=registry,
                )
            if not synthetic:
                for channel in sorted(context_channels(batch)):
                    require_permissions(registry, channel, CONTEXT_USES)
                rows = [
                    *(r for t in batch.get("reservoir_tables", []) for r in t.rows),
                    *batch.get("climate", []),
                    *batch.get("projects", []),
                    *batch.get("ordinances", []),
                ]
                if any("publisher_host_unqualified" in row.issues for row in rows):
                    raise PermissionError("Editore non qualificato: nessuna conservazione remota")
            store = Store(database)
            try:
                report = ingest_context(
                    store,
                    observed_at=at,
                    run_id=run_id,
                    data_origin=origin,
                    registry=registry,
                    **batch,
                )
                snapshot = export_datasets(store, Path(root) / "exports")
                errors, quarantine = report["errors"], report["review_records"]
                open_reviews = open_context_review_count(store.connection)
            finally:
                store.close()
            if errors:
                # Un prospetto incoerente non entra nell'archivio: l'head resta invariato.
                raise ValueError("Errori di parsing: ultimo snapshot valido invariato")
            identifier = archive.commit(database, snapshot, run_id, fingerprint, origin=origin)
            archive.state["open_context_review_records"] = open_reviews
            archive.state["context_last_success_at"] = datetime.now(UTC).isoformat()
            archive.record_attempt(
                status="needs_review" if quarantine else "completed", quarantine=quarantine
            )
            return identifier
        except Exception as error:
            archive.record_attempt(
                status="failed",
                errors=errors or int(isinstance(error, ValueError)),
                quarantine=quarantine,
                unreachable=int(isinstance(error, httpx.HTTPError)),
            )
            logger.error(
                json.dumps(
                    {
                        "stage": "context_pipeline",
                        "status": "failed",
                        "error_type": type(error).__name__,
                        "run_id_hash": run_key,
                    }
                )
            )
            raise
