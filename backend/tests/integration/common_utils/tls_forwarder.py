"""An https front for a local http test server. Onyx saves an OAuth token URL
only when it is https, as an admin enters it; the mock servers serve http.
The forwarder runs in the test process, with a self-signed certificate for
127.0.0.1, and sends each request on to the http server.

``trust_forwarder`` makes the test process trust the certificate: it sets
``REQUESTS_CA_BUNDLE`` and ``SSL_CERT_FILE`` to the certifi bundle plus the
certificate, so other https calls keep working."""

import ipaddress
import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import certifi
import httpx
import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from tests.integration.common_utils.personal_index_e2e import poll

# Hop-by-hop and length headers that the forwarder sets again.
_SKIPPED_HEADERS = {"host", "content-length", "transfer-encoding", "connection"}


def _self_signed(directory: Path) -> tuple[Path, Path]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                    x509.DNSName("localhost"),
                ]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_path = directory / "forwarder.pem"
    key_path = directory / "forwarder.key"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


def _app(target: str, public_base: str, seen: list[str]) -> Starlette:
    async def forward(request: Request) -> Response:
        seen.append(f"{request.method} {request.url.path}")
        async with httpx.AsyncClient(base_url=target, timeout=30) as http:
            answer = await http.request(
                request.method,
                request.url.path,
                params=request.query_params,
                headers={
                    **{
                        key: value
                        for key, value in request.headers.items()
                        if key.lower() not in _SKIPPED_HEADERS
                    },
                    # The mock names this base in its discovery documents.
                    "x-forwarded-base": public_base,
                },
                content=await request.body(),
            )
        return Response(
            answer.content,
            status_code=answer.status_code,
            headers={
                key: value
                for key, value in answer.headers.items()
                if key.lower() not in _SKIPPED_HEADERS
                and key.lower() != "content-encoding"
            },
        )

    methods = ["GET", "POST", "PUT", "PATCH", "DELETE"]
    return Starlette(routes=[Route("/{path:path}", forward, methods=methods)])


@contextmanager
def tls_forwarder(
    target: str, directory: Path
) -> Iterator[tuple[str, Path, list[str]]]:
    """Serves https on a free loopback port and forwards to ``target``.
    Yields the https base URL, the certificate path and the list of
    "METHOD /path" of each request that it forwarded."""
    cert_path, key_path = _self_signed(directory)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])
    base = f"https://127.0.0.1:{port}"
    seen: list[str] = []
    server = uvicorn.Server(
        uvicorn.Config(
            _app(target, base, seen),
            host="127.0.0.1",
            port=port,
            ssl_certfile=str(cert_path),
            ssl_keyfile=str(key_path),
            log_level="warning",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    poll(lambda: server.started, bool, "The TLS forwarder did not start", timeout_s=30)
    try:
        yield base, cert_path, seen
    finally:
        server.should_exit = True
        thread.join(timeout=30)


def trust_forwarder(
    monkeypatch: pytest.MonkeyPatch, cert_path: Path, directory: Path
) -> None:
    bundle = directory / "ca-bundle.pem"
    bundle.write_text(Path(certifi.where()).read_text() + cert_path.read_text())
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(bundle))
    monkeypatch.setenv("SSL_CERT_FILE", str(bundle))
