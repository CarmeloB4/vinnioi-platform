"""Repository snapshot: controllo CAS, lock senza scadenza automatica e retention."""

import json
import tempfile
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from vinnioi.backup import backup, restore
from vinnioi.object_storage import Conflict, ObjectStorage, sha256


def encode(value):
    return (
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n"
    ).encode()


class Archive:
    def __init__(self, storage: ObjectStorage):
        self.storage = storage
        self.state = None
        self.etag = None
        self.token = None

    @contextmanager
    def transaction(self):
        found = self.storage.read_version("control.json")
        state = (
            json.loads(found[0])
            if found
            else {
                "version": 1,
                "revision": 0,
                "lock": None,
                "head": None,
                "runs": {},
                "snapshots": {},
                "last_success_at": None,
                "last_attempt": None,
            }
        )
        if state["version"] != 1 or state["lock"]:
            raise Conflict("Archivio occupato: recupero manuale del lock richiesto se abbandonato")
        self.state, self.etag = state, found[1] if found else None
        self.token = str(uuid4())
        state["lock"] = self.token
        self._save()
        try:
            yield self
        finally:
            # Se la risposta remota è incerta, non si rimuove il lock di un altro writer.
            state["lock"] = None
            self._save()
            self.state = None
            self.token = None

    def _save(self):
        self.state["revision"] += 1
        self.etag = self.storage.compare_swap("control.json", encode(self.state), self.etag)

    def restore_head(self, destination: Path):
        if self.state is None:
            raise RuntimeError("Transazione obbligatoria")
        head = self.state["head"]
        if head:
            self.verify(head)
            restore(head, destination, self.storage)
            return destination / "history.duckdb"
        return None

    def verify(self, identifier):
        expected = self.state["snapshots"][identifier]["manifest_sha256"]
        raw = self.storage.get(f"{identifier}/manifest.json")
        if sha256(raw) != expected:
            raise ValueError("Manifest snapshot non integro")
        # Restore verifica anche lunghezze, hash, DuckDB e versione schema.
        with tempfile.TemporaryDirectory() as root:
            restore(identifier, Path(root) / "verified", self.storage)

    def commit(self, database, snapshot, run_id, fingerprint, *, origin):
        if self.state is None or origin not in {"real", "synthetic"}:
            raise ValueError("Transazione e origine obbligatorie")
        if self.state.get("origin", origin) != origin:
            raise ValueError("Archivio reale e sintetico non possono essere mescolati")
        key = sha256(run_id.encode())
        previous = self.state["runs"].get(key)
        if previous:
            if previous["fingerprint"] != fingerprint:
                raise ValueError("Run id riusato con input differente")
            if previous["backup_id"] not in self.state["snapshots"]:
                raise ValueError("Replay di snapshot eliminato dalla retention")
            self.verify(previous["backup_id"])
            return previous["backup_id"]
        identifier = backup(database, snapshot, self.storage)
        manifest_hash = sha256(self.storage.get(f"{identifier}/manifest.json"))
        now = datetime.now(UTC).isoformat()
        self.state["snapshots"][identifier] = {
            "manifest_sha256": manifest_hash,
            "created_at": now,
        }
        # Nessun puntatore cambia finché tutti i file non sono riletti e ripristinati.
        try:
            self.verify(identifier)
        except Exception:
            del self.state["snapshots"][identifier]
            raise
        self.state.update(head=identifier, origin=origin, last_backup_at=now)
        self.state["runs"][key] = {"fingerprint": fingerprint, "backup_id": identifier}
        self._save()
        return identifier

    def retention(self, *, keep=30, days=90, apply=False, now=None):
        if self.state is None or keep < 2 or days < 1:
            raise ValueError("Transazione e almeno due backup / un giorno obbligatori")
        now = now or datetime.now(UTC)
        snapshots = self.state["snapshots"]
        newest = sorted(snapshots, key=lambda i: snapshots[i]["created_at"], reverse=True)
        protected = set(newest[:keep]) | {self.state["head"]}
        candidates = [
            i
            for i in newest
            if i not in protected
            and datetime.fromisoformat(snapshots[i]["created_at"]) < now - timedelta(days=days)
        ]
        if apply:
            # Tutti i lettori/manutentori usano lo stesso lock; il backup corrente resta intatto.
            retired = self.state.setdefault("retired", [])
            for identifier in candidates:
                retired.append(identifier)
                del snapshots[identifier]
            self._save()
            # Un'interruzione lascia una lista riprendibile, non un backup parziale nel catalogo.
            for identifier in list(retired):
                for key in self.storage.keys(identifier + "/"):
                    self.storage.delete(key)
                retired.remove(identifier)
                self._save()
        return candidates

    def record_attempt(self, *, status, errors=0, quarantine=0, unreachable=0):
        self.state["last_attempt"] = dict(
            at=datetime.now(UTC).isoformat(),
            status=status,
            parsing_errors=errors,
            quarantine_records=quarantine,
            unreachable_sources=unreachable,
        )
        self._save()
