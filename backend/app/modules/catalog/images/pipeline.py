"""Bounded quarantine, upload double AV/re-encoding, and verified read storage."""

import hashlib
import json
import os
import re
import secrets
import stat
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import BinaryIO

from app.core.release import require_files
from app.modules.kb.files import storage
from app.modules.kb.files.admission import FileAdmission
from app.modules.kb.files.process import FileRejected, Limits
from app.modules.kb.files.sandbox import run_parser, sealed_snapshot
from app.modules.kb.files.scanner import ClamAV, ScanStamp

MAX_BYTES = 5 * 1024**2
IMAGE_LIMITS = Limits(cpu=3, memory=384 * 1024**2, seconds=5, output=MAX_BYTES)
KEY = re.compile(r"[a-f0-9]{64}\.(jpg|png)\Z")
MIMES = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png"}


def valid_key(key: str) -> None:
    if not KEY.fullmatch(key):
        raise FileRejected("IMAGE_KEY")


def signature(data: bytes) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    raise FileRejected("IMAGE_FORMAT")


def create(directory: int, key: str, data: bytes) -> None:
    valid_key(key)
    descriptor = os.open(
        key,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
        dir_fd=directory,
    )
    with os.fdopen(descriptor, "wb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
        os.fchmod(file.fileno(), 0o400)
    os.fsync(directory)


def read(directory: int, key: str, maximum: int = MAX_BYTES) -> bytes:
    valid_key(key)
    descriptor = os.open(
        key,
        os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC,
        dir_fd=directory,
    )
    with os.fdopen(descriptor, "rb") as file:
        metadata = os.fstat(file.fileno())
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != os.geteuid()
            or metadata.st_nlink != 1
            or stat.S_IMODE(metadata.st_mode) != 0o400
            or not 0 < metadata.st_size <= maximum
        ):
            raise FileRejected("STORAGE_FILE")
        # Size the buffer to the checked file. One extra byte detects growth
        # after fstat without reserving the full image limit on every read.
        data = file.read(metadata.st_size + 1)
        if len(data) != metadata.st_size:
            raise FileRejected("FILE_CHANGED")
        return data


@dataclass(frozen=True, repr=False)
class VerifiedImage:
    image_key: str
    mime: str
    size_bytes: int
    checksum_sha256: str
    original_scan: ScanStamp
    output_scan: ScanStamp


def _valid_stamp(raw: object) -> ScanStamp:
    if not isinstance(raw, dict) or set(raw) != {
        "checked_at",
        "database_version",
        "signatures_at",
    }:
        raise FileRejected("EVIDENCE_INVALID")
    checked_at = raw["checked_at"]
    database_version = raw["database_version"]
    signatures_at = raw["signatures_at"]
    if (
        not isinstance(checked_at, int)
        or isinstance(checked_at, bool)
        or checked_at <= 0
        or not isinstance(signatures_at, int)
        or isinstance(signatures_at, bool)
        or signatures_at <= 0
        or not isinstance(database_version, str)
        or not database_version.strip()
    ):
        raise FileRejected("EVIDENCE_INVALID")
    return ScanStamp(
        checked_at=checked_at,
        database_version=database_version,
        signatures_at=signatures_at,
    )


def _revoked_in_areas(revoked_fd: int, key: str) -> bool:
    """Confirm a canonical tombstone exists in images/revoked (authoritative)."""
    valid_key(key)
    try:
        descriptor = os.open(
            key,
            os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC,
            dir_fd=revoked_fd,
        )
    except OSError:
        return False
    try:
        with os.fdopen(descriptor, "rb") as file:
            metadata = os.fstat(file.fileno())
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_uid != os.geteuid()
                or metadata.st_nlink != 1
                or stat.S_IMODE(metadata.st_mode) != 0o400
                or not 0 < metadata.st_size <= 4096
            ):
                return False
            raw = file.read(4097)
            if len(raw) != metadata.st_size:
                return False
        parsed = json.loads(raw.decode("ascii"))
    except (OSError, UnicodeError, ValueError):
        return False
    if not isinstance(parsed, dict) or set(parsed) != {
        "format",
        "image_key",
        "reason",
        "revoked_at",
    }:
        return False
    revoked_at = parsed["revoked_at"]
    reason = parsed["reason"]
    return (
        type(parsed["format"]) is int
        and parsed["format"] == 1
        and parsed["image_key"] == key
        and isinstance(reason, str)
        and bool(reason.strip())
        and type(revoked_at) is int
        and revoked_at > 0
    )


def _reject_if_revoked_entry(revoked_fd: int, key: str) -> None:
    """Reject read/metadata whenever a revoked entry exists, even if receipt lingers."""
    valid_key(key)
    try:
        os.lstat(key, dir_fd=revoked_fd)
    except FileNotFoundError:
        return
    except OSError:
        raise FileRejected("STORAGE_FAILURE") from None
    if _revoked_in_areas(revoked_fd, key):
        raise FileRejected("IMAGE_REVOKED")
    raise FileRejected("EVIDENCE_INVALID")


class ImagePipeline:
    def __init__(
        self,
        root: Path,
        *,
        _scanner: ClamAV | None = None,
        _admission: FileAdmission | None = None,
        _heavy_admission: FileAdmission | None = None,
    ) -> None:
        self.root = root
        self.scanner = _scanner if _scanner is not None else ClamAV()
        # Verified reads typically release a slot in milliseconds. Retry promptly
        # during bursts, backing off to the usual cadence under sustained load.
        self.admission = (
            _admission
            if _admission is not None
            else FileAdmission(root, initial_poll_interval=0.002)
        )
        self.heavy_admission = (
            _heavy_admission
            if _heavy_admission is not None
            else FileAdmission(root, max_concurrent=2, lock_area="heavy_locks")
        )

    @classmethod
    def from_environment(cls) -> "ImagePipeline":
        try:
            require_files()
        except ValueError:
            raise FileRejected("STORAGE_FAILURE") from None
        return cls(Path(os.environ.get("APP_FILES_DIR", "/var/lib/akbrizcase/files")))

    @contextmanager
    def _areas(self) -> Iterator[tuple[int, int, int]]:
        descriptors: list[int] = []
        try:
            descriptors.append(storage.open_root(self.root))
            descriptors.append(storage.open_area(descriptors[-1], "images"))
            root = descriptors[-1]
            for name in ("quarantine", "verified", "receipts"):
                descriptors.append(storage.open_area(root, name))
            yield descriptors[-3], descriptors[-2], descriptors[-1]
        except OSError:
            raise FileRejected("STORAGE_FAILURE") from None
        finally:
            for descriptor in reversed(descriptors):
                os.close(descriptor)

    @contextmanager
    def _open_revoked_area(self) -> Iterator[int]:
        descriptors: list[int] = []
        try:
            descriptors.append(storage.open_root(self.root))
            descriptors.append(storage.open_area(descriptors[-1], "images"))
            descriptors.append(storage.open_area(descriptors[-1], "revoked"))
            yield descriptors[-1]
        except OSError:
            raise FileRejected("STORAGE_FAILURE") from None
        finally:
            for descriptor in reversed(descriptors):
                os.close(descriptor)

    def accept(
        self,
        stream: BinaryIO,
        *,
        filename: str,
        mime: str,
        declared_size: int | None = None,
    ) -> VerifiedImage:
        extension = filename.rsplit(".", 1)[-1].lower()
        if (
            "/" in filename
            or "\\" in filename
            or "\x00" in filename
            or extension not in MIMES
            or MIMES[extension] != mime
        ):
            raise FileRejected("IMAGE_FORMAT")
        if declared_size is not None and not 0 < declared_size <= MAX_BYTES:
            raise FileRejected("FILE_SIZE")
        key = secrets.token_hex(32) + (".jpg" if mime == "image/jpeg" else ".png")
        with self._areas() as (quarantine, verified, receipts):
            # A bounded stream is written to a new private quarantine object.
            fd = os.open(
                key,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=quarantine,
            )
            size = 0
            with os.fdopen(fd, "wb") as file:
                while True:
                    try:
                        chunk = stream.read(min(65536, MAX_BYTES + 1 - size))
                    except Exception:
                        raise FileRejected("STREAM_FAILURE") from None
                    if not isinstance(chunk, bytes):
                        raise FileRejected("STREAM_FAILURE")
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise FileRejected("FILE_SIZE")
                    file.write(chunk)
                if not size or (declared_size is not None and size != declared_size):
                    raise FileRejected("FILE_SIZE")
                file.flush()
                os.fsync(file.fileno())
                os.fchmod(file.fileno(), 0o400)
            data = read(quarantine, key)
            if signature(data) != mime:
                raise FileRejected("IMAGE_FORMAT")
            with self.heavy_admission.acquire():
                original = sealed_snapshot(data)
                try:
                    original_scan = self.scanner.scan(original)
                    result = run_parser(original, "image", limits=IMAGE_LIMITS)
                finally:
                    os.close(original)
                if not 0 < len(result) <= MAX_BYTES or signature(result) != mime:
                    raise FileRejected("IMAGE_OUTPUT")
                output = sealed_snapshot(result)
                try:
                    output_scan = self.scanner.scan(output)
                    run_parser(output, "image-check", limits=IMAGE_LIMITS)
                finally:
                    os.close(output)
            accepted = VerifiedImage(
                key,
                mime,
                len(result),
                hashlib.sha256(result).hexdigest(),
                original_scan,
                output_scan,
            )
            create(verified, key, result)
            create(receipts, key, json.dumps(asdict(accepted)).encode("ascii"))
            # Reopen using the same strict file metadata/checksum boundary.
            self._checked(verified, receipts, key)
            return accepted

    @staticmethod
    def _checked(verified: int, receipts: int, key: str) -> tuple[VerifiedImage, bytes]:
        try:
            evidence = json.loads(read(receipts, key, 4096))
            data = read(verified, key)
            mime = "image/jpeg" if key.endswith(".jpg") else "image/png"
            if (
                evidence["image_key"] != key
                or evidence["mime"] != mime
                or evidence["size_bytes"] != len(data)
                or evidence["checksum_sha256"] != hashlib.sha256(data).hexdigest()
                or signature(data) != mime
            ):
                raise FileRejected("FILE_CHANGED")
            return VerifiedImage(
                key,
                mime,
                len(data),
                evidence["checksum_sha256"],
                _valid_stamp(evidence["original_scan"]),
                _valid_stamp(evidence["output_scan"]),
            ), data
        except FileRejected:
            raise
        except (ValueError, KeyError, TypeError):
            raise FileRejected("EVIDENCE_INVALID") from None

    def metadata(self, key: str) -> VerifiedImage:
        valid_key(key)
        with (
            self._areas() as (_, verified, receipts),
            self._open_revoked_area() as revoked,
        ):
            _reject_if_revoked_entry(revoked, key)
            return self._checked(verified, receipts, key)[0]

    def is_revoked(self, key: str) -> bool:
        try:
            valid_key(key)
            with self._open_revoked_area() as revoked:
                return _revoked_in_areas(revoked, key)
        except (FileRejected, OSError):
            return False

    @contextmanager
    def prepare(self, key: str) -> Iterator[tuple[VerifiedImage, int]]:
        """Verified-storage read snapshot with strict metadata/receipt/SHA-256 checks.

        Upload (accept()) owns double AV scanning and isolated Pillow re-encoding.
        Complete storage reads before acquiring any catalog/staff row locks.
        Exit this context inside the binding UoW, before its commit.
        """
        valid_key(key)
        with ExitStack() as prepared:
            # Queued calls must not retain a full image or sealed snapshot.
            with self.admission.acquire():
                _, verified, receipts = prepared.enter_context(self._areas())
                revoked = prepared.enter_context(self._open_revoked_area())
                _reject_if_revoked_entry(revoked, key)
                metadata, data = self._checked(verified, receipts, key)
                descriptor = sealed_snapshot(data)
                prepared.callback(os.close, descriptor)
                del data
            yield metadata, descriptor
            _reject_if_revoked_entry(revoked, key)
            if self._checked(verified, receipts, key)[0] != metadata:
                raise FileRejected("FILE_CHANGED")
