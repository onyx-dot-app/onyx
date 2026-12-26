"""The nginx configs of Docker Compose and Helm, run in a real nginx."""

import gzip
import http.client
import os
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

REPO_ROOT: Path = Path(__file__).resolve().parents[2]
NGINX_DIR: Path = REPO_ROOT / "deployment/data/nginx"
CHART: Path = REPO_ROOT / "deployment/helm/charts/onyx"
NGINX_IMAGE: str = os.environ.get("MCP_PROXY_NGINX_IMAGE", "nginx:1.30.7-alpine")
UPSTREAM_HOSTS: tuple[str, ...] = (
    "api_server",
    "web_server",
    "mcp_server",
    "onyx-api-service",
    "onyx-webserver",
    "onyx-mcp-server-service",
    "onyx-webhook-server-service",
)

LARGE_BODY: str = "x" * 3000
# A stand-in API server in the same container, on the port that the configs use.
# It serves a file, so that it answers HEAD, Range and If-None-Match by itself.
MOCK_API: str = f"""
server {{
    listen 127.0.0.1:8080;
    root /etc/nginx/conf.d;
    add_header X-Upstream-Uri $request_uri;
    default_type application/json;
    location / {{
        if ($arg_encoded) {{ add_header Content-Encoding br; return 200 "{LARGE_BODY}"; }}
        if ($arg_small) {{ return 200 "[]"; }}
        try_files /large.json =404;
    }}
    location = /chat/send-chat-message {{
        types {{ text/event-stream json; }}
        limit_rate 1000;
        try_files /large.json =404;
    }}
}}
"""
GZIP: dict[str, str] = {"Accept-Encoding": "gzip, br"}


def _compose_config(directory: Path) -> list[str]:
    shutil.copytree(NGINX_DIR, directory, dirs_exist_ok=True)
    compose: dict = yaml.safe_load(
        (REPO_ROOT / "deployment/docker_compose/docker-compose.yml").read_text()
    )
    return [
        "--publish",
        "127.0.0.1::80",
        "--volume",
        f"{directory}:/nginx-templates:ro",
        NGINX_IMAGE,
        "/bin/sh",
        "-c",
        compose["services"]["nginx"]["command"],
    ]


def _helm_config(directory: Path) -> list[str]:
    chart: Path = directory / "chart"
    (chart / "templates").mkdir(parents=True)
    (chart / "Chart.yaml").write_text("apiVersion: v2\nname: onyx\nversion: 0.0.1\n")
    shutil.copyfile(CHART / "values.yaml", chart / "values.yaml")
    for name in ("_helpers.tpl", "nginx-conf.yaml"):
        shutil.copyfile(CHART / "templates" / name, chart / "templates" / name)
    rendered: str = subprocess.check_output(
        ["helm", "template", "onyx", str(chart)], text=True
    )
    for name, text in yaml.safe_load(rendered)["data"].items():
        (directory / name).write_text(text)
    return [
        "--publish",
        "127.0.0.1::1024",
        "--volume",
        f"{directory}:/etc/nginx/conf.d:ro",
        NGINX_IMAGE,
    ]


@pytest.fixture(scope="module", params=[_compose_config, _helm_config])
def nginx(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[str]:
    directory: Path = tmp_path_factory.mktemp("nginx")
    arguments: list[str] = request.param(directory)
    (directory / "mock_api.conf").write_text(MOCK_API)
    (directory / "large.json").write_text(LARGE_BODY)
    directory.chmod(0o755)  # The nginx workers are another user.
    container: str = f"nginx-compression-{uuid4().hex}"
    hosts: list[str] = [
        argument
        for host in UPSTREAM_HOSTS
        for argument in ("--add-host", f"{host}:127.0.0.1")
    ]
    try:
        subprocess.run(
            ["docker", "run", "--detach", "--name", container, *hosts, *arguments],
            check=True,
            capture_output=True,
            timeout=120,
        )
        address: str = subprocess.check_output(
            ["docker", "port", container], text=True
        ).split()[-1]
        deadline: float = time.monotonic() + 20
        while True:
            try:
                assert _get(address, "/nginx-health").status == 200
                break
            except (OSError, http.client.HTTPException):
                if time.monotonic() >= deadline:
                    logs = subprocess.run(
                        ["docker", "logs", container], capture_output=True, text=True
                    )
                    pytest.fail(f"nginx did not start: {logs.stderr}")
                time.sleep(0.2)
        yield address
    finally:
        subprocess.run(["docker", "rm", "--force", container], capture_output=True)


def _get(
    address: str,
    path: str,
    headers: dict[str, str] | None = None,
    method: str = "GET",
) -> http.client.HTTPResponse:
    connection = http.client.HTTPConnection(address, timeout=10)
    connection.request(method, path, headers=headers or {})
    return connection.getresponse()


# A proxy in front of nginx, such as a CDN, sends Via.
@pytest.mark.parametrize("proxy_headers", [{}, {"Via": "1.1 cdn"}])
@pytest.mark.parametrize(
    "path", ["/persona", "/manage/users?page=1", "/chat/get-chat-session/a?limit=20"]
)
def test_listed_route_is_compressed(
    nginx: str, path: str, proxy_headers: dict[str, str]
) -> None:
    response = _get(nginx, f"/api{path}", {**GZIP, **proxy_headers})

    assert response.headers["X-Upstream-Uri"] == path
    assert response.headers["Content-Encoding"] == "gzip"
    assert response.headers["Vary"] == "Accept-Encoding"
    assert gzip.decompress(response.read()).decode() == LARGE_BODY


@pytest.mark.parametrize(
    "path",
    [
        "/manage/credential",
        "/manage/admin/user-group",
        "/manage/admin/connector/status",
        "/admin/llm/provider",
        "/user/pats",
        "/auth/mobile/refresh",
        "/oauth-provider/consent?request=a",
        # Below or beside a listed route.
        "/persona/1",
        "/users/a",
        "/chat/get-chat-session/a/b",
        "/chat/file/a",
        # A listed route with a small answer.
        "/persona?small=1",
    ],
)
def test_other_answer_is_not_compressed(nginx: str, path: str) -> None:
    response = _get(nginx, f"/api{path}", GZIP)

    assert response.status == 200
    assert response.headers["X-Upstream-Uri"] == path
    assert response.headers["Content-Encoding"] is None
    assert response.headers["Content-Length"] == str(len(response.read()))


def test_client_without_gzip_gets_plain_json(nginx: str) -> None:
    response = _get(nginx, "/api/persona")

    assert response.headers["Content-Encoding"] is None
    assert response.headers["Vary"] == "Accept-Encoding"
    assert response.read().decode() == LARGE_BODY


def test_encoded_response_is_not_compressed_again(nginx: str) -> None:
    response = _get(nginx, "/api/persona?encoded=1", GZIP)

    assert response.headers.get_all("Content-Encoding") == ["br"]
    assert response.read().decode() == LARGE_BODY


def test_stream_is_not_buffered_or_compressed(nginx: str) -> None:
    response = _get(nginx, "/api/chat/send-chat-message", GZIP)
    first: bytes = response.read1()

    assert response.headers["Content-Type"] == "text/event-stream"
    assert response.headers["Content-Encoding"] is None
    assert 0 < len(first) < len(LARGE_BODY)
    assert (first + response.read()).decode() == LARGE_BODY


@pytest.mark.parametrize(
    "path, encoding", [("/api/persona", "gzip"), ("/api/chat/file/a", None)]
)
def test_head_has_the_encoding_of_get(
    nginx: str, path: str, encoding: str | None
) -> None:
    for method in ("HEAD", "GET"):
        response = _get(nginx, path, GZIP, method=method)

        assert response.status == 200
        assert response.headers["Content-Encoding"] == encoding


@pytest.mark.parametrize("path", ["/api/persona", "/api/chat/file/a"])
def test_range_is_not_compressed(nginx: str, path: str) -> None:
    part = _get(nginx, path, {**GZIP, "Range": "bytes=0-9"})

    assert part.status == 206
    assert part.headers["Content-Encoding"] is None
    assert part.headers["Content-Range"] == f"bytes 0-9/{len(LARGE_BODY)}"
    assert part.read().decode() == LARGE_BODY[:10]


def test_file_keeps_its_strong_etag(nginx: str) -> None:
    etag = _get(nginx, "/api/chat/file/a", GZIP).headers["ETag"]
    not_modified = _get(nginx, "/api/chat/file/a", {**GZIP, "If-None-Match": etag})

    assert not etag.startswith("W/")
    assert not_modified.status == 304
    assert not_modified.headers["ETag"] == etag
