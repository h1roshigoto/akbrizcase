"""Synthetic images, real sealed descriptors, Pillow sandbox and local ClamAV."""

import hashlib
import io
import json
import os
import secrets
import struct
import zlib
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import PIL
import pytest
from PIL import Image, PngImagePlugin
from pytest import MonkeyPatch
from test_files_acceptance import INFECTED, SyntheticClamAV

from app.modules.catalog.images import pipeline as image_module
from app.modules.catalog.images import rescan as rescan_module
from app.modules.catalog.images.pipeline import IMAGE_LIMITS, MAX_BYTES, ImagePipeline
from app.modules.catalog.images.rescan import (
    check_rescan_freshness,
    rescan_verified_images,
)
from app.modules.kb.files import admission as admission_module
from app.modules.kb.files.admission import FileAdmission
from app.modules.kb.files.process import FileRejected
from app.modules.kb.files.sandbox import run_parser, sealed_snapshot
from app.modules.kb.files.scanner import ClamAV, ScanStamp

pytestmark = pytest.mark.file_acceptance


def picture(fmt: str = "PNG", *, color: str = "red", metadata: bool = False) -> bytes:
    buffer = io.BytesIO()
    image = Image.new("RGB", (32, 16), color)
    if metadata and fmt == "JPEG":
        exif = Image.Exif()
        exif[274] = 6
        exif[34853] = {1: "N", 2: (1, 2, 3)}
        exif[270] = "SYNTHETIC SECRET EXIF"
        image.save(
            buffer,
            format=fmt,
            exif=exif,
            comment=b"SYNTHETIC COMMENT",
            icc_profile=b"SYNTHETIC ICC",
            xmp=b"SYNTHETIC XMP",
        )
    elif metadata:
        info = PngImagePlugin.PngInfo()
        info.add_text("secret", "SYNTHETIC SECRET PNG")
        info.add_itxt("XML:com.adobe.xmp", "SYNTHETIC XMP")
        image.save(buffer, format=fmt, pnginfo=info)
    else:
        image.save(buffer, format=fmt)
    return buffer.getvalue()


@pytest.fixture
def images(tmp_path: Path) -> ImagePipeline:
    database = tmp_path / "signatures"
    database.mkdir()
    (database / "test.ndb").write_text(f"MVP025.Safe.Test:0:*:{INFECTED.hex()}\n")
    root = tmp_path / "files"
    root.mkdir(mode=0o700)
    return ImagePipeline(root, _scanner=SyntheticClamAV(database))


@pytest.mark.parametrize("final_size", [3, 4, 5])
def test_read_bounds_buffer_and_detects_size_change_after_stat(
    tmp_path: Path, monkeypatch: MonkeyPatch, final_size: int
) -> None:
    key = "a" * 64 + ".png"
    path = tmp_path / key
    with path.open("wb", buffering=0) as writer:
        writer.write(b"data")
        path.chmod(0o400)

        class Reader(io.BufferedReader):
            def read(self, size: int | None = -1, /) -> bytes:
                assert size == 5  # Original four bytes plus the growth probe.
                writer.truncate(final_size)
                return super().read(size)

        monkeypatch.setattr(os, "fdopen", lambda fd, mode: Reader(io.FileIO(fd, mode)))
        directory = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            if final_size == 4:
                assert image_module.read(directory, key) == b"data"
            else:
                with pytest.raises(FileRejected, match="FILE_CHANGED"):
                    image_module.read(directory, key)
        finally:
            os.close(directory)


@pytest.mark.parametrize("fmt,mime", [("JPEG", "image/jpeg"), ("PNG", "image/png")])
def test_double_scan_metadata_and_full_decode(
    images: ImagePipeline, fmt: str, mime: str, monkeypatch: MonkeyPatch
) -> None:
    data = picture(fmt, metadata=True)
    observed: list[bytes] = []
    scan = images.scanner.scan

    def capture(descriptor: int):  # type: ignore[no-untyped-def]
        os.lseek(descriptor, 0, os.SEEK_SET)
        observed.append(os.read(descriptor, MAX_BYTES + 1))
        with pytest.raises(OSError):
            os.write(descriptor, b"changed")
        return scan(descriptor)

    monkeypatch.setattr(images.scanner, "scan", capture)
    accepted = images.accept(
        io.BytesIO(data), filename="client." + fmt.lower(), mime=mime
    )
    output = (images.root / "images/verified" / accepted.image_key).read_bytes()
    assert observed == [data, output]
    assert accepted.checksum_sha256 == hashlib.sha256(output).hexdigest()
    assert accepted.image_key.endswith(".jpg" if fmt == "JPEG" else ".png")
    assert accepted.original_scan.database_version == "synthetic-only"
    assert accepted.output_scan.database_version == "synthetic-only"
    assert b"SYNTHETIC" not in output
    with Image.open(io.BytesIO(output)) as result:
        result.load()
        assert not result.getexif()
        assert result.size == ((16, 32) if fmt == "JPEG" else (32, 16))
        assert set(result.info) <= {"jfif", "jfif_version", "jfif_unit", "jfif_density"}
        pixel = result.convert("RGB").getpixel((0, 0))
        assert isinstance(pixel, tuple) and pixel[0] > 240 and pixel[1] < 10
    with images.prepare(accepted.image_key) as (metadata, descriptor):
        assert metadata == accepted
        run_parser(descriptor, "image-check", limits=IMAGE_LIMITS)
    with pytest.raises(OSError):
        os.fstat(descriptor)


def test_only_verified_reads_retry_early(
    images: ImagePipeline, monkeypatch: MonkeyPatch
) -> None:
    accepted = images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")
    delays: list[float] = []
    with ExitStack() as occupied:

        def release_slot(delay: float) -> None:
            delays.append(delay)
            occupied.close()

        clock = SimpleNamespace(monotonic=lambda: sum(delays), sleep=release_slot)
        monkeypatch.setattr(admission_module, "time", clock)
        with images.admission.acquire():
            occupied.enter_context(images.admission.acquire())
            with images.prepare(accepted.image_key) as (metadata, descriptor):
                assert metadata == accepted
                assert os.fstat(descriptor).st_size == accepted.size_bytes
        assert delays == [0.002]
        with images.heavy_admission.acquire():
            occupied.enter_context(images.heavy_admission.acquire())
            with images.heavy_admission.acquire():
                assert delays == [0.002, 0.025]


def test_busy_prepare_does_not_load_image(
    images: ImagePipeline, monkeypatch: MonkeyPatch
) -> None:
    accepted = images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")
    admission = FileAdmission(images.root, max_concurrent=1, wait_timeout=0.05)
    monkeypatch.setattr(images, "admission", admission)

    def unexpected_read(verified: int, receipts: int, key: str) -> None:
        pytest.fail("Image data was loaded before admission")

    with admission.acquire(), monkeypatch.context() as blocked:
        blocked.setattr(images, "_checked", unexpected_read)
        with pytest.raises(FileRejected, match="PIPELINE_BUSY"):
            with images.prepare(accepted.image_key):
                pytest.fail("Unexpected admission to a full queue")

    with images.prepare(accepted.image_key) as (metadata, descriptor):
        assert metadata == accepted
        assert os.fstat(descriptor).st_size == metadata.size_bytes


@pytest.mark.parametrize("mode", ["RGBA", "P", "L", "LA", "RGB"])
def test_png_modes_and_transparency(images: ImagePipeline, mode: str) -> None:
    image = Image.new("RGBA", (12, 10), (255, 0, 0, 0)).convert(mode)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    accepted = images.accept(
        io.BytesIO(buffer.getvalue()), filename="a.png", mime="image/png"
    )
    output = (images.root / "images/verified" / accepted.image_key).read_bytes()
    with Image.open(io.BytesIO(output)) as result:
        result.load()
        assert result.mode == "RGBA"
        if mode in {"RGBA", "LA", "P"}:
            pixel = result.getpixel((0, 0))
            assert isinstance(pixel, tuple) and pixel[3] == 0


@pytest.mark.parametrize("fmt", ["GIF", "WEBP", "TIFF", "BMP", "PDF"])
def test_other_formats_rejected(images: ImagePipeline, fmt: str) -> None:
    data = picture(fmt)
    for filename, mime in [
        ("a." + fmt.lower(), "image/" + fmt.lower()),
        ("a.png", "image/png"),
    ]:
        with pytest.raises(FileRejected):
            images.accept(io.BytesIO(data), filename=filename, mime=mime)


@pytest.mark.parametrize(
    "data,filename,mime",
    [
        (b"<svg/>", "a.svg", "image/svg+xml"),
        (b"MZ executable", "a.jpg", "image/jpeg"),
        (b"PK\x03\x04archive", "a.png", "image/png"),
        (picture(), "a.jpg", "image/png"),
        (picture(), "a.png", "image/jpeg"),
        (picture(), "a.jpg", "image/jpeg"),
        (picture(), "../a.png", "image/png"),
        (picture(), "https://example.invalid/a.png", "image/png"),
        (picture(), "a.png", "IMAGE/PNG"),
        (b"", "a.png", "image/png"),
        (b"x" * (MAX_BYTES + 1), "a.png", "image/png"),
    ],
)
def test_untrusted_format_size_and_name(
    images: ImagePipeline, data: bytes, filename: str, mime: str
) -> None:
    with pytest.raises(FileRejected):
        images.accept(io.BytesIO(data), filename=filename, mime=mime)
    assert not list((images.root / "images/verified").glob("*"))


@pytest.mark.parametrize("fmt", ["PNG", "JPEG"])
def test_truncated_and_corrupt(images: ImagePipeline, fmt: str) -> None:
    data = picture(fmt)
    for broken in (
        data[: len(data) // 2],
        data[:-12],
        data[:30] + b"broken" + data[38:],
    ):
        with pytest.raises(FileRejected):
            images.accept(
                io.BytesIO(broken),
                filename="a." + fmt.lower(),
                mime="image/" + ("jpeg" if fmt == "JPEG" else "png"),
            )


def png_dimensions(width: int, height: int) -> bytes:
    data = bytearray(picture())
    data[16:24] = struct.pack(">II", width, height)
    data[29:33] = struct.pack(">I", zlib.crc32(data[12:29]))
    return bytes(data)


@pytest.mark.parametrize(
    "width,height", [(4097, 1), (1, 4097), (4001, 4000), (100000, 100000)]
)
def test_dimensions_bomb_before_allocation(
    images: ImagePipeline, width: int, height: int
) -> None:
    with pytest.raises(FileRejected):
        images.accept(
            io.BytesIO(png_dimensions(width, height)),
            filename="a.png",
            mime="image/png",
        )


@pytest.mark.parametrize("frames", [1, 2])
def test_animated_png(images: ImagePipeline, frames: int) -> None:
    buffer = io.BytesIO()
    Image.new("RGB", (10, 10), "red").save(
        buffer,
        format="PNG",
        save_all=True,
        append_images=[Image.new("RGB", (10, 10), "blue")] if frames == 2 else [],
    )
    data = buffer.getvalue()
    if frames == 1:
        # Pillow optimizes save_all with one frame to ordinary PNG. Construct a
        # valid one-frame APNG: it still has an animation container, even though
        # Pillow reports is_animated=False and n_frames=1.
        def chunk(name: bytes, payload: bytes) -> bytes:
            return (
                struct.pack(">I", len(payload))
                + name
                + payload
                + struct.pack(">I", zlib.crc32(name + payload))
            )

        control = chunk(b"acTL", struct.pack(">II", 1, 0))
        frame = chunk(b"fcTL", struct.pack(">IIIIIHHBB", 0, 10, 10, 0, 0, 1, 10, 0, 0))
        data = data[:33] + control + frame + data[33:]
    with Image.open(io.BytesIO(data)) as source:
        assert (
            getattr(source, "n_frames", 1) == frames
            and source.custom_mimetype == "image/apng"
        )
    with pytest.raises(FileRejected):
        images.accept(io.BytesIO(data), filename="a.png", mime="image/png")


def test_infected_original_and_unsigned_stale_missing(images: ImagePipeline) -> None:
    with pytest.raises(FileRejected, match="SCANNER_INFECTED"):
        images.accept(
            io.BytesIO(picture() + INFECTED), filename="a.png", mime="image/png"
        )
    with pytest.raises(FileRejected):
        ClamAV(images.scanner.database)._database()
    with pytest.raises(FileRejected):
        ClamAV(images.root / "missing").scan(0)
    os.utime(images.scanner.database / "test.ndb", (1, 1))
    with pytest.raises(FileRejected, match="SIGNATURES_STALE"):
        images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")


def test_second_scan_failure_and_encoder_failure(
    images: ImagePipeline, monkeypatch: MonkeyPatch
) -> None:
    scan = images.scanner.scan
    calls = 0

    def fault(descriptor: int):  # type: ignore[no-untyped-def]
        nonlocal calls
        calls += 1
        if calls == 2:
            raise FileRejected("SCANNER_FAILURE")
        return scan(descriptor)

    monkeypatch.setattr(images.scanner, "scan", fault)
    with pytest.raises(FileRejected, match="SCANNER_FAILURE"):
        images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")
    assert calls == 2
    assert not list((images.root / "images/verified").iterdir())
    monkeypatch.setattr(images.scanner, "scan", scan)

    def fail(*args: object, **kwargs: object) -> bytes:
        raise FileRejected("PARSER_REJECTED")

    monkeypatch.setattr(image_module, "run_parser", fail)
    with pytest.raises(FileRejected, match="PARSER_REJECTED"):
        images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")
    assert not list((images.root / "images/verified").iterdir())


@pytest.mark.parametrize(
    "attack", ["symlink", "hardlink", "changed", "receipt", "mode"]
)
def test_storage_attacks(images: ImagePipeline, attack: str) -> None:
    accepted = images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")
    path = images.root / "images/verified" / accepted.image_key
    if attack == "symlink":
        path.unlink()
        path.symlink_to("/etc/passwd")
    elif attack == "hardlink":
        os.link(path, path.with_name("hardlink"))
    elif attack in {"changed", "mode"}:
        path.chmod(0o600)
        if attack == "changed":
            path.write_bytes(picture(color="blue"))
            path.chmod(0o400)
    else:
        path = images.root / "images/receipts" / accepted.image_key
        path.chmod(0o600)
        path.write_text("{}")
        path.chmod(0o400)
    with pytest.raises(FileRejected):
        with images.prepare(accepted.image_key):
            pytest.fail("attacked storage must never yield")


def test_snapshot_exit_integrity_and_exclusive_keys(
    images: ImagePipeline, monkeypatch: MonkeyPatch
) -> None:
    accepted = images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")
    original = (images.root / "images/verified" / accepted.image_key).read_bytes()
    with pytest.raises(FileRejected):
        with images.prepare(accepted.image_key) as (_, descriptor):
            path = images.root / "images/verified" / accepted.image_key
            path.chmod(0o600)
            path.write_bytes(picture(color="blue"))
            path.chmod(0o400)
            os.lseek(descriptor, 0, os.SEEK_SET)
            assert os.read(descriptor, MAX_BYTES) == original
    monkeypatch.setattr(secrets, "token_hex", lambda _: accepted.image_key[:64])
    with pytest.raises(FileRejected):
        images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")


@pytest.mark.parametrize(
    "key",
    ["../a.png", "/etc/passwd", "a" * 64, "a" * 64 + ".gif", "a" * 64 + ".png/.."],
)
def test_invalid_key(images: ImagePipeline, key: str) -> None:
    with pytest.raises(FileRejected):
        with images.prepare(key):
            pytest.fail("untrusted key")


def test_sandbox_uses_existing_kernel_boundary() -> None:
    fd = sealed_snapshot(picture())
    try:
        run_parser(fd, "image-check", limits=IMAGE_LIMITS)
        result = json.loads(run_parser(fd, "probe"))
        assert result["uid"] != 0
        assert all(
            result[name] != 0
            for name in ("filesystem", "network", "fork", "input_write")
        )
    finally:
        os.close(fd)


@pytest.mark.parametrize("width,height", [(4096, 1), (4000, 4000)])
def test_real_dimension_boundaries(
    images: ImagePipeline, width: int, height: int
) -> None:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), "red").save(buffer, format="PNG")
    accepted = images.accept(
        io.BytesIO(buffer.getvalue()), filename="a.png", mime="image/png"
    )
    output = (images.root / "images/verified" / accepted.image_key).read_bytes()
    with Image.open(io.BytesIO(output)) as result:
        result.load()
        assert result.size == (width, height)


def test_output_limit_and_declared_length(
    images: ImagePipeline, monkeypatch: MonkeyPatch
) -> None:
    for declared in (-1, 0, MAX_BYTES + 1, len(picture()) + 1):
        with pytest.raises(FileRejected, match="FILE_SIZE"):
            images.accept(
                io.BytesIO(picture()),
                filename="a.png",
                mime="image/png",
                declared_size=declared,
            )

    def oversized(fd: int, task: str, *, limits: object) -> bytes:
        return b"\x89PNG\r\n\x1a\n" + b"x" * MAX_BYTES

    monkeypatch.setattr(image_module, "run_parser", oversized)
    with pytest.raises(FileRejected, match="IMAGE_OUTPUT"):
        images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")
    assert not list((images.root / "images/verified").iterdir())


def test_real_clamav_rejects_infected_reencoded_output(images: ImagePipeline) -> None:
    # Derive a synthetic signature present only in the canonical RGBA encoding.
    # This proves the second real scan sees output bytes, not the input again.
    data = picture()
    descriptor = sealed_snapshot(data)
    try:
        output = run_parser(descriptor, "image", limits=IMAGE_LIMITS)
    finally:
        os.close(descriptor)
    needle = next(
        output[i : i + 16]
        for i in range(len(output) - 16)
        if output[i : i + 16] not in data
    )
    (images.scanner.database / "test.ndb").write_text(
        f"MVP025.Output.Test:0:*:{needle.hex()}\n"
    )
    with pytest.raises(FileRejected, match="SCANNER_INFECTED"):
        images.accept(io.BytesIO(data), filename="a.png", mime="image/png")
    assert not list((images.root / "images/verified").iterdir())


def test_prepare_does_not_rescan_or_redecode_verified_image(
    images: ImagePipeline, monkeypatch: MonkeyPatch
) -> None:
    accepted = images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")
    expected = (images.root / "images/verified" / accepted.image_key).read_bytes()
    os.utime(images.scanner.database / "test.ndb", (1, 1))

    def fail_scan(descriptor: int) -> object:
        pytest.fail("ClamAV scan must not run on verified image read path")

    def fail_parser(*args: object, **kwargs: object) -> bytes:
        pytest.fail("Pillow sandbox parser must not run on verified image read path")

    monkeypatch.setattr(images.scanner, "scan", fail_scan)
    monkeypatch.setattr(image_module, "run_parser", fail_parser)

    with images.prepare(accepted.image_key) as (metadata, descriptor):
        assert metadata == accepted
        os.lseek(descriptor, 0, os.SEEK_SET)
        assert os.read(descriptor, MAX_BYTES + 1) == expected
    with pytest.raises(OSError):
        os.fstat(descriptor)


@pytest.mark.parametrize(
    "tamper",
    ["empty_version", "bool_checked_at", "zero_signatures_at", "extra_key"],
)
def test_prepare_rejects_invalid_scan_receipt_metadata(
    images: ImagePipeline, tamper: str
) -> None:
    accepted = images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")
    receipt_path = images.root / "images/receipts" / accepted.image_key
    receipt = json.loads(receipt_path.read_text(encoding="ascii"))
    if tamper == "empty_version":
        receipt["output_scan"]["database_version"] = "   "
    elif tamper == "bool_checked_at":
        receipt["original_scan"]["checked_at"] = True
    elif tamper == "zero_signatures_at":
        receipt["output_scan"]["signatures_at"] = 0
    else:
        receipt["original_scan"]["extra"] = "unexpected"
    receipt_path.chmod(0o600)
    receipt_path.write_text(json.dumps(receipt), encoding="ascii")
    receipt_path.chmod(0o400)
    with pytest.raises(FileRejected, match="EVIDENCE_INVALID"):
        with images.prepare(accepted.image_key):
            pytest.fail("invalid scan receipt must never yield")


def test_rescan_clean_and_redecode(images: ImagePipeline) -> None:
    first = images.accept(
        io.BytesIO(picture("JPEG")), filename="a.jpg", mime="image/jpeg"
    )
    second = images.accept(
        io.BytesIO(picture("PNG")), filename="b.png", mime="image/png"
    )
    report = rescan_verified_images(images, redecode=True)
    assert report.ok is True
    assert report.scanner_error is None
    assert report.database_version == "synthetic-only"
    assert report.scanned == 2
    assert report.clean == 2
    assert report.failed == 0
    assert report.quarantined == 0
    assert report.failures == ()
    for key in (first.image_key, second.image_key):
        with images.prepare(key):
            pass


def test_rescan_quarantines_newly_detected_infected_image(
    images: ImagePipeline,
) -> None:
    clean = images.accept(
        io.BytesIO(picture(color="red")), filename="clean.png", mime="image/png"
    )
    threat = images.accept(
        io.BytesIO(picture(color="blue")), filename="threat.png", mime="image/png"
    )
    threat_bytes = (images.root / "images/verified" / threat.image_key).read_bytes()
    needle = threat_bytes[len(threat_bytes) // 2 : len(threat_bytes) // 2 + 16]
    (images.scanner.database / "test.ndb").write_text(
        f"MVP025.Safe.Test:0:*:{INFECTED.hex()}\nR05.Rescan.Threat:0:*:{needle.hex()}\n"
    )

    report = rescan_verified_images(images, quarantine_failed=True)
    assert report.ok is False
    assert report.scanner_error is None
    assert report.scanned == 2
    assert report.clean == 1
    assert report.failed == 1
    assert report.quarantined == 1
    assert len(report.failures) == 1
    assert report.failures[0].image_key == threat.image_key
    assert report.failures[0].reason == "SCANNER_INFECTED"
    assert report.failures[0].quarantined is True

    assert (images.root / "images/verified" / threat.image_key).is_file()
    assert not (images.root / "images/receipts" / threat.image_key).exists()
    assert (images.root / "images/revoked" / threat.image_key).is_file()
    with pytest.raises(FileRejected):
        with images.prepare(threat.image_key):
            pytest.fail("quarantined image must never prepare")
    with images.prepare(clean.image_key) as (metadata, _):
        assert metadata == clean


def test_rescan_stale_cvd_fails_closed_without_quarantining_clean_images(
    images: ImagePipeline,
) -> None:
    accepted = images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")
    os.utime(images.scanner.database / "test.ndb", (1, 1))

    report = rescan_verified_images(images, quarantine_failed=True)
    assert report.ok is False
    assert report.scanner_error == "SIGNATURES_STALE"
    assert report.quarantined == 0
    assert report.failures == ()
    assert (images.root / "images/receipts" / accepted.image_key).is_file()
    with images.prepare(accepted.image_key) as (metadata, _):
        assert metadata == accepted


def test_rescan_redecode_failure_and_tampered_file_quarantined(
    images: ImagePipeline, monkeypatch: MonkeyPatch
) -> None:
    accepted = images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")

    def broken_parser(*args: object, **kwargs: object) -> bytes:
        raise FileRejected("PARSER_REJECTED")

    monkeypatch.setattr(rescan_module, "run_parser", broken_parser)
    redecode_report = rescan_verified_images(
        images, redecode=True, quarantine_failed=True
    )
    assert redecode_report.ok is False
    assert redecode_report.failed == 1
    assert redecode_report.quarantined == 0
    assert redecode_report.failures[0].reason == "PARSER_REJECTED"
    assert redecode_report.failures[0].quarantined is False
    assert (images.root / "images/receipts" / accepted.image_key).is_file()
    monkeypatch.undo()

    tampered = images.accept(
        io.BytesIO(picture(color="blue")), filename="b.png", mime="image/png"
    )
    path = images.root / "images/verified" / tampered.image_key
    path.chmod(0o600)
    path.write_bytes(picture(color="green"))
    path.chmod(0o400)
    tampered_report = rescan_verified_images(
        images, keys=[tampered.image_key], quarantine_failed=True
    )
    assert tampered_report.ok is False
    assert tampered_report.failed == 1
    assert tampered_report.quarantined == 1
    assert tampered_report.failures[0].reason == "FILE_CHANGED"


def test_rescan_cli_exit_codes_and_safe_json(
    images: ImagePipeline,
    monkeypatch: MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        ImagePipeline, "from_environment", classmethod(lambda cls: images)
    )
    accepted = images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")

    assert rescan_module.main(["--redecode"]) == 0
    clean_out = capsys.readouterr().out
    clean_payload = json.loads(clean_out)
    assert clean_payload["ok"] is True
    assert clean_payload["scanned"] == 1
    assert str(images.root) not in clean_out

    verified_bytes = (images.root / "images/verified" / accepted.image_key).read_bytes()
    needle = verified_bytes[len(verified_bytes) // 2 : len(verified_bytes) // 2 + 16]
    (images.scanner.database / "test.ndb").write_text(
        f"MVP025.Safe.Test:0:*:{INFECTED.hex()}\nR05.Cli.Threat:0:*:{needle.hex()}\n"
    )
    assert rescan_module.main(["--quarantine-failed"]) == 1
    fail_out = capsys.readouterr().out
    fail_payload = json.loads(fail_out)
    assert fail_payload["ok"] is False
    assert fail_payload["quarantined"] == 1
    assert fail_payload["failures"][0]["reason"] == "SCANNER_INFECTED"
    assert str(images.root) not in fail_out

    os.utime(images.scanner.database / "test.ndb", (1, 1))
    assert rescan_module.main([]) == 2
    stale_out = capsys.readouterr().out
    stale_payload = json.loads(stale_out)
    assert stale_payload["ok"] is False
    assert stale_payload["scanner_error"] == "SIGNATURES_STALE"
    assert str(images.root) not in stale_out


def test_rescan_is_idempotent_for_revoked_and_flags_missing_receipt(
    images: ImagePipeline,
) -> None:
    clean = images.accept(
        io.BytesIO(picture(color="red")), filename="clean.png", mime="image/png"
    )
    threat = images.accept(
        io.BytesIO(picture(color="blue")), filename="threat.png", mime="image/png"
    )
    threat_bytes = (images.root / "images/verified" / threat.image_key).read_bytes()
    needle = threat_bytes[len(threat_bytes) // 2 : len(threat_bytes) // 2 + 16]
    (images.scanner.database / "test.ndb").write_text(
        f"MVP025.Safe.Test:0:*:{INFECTED.hex()}\nR05.Idem.Threat:0:*:{needle.hex()}\n"
    )
    first = rescan_verified_images(images, quarantine_failed=True)
    assert first.ok is False and first.quarantined == 1

    second = rescan_verified_images(images, quarantine_failed=True)
    assert second.ok is True
    assert second.scanned == 1
    assert second.clean == 1
    assert second.already_revoked == 1
    assert second.failed == 0
    assert second.quarantined == 0
    assert (images.root / "images/rescan_state.json").is_file()

    (images.root / "images/receipts" / clean.image_key).unlink()
    missing = rescan_verified_images(images, quarantine_failed=False)
    assert missing.ok is False
    assert missing.already_revoked == 1
    assert missing.failed == 1
    assert missing.failures[0].image_key == clean.image_key
    assert missing.failures[0].reason == "STORAGE_FILE"


def test_rescan_aborts_on_mid_run_cvd_generation_change_and_retries(
    images: ImagePipeline, monkeypatch: MonkeyPatch
) -> None:
    images.accept(io.BytesIO(picture(color="red")), filename="a.png", mime="image/png")
    images.accept(io.BytesIO(picture(color="blue")), filename="b.png", mime="image/png")
    original_scan = images.scanner.scan
    calls = 0

    def switch_after_first(descriptor: int):  # type: ignore[no-untyped-def]
        nonlocal calls
        calls += 1
        stamp = original_scan(descriptor)
        if calls == 1:
            return ScanStamp(
                checked_at=stamp.checked_at,
                database_version="synthetic-next",
                signatures_at=stamp.signatures_at,
            )
        return stamp

    monkeypatch.setattr(images.scanner, "scan", switch_after_first)
    aborted = rescan_verified_images(images, quarantine_failed=True)
    assert aborted.ok is False
    assert aborted.scanner_error == "SIGNATURES_CHANGED"
    assert aborted.quarantined == 0
    assert not (images.root / "images/rescan_state.json").exists()

    calls = 0
    retried = rescan_verified_images(images, quarantine_failed=True, retries=1)
    assert retried.ok is True
    assert retried.scanner_error is None
    assert retried.scanned == 2
    assert retried.clean == 2
    assert (images.root / "images/rescan_state.json").is_file()


def test_rescan_uses_admission_and_handles_pipeline_busy(
    images: ImagePipeline, monkeypatch: MonkeyPatch
) -> None:
    images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")
    heavy = FileAdmission(
        images.root, max_concurrent=1, wait_timeout=0.05, lock_area="heavy_locks"
    )
    monkeypatch.setattr(images, "heavy_admission", heavy)
    monkeypatch.setattr(
        ImagePipeline, "from_environment", classmethod(lambda cls: images)
    )
    with heavy.acquire():
        report = rescan_verified_images(images, quarantine_failed=True)
        assert report.ok is False
        assert report.scanner_error == "PIPELINE_BUSY"
        assert report.quarantined == 0
        assert rescan_module.main(["--quarantine-failed"]) == 2


def test_rescan_state_persistence_if_needed_and_freshness_check(
    images: ImagePipeline,
    monkeypatch: MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        ImagePipeline, "from_environment", classmethod(lambda cls: images)
    )
    images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")

    assert rescan_module.main(["--check-freshness", "--max-age-hours", "24"]) == 2
    initial = json.loads(capsys.readouterr().out)
    assert initial["ok"] is False and initial["reason"] == "RESCAN_REQUIRED"

    assert rescan_module.main(["--if-needed", "--quarantine-failed"]) == 0
    first_run = json.loads(capsys.readouterr().out)
    assert first_run["ok"] is True
    assert first_run["skipped"] is False
    assert first_run["scanned"] == 1
    assert first_run["completed_at"] is not None

    assert rescan_module.main(["--check-freshness", "--max-age-hours", "24"]) == 0
    fresh = json.loads(capsys.readouterr().out)
    assert fresh["ok"] is True

    with monkeypatch.context() as skip_guard:
        skip_guard.setattr(
            images.scanner,
            "scan",
            lambda _: pytest.fail("skipped --if-needed must not invoke scanner"),
        )
        assert rescan_module.main(["--if-needed"]) == 0
        skipped = json.loads(capsys.readouterr().out)
        assert skipped["ok"] is True and skipped["skipped"] is True

    state_path = images.root / "images/rescan_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    overdue = check_rescan_freshness(
        images, max_age_hours=1, now=state["completed_at"] + 3601
    )
    assert overdue["ok"] is False and overdue["reason"] == "RESCAN_OVERDUE"

    state_path.unlink()
    assert rescan_module.main(["--check-freshness"]) == 2
    after_restore = json.loads(capsys.readouterr().out)
    assert after_restore["reason"] == "RESCAN_REQUIRED"
    assert rescan_module.main(["--if-needed", "--redecode"]) == 0
    reverified = json.loads(capsys.readouterr().out)
    assert reverified["skipped"] is False and reverified["scanned"] == 1


def test_rescan_triggers_after_engine_or_pillow_or_policy_upgrade(
    images: ImagePipeline,
    monkeypatch: MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        ImagePipeline, "from_environment", classmethod(lambda cls: images)
    )
    images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")
    assert rescan_module.main(["--if-needed", "--redecode"]) == 0
    baseline = json.loads(capsys.readouterr().out)
    assert baseline["ok"] is True and baseline["skipped"] is False
    assert rescan_module.main(["--check-freshness"]) == 0
    capsys.readouterr()

    with monkeypatch.context() as engine_upgrade:
        engine_upgrade.setattr(
            rescan_module,
            "_runtime_versions",
            lambda: ("ClamAV 1.4.7", PIL.__version__, "r05-v1"),
        )
        assert rescan_module.main(["--check-freshness"]) == 2
        engine_check = json.loads(capsys.readouterr().out)
        assert engine_check["ok"] is False
        assert engine_check["reason"] == "ENGINE_CHANGED"
        assert rescan_module.main(["--if-needed"]) == 0
        engine_rescan = json.loads(capsys.readouterr().out)
        assert engine_rescan["skipped"] is False
        assert engine_rescan["clamav_version"] == "ClamAV 1.4.7"

    with monkeypatch.context() as policy_upgrade:
        policy_upgrade.setattr(
            rescan_module,
            "_runtime_versions",
            lambda: ("ClamAV 1.4.7", PIL.__version__, "r05-v2"),
        )
        assert rescan_module.main(["--check-freshness"]) == 2
        policy_check = json.loads(capsys.readouterr().out)
        assert policy_check["ok"] is False
        assert policy_check["reason"] == "POLICY_CHANGED"
        redecode_calls = 0
        real_parser = run_parser

        def count_parser(*args: object, **kwargs: object) -> bytes:
            nonlocal redecode_calls
            redecode_calls += 1
            return real_parser(*args, **kwargs)  # type: ignore[arg-type]

        policy_upgrade.setattr(rescan_module, "run_parser", count_parser)
        assert rescan_module.main(["--if-needed"]) == 0
        policy_rescan = json.loads(capsys.readouterr().out)
        assert policy_rescan["skipped"] is False and redecode_calls == 1


def test_rescan_clears_fresh_state_after_failed_run(
    images: ImagePipeline, monkeypatch: MonkeyPatch
) -> None:
    accepted = images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")
    first = rescan_verified_images(images, if_needed=True, redecode=True)
    assert first.ok is True
    assert (images.root / "images/rescan_state.json").is_file()

    def broken_parser(*args: object, **kwargs: object) -> bytes:
        raise FileRejected("PARSER_REJECTED")

    monkeypatch.setattr(rescan_module, "run_parser", broken_parser)
    failed = rescan_verified_images(images, redecode=True, quarantine_failed=False)
    assert failed.ok is False and failed.failed == 1
    assert not (images.root / "images/rescan_state.json").exists()
    assert check_rescan_freshness(images)["reason"] == "RESCAN_REQUIRED"
    assert (images.root / "images/receipts" / accepted.image_key).is_file()


def test_rescan_heavy_admission_does_not_block_lightweight_prepare(
    images: ImagePipeline, monkeypatch: MonkeyPatch
) -> None:
    accepted = images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")
    heavy = FileAdmission(
        images.root, max_concurrent=1, wait_timeout=0.05, lock_area="heavy_locks"
    )
    light = FileAdmission(
        images.root, max_concurrent=1, wait_timeout=0.05, lock_area="locks"
    )
    monkeypatch.setattr(images, "heavy_admission", heavy)
    monkeypatch.setattr(images, "admission", light)

    with heavy.acquire():
        with images.prepare(accepted.image_key) as (metadata, _):
            assert metadata == accepted
        blocked_rescan = rescan_verified_images(images)
        assert blocked_rescan.ok is False
        assert blocked_rescan.scanner_error == "PIPELINE_BUSY"


def test_rescan_preserves_mandatory_redecode_after_failed_upgrade_run(
    images: ImagePipeline,
    monkeypatch: MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        ImagePipeline, "from_environment", classmethod(lambda cls: images)
    )
    images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")
    assert rescan_module.main(["--if-needed", "--redecode"]) == 0
    capsys.readouterr()

    monkeypatch.setattr(
        rescan_module,
        "_runtime_versions",
        lambda: ("ClamAV 1.4.6", PIL.__version__, "r05-v2"),
    )

    def broken_parser(*args: object, **kwargs: object) -> bytes:
        raise FileRejected("PARSER_REJECTED")

    with monkeypatch.context() as failed_run:
        failed_run.setattr(rescan_module, "run_parser", broken_parser)
        assert rescan_module.main(["--if-needed"]) == 1
        failed_payload = json.loads(capsys.readouterr().out)
        assert failed_payload["ok"] is False
        assert failed_payload["failed"] == 1
        assert not (images.root / "images/rescan_state.json").exists()

    redecode_calls = 0
    real_parser = run_parser

    def count_parser(*args: object, **kwargs: object) -> bytes:
        nonlocal redecode_calls
        redecode_calls += 1
        return real_parser(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(rescan_module, "run_parser", count_parser)
    assert rescan_module.main(["--if-needed"]) == 0
    recovered = json.loads(capsys.readouterr().out)
    assert recovered["ok"] is True
    assert recovered["skipped"] is False
    assert redecode_calls == 1
    assert rescan_module.main(["--check-freshness"]) == 0
    freshness = json.loads(capsys.readouterr().out)
    assert freshness["ok"] is True and freshness["redecoded"] is True


def test_rescan_holds_lock_through_state_write_and_clears_freshness_on_timeout(
    images: ImagePipeline, monkeypatch: MonkeyPatch
) -> None:
    images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")
    real_write = rescan_module._write_rescan_state
    observed_concurrent_busy = False

    def racing_write(images_fd: int, state: rescan_module.RescanState) -> None:
        nonlocal observed_concurrent_busy
        concurrent = rescan_verified_images(images)
        observed_concurrent_busy = (
            not concurrent.ok and concurrent.scanner_error == "PIPELINE_BUSY"
        )
        real_write(images_fd, state)

    monkeypatch.setattr(rescan_module, "_write_rescan_state", racing_write)
    baseline = rescan_verified_images(images, if_needed=True)
    assert baseline.ok is True
    assert observed_concurrent_busy is True
    assert check_rescan_freshness(images)["ok"] is True
    monkeypatch.undo()

    def timeout_scan(descriptor: int) -> ScanStamp:
        raise FileRejected("PROCESS_TIMEOUT")

    monkeypatch.setattr(images.scanner, "scan", timeout_scan)
    timed_out = rescan_verified_images(images)
    assert timed_out.ok is False
    assert timed_out.scanner_error == "PROCESS_TIMEOUT"
    assert not (images.root / "images/rescan_state.json").exists()
    assert check_rescan_freshness(images)["reason"] == "RESCAN_REQUIRED"


def test_rescan_quarantines_corrupted_receipt_into_valid_tombstone_idempotently(
    images: ImagePipeline,
) -> None:
    accepted = images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")
    receipt_path = images.root / "images/receipts" / accepted.image_key
    receipt_path.chmod(0o600)
    receipt_path.write_bytes(b"{not-json")
    receipt_path.chmod(0o400)

    first = rescan_verified_images(images, quarantine_failed=True)
    assert first.ok is False
    assert first.quarantined == 1
    assert first.failures[0].reason == "EVIDENCE_INVALID"
    assert first.failures[0].quarantined is True
    assert not receipt_path.exists()
    assert images.is_revoked(accepted.image_key) is True

    tombstone = json.loads(
        (images.root / "images/revoked" / accepted.image_key).read_text(
            encoding="ascii"
        )
    )
    assert tombstone["format"] == 1
    assert tombstone["image_key"] == accepted.image_key
    assert tombstone["reason"] == "EVIDENCE_INVALID"
    assert isinstance(tombstone["revoked_at"], int) and tombstone["revoked_at"] > 0

    second = rescan_verified_images(images, quarantine_failed=True)
    assert second.ok is True
    assert second.already_revoked == 1
    assert second.failed == 0
    assert second.quarantined == 0


def test_revoked_tombstone_overrides_leftover_receipt_and_rescan_recovers(
    images: ImagePipeline, monkeypatch: MonkeyPatch
) -> None:
    accepted = images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")
    receipt_path = images.root / "images/receipts" / accepted.image_key
    revoked_path = images.root / "images/revoked" / accepted.image_key
    receipt_path.chmod(0o600)
    receipt_path.write_bytes(b"{not-json")
    receipt_path.chmod(0o400)

    # Simulate interruption right after tombstone write and before receipt unlink.
    monkeypatch.setattr(
        rescan_module, "_unlink_receipt_if_present", lambda *_args, **_kwargs: None
    )
    interrupted = rescan_verified_images(images, quarantine_failed=True)
    assert interrupted.ok is False
    assert interrupted.quarantined == 1
    assert revoked_path.is_file()
    assert receipt_path.is_file()

    assert images.is_revoked(accepted.image_key) is True
    with pytest.raises(FileRejected, match="IMAGE_REVOKED"):
        images.metadata(accepted.image_key)
    with pytest.raises(FileRejected, match="IMAGE_REVOKED"):
        with images.prepare(accepted.image_key):
            pytest.fail("revoked image with leftover receipt must not prepare")

    monkeypatch.undo()
    healed = rescan_verified_images(images, quarantine_failed=True)
    assert healed.ok is True
    assert healed.already_revoked == 1
    assert healed.failed == 0
    assert healed.quarantined == 0
    assert revoked_path.is_file()
    assert not receipt_path.exists()


def test_rescan_initial_clamav_timeout_and_crash_clear_freshness_and_keep_redecode(
    images: ImagePipeline, monkeypatch: MonkeyPatch
) -> None:
    images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")
    baseline = rescan_verified_images(images, if_needed=True, redecode=True)
    assert baseline.ok is True
    assert check_rescan_freshness(images)["ok"] is True

    # Part A: initial ClamAV timeout clears state & preserves mandatory redecode.
    with monkeypatch.context() as init_timeout:
        init_timeout.setattr(
            images.scanner,
            "_database",
            lambda: (_ for _ in ()).throw(FileRejected("PROCESS_TIMEOUT")),
        )
        timed_out = rescan_verified_images(images, if_needed=True)
        assert timed_out.ok is False
        assert timed_out.scanner_error == "PROCESS_TIMEOUT"
        assert not (images.root / "images/rescan_state.json").exists()

    assert check_rescan_freshness(images)["reason"] == "RESCAN_REQUIRED"
    redecode_calls = 0
    real_parser = run_parser

    def count_parser(*args: object, **kwargs: object) -> bytes:
        nonlocal redecode_calls
        redecode_calls += 1
        return real_parser(*args, **kwargs)  # type: ignore[arg-type]

    with monkeypatch.context() as count_ctx:
        count_ctx.setattr(rescan_module, "run_parser", count_parser)
        recovered = rescan_verified_images(images, if_needed=True)
        assert recovered.ok is True
        assert recovered.skipped is False
        assert redecode_calls == 1
        assert check_rescan_freshness(images)["redecoded"] is True

    # Part B: abrupt crash mid-scan cannot leave stale freshness; next pass redecodes.
    with monkeypatch.context() as crash_ctx:

        def crash_scan(descriptor: int) -> ScanStamp:
            raise RuntimeError("abrupt worker termination")

        crash_ctx.setattr(images.scanner, "scan", crash_scan)
        with pytest.raises(RuntimeError, match="abrupt worker termination"):
            rescan_verified_images(images)

    assert not (images.root / "images/rescan_state.json").exists()
    assert check_rescan_freshness(images)["reason"] == "RESCAN_REQUIRED"
    redecode_calls = 0
    with monkeypatch.context() as count_after_crash:
        count_after_crash.setattr(rescan_module, "run_parser", count_parser)
        after_crash = rescan_verified_images(images, if_needed=True)
        assert after_crash.ok is True
        assert after_crash.skipped is False
        assert redecode_calls == 1
        assert check_rescan_freshness(images)["redecoded"] is True


def test_rescan_cleans_abandoned_revoked_temp_file_without_ignoring_corrupt_entries(
    images: ImagePipeline,
) -> None:
    accepted = images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")
    temp_path = images.root / "images/revoked" / f".{accepted.image_key}.tmp.99999"
    temp_path.parent.mkdir(mode=0o700, exist_ok=True)
    temp_path.write_bytes(b"{partial")
    temp_path.chmod(0o600)

    cleaned = rescan_verified_images(images)
    assert cleaned.ok is True
    assert cleaned.scanned == 1
    assert cleaned.clean == 1
    assert cleaned.failed == 0
    assert not temp_path.exists()

    corrupt_entry = images.root / "images/revoked/bogus-entry.txt"
    corrupt_entry.write_bytes(b"{not-a-valid-revoked-entry")
    corrupt_entry.chmod(0o400)

    rejected = rescan_verified_images(images)
    assert rejected.ok is False
    assert rejected.failed == 1
    assert rejected.failures[0].reason == "IMAGE_KEY"
    assert corrupt_entry.is_file()


def test_rescan_flags_invalid_tombstone_even_with_clean_payload_and_receipt(
    images: ImagePipeline,
) -> None:
    accepted = images.accept(io.BytesIO(picture()), filename="a.png", mime="image/png")
    baseline = rescan_verified_images(images, if_needed=True, redecode=True)
    assert baseline.ok is True
    assert check_rescan_freshness(images)["ok"] is True

    revoked_path = images.root / "images/revoked" / accepted.image_key
    revoked_path.parent.mkdir(mode=0o700, exist_ok=True)
    revoked_path.write_bytes(b"{corrupt-tombstone")
    revoked_path.chmod(0o400)

    report = rescan_verified_images(images)
    assert report.ok is False
    assert report.clean == 0
    assert report.failed == 1
    assert report.failures[0].image_key == accepted.image_key
    assert report.failures[0].reason == "EVIDENCE_INVALID"
    assert not (images.root / "images/rescan_state.json").exists()
    assert check_rescan_freshness(images)["ok"] is False
    assert images.is_revoked(accepted.image_key) is False
    with pytest.raises(FileRejected, match="EVIDENCE_INVALID"):
        with images.prepare(accepted.image_key):
            pytest.fail("invalid tombstone must fail closed")
