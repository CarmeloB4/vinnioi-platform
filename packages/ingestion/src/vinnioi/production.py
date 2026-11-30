"""Pipeline incrementale privata: ripristino, acquisizione limitata e commit verificato."""

import json
import logging
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import httpx

from vinnioi.aica import INDEX_URL, discover
from vinnioi.archive import Archive, encode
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
        errors, quarantine = 0, 0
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
                else:
                    events, calendars = [], []
                    for url, _, body in documents:
                        if channel == "aica_turnations":
                            calendars.append(
                                parse_calendar(
                                    body, source_url=url, acquired_at=at, data_origin=origin
                                )
                            )
                        else:
                            event = parse_article(
                                body,
                                source_id=CHANNELS[channel][0],
                                source_url=url,
                                acquired_at=at,
                                data_origin=origin,
                            )
                            if event:
                                events.append(event)
                    report = ingest_integration(
                        store,
                        events=events,
                        calendars=calendars,
                        observed_at=at,
                        run_id=run_id,
                        data_origin=origin,
                    )
                snapshot = export_datasets(store, Path(root) / "exports")
                source_observed = store.connection.execute("""SELECT max(observed_at) FROM (
                    SELECT observed_at FROM intervention_observations UNION ALL
                    SELECT observed_at FROM event_observations UNION ALL
                    SELECT observed_at FROM turnation_observations)""").fetchone()[0]
                errors, quarantine = report["errors"], report["review_records"]
                open_reviews = open_review_count(store.connection)
            finally:
                store.close()
            if errors:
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
                status="needs_review" if quarantine else "completed", quarantine=quarantine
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
