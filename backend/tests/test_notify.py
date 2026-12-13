"""Transport configuration, MIME allowlist, TLS and safe failure mapping."""

import os
import smtplib
import socketserver
import ssl
import subprocess
from dataclasses import replace
from email import policy
from email.parser import BytesParser
from pathlib import Path
from threading import Thread
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from app.modules.notify.outbox import Claim
from app.modules.notify.smtp import (
    SendFailure,
    SMTPConfigurationError,
    SMTPSettings,
    notification,
    send_notification,
)


def settings() -> SMTPSettings:
    return SMTPSettings(
        "smtp.example.invalid",
        465,
        "tls",
        "notify@example.invalid",
        "manager@example.invalid",
        "https://staff.example.invalid",
        frozenset({"https://staff.example.invalid"}),
    )


def claim() -> Claim:
    return Claim(uuid4(), uuid4(), 73, uuid4(), 1)


@pytest.mark.parametrize(
    "field,value",
    [
        ("sender", "a@example.invalid\r\nBcc: other@example.invalid"),
        ("recipient", "a@example.invalid,b@example.invalid"),
        ("sender", "Display <a@example.invalid>"),
        ("recipient", "a@localhost"),
        ("recipient", ".a@example.invalid"),
        ("sender", "a..b@example.invalid"),
        ("sender", "a.@example.invalid"),
        ("host", "."),
        ("host", "-smtp.example.invalid"),
        ("host", "smtp.invalid\nsecret"),
        ("admin_origin", "http://staff.example.invalid"),
        ("admin_origin", "https://evil.invalid"),
        ("admin_origin", "https://staff.example.invalid/path"),
        ("admin_origin", "https://a@staff.example.invalid"),
        ("admin_origin", "https://staff.example.invalid?token=bad"),
        ("port", 0),
        ("port", 65536),
        ("mode", "plain"),
        ("mode", "test"),
        ("username", "user"),
        ("password", "secret"),
    ],
)
def test_invalid_settings(field: str, value: object) -> None:
    with pytest.raises(
        SMTPConfigurationError, match="^SMTP configuration unavailable$"
    ):
        replace(settings(), **{field: value})  # type: ignore[arg-type]


def test_disabled_partial_and_secret_file(tmp_path: Path) -> None:
    with patch.dict(os.environ, {}, clear=True):
        assert SMTPSettings.from_environment() is None
    with patch.dict(os.environ, {"SMTP_HOST": "smtp.example.invalid"}, clear=True):
        with pytest.raises(SMTPConfigurationError):
            SMTPSettings.from_environment()
    path = tmp_path / "secret"
    path.write_text("synthetic-auth-secret\n")
    path.chmod(0o400)
    environment = {
        "SMTP_HOST": "smtp.example.invalid",
        "SMTP_PORT": "465",
        "SMTP_MODE": "tls",
        "SMTP_FROM": "notify@example.invalid",
        "SMTP_TO": "manager@example.invalid",
        "SMTP_ADMIN_ORIGIN": "https://staff.example.invalid",
        "STAFF_TRUSTED_ORIGINS": "https://staff.example.invalid",
        "SMTP_USERNAME": "synthetic",
        "SMTP_PASSWORD_FILE": str(path),
    }
    with patch.dict(os.environ, environment, clear=True):
        configured = SMTPSettings.from_environment()
        assert configured is not None
        assert configured.password == "synthetic-auth-secret"
        assert "synthetic-auth-secret" not in repr(configured)
        path.chmod(0o666)
        with pytest.raises(SMTPConfigurationError):
            SMTPSettings.from_environment()
        path.chmod(0o400)
        path.chmod(0o600)
        path.write_text("bad\r\nheader")
        with pytest.raises(SMTPConfigurationError):
            SMTPSettings.from_environment()


def test_exact_mime_and_stable_message_id() -> None:
    item = claim()
    message = notification(settings(), item)
    parsed = BytesParser(policy=policy.default).parsebytes(message.as_bytes())
    assert set(parsed.keys()) == {
        "From",
        "To",
        "Subject",
        "Message-ID",
        "Content-Type",
        "Content-Transfer-Encoding",
        "MIME-Version",
    }
    assert str(parsed["From"]) == "notify@example.invalid"
    assert str(parsed["To"]) == "manager@example.invalid"
    assert str(parsed["Subject"]) == "Order #73"
    assert parsed.get_content() == (
        f"Order #73\r\nhttps://staff.example.invalid/admin/orders/{item.order_id}\r\n"
    )
    retry = replace(item, token=uuid4(), attempts=5)
    assert message["Message-ID"] == notification(settings(), retry)["Message-ID"]
    assert str(message["Message-ID"]) == f"<outbox.{item.id}@example.invalid>"


@pytest.mark.parametrize("mode", ["tls", "starttls"])
def test_tls_verification_and_timeout(mode: str) -> None:
    with (
        patch("app.modules.notify.smtp.smtplib.SMTP_SSL") as implicit,
        patch("app.modules.notify.smtp.smtplib.SMTP") as explicit,
    ):
        factory = implicit if mode == "tls" else explicit
        client = factory.return_value
        client.send_message.return_value = {}
        send_notification(replace(settings(), mode=mode), claim())
        assert factory.call_args.kwargs["timeout"] == 20
        context = (
            factory.call_args.kwargs["context"]
            if mode == "tls"
            else client.starttls.call_args.kwargs["context"]
        )
        assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
        if mode == "starttls":
            assert client.ehlo.call_count == 2


@pytest.mark.parametrize(
    "error,code",
    [
        (TimeoutError("private"), "SMTP_TIMEOUT"),
        (ssl.SSLError("private"), "SMTP_TLS"),
        (smtplib.SMTPAuthenticationError(535, b"private"), "SMTP_AUTH"),
        (smtplib.SMTPDataError(451, b"private"), "SMTP_REJECTED"),
        (OSError("private"), "SMTP_UNAVAILABLE"),
    ],
)
def test_safe_failures(error: Exception, code: str) -> None:
    factory = MagicMock(side_effect=error)
    with patch("app.modules.notify.smtp.smtplib.SMTP_SSL", factory):
        with pytest.raises(SendFailure) as caught:
            send_notification(settings(), claim())
    assert str(caught.value) == code
    assert "private" not in str(caught.value)


def test_starttls_failure_never_sends_or_falls_back() -> None:
    with patch("app.modules.notify.smtp.smtplib.SMTP") as factory:
        client = factory.return_value
        client.starttls.side_effect = smtplib.SMTPNotSupportedError("private")
        with pytest.raises(SendFailure):
            send_notification(replace(settings(), mode="starttls"), claim())
        client.send_message.assert_not_called()
        client.login.assert_not_called()


def test_real_tls_implicit_connection_verifies_hostname(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ca_key = tmp_path / "ca.key"
    ca_crt = tmp_path / "ca.crt"
    srv_key = tmp_path / "srv.key"
    srv_csr = tmp_path / "srv.csr"
    srv_crt = tmp_path / "srv.crt"
    srv_ext = tmp_path / "srv.ext"

    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=SMTPTestCA",
            "-addext",
            "basicConstraints=critical,CA:TRUE",
            "-addext",
            "keyUsage=critical,keyCertSign,cRLSign",
            "-keyout",
            str(ca_key),
            "-out",
            str(ca_crt),
        ],
        check=True,
        capture_output=True,
    )
    srv_ext.write_text(
        "basicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth\n"
        "subjectAltName=DNS:localhost\n",
        encoding="utf-8",
    )
    subprocess.run(
        [
            "openssl",
            "req",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-subj",
            "/CN=localhost",
            "-keyout",
            str(srv_key),
            "-out",
            str(srv_csr),
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "openssl",
            "x509",
            "-req",
            "-in",
            str(srv_csr),
            "-CA",
            str(ca_crt),
            "-CAkey",
            str(ca_key),
            "-CAcreateserial",
            "-out",
            str(srv_crt),
            "-days",
            "1",
            "-extfile",
            str(srv_ext),
        ],
        check=True,
        capture_output=True,
    )

    received: list[bytes] = []

    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            self.wfile.write(b"220 localhost ESMTP\r\n")
            self.wfile.flush()
            while line := self.rfile.readline(4096):
                upper = line.upper()
                if upper.startswith((b"EHLO", b"HELO")):
                    self.wfile.write(b"250 localhost\r\n")
                elif upper.startswith((b"MAIL ", b"RCPT ")):
                    self.wfile.write(b"250 OK\r\n")
                elif upper.startswith(b"DATA"):
                    self.wfile.write(b"354 End\r\n")
                    self.wfile.flush()
                    body: list[bytes] = []
                    while (chunk := self.rfile.readline(4096)) not in (b".\r\n", b""):
                        body.append(chunk)
                    received.append(b"".join(body))
                    self.wfile.write(b"250 Accepted\r\n")
                elif upper.startswith(b"QUIT"):
                    self.wfile.write(b"221 Bye\r\n")
                    self.wfile.flush()
                    return
                self.wfile.flush()

    tls_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls_ctx.load_cert_chain(certfile=str(srv_crt), keyfile=str(srv_key))

    class TLSServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True

        def get_request(self) -> tuple[ssl.SSLSocket, Any]:
            sock, addr = super().get_request()
            return tls_ctx.wrap_socket(sock, server_side=True), addr

    item = claim()
    server = TLSServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("SSL_CERT_FILE", str(ca_crt))
    try:
        with pytest.raises(SendFailure) as mismatch:
            send_notification(replace(settings(), host="127.0.0.1", port=port), item)
        assert mismatch.value.code == "SMTP_TLS"
        assert not received
        send_notification(replace(settings(), host="localhost", port=port), item)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    assert len(received) == 1
    assert f"Subject: Order #{item.number}".encode("ascii") in received[0]
