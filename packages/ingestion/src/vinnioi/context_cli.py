"""Fonti di contesto: registri locali, anteprima e pubblicazione firmata separata."""

import argparse
import json
import os
import tomllib
from datetime import UTC, datetime
from pathlib import Path

import httpx

from vinnioi.archive import encode
from vinnioi.context_data import context_preview, publish_context
from vinnioi.context_models import ContextReviewDecision
from vinnioi.context_sources import ContextFetcher, discover_reservoir_tables
from vinnioi.context_store import apply_context_review, ingest_context, pending_context_reviews
from vinnioi.curated import load_climate, load_ordinances, load_population
from vinnioi.investments import parse_opencoesione_csv
from vinnioi.permissions import require_permissions
from vinnioi.publication import PublicationReview
from vinnioi.reservoirs import parse_reservoir_table
from vinnioi.store import Store


def load_manifest(manifest: dict, base: Path, *, at: datetime, origin: str, registry: dict):
    """File già legittimamente disponibili in locale: nessuna richiesta di rete."""
    unknown = set(manifest) - {
        "reservoir_tables",
        "projects",
        "climate",
        "ordinances",
        "population",
    }
    if unknown:
        raise ValueError("Sezioni del manifest sconosciute: " + ", ".join(sorted(unknown)))
    tables, projects, errors = [], [], []
    for entry in manifest.get("reservoir_tables", []):
        tables.append(
            parse_reservoir_table(
                (base / entry["path"]).read_bytes(),
                source_url=entry["source_url"],
                acquired_at=at,
                data_origin=origin,
            )
        )
    for entry in manifest.get("projects", []):
        parsed = parse_opencoesione_csv(
            (base / entry["path"]).read_bytes(),
            source_url=entry["source_url"],
            acquired_at=at,
            data_origin=origin,
            themes=set(entry["themes"]) if "themes" in entry else None,
        )
        projects += parsed["projects"]
        errors += parsed["errors"]
    return dict(
        reservoir_tables=tables,
        projects=projects,
        climate=load_climate(manifest.get("climate", []), acquired_at=at, data_origin=origin),
        ordinances=load_ordinances(
            manifest.get("ordinances", []), acquired_at=at, registry=registry, data_origin=origin
        ),
        population=load_population(manifest.get("population", []), data_origin=origin),
        input_errors=errors,
    )


def acquire_reservoir_tables(page_url: str, registry: dict, *, client=None, now=None):
    """Un comunicato mensile per run; i permessi del canale sono verificati prima della rete."""
    require_permissions(
        registry, "regione_invasi", ["acquisition", "retention", "processing"], now=now
    )
    if registry["regione_invasi"].get("pdf_parser_verified") is not True:
        raise PermissionError("Verifica del parser PDF su campioni reali necessaria")
    at = now or datetime.now(UTC)
    session = client or httpx.Client()
    try:
        fetcher = ContextFetcher(session, channel="regione_invasi", approved=True)
        urls = discover_reservoir_tables(fetcher.fetch(page_url).decode("utf-8"), page_url=page_url)
        return [
            parse_reservoir_table(fetcher.fetch(url), source_url=url, acquired_at=at)
            for url in urls[:1]
        ]
    finally:
        if client is None:
            session.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", type=Path, default=Path("config/sources.toml"))
    sub = parser.add_subparsers(dest="command", required=True)
    ingest = sub.add_parser("ingest")
    ingest.add_argument("--database", type=Path, required=True)
    choice = ingest.add_mutually_exclusive_group(required=True)
    choice.add_argument("--manifest", type=Path)
    choice.add_argument("--reservoir-page", help="URL del comunicato mensile sugli invasi")
    ingest.add_argument("--observed-at")
    ingest.add_argument("--synthetic", action="store_true")
    ingest.add_argument("--run-id")
    preview = sub.add_parser("preview")
    preview.add_argument("--database", type=Path, required=True)
    preview.add_argument("--output", type=Path, required=True)
    preview.add_argument("--without-indicators", action="store_true")
    pending = sub.add_parser("pending")
    pending.add_argument("--database", type=Path, required=True)
    review = sub.add_parser("review")
    review.add_argument("--database", type=Path, required=True)
    review.add_argument("--decision", type=Path, required=True)
    publish = sub.add_parser("publish")
    publish.add_argument("--candidate", type=Path, required=True)
    publish.add_argument("--review", type=Path, required=True)
    publish.add_argument("--backup-id", required=True)
    publish.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    registry = tomllib.loads(args.registry.read_text())
    if args.command == "publish":
        key = os.environ.get("VINNIOI_PUBLICATION_HMAC_KEY", "").encode()
        dataset, authorization = publish_context(
            args.candidate.read_bytes(),
            registry,
            PublicationReview.model_validate_json(args.review.read_text()),
            key=key,
            backup_id=args.backup_id,
        )
        args.output.mkdir(parents=True, exist_ok=True)
        (args.output / "context.json").write_bytes(dataset)
        (args.output / "context.authorization.json").write_bytes(authorization)
        return
    if args.command in {"pending", "review"}:
        if not args.database.is_file():
            parser.error("Database non esistente")
        store = Store(args.database)
        try:
            if args.command == "review":
                decision = ContextReviewDecision.model_validate_json(args.decision.read_text())
                print(apply_context_review(store, decision))
            else:
                print(json.dumps(pending_context_reviews(store.connection), indent=2))
        finally:
            store.close()
        return
    if args.command == "preview":
        if not args.database.is_file():
            parser.error("Database non esistente")
        store = Store(args.database)
        try:
            value = context_preview(store, include_indicators=not args.without_indicators)
        finally:
            store.close()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(encode(value.model_dump(mode="json")))
        return
    if args.synthetic and args.reservoir_page:
        parser.error("Le fixture sintetiche non possono acquisire fonti reali")
    if args.manifest and not args.observed_at:
        parser.error("Manifest locale: specificare il tempo effettivo di consultazione")
    at = datetime.fromisoformat(args.observed_at) if args.observed_at else datetime.now(UTC)
    if at.tzinfo is None or at > datetime.now(UTC):
        parser.error("Tempo di osservazione senza fuso orario o futuro")
    origin = "synthetic" if args.synthetic else "real"
    if args.manifest:
        batch = load_manifest(
            json.loads(args.manifest.read_text()),
            args.manifest.parent,
            at=at,
            origin=origin,
            registry=registry,
        )
    else:
        batch = dict(reservoir_tables=acquire_reservoir_tables(args.reservoir_page, registry))
    store = Store(args.database)
    try:
        report = ingest_context(
            store,
            observed_at=at,
            run_id=args.run_id,
            data_origin=origin,
            registry=registry,
            **batch,
        )
    finally:
        store.close()
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
