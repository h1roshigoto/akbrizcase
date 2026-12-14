"""Event-driven ClamAV and decoder re-verification for verified catalog images."""

import json
import os
import sys
from collections.abc import Iterable
from dataclasses import dataclass

from app.core.cli import SafeParser
from app.modules.catalog.images.pipeline import IMAGE_LIMITS, ImagePipeline, valid_key
from app.modules.kb.files.process import FileRejected
from app.modules.kb.files.sandbox import run_parser, sealed_snapshot

QUARANTINABLE_REASONS: frozenset[str] = frozenset(
    {
        "SCANNER_INFECTED",
        "FILE_CHANGED",
        "EVIDENCE_INVALID",
        "IMAGE_FORMAT",
        "IMAGE_KEY",
        "IMAGE_OUTPUT",
        "PARSER_REJECTED",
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
    }
)


@dataclass(frozen=True)
class RescanFailure:
    image_key: str
    reason: str
    quarantined: bool


@dataclass(frozen=True)
class RescanReport:
    ok: bool
    scanner_error: str | None
    database_version: str | None
    signatures_at: int | None
    scanned: int
    clean: int
    failed: int
    quarantined: int
    failures: tuple[RescanFailure, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "scanner_error": self.scanner_error,
            "database_version": self.database_version,
            "signatures_at": self.signatures_at,
            "scanned": self.scanned,
            "clean": self.clean,
            "failed": self.failed,
            "quarantined": self.quarantined,
            "failures": [
                {
                    "image_key": item.image_key,
                    "reason": item.reason,
                    "quarantined": item.quarantined,
                }
                for item in self.failures
            ],
        }


def _revoke_receipt(quarantine_fd: int, receipts_fd: int, key: str) -> bool:
    """Revoke read access by moving the receipt out while keeping verified bytes."""
    valid_key(key)
    try:
        os.replace(
            key,
            f"{key}.revoked",
            src_dir_fd=receipts_fd,
            dst_dir_fd=quarantine_fd,
        )
    except FileNotFoundError:
        return False
    os.fsync(receipts_fd)
    os.fsync(quarantine_fd)
    return True


def rescan_verified_images(
    pipeline: ImagePipeline,
    *,
    keys: Iterable[str] | None = None,
    redecode: bool = False,
    quarantine_failed: bool = False,
) -> RescanReport:
    """Re-verify stored catalog images after AV, engine, decoder, or restore events."""
    try:
        version, signatures_at = pipeline.scanner._database()
    except FileRejected as exc:
        return RescanReport(
            ok=False,
            scanner_error=exc.code,
            database_version=None,
            signatures_at=None,
            scanned=0,
            clean=0,
            failed=0,
            quarantined=0,
            failures=(),
        )
    except OSError:
        return RescanReport(
            ok=False,
            scanner_error="SIGNATURES_UNAVAILABLE",
            database_version=None,
            signatures_at=None,
            scanned=0,
            clean=0,
            failed=0,
            quarantined=0,
            failures=(),
        )

    try:
        with pipeline._areas() as (quarantine, verified, receipts):
            target_keys = sorted(os.listdir(verified)) if keys is None else list(keys)
            scanned = 0
            clean = 0
            quarantined_count = 0
            failures: list[RescanFailure] = []
            for key in target_keys:
                scanned += 1
                try:
                    valid_key(key)
                except FileRejected as exc:
                    failures.append(
                        RescanFailure(image_key=key, reason=exc.code, quarantined=False)
                    )
                    continue
                try:
                    _metadata, data = pipeline._checked(verified, receipts, key)
                    descriptor = sealed_snapshot(data)
                    del data
                    try:
                        stamp = pipeline.scanner.scan(descriptor)
                        version = stamp.database_version
                        signatures_at = stamp.signatures_at
                        if redecode:
                            run_parser(descriptor, "image-check", limits=IMAGE_LIMITS)
                    finally:
                        os.close(descriptor)
                except FileRejected as exc:
                    if exc.code in TRANSIENT_SCANNER_REASONS:
                        return RescanReport(
                            ok=False,
                            scanner_error=exc.code,
                            database_version=version,
                            signatures_at=signatures_at,
                            scanned=scanned,
                            clean=clean,
                            failed=len(failures),
                            quarantined=quarantined_count,
                            failures=tuple(failures),
                        )
                    quarantined = False
                    if quarantine_failed and exc.code in QUARANTINABLE_REASONS:
                        quarantined = _revoke_receipt(quarantine, receipts, key)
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
    except FileRejected as exc:
        return RescanReport(
            ok=False,
            scanner_error=exc.code,
            database_version=version,
            signatures_at=signatures_at,
            scanned=0,
            clean=0,
            failed=0,
            quarantined=0,
            failures=(),
        )
    except OSError:
        return RescanReport(
            ok=False,
            scanner_error="STORAGE_FAILURE",
            database_version=version,
            signatures_at=signatures_at,
            scanned=0,
            clean=0,
            failed=0,
            quarantined=0,
            failures=(),
        )

    return RescanReport(
        ok=len(failures) == 0,
        scanner_error=None,
        database_version=version,
        signatures_at=signatures_at,
        scanned=scanned,
        clean=clean,
        failed=len(failures),
        quarantined=quarantined_count,
        failures=tuple(failures),
    )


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
        "--key",
        action="append",
        dest="keys",
        default=None,
        help="Optional verified image key to scan; defaults to all verified images",
    )
    args = parser.parse_args(argv)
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
            failed=0,
            quarantined=0,
            failures=(),
        )
        print(json.dumps(error_report.to_dict(), sort_keys=True))
        return 2
    report = rescan_verified_images(
        pipeline,
        keys=args.keys,
        redecode=bool(args.redecode),
        quarantine_failed=bool(args.quarantine_failed),
    )
    print(json.dumps(report.to_dict(), sort_keys=True))
    if report.scanner_error is not None:
        return 2
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
