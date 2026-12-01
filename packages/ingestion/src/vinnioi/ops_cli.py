"""Operazioni esplicite su archivio privato e release minimizzate: nessun deploy implicito."""

import argparse
import json
import logging
import os
import tempfile
import tomllib
from datetime import UTC, datetime
from pathlib import Path

from vinnioi.archive import Archive, encode
from vinnioi.backup import restore
from vinnioi.calendar_review import apply_calendar_week, pending_calendar_weeks
from vinnioi.context_data import (
    context_preview,
    publish_context,
    validate_context_candidate,
    verify_context_release,
)
from vinnioi.context_models import ContextReviewDecision
from vinnioi.context_store import apply_context_review, pending_context_reviews
from vinnioi.datasets import export_datasets
from vinnioi.frontend_data import frontend_preview
from vinnioi.object_storage import Conflict, sha256, storage_from_env
from vinnioi.production import open_review_count, run_context_pipeline, run_pipeline
from vinnioi.publication import (
    NothingToPublish,
    PublicationReview,
    publish_candidate,
    validate_candidate,
    verify_release,
)
from vinnioi.review import apply_review
from vinnioi.store import Store
from vinnioi.water_models import CalendarWeekDecision, ReviewDecision


def candidate_from_database(database, *, automatic=False):
    """automatic: solo record validati; quelli in revisione sono esclusi e contati."""
    store = Store(database)
    try:
        origins = store.connection.execute(
            "SELECT DISTINCT data_origin FROM ingestion_runs"
        ).fetchall()
        if origins != [("real",)]:
            raise ValueError("Candidato solo da storico reale verificato, non da fixture")
        for table in ("water_events", "water_turnations"):
            for (payload,) in store.connection.execute(f"SELECT payload FROM {table}").fetchall():
                if json.loads(payload).get("data_origin") != "real":
                    raise ValueError("Record sintetico nello storico")
        if any(row["data_origin"] != "real" for row in store.records()):
            raise ValueError("Intervento non reale")
        if automatic:
            raw = frontend_preview(store, publishable_only=True).model_dump(mode="json")
            data, _ = validate_candidate(raw, allow_partial=True)
            return encode(data)
        if any(row["validation_status"] != "validated" for row in store.records()):
            raise ValueError("Intervento non validato")
        unresolved = store.connection.execute("""SELECT count(*) FROM review_records r
            WHERE NOT EXISTS (SELECT 1 FROM review_decisions d
                              WHERE d.review_id=r.review_id)""").fetchone()[0]
        if unresolved:
            raise ValueError("Quarantena ancora da revisionare, anche da run precedenti")
        raw = frontend_preview(store).model_dump(mode="json")
        raw["last_update"]["review_records"] = 0
        if raw["last_update"]["status"] == "needs_review" and not raw["last_update"]["errors"]:
            raw["last_update"]["status"] = "completed"
        # Snapshot non approvabili restano nell'archivio, mai promossi automaticamente.
        data, _ = validate_candidate(raw)
        return encode(data)
    finally:
        store.close()


def context_candidate_from_database(
    database, registry, *, include_indicators=True, automatic=False
):
    store = Store(database)
    try:
        origins = store.connection.execute("""SELECT data_origin FROM context_runs
            UNION SELECT data_origin FROM ingestion_runs
            UNION SELECT data_origin FROM population""").fetchall()
        if origins != [("real",)]:
            raise ValueError("Candidato solo da storico reale verificato, non da fixture")
        if pending_context_reviews(store.connection) and not automatic:
            raise ValueError("Record di contesto ancora da revisionare")
        raw = context_preview(store, include_indicators=include_indicators).model_dump(mode="json")
        # Fallisce qui, prima della revisione umana, se il candidato non è approvabile.
        data, _ = validate_context_candidate(raw, registry, allow_partial=automatic)
        return encode(data)
    finally:
        store.close()


def _stage(storage, dataset, authorization, manifest, *, pointer_key, prefix, verify):
    identifier = sha256(dataset + authorization)
    previous = storage.read_version(pointer_key)
    for name, content in (("dataset.json", dataset), ("authorization.json", authorization)):
        storage.put(f"{prefix}/{identifier}/{name}", content)
    verify(
        storage.get(f"{prefix}/{identifier}/dataset.json"),
        storage.get(f"{prefix}/{identifier}/authorization.json"),
    )
    pointer = dict(
        release_id=identifier,
        dataset_sha256=sha256(dataset),
        authorization_sha256=sha256(authorization),
        published_at=datetime.now(UTC).isoformat(),
        approved_at=manifest["approved_at"],
    )
    if previous and json.loads(previous[0])["release_id"] == identifier:
        return identifier
    storage.compare_swap(pointer_key, encode(pointer), previous[1] if previous else None)
    return identifier


def stage_context_release(storage, dataset, authorization, key):
    """Puntatore e prefisso propri: una release di contesto non sostituisce quella operativa."""
    manifest = verify_context_release(dataset, authorization, key)
    return _stage(
        storage,
        dataset,
        authorization,
        manifest,
        pointer_key="context-release.json",
        prefix="context-releases",
        verify=lambda data, approval: verify_context_release(data, approval, key),
    )


def fetch_context_release(storage, output, key, *, registry=None, into_existing=False):
    release = json.loads(storage.get("context-release.json"))
    identifier = release["release_id"]
    if len(identifier) != 64 or any(c not in "0123456789abcdef" for c in identifier):
        raise ValueError("Identificativo release non valido")
    dataset = storage.get(f"context-releases/{identifier}/dataset.json")
    authorization = storage.get(f"context-releases/{identifier}/authorization.json")
    if (
        sha256(dataset) != release["dataset_sha256"]
        or sha256(authorization) != release["authorization_sha256"]
    ):
        raise ValueError("Release non integra")
    manifest = verify_context_release(dataset, authorization, key)
    if registry is not None and manifest["registry_sha256"] != sha256(encode(registry)):
        raise PermissionError("Qualificazione cambiata: nuova approvazione necessaria")
    output.mkdir(mode=0o700, parents=True, exist_ok=into_existing)
    (output / "context.json").write_bytes(dataset)
    (output / "context.authorization.json").write_bytes(authorization)
    return identifier


def stage_release(storage, dataset, authorization, key):
    manifest = verify_release(dataset, authorization, key)
    return _stage(
        storage,
        dataset,
        authorization,
        manifest,
        pointer_key="release.json",
        prefix="releases",
        verify=lambda data, approval: verify_release(data, approval, key),
    )


def fetch_release(storage, output, key, *, registry=None):
    pointer = storage.get("release.json")
    release = json.loads(pointer)
    identifier = release["release_id"]
    if len(identifier) != 64 or any(c not in "0123456789abcdef" for c in identifier):
        raise ValueError("Identificativo release non valido")
    dataset = storage.get(f"releases/{identifier}/dataset.json")
    authorization = storage.get(f"releases/{identifier}/authorization.json")
    if (
        sha256(dataset) != release["dataset_sha256"]
        or sha256(authorization) != release["authorization_sha256"]
    ):
        raise ValueError("Release non integra")
    manifest = verify_release(dataset, authorization, key)
    if registry is not None and manifest["registry_sha256"] != sha256(encode(registry)):
        raise PermissionError("Qualificazione cambiata: nuova approvazione necessaria")
    # Directory nuova: nessuna coppia dataset/manifest parzialmente sovrascritta.
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    (output / "dataset.json").write_bytes(dataset)
    (output / "authorization.json").write_bytes(authorization)
    return identifier


def private_status(storage):
    found = storage.read_version("control.json")
    if not found:
        return {"status": "not_initialized", "snapshot_count": 0}
    state = json.loads(found[0])
    return dict(
        last_successful_acquisition=state["last_success_at"],
        last_attempt=state["last_attempt"],
        snapshot_count=len(state["snapshots"]),
        locked=bool(state["lock"]),
        origin=state.get("origin"),
        last_source_observed_at=state.get("last_source_observed_at"),
        open_quarantine_records=state.get("open_quarantine_records"),
        last_verified_backup_at=state.get("last_backup_at"),
        context_last_success_at=state.get("context_last_success_at"),
        open_context_review_records=state.get("open_context_review_records"),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", type=Path, default=Path("config/sources.toml"))
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument(
        "--channel",
        choices=["aica", "aica_communications", "aica_turnations", "siciliacque_notices"],
        required=True,
    )
    run.add_argument("--run-id", required=True)
    run.add_argument("--initialize", action="store_true")
    run_context = sub.add_parser("run-context")
    source = run_context.add_mutually_exclusive_group(required=True)
    source.add_argument("--reservoir-page")
    source.add_argument("--manifest", type=Path)
    run_context.add_argument("--run-id", required=True)
    run_context.add_argument("--initialize", action="store_true")
    context_review = sub.add_parser("review-context")
    context_review.add_argument("--decision", type=Path, required=True)
    context_review.add_argument("--run-id", required=True)
    sub.add_parser("pending-context")
    sub.add_parser("pending-weeks")
    confirm_week = sub.add_parser("confirm-week")
    confirm_week.add_argument("--decision", type=Path, required=True)
    confirm_week.add_argument("--run-id", required=True)
    prepare_context = sub.add_parser("prepare-context-publication")
    prepare_context.add_argument("--output", type=Path, required=True)
    prepare_context.add_argument("--without-indicators", action="store_true")
    sub.add_parser("auto-publish")
    auto_context = sub.add_parser("auto-publish-context")
    auto_context.add_argument("--without-indicators", action="store_true")
    publish_ctx = sub.add_parser("publish-context")
    publish_ctx.add_argument("--candidate-sha256", required=True)
    publish_ctx.add_argument("--review", type=Path, required=True)
    sub.add_parser("status")
    sub.add_parser("integrity")
    record_review = sub.add_parser("review")
    record_review.add_argument("--decision", type=Path, required=True)
    record_review.add_argument("--run-id", required=True)
    prepare = sub.add_parser("prepare-publication")
    prepare.add_argument("--output", type=Path, required=True)
    publish = sub.add_parser("publish")
    publish.add_argument("--candidate-sha256", required=True)
    publish.add_argument("--review", type=Path, required=True)
    fetch = sub.add_parser("fetch-publication")
    fetch.add_argument("--output", type=Path, required=True)
    load = sub.add_parser("restore")
    load.add_argument("--destination", type=Path, required=True)
    save = sub.add_parser("backup")
    save.add_argument("--run-id", required=True)
    retain = sub.add_parser("retention")
    retain.add_argument("--keep", type=int, default=30)
    retain.add_argument("--days", type=int, default=90)
    retain.add_argument("--apply", action="store_true")
    unlock = sub.add_parser("unlock")
    unlock.add_argument("--expected-etag", required=True)
    unlock.add_argument("--expected-token", required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        registry = tomllib.loads(args.registry.read_text())
        if args.command == "fetch-publication":
            # Le due release sono indipendenti: ne basta una, ma ciascuna è verificata.
            published = storage_from_env(publishable=True)
            key = os.environ["VINNIOI_PUBLICATION_HMAC_KEY"].encode()
            operational = published.read_version("release.json") is not None
            context = published.read_version("context-release.json") is not None
            if not operational and not context:
                raise ValueError("Nessuna release pubblicata")
            with tempfile.TemporaryDirectory() as root:
                # Verifica completa in una directory temporanea: nessun output parziale.
                staged = Path(root) / "publication"
                if operational:
                    print(fetch_release(published, staged, key, registry=registry))
                if context:
                    print(
                        fetch_context_release(
                            published, staged, key, registry=registry, into_existing=operational
                        )
                    )
                args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
                for file in staged.iterdir():
                    (args.output / file.name).write_bytes(file.read_bytes())
            return
        storage = storage_from_env()
        if args.command == "status":
            report = private_status(storage)
            # Solo il percorso pubblicabile viene consultato per l'ultima pubblicazione.
            found = storage_from_env(publishable=True).read_version("release.json")
            report["last_publication"] = json.loads(found[0])["published_at"] if found else None
            print(json.dumps(report, indent=2))
            return
        if args.command == "unlock":
            found = storage.read_version("control.json")
            if not found or found[1] != args.expected_etag:
                raise Conflict("Versione lock non corrispondente")
            value = json.loads(found[0])
            if not value["lock"] or value["lock"] != args.expected_token:
                raise Conflict("Token lock non corrispondente")
            value["lock"] = None
            value["revision"] += 1
            storage.compare_swap("control.json", encode(value), found[1])
            return
        if args.command == "run-context":
            print(
                run_context_pipeline(
                    storage,
                    registry,
                    run_id=args.run_id,
                    reservoir_page=args.reservoir_page,
                    manifest=args.manifest,
                    initialize=args.initialize,
                )
            )
            return
        if args.command == "run":
            print(
                run_pipeline(
                    storage,
                    registry,
                    channel=args.channel,
                    run_id=args.run_id,
                    initialize=args.initialize,
                )
            )
            return
        with Archive(storage).transaction() as archive:
            if args.command == "retention":
                print(
                    json.dumps(archive.retention(keep=args.keep, days=args.days, apply=args.apply))
                )
                return
            if not archive.state["head"]:
                raise ValueError("Archivio non inizializzato")
            head = archive.state["head"]
            if args.command == "integrity":
                for identifier in archive.state["snapshots"]:
                    archive.verify(identifier)
                print(
                    json.dumps(
                        {"integrity": "verified", "snapshots": len(archive.state["snapshots"])}
                    )
                )
            elif args.command == "restore":
                archive.verify(head)
                restore(head, args.destination, storage)
            elif args.command in {"pending-context", "pending-weeks"}:
                with tempfile.TemporaryDirectory() as root:
                    store = Store(archive.restore_head(Path(root) / "restored"))
                    try:
                        # Output privato dell'operatore: identificativi, dubbi e fonte.
                        pending = (
                            pending_calendar_weeks
                            if args.command == "pending-weeks"
                            else pending_context_reviews
                        )
                        print(json.dumps(pending(store.connection), indent=2))
                    finally:
                        store.close()
            elif args.command in {"backup", "review", "review-context", "confirm-week"}:
                previous = archive.state["runs"].get(sha256(args.run_id.encode()))
                decision_bytes = args.decision.read_bytes() if args.command != "backup" else None
                operation_fingerprint = sha256(decision_bytes or b"backup")
                if previous:
                    if previous["fingerprint"] != operation_fingerprint:
                        raise ValueError("Run manutenzione riusato con dati differenti")
                    archive.verify(previous["backup_id"])
                    print(previous["backup_id"])
                    return
                with tempfile.TemporaryDirectory() as root:
                    database = archive.restore_head(Path(root) / "restored")
                    store = Store(database)
                    try:
                        if args.command == "review-context":
                            apply_context_review(
                                store, ContextReviewDecision.model_validate_json(decision_bytes)
                            )
                            archive.state["open_context_review_records"] = len(
                                pending_context_reviews(store.connection)
                            )
                        elif args.command == "confirm-week":
                            apply_calendar_week(
                                store, CalendarWeekDecision.model_validate_json(decision_bytes)
                            )
                        elif decision_bytes:
                            decision = ReviewDecision.model_validate_json(decision_bytes)
                            if decision.decided_at > datetime.now(UTC):
                                raise ValueError("Decisione futura")
                            apply_review(store, decision)
                        snapshot = export_datasets(store, Path(root) / "exports")
                        archive.state["open_quarantine_records"] = open_review_count(
                            store.connection
                        )
                    finally:
                        store.close()
                    print(
                        archive.commit(
                            database,
                            snapshot,
                            args.run_id,
                            operation_fingerprint,
                            origin=archive.state["origin"],
                        )
                    )
            elif args.command == "prepare-publication":
                with tempfile.TemporaryDirectory() as root:
                    database = archive.restore_head(Path(root) / "restored")
                    candidate = candidate_from_database(database)
                digest = sha256(candidate)
                storage.put(f"candidates/{digest}/dataset.json", candidate)
                storage.put(
                    f"candidates/{digest}/binding.json",
                    encode(
                        {
                            "backup_id": head,
                            "registry_sha256": sha256(encode(registry)),
                            "backup_manifest_sha256": archive.state["snapshots"][head][
                                "manifest_sha256"
                            ],
                        }
                    ),
                )
                args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
                (args.output / "candidate.json").write_bytes(candidate)
                (args.output / "review.template.json").write_bytes(
                    encode(
                        {
                            "candidate_sha256": digest,
                            "backup_id": head,
                            "registry_sha256": sha256(encode(registry)),
                            "actor": "",
                            "reviewed_at": None,
                            "privacy_reviewed": False,
                            "facts_reviewed": False,
                            "approved": False,
                            "reason": "",
                        }
                    )
                )
                print(digest)
            elif args.command == "prepare-context-publication":
                with tempfile.TemporaryDirectory() as root:
                    database = archive.restore_head(Path(root) / "restored")
                    candidate = context_candidate_from_database(
                        database, registry, include_indicators=not args.without_indicators
                    )
                digest = sha256(candidate)
                storage.put(f"context-candidates/{digest}/dataset.json", candidate)
                storage.put(
                    f"context-candidates/{digest}/binding.json",
                    encode(
                        {
                            "backup_id": head,
                            "registry_sha256": sha256(encode(registry)),
                            "backup_manifest_sha256": archive.state["snapshots"][head][
                                "manifest_sha256"
                            ],
                        }
                    ),
                )
                args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
                (args.output / "context-candidate.json").write_bytes(candidate)
                (args.output / "review.template.json").write_bytes(
                    encode(
                        {
                            "candidate_sha256": digest,
                            "backup_id": head,
                            "registry_sha256": sha256(encode(registry)),
                            "actor": "",
                            "reviewed_at": None,
                            "privacy_reviewed": False,
                            "facts_reviewed": False,
                            "approved": False,
                            "reason": "",
                        }
                    )
                )
                print(digest)
            elif args.command == "publish-context":
                digest = args.candidate_sha256
                if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
                    raise ValueError("SHA candidato non valido")
                binding = json.loads(storage.get(f"context-candidates/{digest}/binding.json"))
                if (
                    binding["backup_id"] != head
                    or binding["registry_sha256"] != sha256(encode(registry))
                    or binding["backup_manifest_sha256"]
                    != archive.state["snapshots"][head]["manifest_sha256"]
                ):
                    raise ValueError(
                        "Snapshot o qualificazione cambiati: nuova revisione necessaria"
                    )
                archive.verify(head)
                key = os.environ["VINNIOI_PUBLICATION_HMAC_KEY"].encode()
                data, approval = publish_context(
                    storage.get(f"context-candidates/{digest}/dataset.json"),
                    registry,
                    PublicationReview.model_validate_json(args.review.read_bytes()),
                    key=key,
                    backup_id=head,
                )
                print(
                    stage_context_release(storage_from_env(publishable=True), data, approval, key)
                )
            elif args.command in {"auto-publish", "auto-publish-context"}:
                # Nessuna persona legge il candidato: valgono solo i controlli deterministici
                # e l'interruttore automatico di ogni canale presente.
                context = args.command == "auto-publish-context"
                key = os.environ["VINNIOI_PUBLICATION_HMAC_KEY"].encode()
                try:
                    with tempfile.TemporaryDirectory() as root:
                        database = archive.restore_head(Path(root) / "restored")
                        candidate = (
                            context_candidate_from_database(
                                database,
                                registry,
                                include_indicators=not args.without_indicators,
                                automatic=True,
                            )
                            if context
                            else candidate_from_database(database, automatic=True)
                        )
                    archive.verify(head)
                    publish = publish_context if context else publish_candidate
                    data, approval = publish(candidate, registry, None, key=key, backup_id=head)
                except NothingToPublish:
                    print("nothing-to-publish")
                    return
                stage = stage_context_release if context else stage_release
                print(stage(storage_from_env(publishable=True), data, approval, key))
            elif args.command == "publish":
                digest = args.candidate_sha256
                if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
                    raise ValueError("SHA candidato non valido")
                binding = json.loads(storage.get(f"candidates/{digest}/binding.json"))
                if (
                    binding["backup_id"] != head
                    or binding["registry_sha256"] != sha256(encode(registry))
                    or binding["backup_manifest_sha256"]
                    != archive.state["snapshots"][head]["manifest_sha256"]
                ):
                    raise ValueError(
                        "Snapshot o qualificazione cambiati: nuova revisione necessaria"
                    )
                archive.verify(head)
                key = os.environ["VINNIOI_PUBLICATION_HMAC_KEY"].encode()
                data, approval = publish_candidate(
                    storage.get(f"candidates/{digest}/dataset.json"),
                    registry,
                    PublicationReview.model_validate_json(args.review.read_bytes()),
                    key=key,
                    backup_id=head,
                )
                print(stage_release(storage_from_env(publishable=True), data, approval, key))
    except Exception as error:
        # Non stampare payload, credenziali, endpoint o messaggi SDK potenzialmente sensibili.
        logger = logging.getLogger("vinnioi.ops")
        logger.error(
            json.dumps(
                {"operation": args.command, "status": "failed", "error_type": type(error).__name__}
            )
        )
        raise SystemExit(2) from None
