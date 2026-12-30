"""Starts the Onyx processes of a local scale run: the API server, every
Celery worker and beat, all routed to the mock Drive server by the mock's
sitecustomize. Postgres, Redis, OpenSearch and the file store come from the
environment: an isolated ``ods`` stack, never the shared dev stack."""

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import IO

import httpx
from tenacity import (
    RetryCallState,
    Retrying,
    retry_if_result,
    stop_after_delay,
    wait_fixed,
)

from onyx.configs.constants import CELERY_WORKER_QUEUES

BACKEND_DIR = Path(__file__).resolve().parents[3]
# The ports of the shared dev stack. A scale run fills the database, so it
# refuses them.
SHARED_PORTS = {
    "POSTGRES_PORT": "5432",
    "REDIS_PORT": "6379",
    "OPENSEARCH_REST_API_PORT": "9200",
}


def refuse_shared_stack() -> None:
    shared = [
        name
        for name, port in SHARED_PORTS.items()
        if os.environ.get(name, port) == port
    ]
    if shared:
        raise SystemExit(
            f"{', '.join(shared)} point at the shared dev stack. Set the ports "
            "of an isolated stack (ods --isolated stack up)."
        )


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class LocalOnyx:
    """The API server and the Celery fleet as child processes. Each writes
    its log in ``log_dir``."""

    def __init__(self, log_dir: Path, mock_env: dict[str, str], api_port: int):
        self.log_dir = log_dir
        self.api_port = api_port
        path_entries = [
            mock_env["PYTHONPATH"],
            str(BACKEND_DIR),
            os.environ.get("PYTHONPATH", ""),
        ]
        self.env = {
            **os.environ,
            **mock_env,
            "PYTHONPATH": os.pathsep.join(p for p in path_entries if p),
        }
        self._processes: list[tuple[str, subprocess.Popen[bytes]]] = []
        self._logs: list[IO[bytes]] = []

    @property
    def api_log(self) -> Path:
        return self.log_dir / "api_server.log"

    @property
    def api_url(self) -> str:
        return f"http://127.0.0.1:{self.api_port}"

    def _spawn(self, name: str, command: list[str]) -> None:
        log = open(self.log_dir / f"{name}.log", "ab")
        self._logs.append(log)
        process = subprocess.Popen(
            command,
            cwd=BACKEND_DIR,
            env=self.env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        self._processes.append((name, process))

    def start(self) -> None:
        self._spawn(
            "api_server",
            [
                sys.executable,
                "-m",
                "uvicorn",
                "onyx.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.api_port),
            ],
        )
        for app_name in CELERY_WORKER_QUEUES:
            self._spawn(
                app_name,
                [
                    sys.executable,
                    "-m",
                    "celery",
                    "-A",
                    f"onyx.background.celery.versioned_apps.{app_name}",
                    "worker",
                    f"--hostname=scale_{app_name}@%h",
                    "--pool=threads",
                    "--without-mingle",
                    "--without-gossip",
                ],
            )
        # The production scheduler: the harness measures its loop.
        self._spawn(
            "beat",
            [
                sys.executable,
                "-m",
                "celery",
                "-A",
                "onyx.background.celery.versioned_apps.beat",
                "beat",
                "--loglevel=info",
            ],
        )
        self._wait_for_api()

    def _wait_for_api(self, timeout_s: float = 240) -> None:
        def healthy() -> bool:
            for name, process in self._processes:
                if process.poll() is not None:
                    raise RuntimeError(f"{name} exited during startup; see its log")
            try:
                return httpx.get(f"{self.api_url}/health", timeout=2).status_code == 200
            except httpx.HTTPError:
                return False

        def fail(_: RetryCallState) -> None:
            raise RuntimeError(f"The API server did not start in {timeout_s:.0f}s")

        Retrying(
            retry=retry_if_result(lambda ok: not ok),
            stop=stop_after_delay(timeout_s),
            wait=wait_fixed(1),
            retry_error_callback=fail,
        )(healthy)

    def stop(self) -> None:
        for _, process in self._processes:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
        deadline = time.monotonic() + 30
        for _, process in self._processes:
            try:
                process.wait(timeout=max(1.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=10)
        for log in self._logs:
            log.close()
