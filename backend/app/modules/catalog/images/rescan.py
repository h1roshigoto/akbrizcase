"""Event-driven ClamAV and decoder re-verification for verified catalog images."""

import fcntl
import json
import os
import re
import stat
import sys
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

from PIL import __version__ as PILLOW_VERSION

from app.core.cli import SafeParser
from app.modules.catalog.images.pipeline import (
    IMAGE_LIMITS,
    ImagePipeline,
    _revoked_in_areas,
    valid_key,
)
from app.modules.kb.files import storage
from app.modules.kb.files.process import FileRejected
from app.modules.kb.files.sandbox import run_parser, run_tool, sealed_snapshot
from app.modules.kb.files.scanner import SCAN_LIMITS

DEFAULT_MAX_AGE_HOURS = 24
POLICY_VERSION = "r05-v1"
RESCAN_LOCK_FILENAME = "rescan.lock"
STATE_FILENAME = "rescan_state.json"
_REVOKED_TEMP_RE = re.compile(r"^\.[a-f0-9]{64}\.(?:jpg|png)\.tmp\.[0-9]{1,10}$")

# PARSER_REJECTED is intentionally excluded: run_parser maps any non-zero exit
# (including resource failures) to PARSER_REJECTED, so it must not auto-quarantine.
QUARANTINABLE_REASONS: frozenset[str] = frozenset(
    {
        "SCANNER_INFECTED",
        "FILE_CHANGED",
        "EVIDENCE_INVALID",
        "IMAGE_FORMAT",
        "IMAGE_KEY",
        "IMAGE_OUTPUT",
    }
)
TRANSIENT_SCANNER_REASONS: frozenset[str] = frozenset(
    {
        "SIGNATURES_STALE",
        "SIGNATURES_INVALID",
        "SIGNATURES_UNAVAILABLE",
        "SIGNATURES_CHANGED",
        "SCANNER_FAILURE",
        "SCANNER_UNCONFIRMED",
        "PROCESS_TIMEOUT",
        "PROCESS_OUTPUT_LIMIT",
        "PROCESS_UNAVAILABLE",
        "PIPELINE_BUSY",
    }
)


@dataclass(frozen=True)
class RescanFailure:
    image_key: str
    reason: str
    quarantined: bool


@dataclass(frozen=True)
class RescanState:
    completed_at: int
    database_version: str
    signatures_at: int
    clamav_version: str
    pillow_version: str
    policy_version: str
    redecoded: bool
    scanned: int
    clean: int
    already_revoked: int

    def to_dict(self) -> dict[str, object]:
        return {
            "completed_at": self.completed_at,
            "database_version": self.database_version,
            "signatures_at": self.signatures_at,
            "clamav_version": self.clamav_version,
            "pillow_version": self.pillow_version,
            "policy_version": self.policy_version,
            "redecoded": self.redecoded,
            "scanned": self.scanned,
            "clean": self.clean,
            "already_revoked": self.already_revoked,
        }


@dataclass(frozen=True)
class RescanReport:
    ok: bool
    scanner_error: str | None
    database_version: str | None
    signatures_at: int | None
    scanned: int
    clean: int
    already_revoked: int
    failed: int
    quarantined: int
    failures: tuple[RescanFailure, ...]
    skipped: bool = False
    completed_at: int | None = None
    clamav_version: str | None = None
    pillow_version: str | None = None
    policy_version: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "scanner_error": self.scanner_error,
            "database_version": self.database_version,
            "signatures_at": self.signatures_at,
            "clamav_version": self.clamav_version,
            "pillow_version": self.pillow_version,
            "policy_version": self.policy_version,
            "scanned": self.scanned,
            "clean": self.clean,
            "already_revoked": self.already_revoked,
            "failed": self.failed,
            "quarantined": self.quarantined,
            "skipped": self.skipped,
            "completed_at": self.completed_at,
            "failures": [
                {
                    "image_key": item.image_key,
                    "reason": item.reason,
                    "quarantined": item.quarantined,
                }
                for item in self.failures
            ],
        }


def _runtime_versions() -> tuple[str, str, str]:
    raw = run_tool(["/usr/bin/clamscan", "--version"], fds=(), limits=SCAN_LIMITS)
    line = raw.decode("ascii", errors="ignore").strip().splitlines()[0]
    engine = line.split("/", 1)[0].strip()
    if not engine or not engine.startswith("ClamAV "):
        raise FileRejected("SCANNER_FAILURE")
    if not PILLOW_VERSION:
        raise FileRejected("SCANNER_FAILURE")
    return engine, PILLOW_VERSION, POLICY_VERSION


@contextmanager
def _open_images_area(pipeline: ImagePipeline) -> Iterator[int]:
    descriptors: list[int] = []
    try:
        descriptors.append(storage.open_root(pipeline.root))
        descriptors.append(storage.open_area(descriptors[-1], "images"))
        yield descriptors[-1]
    except OSError:
        raise FileRejected("STORAGE_FAILURE") from None
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


@contextmanager
def _rescan_lock(images_fd: int) -> Iterator[None]:
    try:
        descriptor = os.open(
            RESCAN_LOCK_FILENAME,
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
            dir_fd=images_fd,
        )
    except OSError:
        raise FileRejected("STORAGE_FAILURE") from None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
            raise FileRejected("STORAGE_FILE")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise FileRejected("PIPELINE_BUSY") from None
        except OSError:
            raise FileRejected("STORAGE_FAILURE") from None
        try:
            yield
        finally:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        os.close(descriptor)


def _read_rescan_state(images_fd: int) -> RescanState | None:
    try:
        descriptor = os.open(
            STATE_FILENAME,
            os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC,
            dir_fd=images_fd,
        )
    except OSError:
        return None
    try:
        with os.fdopen(descriptor, "rb") as file:
            metadata = os.fstat(file.fileno())
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_uid != os.geteuid()
                or metadata.st_nlink != 1
                or not 0 < metadata.st_size <= 4096
            ):
                return None
            raw = file.read(4097)
            if len(raw) != metadata.st_size:
                return None
        parsed = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    if not isinstance(parsed, dict) or set(parsed) != {
        "completed_at",
        "database_version",
        "signatures_at",
        "clamav_version",
        "pillow_version",
        "policy_version",
        "redecoded",
        "scanned",
        "clean",
        "already_revoked",
    }:
        return None
    completed_at = parsed["completed_at"]
    database_version = parsed["database_version"]
    signatures_at = parsed["signatures_at"]
    clamav_version = parsed["clamav_version"]
    pillow_version = parsed["pillow_version"]
    policy_version = parsed["policy_version"]
    redecoded = parsed["redecoded"]
    scanned = parsed["scanned"]
    clean = parsed["clean"]
    already_revoked = parsed["already_revoked"]
    if (
        not isinstance(completed_at, int)
        or isinstance(completed_at, bool)
        or completed_at <= 0
        or not isinstance(signatures_at, int)
        or isinstance(signatures_at, bool)
        or signatures_at <= 0
        or not isinstance(database_version, str)
        or not database_version.strip()
        or not isinstance(clamav_version, str)
        or not clamav_version.strip()
        or not isinstance(pillow_version, str)
        or not pillow_version.strip()
        or not isinstance(policy_version, str)
        or not policy_version.strip()
        or not isinstance(redecoded, bool)
        or not isinstance(scanned, int)
        or isinstance(scanned, bool)
        or scanned < 0
        or not isinstance(clean, int)
        or isinstance(clean, bool)
        or clean < 0
        or not isinstance(already_revoked, int)
        or isinstance(already_revoked, bool)
        or already_revoked < 0
    ):
        return None
    return RescanState(
        completed_at=completed_at,
        database_version=database_version,
        signatures_at=signatures_at,
        clamav_version=clamav_version,
        pillow_version=pillow_version,
        policy_version=policy_version,
        redecoded=redecoded,
        scanned=scanned,
        clean=clean,
        already_revoked=already_revoked,
    )


def _write_rescan_state(images_fd: int, state: RescanState) -> None:
    payload = json.dumps(state.to_dict(), sort_keys=True).encode("utf-8")
    temp_name = f"{STATE_FILENAME}.tmp.{os.getpid()}"
    descriptor = os.open(
        temp_name,
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
        dir_fd=images_fd,
    )
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(payload)
            file.flush()
            os.fsync(file.fileno())
        os.replace(
            temp_name, STATE_FILENAME, src_dir_fd=images_fd, dst_dir_fd=images_fd
        )
        os.fsync(images_fd)
    except BaseException:
        try:
            os.unlink(temp_name, dir_fd=images_fd)
        except OSError:
            pass
        raise


def _clear_rescan_state(images_fd: int) -> None:
    try:
        os.unlink(STATE_FILENAME, dir_fd=images_fd)
    except FileNotFoundError:
        return
    os.fsync(images_fd)


def _state_is_fresh(
    state: RescanState | None,
    *,
    expected_version: str,
    expected_signatures_at: int,
    expected_clamav: str,
    expected_pillow: str,
    expected_policy: str,
    require_redecode: bool,
    max_age_hours: int,
    now: int | None = None,
) -> bool:
    if state is None:
        return False
    if (state.database_version, state.signatures_at) != (
        expected_version,
        expected_signatures_at,
    ):
        return False
    if (
        state.clamav_version,
        state.pillow_version,
        state.policy_version,
    ) != (expected_clamav, expected_pillow, expected_policy):
        return False
    if require_redecode and not state.redecoded:
        return False
    current_time = int(datetime.now(UTC).timestamp()) if now is None else now
    age = current_time - state.completed_at
    return 0 <= age <= max_age_hours * 3600


def _unlink_receipt_if_present(receipts_fd: int, key: str) -> None:
    valid_key(key)
    try:
        os.unlink(key, dir_fd=receipts_fd)
    except FileNotFoundError:
        return
    os.fsync(receipts_fd)


def _cleanup_abandoned_revoked_temps(revoked_fd: int) -> None:
    """Remove abandoned atomic tombstone staging files left by a crashed rescan."""
    cleaned = False
    for entry in sorted(os.listdir(revoked_fd)):
        if _REVOKED_TEMP_RE.fullmatch(entry) is None:
            continue
        try:
            info = os.lstat(entry, dir_fd=revoked_fd)
        except FileNotFoundError:
            continue
        if stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid():
            os.unlink(entry, dir_fd=revoked_fd)
            cleaned = True
    if cleaned:
        os.fsync(revoked_fd)


def _revoke_receipt(
    revoked_fd: int, receipts_fd: int, key: str, *, reason: str
) -> bool:
    """Record a canonical tombstone in images/revoked and remove receipts/<key>."""
    valid_key(key)
    try:
        info = os.lstat(key, dir_fd=receipts_fd)
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode):
        return False
    payload = json.dumps(
        {
            "format": 1,
            "image_key": key,
            "reason": reason,
            "revoked_at": int(datetime.now(UTC).timestamp()),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")
    temp_name = f".{key}.tmp.{os.getpid()}"
    descriptor = os.open(
        temp_name,
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
        dir_fd=revoked_fd,
    )
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(payload)
            file.flush()
            os.fchmod(file.fileno(), 0o400)
            os.fsync(file.fileno())
        os.replace(temp_name, key, src_dir_fd=revoked_fd, dst_dir_fd=revoked_fd)
        os.fsync(revoked_fd)
    except BaseException:
        try:
            os.unlink(temp_name, dir_fd=revoked_fd)
        except OSError:
            pass
        raise
    _unlink_receipt_if_present(receipts_fd, key)
    return True


def _run_rescan_once(
    pipeline: ImagePipeline,
    *,
    keys: list[str] | None,
    redecode: bool,
    quarantine_failed: bool,
    if_needed: bool,
    max_age_hours: int,
) -> RescanReport:
    try:
        with (
            _open_images_area(pipeline) as images_fd,
            _rescan_lock(images_fd),
        ):
            try:
                expected_version, expected_signatures_at = pipeline.scanner._database()
                clamav_version, pillow_version, policy_version = _runtime_versions()
            except FileRejected as exc:
                if keys is None:
                    _clear_rescan_state(images_fd)
                return RescanReport(
                    ok=False,
                    scanner_error=exc.code,
                    database_version=None,
                    signatures_at=None,
                    scanned=0,
                    clean=0,
                    already_revoked=0,
                    failed=0,
                    quarantined=0,
                    failures=(),
                )
            except (OSError, IndexError):
                if keys is None:
                    _clear_rescan_state(images_fd)
                return RescanReport(
                    ok=False,
                    scanner_error="SIGNATURES_UNAVAILABLE",
                    database_version=None,
                    signatures_at=None,
                    scanned=0,
                    clean=0,
                    already_revoked=0,
                    failed=0,
                    quarantined=0,
                    failures=(),
                )

            existing = _read_rescan_state(images_fd)
            if (
                if_needed
                and keys is None
                and existing is not None
                and _state_is_fresh(
                    existing,
                    expected_version=expected_version,
                    expected_signatures_at=expected_signatures_at,
                    expected_clamav=clamav_version,
                    expected_pillow=pillow_version,
                    expected_policy=policy_version,
                    require_redecode=redecode,
                    max_age_hours=max_age_hours,
                )
            ):
                return RescanReport(
                    ok=True,
                    scanner_error=None,
                    database_version=expected_version,
                    signatures_at=expected_signatures_at,
                    scanned=0,
                    clean=0,
                    already_revoked=existing.already_revoked,
                    failed=0,
                    quarantined=0,
                    failures=(),
                    skipped=True,
                    completed_at=existing.completed_at,
                    clamav_version=clamav_version,
                    pillow_version=pillow_version,
                    policy_version=policy_version,
                )

            effective_redecode = redecode
            if keys is None and (
                existing is None
                or existing.pillow_version != pillow_version
                or existing.policy_version != policy_version
            ):
                # Missing state (first run, restore, or cleared after failure) or
                # Pillow/policy changes require full decoded image re-verification.
                effective_redecode = True

            if keys is None:
                # Write-ahead invalidation: an interrupted/crashed mandatory pass
                # must never leave stale freshness behind.
                _clear_rescan_state(images_fd)

            with (
                pipeline._areas() as (_quarantine, verified, receipts),
                pipeline._open_revoked_area() as revoked,
            ):
                if keys is None:
                    _cleanup_abandoned_revoked_temps(revoked)
                verified_keys = sorted(os.listdir(verified)) if keys is None else keys
                revoked_only_keys = (
                    [
                        k
                        for k in sorted(os.listdir(revoked))
                        if k not in set(verified_keys)
                    ]
                    if keys is None
                    else []
                )
                scanned = 0
                clean = 0
                already_revoked = 0
                quarantined_count = 0
                failures: list[RescanFailure] = []
                for key in revoked_only_keys:
                    try:
                        valid_key(key)
                    except FileRejected as exc:
                        scanned += 1
                        failures.append(
                            RescanFailure(
                                image_key=key, reason=exc.code, quarantined=False
                            )
                        )
                        continue
                    if _revoked_in_areas(revoked, key):
                        _unlink_receipt_if_present(receipts, key)
                        already_revoked += 1
                    else:
                        scanned += 1
                        failures.append(
                            RescanFailure(
                                image_key=key,
                                reason="EVIDENCE_INVALID",
                                quarantined=False,
                            )
                        )
                for key in verified_keys:
                    try:
                        valid_key(key)
                    except FileRejected as exc:
                        scanned += 1
                        failures.append(
                            RescanFailure(
                                image_key=key, reason=exc.code, quarantined=False
                            )
                        )
                        continue
                    if _revoked_in_areas(revoked, key):
                        _unlink_receipt_if_present(receipts, key)
                        already_revoked += 1
                        continue
                    try:
                        os.lstat(key, dir_fd=revoked)
                    except FileNotFoundError:
                        pass
                    except OSError:
                        scanned += 1
                        failures.append(
                            RescanFailure(
                                image_key=key,
                                reason="STORAGE_FILE",
                                quarantined=False,
                            )
                        )
                        continue
                    else:
                        scanned += 1
                        failures.append(
                            RescanFailure(
                                image_key=key,
                                reason="EVIDENCE_INVALID",
                                quarantined=False,
                            )
                        )
                        continue
                    scanned += 1
                    try:
                        with pipeline.heavy_admission.acquire():
                            _metadata, data = pipeline._checked(verified, receipts, key)
                            descriptor = sealed_snapshot(data)
                            del data
                            try:
                                stamp = pipeline.scanner.scan(descriptor)
                                if (stamp.database_version, stamp.signatures_at) != (
                                    expected_version,
                                    expected_signatures_at,
                                ):
                                    raise FileRejected("SIGNATURES_CHANGED")
                                if effective_redecode:
                                    run_parser(
                                        descriptor, "image-check", limits=IMAGE_LIMITS
                                    )
                            finally:
                                os.close(descriptor)
                    except FileRejected as exc:
                        if exc.code in TRANSIENT_SCANNER_REASONS:
                            if keys is None:
                                _clear_rescan_state(images_fd)
                            return RescanReport(
                                ok=False,
                                scanner_error=exc.code,
                                database_version=expected_version,
                                signatures_at=expected_signatures_at,
                                scanned=scanned,
                                clean=clean,
                                already_revoked=already_revoked,
                                failed=len(failures),
                                quarantined=quarantined_count,
                                failures=tuple(failures),
                                clamav_version=clamav_version,
                                pillow_version=pillow_version,
                                policy_version=policy_version,
                            )
                        quarantined = False
                        if quarantine_failed and exc.code in QUARANTINABLE_REASONS:
                            quarantined = _revoke_receipt(
                                revoked, receipts, key, reason=exc.code
                            )
                            if quarantined:
                                quarantined_count += 1
                        failures.append(
                            RescanFailure(
                                image_key=key,
                                reason=exc.code,
                                quarantined=quarantined,
                            )
                        )
                    except OSError:
                        failures.append(
                            RescanFailure(
                                image_key=key,
                                reason="STORAGE_FILE",
                                quarantined=False,
                            )
                        )
                    else:
                        clean += 1
                if keys is None and failures:
                    _clear_rescan_state(images_fd)

            completed_at: int | None = None
            if len(failures) == 0 and keys is None:
                try:
                    end_generation = pipeline.scanner._database()
                    end_runtime = _runtime_versions()
                except FileRejected as exc:
                    _clear_rescan_state(images_fd)
                    return RescanReport(
                        ok=False,
                        scanner_error=exc.code,
                        database_version=expected_version,
                        signatures_at=expected_signatures_at,
                        scanned=scanned,
                        clean=clean,
                        already_revoked=already_revoked,
                        failed=0,
                        quarantined=quarantined_count,
                        failures=(),
                        clamav_version=clamav_version,
                        pillow_version=pillow_version,
                        policy_version=policy_version,
                    )
                except (OSError, IndexError):
                    _clear_rescan_state(images_fd)
                    return RescanReport(
                        ok=False,
                        scanner_error="SIGNATURES_UNAVAILABLE",
                        database_version=expected_version,
                        signatures_at=expected_signatures_at,
                        scanned=scanned,
                        clean=clean,
                        already_revoked=already_revoked,
                        failed=0,
                        quarantined=quarantined_count,
                        failures=(),
                        clamav_version=clamav_version,
                        pillow_version=pillow_version,
                        policy_version=policy_version,
                    )
                if end_generation != (
                    expected_version,
                    expected_signatures_at,
                ) or end_runtime != (clamav_version, pillow_version, policy_version):
                    _clear_rescan_state(images_fd)
                    return RescanReport(
                        ok=False,
                        scanner_error="SIGNATURES_CHANGED",
                        database_version=expected_version,
                        signatures_at=expected_signatures_at,
                        scanned=scanned,
                        clean=clean,
                        already_revoked=already_revoked,
                        failed=0,
                        quarantined=quarantined_count,
                        failures=(),
                        clamav_version=clamav_version,
                        pillow_version=pillow_version,
                        policy_version=policy_version,
                    )
                completed_at = int(datetime.now(UTC).timestamp())
                state = RescanState(
                    completed_at=completed_at,
                    database_version=expected_version,
                    signatures_at=expected_signatures_at,
                    clamav_version=clamav_version,
                    pillow_version=pillow_version,
                    policy_version=policy_version,
                    redecoded=effective_redecode,
                    scanned=scanned,
                    clean=clean,
                    already_revoked=already_revoked,
                )
                _write_rescan_state(images_fd, state)
    except FileRejected as exc:
        return RescanReport(
            ok=False,
            scanner_error=exc.code,
            database_version=None,
            signatures_at=None,
            scanned=0,
            clean=0,
            already_revoked=0,
            failed=0,
            quarantined=0,
            failures=(),
        )
    except OSError:
        return RescanReport(
            ok=False,
            scanner_error="STORAGE_FAILURE",
            database_version=None,
            signatures_at=None,
            scanned=0,
            clean=0,
            already_revoked=0,
            failed=0,
            quarantined=0,
            failures=(),
        )

    return RescanReport(
        ok=len(failures) == 0,
        scanner_error=None,
        database_version=expected_version,
        signatures_at=expected_signatures_at,
        scanned=scanned,
        clean=clean,
        already_revoked=already_revoked,
        failed=len(failures),
        quarantined=quarantined_count,
        failures=tuple(failures),
        completed_at=completed_at,
        clamav_version=clamav_version,
        pillow_version=pillow_version,
        policy_version=policy_version,
    )


def rescan_verified_images(
    pipeline: ImagePipeline,
    *,
    keys: Iterable[str] | None = None,
    redecode: bool = False,
    quarantine_failed: bool = False,
    if_needed: bool = False,
    max_age_hours: int = DEFAULT_MAX_AGE_HOURS,
    retries: int = 0,
) -> RescanReport:
    """Re-verify stored catalog images with generation consistency and retries."""
    if not 1 <= max_age_hours <= 72:
        raise ValueError("max_age_hours must be between 1 and 72")
    if not 0 <= retries <= 3:
        raise ValueError("retries must be between 0 and 3")
    key_list = None if keys is None else list(keys)
    report = _run_rescan_once(
        pipeline,
        keys=key_list,
        redecode=redecode,
        quarantine_failed=quarantine_failed,
        if_needed=if_needed,
        max_age_hours=max_age_hours,
    )
    for _ in range(retries):
        if report.scanner_error not in {"SIGNATURES_CHANGED", "PIPELINE_BUSY"}:
            break
        report = _run_rescan_once(
            pipeline,
            keys=key_list,
            redecode=redecode,
            quarantine_failed=quarantine_failed,
            if_needed=if_needed,
            max_age_hours=max_age_hours,
        )
    return report


def check_rescan_freshness(
    pipeline: ImagePipeline,
    *,
    require_redecode: bool = False,
    max_age_hours: int = DEFAULT_MAX_AGE_HOURS,
    now: int | None = None,
) -> dict[str, object]:
    """Read-only check that a completed rescan covers active CVD within window."""
    if not 1 <= max_age_hours <= 72:
        raise ValueError("max_age_hours must be between 1 and 72")
    try:
        version, signatures_at = pipeline.scanner._database()
        clamav_version, pillow_version, policy_version = _runtime_versions()
    except FileRejected as exc:
        return {
            "ok": False,
            "reason": exc.code,
            "database_version": None,
            "signatures_at": None,
            "completed_at": None,
        }
    except (OSError, IndexError):
        return {
            "ok": False,
            "reason": "SIGNATURES_UNAVAILABLE",
            "database_version": None,
            "signatures_at": None,
            "completed_at": None,
        }
    try:
        with _open_images_area(pipeline) as images_fd:
            state = _read_rescan_state(images_fd)
    except FileRejected as exc:
        return {
            "ok": False,
            "reason": exc.code,
            "database_version": version,
            "signatures_at": signatures_at,
            "completed_at": None,
        }
    if _state_is_fresh(
        state,
        expected_version=version,
        expected_signatures_at=signatures_at,
        expected_clamav=clamav_version,
        expected_pillow=pillow_version,
        expected_policy=policy_version,
        require_redecode=require_redecode,
        max_age_hours=max_age_hours,
        now=now,
    ):
        assert state is not None
        return {
            "ok": True,
            "reason": None,
            "database_version": version,
            "signatures_at": signatures_at,
            "clamav_version": clamav_version,
            "pillow_version": pillow_version,
            "policy_version": policy_version,
            "completed_at": state.completed_at,
            "redecoded": state.redecoded,
            "clean": state.clean,
            "already_revoked": state.already_revoked,
        }
    if state is None:
        reason = "RESCAN_REQUIRED"
    elif (state.database_version, state.signatures_at) != (version, signatures_at):
        reason = "SIGNATURES_CHANGED"
    elif state.clamav_version != clamav_version:
        reason = "ENGINE_CHANGED"
    elif (state.pillow_version, state.policy_version) != (
        pillow_version,
        policy_version,
    ):
        reason = "POLICY_CHANGED"
    elif require_redecode and not state.redecoded:
        reason = "REDECODE_REQUIRED"
    else:
        reason = "RESCAN_OVERDUE"
    return {
        "ok": False,
        "reason": reason,
        "database_version": version,
        "signatures_at": signatures_at,
        "clamav_version": clamav_version,
        "pillow_version": pillow_version,
        "policy_version": policy_version,
        "completed_at": None if state is None else state.completed_at,
    }


def main(argv: list[str] | None = None) -> int:
    parser = SafeParser(
        description="Re-verify stored catalog images with current ClamAV CVD/decoder"
    )
    parser.add_argument(
        "--redecode",
        action="store_true",
        help="Also run full isolated Pillow decoding on every stored image",
    )
    parser.add_argument(
        "--quarantine-failed",
        action="store_true",
        help="Revoke receipts of infected or corrupted images (closing GET with 404)",
    )
    parser.add_argument(
        "--if-needed",
        action="store_true",
        help="Skip full scan when active CVD was already verified in window",
    )
    parser.add_argument(
        "--check-freshness",
        action="store_true",
        help="Check whether a full rescan covers active CVD within --max-age-hours",
    )
    parser.add_argument(
        "--max-age-hours",
        type=int,
        default=DEFAULT_MAX_AGE_HOURS,
        help="Proposed maximum hours between full rescans (1..72, default 24)",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=0,
        help="Automatic retries on mid-run CVD change or admission busy (0..3)",
    )
    parser.add_argument(
        "--key",
        action="append",
        dest="keys",
        default=None,
        help="Optional verified image key to scan; defaults to all verified images",
    )
    args = parser.parse_args(argv)
    if not 1 <= args.max_age_hours <= 72 or not 0 <= args.retries <= 3:
        print(json.dumps({"ok": False, "scanner_error": "INVALID_ARGUMENTS"}))
        return 2
    if args.check_freshness and (args.keys is not None or args.quarantine_failed):
        print(json.dumps({"ok": False, "scanner_error": "INVALID_ARGUMENTS"}))
        return 2
    try:
        pipeline = ImagePipeline.from_environment()
    except FileRejected as exc:
        error_report = RescanReport(
            ok=False,
            scanner_error=exc.code,
            database_version=None,
            signatures_at=None,
            scanned=0,
            clean=0,
            already_revoked=0,
            failed=0,
            quarantined=0,
            failures=(),
        )
        print(json.dumps(error_report.to_dict(), sort_keys=True))
        return 2
    if args.check_freshness:
        freshness = check_rescan_freshness(
            pipeline,
            require_redecode=bool(args.redecode),
            max_age_hours=args.max_age_hours,
        )
        print(json.dumps(freshness, sort_keys=True))
        return 0 if freshness["ok"] else 2
    report = rescan_verified_images(
        pipeline,
        keys=args.keys,
        redecode=bool(args.redecode),
        quarantine_failed=bool(args.quarantine_failed),
        if_needed=bool(args.if_needed),
        max_age_hours=args.max_age_hours,
        retries=args.retries,
    )
    print(json.dumps(report.to_dict(), sort_keys=True))
    if report.scanner_error is not None:
        return 2
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
