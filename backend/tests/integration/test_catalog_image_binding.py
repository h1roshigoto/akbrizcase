"""Image acceptance with PostgreSQL 16, real ClamAV/FDs, HTTP and commit races."""

import hashlib
import io
import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from threading import Event
from typing import NoReturn
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pytest import MonkeyPatch
from sqlalchemy import Select, event, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import ORMExecuteState, Session
from sqlalchemy.pool import QueuePool
from test_kb_import import SyntheticClamAV
from test_kb_lifecycle import live_http
from test_order_reads import business_rows, create, login
from test_order_reads import read_client as read_client

from app.core.csrf import SESSION_COOKIE
from app.core.db import Database
from app.core.db_types import utc_now
from app.core.staff_models import AuditEvent, StaffSession, StaffUser
from app.core.staff_sessions import StaffIdentity, resolve_session
from app.main import app
from app.modules.catalog.image_service import CatalogImageService
from app.modules.catalog.images import pipeline as pipeline_module
from app.modules.catalog.images.pipeline import ImagePipeline
from app.modules.catalog.images.rescan import rescan_verified_images
from app.modules.catalog.models import CatalogItem
from app.modules.catalog.router import image_pipeline
from app.modules.catalog.write_dto import ItemState
from app.modules.catalog.write_service import CatalogRejected, CatalogWriteService
from app.modules.kb.files import FilePipeline, FileRejected
from app.modules.kb.files.admission import FileAdmission
from app.modules.kb.files.process import Limits
from app.modules.orders.seed import DEMO_VERSION

pytestmark = pytest.mark.integration


def picture(fmt: str = "PNG", color: str = "red") -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (32, 16), color).save(buffer, format=fmt)
    return buffer.getvalue()


@pytest.fixture
def images(tmp_path: Path) -> ImagePipeline:
    signatures = tmp_path / "signatures"
    signatures.mkdir()
    (signatures / "test.ndb").write_text(
        "Synthetic.Image.Test:0:*:53594e5448494e464543544544\n"
    )
    root = Path(os.environ["APP_FILES_DIR"]) / ("image-" + uuid4().hex)
    root.mkdir(mode=0o700)
    return ImagePipeline(root, _scanner=SyntheticClamAV(signatures))


def actor(client: TestClient, database: Database, role: str = "admin") -> StaffIdentity:
    login(client, role)
    token = client.cookies.get(SESSION_COOKIE)
    assert token is not None
    with database.unit_of_work() as session:
        identity = resolve_session(session, token)
        assert identity is not None
        return identity


def item(database: Database, kind: str = "product") -> CatalogItem:
    with database.unit_of_work() as session:
        value = session.scalar(
            select(CatalogItem).where(CatalogItem.kind == kind).limit(1)
        )
        assert value is not None
        return value


def replace(
    database: Database,
    identity: StaffIdentity,
    images: ImagePipeline,
    row: CatalogItem,
    fmt: str = "PNG",
    color: str = "red",
) -> CatalogItem:
    with database.unit_of_work() as session:
        return CatalogImageService(session, identity, images).replace(
            row.id,
            row.revision,
            io.BytesIO(picture(fmt, color)),
            filename="a." + fmt.lower(),
            mime="image/jpeg" if fmt == "JPEG" else "image/png",
        )


def url(row: CatalogItem) -> str:
    return f"/api/v1/catalog/items/{row.id}/image/{row.image_key}"


@contextmanager
def serving(images: ImagePipeline) -> Iterator[None]:
    app.dependency_overrides[image_pipeline] = lambda: images
    try:
        yield
    finally:
        app.dependency_overrides.pop(image_pipeline, None)


@pytest.mark.parametrize("kind", ["product", "service"])
@pytest.mark.parametrize("fmt", ["JPEG", "PNG"])
def test_install_replace_remove_http_and_orders(
    read_client: TestClient,
    staff_database: Database,
    images: ImagePipeline,
    kind: str,
    fmt: str,
) -> None:
    identity = actor(read_client, staff_database)
    create(read_client, staff_database)
    before = business_rows(staff_database)
    row = item(staff_database, kind)
    initial_revision = row.revision
    first = replace(staff_database, identity, images, row, fmt)
    assert first.revision == initial_revision + 1
    assert first.updated_at > row.updated_at
    assert first.image_key is not None
    stale_order = read_client.post(
        "/api/v1/orders",
        json={
            "kind": "commercial",
            "items": [
                {
                    "item_id": str(row.id),
                    "qty": 1,
                    "expected_revision": initial_revision,
                }
            ],
            "contact": {"name": "SYNTHETIC", "email": "synthetic@example.invalid"},
            "source": "site",
            "confirmed": True,
            "consent": {"version": DEMO_VERSION, "accepted": True},
        },
        headers={"Idempotency-Key": str(uuid4()), "X-Request-Token": "d" * 64},
    )
    assert stale_order.status_code == 409
    assert stale_order.json()["error"]["code"] == "CATALOG_CHANGED"
    historical = images.root / "images/verified" / first.image_key
    first_bytes = historical.read_bytes()
    with serving(images):
        response = read_client.get(url(first))
        assert response.status_code == 200
        assert response.content == first_bytes
        assert response.headers["content-type"] == (
            "image/jpeg" if fmt == "JPEG" else "image/png"
        )
        assert response.headers["content-disposition"] == "inline"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["cache-control"] == "no-cache"
        assert (
            response.headers["etag"] == f'"{hashlib.sha256(first_bytes).hexdigest()}"'
        )
        detail = read_client.get(f"/api/v1/catalog/items/{first.id}").json()
        page = read_client.get("/api/v1/catalog/items").json()
        assert detail["image_url"] == url(first)
        assert next(card for card in page["items"] if card["id"] == str(first.id))[
            "image_url"
        ] == url(first)
        assert (
            replace(staff_database, identity, images, first, fmt).revision
            == first.revision
        )
        second = replace(staff_database, identity, images, first, fmt, "blue")
        assert (
            second.revision == first.revision + 1
            and second.image_key != first.image_key
        )
        assert read_client.get(url(first)).status_code == 404
        assert read_client.get(url(second)).status_code == 200
        with pytest.raises(CatalogRejected) as conflict:
            replace(staff_database, identity, images, first, fmt, "green")
        assert conflict.value.status == 409
        with staff_database.unit_of_work() as session:
            removed = CatalogImageService(session, identity, images).remove(
                second.id, second.revision
            )
        assert removed.revision == second.revision + 1 and removed.image_key is None
        assert read_client.get(url(second)).status_code == 404
        assert (
            read_client.get(f"/api/v1/catalog/items/{first.id}").json()["image_url"]
            is None
        )
        with staff_database.unit_of_work() as session:
            repeated = CatalogImageService(session, identity, images).remove(
                removed.id, removed.revision
            )
        assert repeated.revision == removed.revision
    assert historical.read_bytes() == first_bytes
    assert before == business_rows(staff_database)
    with staff_database.unit_of_work() as session:
        audits = list(
            session.scalars(
                select(AuditEvent).where(
                    AuditEvent.entity_id == first.id,
                    AuditEvent.action == "catalog_item.edit",
                )
            )
        )
        assert len(audits) == 3
        assert all(
            audit.actor_id == identity.user.id and audit.result == "success"
            for audit in audits
        )


@pytest.mark.parametrize("status", ["draft", "archived"])
def test_nonpublic_missing_and_invalid_http(
    read_client: TestClient,
    staff_database: Database,
    images: ImagePipeline,
    status: str,
) -> None:
    identity = actor(read_client, staff_database)
    row = replace(staff_database, identity, images, item(staff_database))
    with staff_database.unit_of_work() as session:
        session.execute(
            update(CatalogItem).where(CatalogItem.id == row.id).values(status=status)
        )
    with serving(images):
        for target in (
            url(row),
            url(row).replace(str(row.id), str(uuid4())),
            f"/api/v1/catalog/items/{row.id}/image/invalid",
            f"/api/v1/catalog/items/{row.id}/image/%2e%2e%2fetc%2fpasswd",
        ):
            response = read_client.get(target)
            assert response.status_code == 404
            assert (
                "checksum" not in response.text
                and str(images.root) not in response.text
            )


def snapshot(database: Database) -> tuple[object, ...]:
    with database.unit_of_work() as session:
        return tuple(
            session.execute(text(sql)).all()
            for sql in (
                "SELECT id,image_key,revision,updated_at "
                "FROM app.catalog_items ORDER BY id",
                "SELECT * FROM app.audit_events ORDER BY id",
            )
        )


@pytest.mark.parametrize(
    "fault",
    [
        "first_scan",
        "second_scan",
        "decode",
        "write",
        "final_integrity",
        "audit",
        "commit",
    ],
)
def test_failures_preserve_current_image_and_audit(
    read_client: TestClient,
    staff_database: Database,
    images: ImagePipeline,
    fault: str,
    monkeypatch: MonkeyPatch,
) -> None:
    identity = actor(read_client, staff_database)
    row = replace(staff_database, identity, images, item(staff_database))
    before = snapshot(staff_database)
    scan = images.scanner.scan
    count = 0

    def scan_fault(fd: int):  # type: ignore[no-untyped-def]
        nonlocal count
        count += 1
        if count == (1 if fault == "first_scan" else 2):
            raise FileRejected("SCANNER_FAILURE")
        return scan(fd)

    def fail(*args: object, **kwargs: object) -> None:
        raise SQLAlchemyError("synthetic failure")

    def broken_parser(fd: int, task: str, *, limits: Limits) -> bytes:
        raise FileRejected("PARSER_REJECTED")

    def broken_write(directory: int, key: str, data: bytes) -> None:
        raise OSError("synthetic write failure")

    actual_checked = images._checked
    checks = 0

    def bad_integrity(verified: int, receipts: int, key: str):  # type: ignore[no-untyped-def]
        nonlocal checks
        checks += 1
        if checks == 4:  # accept, prepare, current metadata, context finalizer
            raise FileRejected("FILE_CHANGED")
        return actual_checked(verified, receipts, key)

    with monkeypatch.context() as patch:
        if fault in {"first_scan", "second_scan"}:
            patch.setattr(images.scanner, "scan", scan_fault)
        elif fault == "decode":
            patch.setattr(pipeline_module, "run_parser", broken_parser)
        elif fault == "write":
            patch.setattr(pipeline_module, "create", broken_write)
        elif fault == "final_integrity":
            patch.setattr(images, "_checked", bad_integrity)
        elif fault == "audit":
            event.listen(AuditEvent, "before_insert", fail)
        elif fault == "commit":
            event.listen(staff_database.engine, "commit", fail)
        try:
            with pytest.raises((FileRejected, OSError, SQLAlchemyError)):
                replace(staff_database, identity, images, row, color="blue")
        finally:
            if fault == "audit":
                event.remove(AuditEvent, "before_insert", fail)
            if fault == "commit":
                event.remove(staff_database.engine, "commit", fail)
    assert snapshot(staff_database) == before
    with serving(images):
        assert read_client.get(url(row)).status_code == 200


@pytest.mark.parametrize("action", ["remove", "replace", "archive"])
@pytest.mark.parametrize("conditional", [False, True])
def test_get_rechecks_after_concurrent_commit(
    read_client: TestClient,
    staff_database: Database,
    images: ImagePipeline,
    action: str,
    conditional: bool,
    monkeypatch: MonkeyPatch,
) -> None:
    identity = actor(read_client, staff_database)
    row = replace(staff_database, identity, images, item(staff_database))
    ready, release = Event(), Event()
    original = images.prepare

    @contextmanager
    def paused(key: str):  # type: ignore[no-untyped-def]
        with original(key) as result:
            ready.set()
            assert release.wait(10)
            yield result

    with serving(images), ThreadPoolExecutor(max_workers=1) as pool:
        headers = {}
        if conditional:
            first = read_client.get(url(row))
            assert first.status_code == 200
            headers["If-None-Match"] = first.headers["etag"]
            assert read_client.get(url(row), headers=headers).status_code == 304
        monkeypatch.setattr(images, "prepare", paused)
        reading = pool.submit(read_client.get, url(row), headers=headers)
        assert ready.wait(10)
        monkeypatch.setattr(images, "prepare", original)
        try:
            if action == "replace":
                changed = replace(staff_database, identity, images, row, color="blue")
            else:
                with staff_database.unit_of_work() as session:
                    if action == "remove":
                        CatalogImageService(session, identity, images).remove(
                            row.id, row.revision
                        )
                    else:
                        CatalogWriteService(session, identity).change_item_state(
                            row.id, ItemState(expected_revision=row.revision), "archive"
                        )
        finally:
            release.set()
        assert reading.result(timeout=10).status_code == 404
        assert read_client.get(url(row)).status_code == 404
        if action == "replace":
            assert read_client.get(url(changed)).status_code == 200


def test_concurrent_replacements_one_revision_wins(
    read_client: TestClient,
    staff_database: Database,
    images: ImagePipeline,
    monkeypatch: MonkeyPatch,
) -> None:
    identity = actor(read_client, staff_database)
    row = replace(staff_database, identity, images, item(staff_database))
    from threading import Barrier

    barrier = Barrier(2)
    original = images.prepare

    @contextmanager
    def simultaneous(key: str):  # type: ignore[no-untyped-def]
        with original(key) as result:
            barrier.wait(timeout=10)
            yield result

    monkeypatch.setattr(images, "prepare", simultaneous)

    def change(color: str) -> int:
        try:
            return replace(staff_database, identity, images, row, color=color).revision
        except CatalogRejected as error:
            assert error.status == 409
            return -1

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(change, ("blue", "green")))
    assert sorted(outcomes) == [-1, row.revision + 1]
    with staff_database.unit_of_work() as session:
        current = session.get(CatalogItem, row.id)
        assert current is not None and current.revision == row.revision + 1


@pytest.mark.parametrize("denial", ["disabled", "manager", "revoked", "expired"])
def test_authority_rechecked_after_scan(
    read_client: TestClient,
    staff_database: Database,
    images: ImagePipeline,
    denial: str,
    monkeypatch: MonkeyPatch,
) -> None:
    identity = actor(read_client, staff_database)
    row = replace(staff_database, identity, images, item(staff_database))
    scan = images.scanner.scan
    changed = False

    def revoke_after_scan(fd: int):  # type: ignore[no-untyped-def]
        nonlocal changed
        result = scan(fd)
        if not changed:
            with staff_database.unit_of_work() as session:
                if denial in {"disabled", "manager"}:
                    session.execute(
                        update(StaffUser)
                        .where(StaffUser.id == identity.user.id)
                        .values(
                            **(
                                {"is_active": False}
                                if denial == "disabled"
                                else {"role": "manager"}
                            )
                        )
                    )
                else:
                    session.execute(
                        update(StaffSession)
                        .where(StaffSession.id == identity.session.id)
                        .values(
                            **(
                                {"revoked_at": utc_now()}
                                if denial == "revoked"
                                else {"expires_at": utc_now() - timedelta(seconds=1)}
                            )
                        )
                    )
            changed = True
        return result

    monkeypatch.setattr(images.scanner, "scan", revoke_after_scan)
    before = snapshot(staff_database)
    with pytest.raises(CatalogRejected) as denied:
        replace(staff_database, identity, images, row, color="blue")
    assert denied.value.status == 403
    assert snapshot(staff_database) == before


def test_real_tcp_http_current_old_and_private_integrity(
    read_client: TestClient, staff_database: Database, images: ImagePipeline
) -> None:
    identity = actor(read_client, staff_database)
    first = replace(staff_database, identity, images, item(staff_database))
    with (
        live_http(staff_database, FilePipeline(images.root)) as browser,
        serving(images),
    ):
        assert browser.get(url(first)).status_code == 200
        second = replace(staff_database, identity, images, first, color="blue")
        assert browser.get(url(first)).status_code == 404
        assert browser.get(url(second)).status_code == 200
        assert second.image_key is not None
        path = images.root / "images/verified" / second.image_key
        path.chmod(0o600)
        path.write_bytes(picture(color="green"))
        path.chmod(0o400)
        assert browser.get(url(second)).status_code == 404


def test_archive_commits_while_replacement_is_preparing(
    read_client: TestClient,
    staff_database: Database,
    images: ImagePipeline,
    monkeypatch: MonkeyPatch,
) -> None:
    identity = actor(read_client, staff_database)
    row = replace(staff_database, identity, images, item(staff_database))
    ready, release = Event(), Event()
    original = images.prepare

    @contextmanager
    def paused(key: str):  # type: ignore[no-untyped-def]
        with original(key) as result:
            ready.set()
            assert release.wait(10)
            yield result

    monkeypatch.setattr(images, "prepare", paused)
    with ThreadPoolExecutor(max_workers=1) as pool:
        replacing = pool.submit(
            replace, staff_database, identity, images, row, "PNG", "blue"
        )
        assert ready.wait(10)
        try:
            with staff_database.unit_of_work() as session:
                archived = CatalogWriteService(session, identity).change_item_state(
                    row.id, ItemState(expected_revision=row.revision), "archive"
                )
        finally:
            release.set()
        with pytest.raises(CatalogRejected) as conflict:
            replacing.result(timeout=10)
        assert conflict.value.status == 409
    assert archived.image_key == row.image_key and archived.revision == row.revision + 1


def test_manager_and_inactive_identity_cannot_start_image_operation(
    read_client: TestClient, staff_database: Database, images: ImagePipeline
) -> None:
    identity = actor(read_client, staff_database, "manager")
    row = item(staff_database)
    with pytest.raises(CatalogRejected) as denied:
        replace(staff_database, identity, images, row)
    assert denied.value.status == 403
    assert not (images.root / "images").exists()


def test_image_binding_uses_fresh_core_reads(
    read_client: TestClient, staff_database: Database, images: ImagePipeline
) -> None:
    identity = actor(read_client, staff_database)
    row = replace(staff_database, identity, images, item(staff_database))
    reads: list[tuple[Session, bool]] = []

    def observe(state: ORMExecuteState) -> None:
        query = state.statement
        if (
            isinstance(query, Select)
            and CatalogItem.__table__ in query.get_final_froms()
        ):
            reads.append((state.session, state.is_orm_statement))

    event.listen(staff_database.sessions, "do_orm_execute", observe)
    try:
        with serving(images):
            headers = {"If-None-Match": "*"}
            assert read_client.get(url(row), headers=headers).status_code == 304
            assert [orm for _, orm in reads] == [False, False]
            assert reads[0][0] is not reads[1][0]

            reads.clear()
            missing = url(row).replace(str(row.id), str(uuid4()))
            assert read_client.get(missing, headers=headers).status_code == 404
            assert [orm for _, orm in reads] == [False]
    finally:
        event.remove(staff_database.sessions, "do_orm_execute", observe)


def test_catalog_image_releases_db_connection_during_prepare(
    read_client: TestClient,
    staff_database: Database,
    images: ImagePipeline,
    monkeypatch: MonkeyPatch,
) -> None:
    identity = actor(read_client, staff_database)
    row = replace(staff_database, identity, images, item(staff_database))
    observed_checkedout: list[int] = []
    original = images.prepare

    @contextmanager
    def inspect_pool(key: str):  # type: ignore[no-untyped-def]
        assert isinstance(staff_database.engine.pool, QueuePool)
        observed_checkedout.append(staff_database.engine.pool.checkedout())
        with original(key) as result:
            yield result

    monkeypatch.setattr(images, "prepare", inspect_pool)
    with serving(images):
        response = read_client.get(url(row))
    assert response.status_code == 200
    assert observed_checkedout == [0]


def test_image_admission_expiry_is_retryable_and_recovers(
    read_client: TestClient,
    staff_database: Database,
    images: ImagePipeline,
    monkeypatch: MonkeyPatch,
) -> None:
    identity = actor(read_client, staff_database)
    row = replace(staff_database, identity, images, item(staff_database))
    single_slot = FileAdmission(images.root, max_concurrent=1, wait_timeout=0.05)
    monkeypatch.setattr(images, "admission", single_slot)
    with serving(images):
        with single_slot.acquire():
            response = read_client.get(url(row))
            assert response.status_code == 503
            assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
            assert response.headers["Retry-After"] == "5"
            assert response.headers["Cache-Control"] == "no-store"
        assert read_client.get(url(row)).status_code == 200


@pytest.mark.parametrize("change", ["archive", "replace"])
def test_image_admission_expiry_rechecks_publication_and_binding(
    read_client: TestClient,
    staff_database: Database,
    images: ImagePipeline,
    monkeypatch: MonkeyPatch,
    change: str,
) -> None:
    identity = actor(read_client, staff_database)
    row = replace(staff_database, identity, images, item(staff_database))
    waiting, changed = Event(), Event()
    original = images.admission.acquire

    def admission_expired() -> NoReturn:
        waiting.set()
        assert changed.wait(10)
        raise FileRejected("PIPELINE_BUSY")

    with serving(images), ThreadPoolExecutor(max_workers=1) as pool:
        monkeypatch.setattr(images.admission, "acquire", admission_expired)
        response = pool.submit(read_client.get, url(row))
        try:
            assert waiting.wait(10)
            monkeypatch.setattr(images.admission, "acquire", original)
            if change == "archive":
                with staff_database.unit_of_work() as session:
                    CatalogWriteService(session, identity).change_item_state(
                        row.id, ItemState(expected_revision=row.revision), "archive"
                    )
            else:
                replace(staff_database, identity, images, row, color="blue")
        finally:
            changed.set()
        result = response.result(timeout=10)
    assert result.status_code == 404
    assert result.json()["error"]["code"] == "NOT_FOUND"
    assert "Retry-After" not in result.headers


def test_ten_concurrent_image_reads_and_subsequent_mutation_404(
    read_client: TestClient,
    staff_database: Database,
    images: ImagePipeline,
) -> None:
    identity = actor(read_client, staff_database)
    base_row = item(staff_database)
    with staff_database.unit_of_work() as session:
        rows = []
        for idx in range(10):
            extra = CatalogItem(
                id=uuid4(),
                sku=f"CONCURRENT-IMG-{idx:02d}-{uuid4().hex[:6]}",
                kind="product",
                name=f"Concurrent Item {idx}",
                description="Synthetic concurrent read item",
                attributes={},
                unit="шт",
                price_mode="fixed",
                price=base_row.price,
                currency="RUB",
                tax_note="Без НДС",
                requires_shipping=True,
                status="published",
                revision=1,
            )
            session.add(extra)
            rows.append(extra)
    updated_rows = [
        replace(staff_database, identity, images, r, fmt="PNG") for r in rows
    ]
    urls = [url(r) for r in updated_rows]

    with serving(images), ThreadPoolExecutor(max_workers=10) as pool:
        statuses = list(
            pool.map(lambda target: read_client.get(target).status_code, urls)
        )
        assert statuses == [200] * 10

        # Every ID and key exists, but only the original pairs may return 304.
        def revalidate(index: int) -> int:
            row = updated_rows[index]
            source = updated_rows[index if index % 2 == 0 else index - 1]
            target = f"/api/v1/catalog/items/{row.id}/image/{source.image_key}"
            return read_client.get(target, headers={"If-None-Match": "*"}).status_code

        assert list(pool.map(revalidate, range(10))) == [304, 404] * 5

    with staff_database.unit_of_work() as session:
        CatalogImageService(session, identity, images).remove(
            updated_rows[0].id, updated_rows[0].revision
        )
    with serving(images):
        assert read_client.get(urls[0]).status_code == 404
        assert read_client.get(urls[1]).status_code == 200


def test_get_serves_verified_image_without_clamav_or_pillow_on_read_path(
    read_client: TestClient,
    staff_database: Database,
    images: ImagePipeline,
    monkeypatch: MonkeyPatch,
) -> None:
    identity = actor(read_client, staff_database)
    row = replace(staff_database, identity, images, item(staff_database))
    assert row.image_key is not None
    expected = (images.root / "images/verified" / row.image_key).read_bytes()
    expected_etag = f'"{hashlib.sha256(expected).hexdigest()}"'

    def fail_scan(descriptor: int) -> object:
        pytest.fail("ClamAV scan must not run on GET")

    def fail_parser(*args: object, **kwargs: object) -> bytes:
        pytest.fail("Pillow parser must not run on GET")

    monkeypatch.setattr(images.scanner, "scan", fail_scan)
    monkeypatch.setattr(pipeline_module, "run_parser", fail_parser)

    with serving(images):
        response = read_client.get(url(row))
    assert response.status_code == 200
    assert response.content == expected
    assert response.headers["etag"] == expected_etag
    assert response.headers["cache-control"] == "no-cache"


def test_get_supports_etag_304_and_revokes_immediately(
    read_client: TestClient,
    staff_database: Database,
    images: ImagePipeline,
    monkeypatch: MonkeyPatch,
) -> None:
    identity = actor(read_client, staff_database)
    row = replace(staff_database, identity, images, item(staff_database))
    assert row.image_key is not None
    expected = (images.root / "images/verified" / row.image_key).read_bytes()
    digest = hashlib.sha256(expected).hexdigest()
    etag = f'"{digest}"'

    with serving(images):
        with monkeypatch.context() as read_only_guard:
            read_only_guard.setattr(
                images.scanner,
                "scan",
                lambda *_: pytest.fail("ClamAV scan must not run on GET"),
            )
            read_only_guard.setattr(
                pipeline_module,
                "run_parser",
                lambda *_, **__: pytest.fail("Pillow parser must not run on GET"),
            )

            first = read_client.get(url(row))
            assert first.status_code == 200
            assert first.content == expected
            assert first.headers["cache-control"] == "no-cache"
            assert first.headers["etag"] == etag
            assert first.headers["x-content-type-options"] == "nosniff"

            for header_value in (etag, f"W/{etag}", f'"other", {etag}', "*"):
                not_modified = read_client.get(
                    url(row), headers={"If-None-Match": header_value}
                )
                assert not_modified.status_code == 304
                assert not_modified.content == b""
                assert not_modified.headers["etag"] == etag
                assert not_modified.headers["cache-control"] == "no-cache"
                assert not_modified.headers["x-content-type-options"] == "nosniff"

            for mismatch in ('"0000"', digest):
                full = read_client.get(url(row), headers={"If-None-Match": mismatch})
                assert full.status_code == 200
                assert full.content == expected

            single_slot = FileAdmission(
                images.root, max_concurrent=1, wait_timeout=0.05
            )
            read_only_guard.setattr(images, "admission", single_slot)
            with single_slot.acquire():
                busy = read_client.get(url(row), headers={"If-None-Match": etag})
                assert busy.status_code == 503
                assert busy.headers["retry-after"] == "5"
                assert busy.headers["cache-control"] == "no-store"

        replaced = replace(staff_database, identity, images, row, color="blue")
        assert replaced.image_key is not None
        replaced_bytes = (
            images.root / "images/verified" / replaced.image_key
        ).read_bytes()
        replaced_etag = f'"{hashlib.sha256(replaced_bytes).hexdigest()}"'

        old_after_replace = read_client.get(url(row), headers={"If-None-Match": etag})
        assert old_after_replace.status_code == 404
        assert old_after_replace.headers["cache-control"] == "no-store"

        fresh = read_client.get(url(replaced), headers={"If-None-Match": replaced_etag})
        assert fresh.status_code == 304

        with staff_database.unit_of_work() as session:
            removed = CatalogImageService(session, identity, images).remove(
                replaced.id, replaced.revision
            )
        removed_response = read_client.get(
            url(replaced), headers={"If-None-Match": replaced_etag}
        )
        assert removed_response.status_code == 404
        assert removed_response.headers["cache-control"] == "no-store"

        archived_src = replace(staff_database, identity, images, removed, color="green")
        assert archived_src.image_key is not None
        archived_bytes = (
            images.root / "images/verified" / archived_src.image_key
        ).read_bytes()
        archived_etag = f'"{hashlib.sha256(archived_bytes).hexdigest()}"'
        with staff_database.unit_of_work() as session:
            CatalogWriteService(session, identity).change_item_state(
                archived_src.id,
                ItemState(expected_revision=archived_src.revision),
                "archive",
            )
        archived_response = read_client.get(
            url(archived_src), headers={"If-None-Match": archived_etag}
        )
        assert archived_response.status_code == 404
        assert archived_response.headers["cache-control"] == "no-store"

        service_row = replace(
            staff_database, identity, images, item(staff_database, "service")
        )
        assert service_row.image_key is not None
        service_bytes = (
            images.root / "images/verified" / service_row.image_key
        ).read_bytes()
        service_etag = f'"{hashlib.sha256(service_bytes).hexdigest()}"'
        assert (
            read_client.get(
                url(service_row), headers={"If-None-Match": service_etag}
            ).status_code
            == 304
        )
        tampered_path = images.root / "images/verified" / service_row.image_key
        tampered_path.chmod(0o600)
        tampered_path.write_bytes(picture(color="green"))
        tampered_path.chmod(0o400)
        tampered_response = read_client.get(
            url(service_row), headers={"If-None-Match": service_etag}
        )
        assert tampered_response.status_code == 404
        assert tampered_response.headers["cache-control"] == "no-store"


def test_rescan_quarantine_immediately_blocks_get_and_304(
    read_client: TestClient,
    staff_database: Database,
    images: ImagePipeline,
) -> None:
    identity = actor(read_client, staff_database)
    safe_row = replace(
        staff_database,
        identity,
        images,
        item(staff_database, "product"),
        color="red",
    )
    threat_row = replace(
        staff_database,
        identity,
        images,
        item(staff_database, "service"),
        color="blue",
    )
    assert safe_row.image_key is not None and threat_row.image_key is not None
    safe_bytes = (images.root / "images/verified" / safe_row.image_key).read_bytes()
    threat_bytes = (images.root / "images/verified" / threat_row.image_key).read_bytes()
    safe_etag = f'"{hashlib.sha256(safe_bytes).hexdigest()}"'
    threat_etag = f'"{hashlib.sha256(threat_bytes).hexdigest()}"'

    with serving(images):
        assert read_client.get(url(threat_row)).status_code == 200
        assert (
            read_client.get(
                url(threat_row), headers={"If-None-Match": threat_etag}
            ).status_code
            == 304
        )

        needle = threat_bytes[len(threat_bytes) // 2 : len(threat_bytes) // 2 + 16]
        sig_file = images.scanner.database / "test.ndb"
        sig_file.write_text(
            sig_file.read_text() + f"R05.PG.Threat:0:*:{needle.hex()}\n"
        )
        report = rescan_verified_images(images, quarantine_failed=True)
        assert report.ok is False
        assert report.quarantined == 1
        assert report.failures[0].image_key == threat_row.image_key

        blocked_get = read_client.get(url(threat_row))
        assert blocked_get.status_code == 404
        assert blocked_get.headers["cache-control"] == "no-store"

        blocked_304 = read_client.get(
            url(threat_row), headers={"If-None-Match": threat_etag}
        )
        assert blocked_304.status_code == 404
        assert blocked_304.headers["cache-control"] == "no-store"

        assert read_client.get(url(safe_row)).status_code == 200
        assert (
            read_client.get(
                url(safe_row), headers={"If-None-Match": safe_etag}
            ).status_code
            == 304
        )


def test_admin_can_directly_replace_quarantined_image_but_not_unrevoked_corrupt(
    read_client: TestClient,
    staff_database: Database,
    images: ImagePipeline,
) -> None:
    identity = actor(read_client, staff_database)
    row = replace(
        staff_database,
        identity,
        images,
        item(staff_database, "product"),
        color="red",
    )
    assert row.image_key is not None
    old_url = url(row)
    old_bytes = (images.root / "images/verified" / row.image_key).read_bytes()
    needle = old_bytes[len(old_bytes) // 2 : len(old_bytes) // 2 + 16]
    sig_file = images.scanner.database / "test.ndb"
    sig_file.write_text(
        sig_file.read_text() + f"R05.Replace.Revoked:0:*:{needle.hex()}\n"
    )

    report = rescan_verified_images(images, quarantine_failed=True)
    assert report.quarantined == 1
    with serving(images):
        assert read_client.get(old_url).status_code == 404

    updated = replace(staff_database, identity, images, row, color="green")
    assert updated.revision == row.revision + 1
    assert updated.image_key is not None and updated.image_key != row.image_key
    new_bytes = (images.root / "images/verified" / updated.image_key).read_bytes()
    new_etag = f'"{hashlib.sha256(new_bytes).hexdigest()}"'
    with serving(images):
        assert read_client.get(old_url).status_code == 404
        assert read_client.get(url(updated)).status_code == 200
        assert (
            read_client.get(
                url(updated), headers={"If-None-Match": new_etag}
            ).status_code
            == 304
        )

    other = replace(
        staff_database,
        identity,
        images,
        item(staff_database, "service"),
        color="blue",
    )
    assert other.image_key is not None
    corrupt_path = images.root / "images/verified" / other.image_key
    corrupt_path.chmod(0o600)
    corrupt_path.write_bytes(picture(color="red"))
    corrupt_path.chmod(0o400)
    with pytest.raises(FileRejected, match="FILE_CHANGED"):
        replace(staff_database, identity, images, other, color="green")


def test_admin_can_directly_replace_image_quarantined_from_corrupted_receipt(
    read_client: TestClient,
    staff_database: Database,
    images: ImagePipeline,
) -> None:
    identity = actor(read_client, staff_database)
    row = replace(
        staff_database,
        identity,
        images,
        item(staff_database, "product"),
        color="red",
    )
    assert row.image_key is not None
    old_url = url(row)
    receipt_path = images.root / "images/receipts" / row.image_key
    receipt_path.chmod(0o600)
    receipt_path.write_bytes(b"{broken")
    receipt_path.chmod(0o400)

    report = rescan_verified_images(images, quarantine_failed=True)
    assert report.ok is False
    assert report.quarantined == 1
    assert report.failures[0].reason == "EVIDENCE_INVALID"
    assert images.is_revoked(row.image_key) is True
    with serving(images):
        assert read_client.get(old_url).status_code == 404

    updated = replace(staff_database, identity, images, row, color="green")
    assert updated.revision == row.revision + 1
    assert updated.image_key is not None and updated.image_key != row.image_key
    with serving(images):
        assert read_client.get(old_url).status_code == 404
        assert read_client.get(url(updated)).status_code == 200


def test_revoked_tombstone_with_leftover_receipt_blocks_http_and_allows_replace(
    read_client: TestClient,
    staff_database: Database,
    images: ImagePipeline,
) -> None:
    identity = actor(read_client, staff_database)
    row = replace(
        staff_database,
        identity,
        images,
        item(staff_database, "product"),
        color="red",
    )
    assert row.image_key is not None
    old_url = url(row)
    old_bytes = (images.root / "images/verified" / row.image_key).read_bytes()
    old_etag = f'"{hashlib.sha256(old_bytes).hexdigest()}"'
    receipt_path = images.root / "images/receipts" / row.image_key
    saved_receipt = receipt_path.read_bytes()

    needle = old_bytes[len(old_bytes) // 2 : len(old_bytes) // 2 + 16]
    sig_file = images.scanner.database / "test.ndb"
    sig_file.write_text(
        sig_file.read_text() + f"R05.Leftover.Receipt:0:*:{needle.hex()}\n"
    )
    report = rescan_verified_images(images, quarantine_failed=True)
    assert report.ok is False and report.quarantined == 1

    # Simulate crash after tombstone write before unlinking the old valid receipt.
    receipt_path.write_bytes(saved_receipt)
    receipt_path.chmod(0o400)
    assert images.is_revoked(row.image_key) is True

    with serving(images):
        get_resp = read_client.get(old_url)
        assert get_resp.status_code == 404
        assert get_resp.headers["cache-control"] == "no-store"
        cond_resp = read_client.get(old_url, headers={"If-None-Match": old_etag})
        assert cond_resp.status_code == 404
        assert cond_resp.headers["cache-control"] == "no-store"

    updated = replace(staff_database, identity, images, row, color="green")
    assert updated.revision == row.revision + 1
    assert updated.image_key is not None and updated.image_key != row.image_key
    with serving(images):
        assert read_client.get(old_url).status_code == 404
        assert read_client.get(url(updated)).status_code == 200


def test_invalid_tombstone_with_clean_payload_returns_404_and_fails_rescan(
    read_client: TestClient,
    staff_database: Database,
    images: ImagePipeline,
) -> None:
    identity = actor(read_client, staff_database)
    row = replace(
        staff_database,
        identity,
        images,
        item(staff_database, "product"),
        color="red",
    )
    assert row.image_key is not None
    revoked_path = images.root / "images/revoked" / row.image_key
    revoked_path.parent.mkdir(mode=0o700, exist_ok=True)
    revoked_path.write_bytes(b"{broken")
    revoked_path.chmod(0o400)

    with serving(images):
        resp = read_client.get(url(row))
        assert resp.status_code == 404
        assert resp.headers["cache-control"] == "no-store"

    report = rescan_verified_images(images)
    assert report.ok is False
    assert report.clean == 0
    assert report.failed == 1
    assert report.failures[0].reason == "EVIDENCE_INVALID"
    assert (images.root / "images/receipts" / row.image_key).is_file()
