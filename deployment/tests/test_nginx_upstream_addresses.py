"""nginx follows an upstream container that gets a new address."""

import os
import shutil
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import pytest
from test_run_nginx import BASE_FILES, INCLUDE_FILES, NGINX_DIR

NGINX_IMAGE: str = os.environ.get("MCP_PROXY_NGINX_IMAGE", "nginx:1.30.7-alpine")
# Stands in for the replaced API container, at its new address.
NEW_API: str = "server { listen 127.0.0.2:8080; return 200 new-api; }"
# The first reload does nothing, as when nginx rejects the config after the signal.
LOSES_A_RELOAD: str = """#!/bin/sh
if [ "$*" = "-s reload" ] && [ ! -e /tmp/lost ]; then touch /tmp/lost; exit 0; fi
exec /usr/sbin/nginx "$@"
"""


def docker(*args: str) -> str:
    return subprocess.run(
        ["docker", *args], check=True, capture_output=True, text=True, timeout=120
    ).stdout


def api_answer(container: str) -> str:
    script: str = "wget -q -O - http://127.0.0.1/api/health || true"
    return docker("exec", container, "sh", "-c", script)


def wait_for_api(container: str, answer: str) -> None:
    deadline: float = time.monotonic() + 30
    while api_answer(container) != answer:
        assert time.monotonic() < deadline, docker("logs", container)
        time.sleep(0.2)


@pytest.mark.parametrize("lose_a_reload", [False, True])
def test_nginx_reloads_when_an_upstream_address_changes(
    tmp_path: Path, lose_a_reload: bool
) -> None:
    for name in BASE_FILES + INCLUDE_FILES:
        shutil.copy2(NGINX_DIR / name, tmp_path / name)
    (tmp_path / "new-api.conf").write_text(NEW_API)
    if lose_a_reload:
        (tmp_path / "nginx").write_text(LOSES_A_RELOAD)
        (tmp_path / "nginx").chmod(0o755)
    container: str = f"nginx-addresses-{uuid4().hex}"
    start: str = (
        "cp -a /nginx-templates/. /etc/nginx/conf.d/"
        " && rm /etc/nginx/conf.d/default.conf"
        " && export PATH=/etc/nginx/conf.d:$PATH"
        " && exec sh /etc/nginx/conf.d/run-nginx.sh app.conf.template"
    )
    hosts: tuple[str, ...] = ("api_server", "web_server", "mcp_server")
    try:
        docker(
            "run",
            "--detach",
            "--name",
            container,
            *(arg for host in hosts for arg in ("--add-host", f"{host}:127.0.0.1")),
            "--env",
            "MCP_SERVER_ENABLED=true",
            "--volume",
            f"{tmp_path}:/nginx-templates:ro",
            NGINX_IMAGE,
            "sh",
            "-c",
            start,
        )
        # Up, and nothing listens at the old API address.
        docker(
            "exec",
            container,
            "sh",
            "-c",
            "until wget -q -O /dev/null http://127.0.0.1/nginx-health; do sleep 0.2; done",
        )
        assert api_answer(container) == ""

        # Docker mounts the file, so it must keep its inode.
        docker(
            "exec",
            container,
            "sh",
            "-c",
            "sed 's/^127.0.0.1\\(.*api_server\\)/127.0.0.2\\1/' /etc/hosts > /tmp/hosts"
            " && cat /tmp/hosts > /etc/hosts",
        )
        wait_for_api(container, "new-api")
    finally:
        subprocess.run(["docker", "rm", "--force", container], capture_output=True)
