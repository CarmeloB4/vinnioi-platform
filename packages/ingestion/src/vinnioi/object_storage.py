"""Oggetti privati immutabili e compare-and-swap; nessuna creazione di bucket."""

import fcntl
import hashlib
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from vinnioi.backup import LocalStorage

MAX_OBJECT_BYTES = 256 * 1024 * 1024


class Conflict(RuntimeError):
    """Un altro processo ha modificato il controllo: non riprovare alla cieca."""


class ObjectStorage(Protocol):
    def put(self, key: str, content: bytes) -> None: ...
    def get(self, key: str) -> bytes: ...
    def read_version(self, key: str) -> tuple[bytes, str] | None: ...
    def compare_swap(self, key: str, content: bytes, expected: str | None) -> str: ...
    def keys(self, prefix: str) -> list[str]: ...
    def delete(self, key: str) -> None: ...


def safe_key(key: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./-]*", key) or any(
        part in {"", ".", ".."} for part in key.split("/")
    ):
        raise ValueError("Chiave oggetto non sicura")
    return key


def sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


class LocalObjects(LocalStorage):
    def __init__(self, root):
        super().__init__(root)
        self.root.chmod(0o700)

    @contextmanager
    def _lock(self):
        with (self.root / ".object-lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def put(self, key, content):
        safe_key(key)
        with self._lock():
            if self._path(key).exists():
                if self.get(key) != content:
                    raise Conflict("Oggetto immutabile già presente")
                return
            self._write(key, content)

    def _write(self, key, content):
        if len(content) > MAX_OBJECT_BYTES:
            raise ValueError("Oggetto oltre il limite di 256 MiB")
        path = self._path(safe_key(key))
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".write-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def read_version(self, key):
        path = self._path(safe_key(key))
        try:
            with path.open("rb") as stream:
                value = stream.read(MAX_OBJECT_BYTES + 1)
            if len(value) > MAX_OBJECT_BYTES:
                raise ValueError("Oggetto locale oltre il limite")
            return value, sha256(value)
        except FileNotFoundError:
            return None

    def get(self, key):
        found = self.read_version(key)
        if found is None:
            raise FileNotFoundError("Oggetto locale mancante")
        return found[0]

    def compare_swap(self, key, content, expected):
        with self._lock():
            found = self.read_version(key)
            if (found[1] if found else None) != expected:
                raise Conflict("Versione locale modificata")
            self._write(key, content)
            return sha256(content)

    def keys(self, prefix):
        safe_key(prefix.rstrip("/"))
        return sorted(
            str(p.relative_to(self.root))
            for p in self.root.rglob("*")
            if p.is_file()
            and str(p.relative_to(self.root)).startswith(prefix)
            and not any(part.startswith(".") for part in p.relative_to(self.root).parts)
        )

    def delete(self, key):
        self._path(safe_key(key)).unlink(missing_ok=True)


class S3Objects:
    """R2/S3: SigV4, TLS, retry limitati SDK e scritture condizionali obbligatorie."""

    def __init__(self, client, bucket: str, prefix: str):
        if prefix not in {"private/real", "private/synthetic", "publishable/real"}:
            raise ValueError("Namespace storage non qualificato")
        self.client, self.bucket, self.prefix = client, bucket, prefix

    def _key(self, key):
        return self.prefix + "/" + safe_key(key)

    def read_version(self, key):
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=self._key(key))
        except ClientError as error:
            if error.response["Error"]["Code"] in {"NoSuchKey", "404"}:
                return None
            raise
        stream = response["Body"]
        try:
            if response["ContentLength"] > MAX_OBJECT_BYTES:
                raise ValueError("Oggetto remoto oltre il limite")
            content = stream.read(MAX_OBJECT_BYTES + 1)
            if len(content) > MAX_OBJECT_BYTES or len(content) != response["ContentLength"]:
                raise ValueError("Oggetto remoto incompleto o troppo grande")
            return content, response["ETag"]
        finally:
            stream.close()

    def get(self, key):
        found = self.read_version(key)
        if found is None:
            raise FileNotFoundError("Oggetto remoto mancante")
        return found[0]

    def compare_swap(self, key, content, expected):
        if len(content) > MAX_OBJECT_BYTES:
            raise ValueError("Oggetto oltre il limite")
        condition = {"IfNoneMatch": "*"} if expected is None else {"IfMatch": expected}
        try:
            result = self.client.put_object(
                Bucket=self.bucket,
                Key=self._key(key),
                Body=content,
                ContentType="application/octet-stream",
                **condition,
            )
            return result["ETag"]
        except (ClientError, BotoCoreError) as error:
            # Una risposta persa può seguire una scrittura riuscita. Accettiamo soltanto
            # gli esatti byte richiesti, mai il solo ETag come hash del contenuto.
            found = self.read_version(key)
            if found and found[0] == content:
                return found[1]
            if isinstance(error, ClientError) and error.response["Error"]["Code"] in {
                "PreconditionFailed",
                "ConditionalRequestConflict",
                "412",
                "409",
            }:
                raise Conflict("Scrittura S3 concorrente") from error
            raise

    def put(self, key, content):
        self.compare_swap(key, content, None)

    def keys(self, prefix):
        full = self._key(prefix.rstrip("/")) + ("/" if prefix.endswith("/") else "")
        pages = self.client.get_paginator("list_objects_v2").paginate(
            Bucket=self.bucket,
            Prefix=full,
        )
        return sorted(
            obj["Key"][len(self.prefix) + 1 :] for page in pages for obj in page.get("Contents", [])
        )

    def delete(self, key):
        self.client.delete_object(Bucket=self.bucket, Key=self._key(key))


def storage_from_env(env=None, *, publishable=False) -> ObjectStorage:
    env = os.environ if env is None else env
    if env.get("VINNIOI_STORAGE", "local") == "local":
        name = "VINNIOI_PUBLICATION_ROOT" if publishable else "VINNIOI_STORAGE_ROOT"
        return LocalObjects(
            Path(env.get(name, "data/publishable" if publishable else "data/archive"))
        )
    if env.get("VINNIOI_STORAGE") != "s3":
        raise ValueError("Backend storage non riconosciuto")
    if env.get("VINNIOI_REMOTE_STORAGE_APPROVED") != "true":
        raise PermissionError("Storage remoto non autorizzato")
    endpoint = env["VINNIOI_S3_ENDPOINT"]
    url = urlsplit(endpoint)
    if (
        url.scheme != "https"
        or not url.netloc
        or url.username
        or url.password
        or url.query
        or url.fragment
        or url.path not in {"", "/"}
    ):
        raise ValueError("Endpoint S3 deve usare HTTPS senza credenziali nella URL")
    private_bucket = env["VINNIOI_PRIVATE_BUCKET"]
    bucket = env["VINNIOI_PUBLICATION_BUCKET"] if publishable else private_bucket
    if publishable and bucket == private_bucket:
        raise ValueError("Archivio privato e pubblicazione richiedono bucket separati")
    if (
        not env.get("AWS_ACCESS_KEY_ID", "").strip()
        or not env.get("AWS_SECRET_ACCESS_KEY", "").strip()
    ):
        raise ValueError("Credenziali S3 esplicite non vuote obbligatorie")
    client = boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name="auto",
        aws_access_key_id=env["AWS_ACCESS_KEY_ID"],
        aws_secret_access_key=env["AWS_SECRET_ACCESS_KEY"],
        config=Config(
            signature_version="s3v4",
            connect_timeout=10,
            read_timeout=30,
            retries={"mode": "standard", "total_max_attempts": 3},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )
    return S3Objects(client, bucket, "publishable/real" if publishable else "private/real")
