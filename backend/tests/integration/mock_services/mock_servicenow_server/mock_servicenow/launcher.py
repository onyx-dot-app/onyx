"""Starts the mock instance in a child process, for tests on the host."""

import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path

import httpx

from .tls import BUNDLE_FILE, CA_FILE

_SERVER_DIR = Path(__file__).resolve().parent.parent
_STARTUP_TIMEOUT_S = 60.0


class RunningMock:
    def __init__(
        self, process: subprocess.Popen[bytes], url: str, tls_dir: Path
    ) -> None:
        self.process = process
        self.url = url
        self.ca_file = tls_dir / CA_FILE
        # The public roots plus the mock's CA.
        self.ca_bundle = tls_dir / BUNDLE_FILE
        self.client = httpx.Client(
            base_url=url,
            verify=ssl.create_default_context(cafile=str(self.ca_file)),
            timeout=30,
        )

    def stop(self) -> None:
        self.client.close()
        self.process.terminate()
        self.process.wait(timeout=10)


def start_mock_servicenow(tls_dir: Path) -> RunningMock:
    """The mock on a free loopback port, on https with a new CA in `tls_dir`."""
    # The server gets a bound socket. With a port number only, a server of
    # another test process could take the port first.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "mock_servicenow",
                "--fd",
                str(sock.fileno()),
                "--tls-dir",
                str(tls_dir),
                "--host-name",
                "localhost",
                "--host-name",
                "127.0.0.1",
            ],
            cwd=_SERVER_DIR,
            pass_fds=[sock.fileno()],
        )
    url = f"https://localhost:{port}"
    deadline = time.monotonic() + _STARTUP_TIMEOUT_S
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("The mock ServiceNow server exited during startup")
        ca_file = tls_dir / CA_FILE
        if ca_file.exists():
            try:
                if httpx.get(
                    f"{url}/health",
                    verify=ssl.create_default_context(cafile=str(ca_file)),
                    timeout=1,
                ).is_success:
                    return RunningMock(process, url, tls_dir)
            except httpx.HTTPError:
                pass
        time.sleep(0.2)  # test-flakes: allow polls a child process; no event exists
    process.terminate()
    raise RuntimeError("The mock ServiceNow server did not start")
