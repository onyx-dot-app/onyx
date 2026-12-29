"""Starts the mock instance on https.

    python -m mock_servicenow --port 9660 --tls-dir /tmp/mock-sn --host-name localhost

It writes a new CA, a server certificate and a CA bundle to `--tls-dir`
before it starts. Point `REQUESTS_CA_BUNDLE` and `SSL_CERT_FILE` of the
processes that call the mock at `<tls-dir>/ca-bundle.pem`. `--fd` serves on a
socket that the caller bound, so a test can pick a free port without a race.
"""

import argparse
import os
from pathlib import Path

import uvicorn

from .tls import write_tls_files


def main() -> None:
    parser = argparse.ArgumentParser(description="Mock ServiceNow instance")
    parser.add_argument("--bind", default=os.environ.get("MOCK_SN_BIND", "127.0.0.1"))
    parser.add_argument(
        "--port", type=int, default=int(os.environ.get("MOCK_SN_PORT", "9660"))
    )
    parser.add_argument("--fd", type=int, default=None)
    parser.add_argument(
        "--tls-dir",
        default=os.environ.get("MOCK_SN_TLS_DIR", "/tmp/mock-servicenow-tls"),
    )
    parser.add_argument(
        "--host-name",
        action="append",
        default=None,
        help="A host name or IP address the certificate names. Repeat it. "
        "Default: MOCK_SN_HOST_NAMES (comma separated), else localhost and 127.0.0.1.",
    )
    args = parser.parse_args()
    hosts: list[str] = args.host_name or [
        host.strip()
        for host in os.environ.get("MOCK_SN_HOST_NAMES", "localhost,127.0.0.1").split(
            ","
        )
        if host.strip()
    ]
    files = write_tls_files(Path(args.tls_dir), hosts)
    uvicorn.run(
        "mock_servicenow.app:app",
        host=args.bind,
        port=args.port,
        fd=args.fd,
        ssl_certfile=str(files.cert),
        ssl_keyfile=str(files.key),
        log_level="warning",
        timeout_keep_alive=120,
        # Open keep-alive connections of a test would hold the stop.
        timeout_graceful_shutdown=1,
    )


if __name__ == "__main__":
    main()
