"""Storage S3 emulato e gateway: nessun account, fonte o dato operativo reale."""

import copy
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import boto3
import httpx
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws
from vinnioi.archive import Archive, encode
from vinnioi.datasets import export_datasets
from vinnioi.object_storage import Conflict, LocalObjects, S3Objects, sha256, storage_from_env
from vinnioi.ops_cli import candidate_from_database, fetch_release, private_status, stage_release
from vinnioi.permissions import require_permissions
from vinnioi.production import ProductionPageFetcher, acquire, run_pipeline
from vinnioi.publication import (
    PublicationReview,
    publish_candidate,
    validate_candidate,
    verify_release,
)
from vinnioi.store import Store
from vinnioi.synthetic_water import article

ROOT = Path(__file__).resolve().parents[1]
AT = datetime(2026, 11, 20, 12, tzinfo=UTC)
URL = "https://www.aicaonline.it/comunicazioni/fixture-sintetica/"
KEY = b"offline-key-only-for-synthetic-test-000000000"
BACKUP = "11111111-1111-1111-1111-111111111111"


@pytest.fixture(params=["local", "s3"])
def objects(request, tmp_path):
    if request.param == "local":
        yield LocalObjects(tmp_path / "objects")
    else:
        with mock_aws():
            client = boto3.client("s3", region_name="us-east-1")
            client.create_bucket(Bucket="offline-vinnioi-private")
            yield S3Objects(client, "offline-vinnioi-private", "private/synthetic")


def registry():
    value = dict(
        acquisition_approved=True,
        retention_approved=True,
        processing_approved=True,
        redistribution_approved=True,
        reviewed_by="revisore-fittizio",
        checked_on="2026-11-20",
        valid_until="2099-12-31",
        evidence_sha256="a" * 64,
        evidence_url="https://example.org/condizioni-test",
        license_url="https://example.org/test",
        attribution="Attribuzione solo per test offline",
    )
    return {
        channel: dict(value)
        for channel in ("aica", "aica_communications", "aica_turnations", "siciliacque_notices")
    }


def candidate():
    # Solo unit test: la CLI vieta di promuovere fixture da database sintetici.
    raw = json.loads((ROOT / "apps/web/fixtures/water-data.synthetic.json").read_text())
    raw["data_origin"] = "real"
    raw["last_update"]["status"] = "completed"
    return raw


def review(content, source_registry):
    return PublicationReview(
        candidate_sha256=sha256(content),
        backup_id=BACKUP,
        registry_sha256=sha256(encode(source_registry)),
        actor="revisore-test",
        reviewed_at=datetime.now(UTC),
        privacy_reviewed=True,
        facts_reviewed=True,
        approved=True,
        reason="Verifica esclusiva su fixture offline",
    )


def run(objects, *, run_id="test-1", at=AT, body=None, initialize=True):
    return run_pipeline(
        objects,
        {},
        channel="aica_communications",
        run_id=run_id,
        observed_at=at,
        inputs=[
            (
                URL,
                None,
                body
                or article(
                    "Avviso sintetico",
                    ["Un guasto alla rete idrica interessa il comune di Licata."],
                ),
            )
        ],
        initialize=initialize,
        synthetic=True,
    )


def test_immutable_objects_and_cas(objects):
    objects.put("example/data", b"uno")
    if isinstance(objects, LocalObjects):
        assert objects.root.stat().st_mode & 0o777 == 0o700
        assert (objects.root / "example/data").stat().st_mode & 0o777 == 0o600
    objects.put("example/data", b"uno")
    with pytest.raises(Conflict):
        objects.put("example/data", b"due")
    version = objects.compare_swap("pointer", b"one", None)
    with pytest.raises(Conflict):
        objects.compare_swap("pointer", b"bad", None)
    objects.compare_swap("pointer", b"two", version)
    with pytest.raises(Conflict):
        objects.compare_swap("pointer", b"three", version)
    assert objects.get("pointer") == b"two"
    assert objects.keys("example/") == ["example/data"]


@pytest.mark.parametrize("key", ["../secret", "/absolute", "a//b", "a/../b", "a/./b"])
def test_storage_paths(objects, key):
    with pytest.raises(ValueError):
        objects.put(key, b"x")


def test_incremental_restore_idempotence_and_failure_preserves_head(objects, tmp_path):
    first = run(objects)
    assert run(objects) == first
    second = run(objects, run_id="test-2", at=AT + timedelta(days=1))
    assert second != first
    with pytest.raises(ValueError):
        run(objects, run_id="test-2", at=AT + timedelta(days=2))
    with pytest.raises(ValueError):
        run(
            objects,
            run_id="bad",
            at=AT + timedelta(days=2),
            body=b"<html>layout sconosciuto</html>",
        )
    with Archive(objects).transaction() as archive:
        assert archive.state["head"] == second
        database = archive.restore_head(tmp_path / "restored")
        with pytest.raises(ValueError, match="storico reale"):
            candidate_from_database(database)
    status = private_status(objects)
    assert status["last_attempt"]["status"] == "failed"
    assert status["snapshot_count"] == 2
    assert status["last_source_observed_at"] is not None


def test_lock_and_corruption(objects, tmp_path):
    identifier = run(objects)
    with Archive(objects).transaction():
        with pytest.raises(Conflict):
            with Archive(objects).transaction():
                pass
    # Corruzione simulata sotto il controllo CAS; gli hash applicativi la rilevano.
    version = objects.read_version(f"{identifier}/manifest.json")[1]
    objects.compare_swap(f"{identifier}/manifest.json", b"{}", version)
    with Archive(objects).transaction() as archive:
        with pytest.raises(ValueError, match="Manifest"):
            archive.restore_head(tmp_path / "no-restore")
    assert not (tmp_path / "no-restore").exists()


def test_retention_keeps_head_and_minimum(objects):
    ids = [run(objects, run_id=f"test-{i}", at=AT + timedelta(days=i)) for i in range(3)]
    with Archive(objects).transaction() as archive:
        future = datetime.now(UTC) + timedelta(days=100)
        plan = archive.retention(keep=2, days=1, now=future)
        assert plan == [ids[0]]
        assert objects.get(f"{ids[0]}/manifest.json")
        archive.retention(keep=2, days=1, now=future, apply=True)
        assert archive.state["head"] == ids[-1]
        assert not objects.keys(ids[0] + "/")
        archive.verify(ids[-1])
        with pytest.raises(ValueError):
            archive.retention(keep=1)


def test_failed_backup_never_changes_head(objects, monkeypatch):
    head = run(objects)
    original = objects.put

    def failing(key, content):
        if key.endswith("history.duckdb"):
            raise OSError("interruzione di rete simulata")
        return original(key, content)

    monkeypatch.setattr(objects, "put", failing)
    with pytest.raises(OSError):
        run(objects, run_id="network-fail", at=AT + timedelta(days=1))
    assert json.loads(objects.get("control.json"))["head"] == head


def test_permissions_fail_closed_before_network(monkeypatch):
    client = Mock()
    with pytest.raises(PermissionError):
        acquire("aica_communications", {}, client=client)
    client.assert_not_called()
    value = registry()
    value["aica_communications"]["retention_approved"] = False
    with pytest.raises(PermissionError):
        require_permissions(value, "aica_communications", ["retention"])
    value = registry()
    value["aica_communications"]["valid_until"] = "2020-01-01"
    with pytest.raises(PermissionError):
        require_permissions(value, "aica_communications", ["redistribution"])
    with pytest.raises(PermissionError):
        storage_from_env({"VINNIOI_STORAGE": "s3"})
    sdk = Mock()
    monkeypatch.setattr("vinnioi.object_storage.boto3.client", sdk)
    with pytest.raises(ValueError, match="Credenziali"):
        storage_from_env(
            {
                "VINNIOI_STORAGE": "s3",
                "VINNIOI_REMOTE_STORAGE_APPROVED": "true",
                "VINNIOI_S3_ENDPOINT": "https://example.org",
                "VINNIOI_PRIVATE_BUCKET": "private",
                "AWS_ACCESS_KEY_ID": "",
                "AWS_SECRET_ACCESS_KEY": "",
            }
        )
    sdk.assert_not_called()


def test_bounded_retries_and_no_retry_on_robots_or_429():
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(503 if len(calls) < 3 else 200, text="ok")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        fetcher = ProductionPageFetcher(client, channel="aica_communications", approved=True)
        fetcher.delay = 0
        assert fetcher._get(URL, 100) == b"ok"
    assert len(calls) == 3
    calls.clear()
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(429))) as client:
        fetcher = ProductionPageFetcher(client, channel="aica_communications", approved=True)
        fetcher.delay = 0
        with pytest.raises(httpx.HTTPStatusError):
            fetcher._get(URL, 100)


def test_publication_release_hmac_and_fetch(tmp_path):
    raw = candidate()
    body = encode(raw)
    reg = registry()
    data, auth = publish_candidate(body, reg, review(body, reg), key=KEY, backup_id=BACKUP)
    verify_release(data, auth, KEY)
    assert b'"publication_approved":true' in data
    assert b'"address"' not in data
    store = LocalObjects(tmp_path / "publications")
    identifier = stage_release(store, data, auth, KEY)
    assert stage_release(store, data, auth, KEY) == identifier
    assert fetch_release(store, tmp_path / "fetched", KEY) == identifier
    with pytest.raises(ValueError):
        verify_release(data + b" ", auth, KEY)
    forged = json.loads(auth)
    forged["approved_by"] = "altro"
    with pytest.raises(ValueError):
        verify_release(data, encode(forged), KEY)
    with pytest.raises(ValueError):
        verify_release(data, auth, b"another-key-that-is-at-least-32-bytes")


@pytest.mark.parametrize(
    "mutation",
    [
        "synthetic",
        "future",
        "review",
        "pii",
        "status",
        "source",
        "calendar",
        "timeline",
        "municipality",
    ],
)
def test_gateway_rejects_unsafe_candidates(mutation):
    raw = candidate()
    if mutation == "synthetic":
        raw["data_origin"] = "synthetic"
    elif mutation == "future":
        raw["recent_events"][0]["acquired_at"] = "2099-01-01T00:00:00Z"
    elif mutation == "review":
        raw["recent_events"][0]["validation_status"] = "needs_review"
    elif mutation == "pii":
        raw["recent_events"][0]["title"] = "Guasto presso mario@example.org"
    elif mutation == "status":
        raw["recent_events"][0]["restoration_confirmed"] = False
    elif mutation == "source":
        raw["recent_events"][0]["source_id"] = "siciliacque"
    elif mutation == "calendar":
        raw["turnations"][0]["date"] = None
    elif mutation == "timeline":
        raw["timeline"][0]["entity_id"] = "non-esiste"
    else:
        raw["technical_interventions"][0]["municipality_istat_code"] = "999999"
    with pytest.raises(ValueError):
        validate_candidate(raw)


def test_gateway_requires_review_hash_and_source_permissions():
    body, reg = encode(candidate()), registry()
    approved = review(body, reg)
    denied = copy.deepcopy(reg)
    denied["aica_communications"]["redistribution_approved"] = False
    with pytest.raises(PermissionError):
        publish_candidate(body, denied, review(body, denied), key=KEY, backup_id=BACKUP)
    with pytest.raises(ValueError):
        publish_candidate(body + b" ", reg, approved, key=KEY, backup_id=BACKUP)
    with pytest.raises(ValueError):
        publish_candidate(body, reg, approved, key=b"short", backup_id=BACKUP)


def test_s3_lost_response_is_reconciled():
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket="offline-vinnioi-test")
        store = S3Objects(client, "offline-vinnioi-test", "private/synthetic")
        store.put("one", b"same")
        # Il retry condizionale vede 412 dopo che l'oggetto è stato scritto.
        store.put("one", b"same")
        with pytest.raises(Conflict):
            store.put("one", b"changed")
        client.put_object = Mock(
            side_effect=ClientError({"Error": {"Code": "AccessDenied"}}, "PutObject")
        )
        with pytest.raises(ClientError):
            store.put("new", b"x")


def test_backup_snapshot_requires_all_datasets(tmp_path):
    from vinnioi.backup import backup

    store = Store(tmp_path / "db.duckdb")
    snapshot = export_datasets(store, tmp_path / "exports")
    store.close()
    manifest = json.loads((snapshot / "manifest.json").read_text())
    manifest["datasets"].pop("water_events")
    (snapshot / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        backup(tmp_path / "db.duckdb", snapshot, LocalObjects(tmp_path / "backup"))


def test_monitoring_records_network_failure_without_success(objects, monkeypatch):
    def unavailable(*args, **kwargs):
        raise httpx.ConnectError("errore simulato")

    monkeypatch.setattr("vinnioi.production.acquire", unavailable)
    with pytest.raises(httpx.ConnectError):
        run_pipeline(
            objects,
            registry(),
            channel="aica_communications",
            run_id="unreachable",
            initialize=True,
        )
    status = private_status(objects)
    assert status["last_attempt"]["unreachable_sources"] == 1
    assert status["last_successful_acquisition"] is None
    assert status["snapshot_count"] == 0


def test_hmac_unicode_canonical_vector():
    from vinnioi.publication import sign_manifest

    assert sign_manifest({"z": "caffè", "a": {"n": 2, "v": ["à", None, True]}}, KEY) == (
        "aeaada7ac0aeebe70b734e079416017457468c9e14858b66624d5d5a3c13098f"
    )


def test_pdf_parser_license_is_separate_from_source_permission():
    with pytest.raises(PermissionError, match="parser PDF"):
        acquire("aica", registry(), client=Mock())
    # Il vecchio flag sulla licenza non sblocca più nulla.
    legacy = registry()
    legacy["aica"]["software_license_reviewed"] = True
    with pytest.raises(PermissionError, match="parser PDF"):
        acquire("aica", legacy, client=Mock())


def test_managed_cli_candidate_publication_and_registry_revocation(tmp_path, monkeypatch):
    import sys

    from vinnioi.ops_cli import main

    archive = LocalObjects(tmp_path / "private")
    reg = registry()
    # Simulazione offline del ramo real: contenuto dichiaratamente sintetico nel titolo.
    run_pipeline(
        archive,
        reg,
        channel="aica_communications",
        run_id="offline-real-path",
        initialize=True,
        observed_at=AT,
        inputs=[
            (
                URL,
                None,
                article(
                    "Avviso sintetico di collaudo",
                    ["Un guasto alla rete idrica interessa il comune di Licata."],
                ),
            )
        ],
    )
    registry_path = tmp_path / "sources.toml"
    registry_path.write_text(
        "\n".join(
            f"[{channel}]\n" + "\n".join(f"{k} = {json.dumps(v)}" for k, v in value.items())
            for channel, value in reg.items()
        )
    )
    monkeypatch.setenv("VINNIOI_STORAGE_ROOT", str(tmp_path / "private"))
    monkeypatch.setenv("VINNIOI_PUBLICATION_ROOT", str(tmp_path / "publications"))
    monkeypatch.setenv("VINNIOI_PUBLICATION_HMAC_KEY", KEY.decode())

    def command(*args):
        monkeypatch.setattr(sys, "argv", ["vinnioi-ops", "--registry", str(registry_path), *args])
        main()

    command("backup", "--run-id", "managed-backup")
    head_after_backup = json.loads(archive.get("control.json"))["head"]
    command("backup", "--run-id", "managed-backup")
    assert json.loads(archive.get("control.json"))["head"] == head_after_backup
    command("prepare-publication", "--output", str(tmp_path / "candidate"))
    template = json.loads((tmp_path / "candidate/review.template.json").read_bytes())
    template.update(
        actor="revisore-test",
        reviewed_at=datetime.now(UTC).isoformat(),
        privacy_reviewed=True,
        facts_reviewed=True,
        approved=True,
        reason="Verificato esclusivamente contenuto sintetico in test offline",
    )
    review_path = tmp_path / "review.json"
    review_path.write_bytes(encode(template))
    command(
        "publish", "--candidate-sha256", template["candidate_sha256"], "--review", str(review_path)
    )
    command("fetch-publication", "--output", str(tmp_path / "downloaded"))
    assert (tmp_path / "downloaded/dataset.json").exists()
    # Revoca nel registro corrente: non si può ricostruire da una release vecchia.
    registry_path.write_text(
        registry_path.read_text().replace(
            "redistribution_approved = true", "redistribution_approved = false"
        )
    )
    with pytest.raises(SystemExit) as result:
        command("fetch-publication", "--output", str(tmp_path / "revoked"))
    assert result.value.code == 2
    assert not (tmp_path / "revoked").exists()


def test_retention_resumes_partial_delete(objects, monkeypatch):
    ids = [run(objects, run_id=f"delete-{i}", at=AT + timedelta(days=i)) for i in range(3)]
    original = objects.delete
    count = 0

    def interrupted(key):
        nonlocal count
        count += 1
        if count == 2:
            raise OSError("cancellazione interrotta")
        original(key)

    monkeypatch.setattr(objects, "delete", interrupted)
    with Archive(objects).transaction() as archive:
        with pytest.raises(OSError):
            archive.retention(
                keep=2, days=1, now=datetime.now(UTC) + timedelta(days=100), apply=True
            )
        assert ids[0] not in archive.state["snapshots"]
    monkeypatch.setattr(objects, "delete", original)
    with Archive(objects).transaction() as archive:
        archive.retention(keep=2, days=1, apply=True)
        assert not archive.state["retired"]
        assert not objects.keys(ids[0] + "/")
        archive.verify(ids[-1])
