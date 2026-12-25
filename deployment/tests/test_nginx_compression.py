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

LARGE_BODY: str = "x" * 2000
# A stand-in API server in the same container, on the port that the configs use.
MOCK_API: str = f"""
server {{
    listen 127.0.0.1:8080;
    add_header ETag '"tag"';
    add_header X-Upstream-Uri $request_uri;
    default_type application/json;
    location / {{ return 200 "{LARGE_BODY}"; }}
    location = /small {{ return 200 "[]"; }}
    location = /stream {{ default_type text/event-stream; return 200 "{LARGE_BODY}"; }}
    location = /csv {{ default_type text/csv; return 200 "{LARGE_BODY}"; }}
    # The headers of a parsed spreadsheet preview.
    location = /preview {{
        add_header ETag 'W/"tag"';
        add_header Vary "Cookie, Accept-Encoding";
        if ($http_if_none_match) {{ return 304; }}
        return 200 "{LARGE_BODY}";
    }}
    location = /encoded {{ add_header Content-Encoding br; return 200 "{LARGE_BODY}"; }}
}}
"""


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
    address: str, path: str, headers: dict[str, str] | None = None
) -> http.client.HTTPResponse:
    connection = http.client.HTTPConnection(address, timeout=5)
    connection.request("GET", path, headers=headers or {})
    return connection.getresponse()


# A proxy in front of nginx, such as a CDN, sends Via.
@pytest.mark.parametrize("proxy_headers", [{}, {"Via": "1.1 cdn"}])
@pytest.mark.parametrize("path", ["/api/persona", "/openapi.json"])
def test_large_json_is_compressed(
    nginx: str, path: str, proxy_headers: dict[str, str]
) -> None:
    response = _get(nginx, path, {"Accept-Encoding": "gzip", **proxy_headers})

    assert response.headers["Content-Encoding"] == "gzip"
    assert response.headers["Vary"] == "Accept-Encoding"
    assert response.headers["ETag"] == 'W/"tag"'
    assert gzip.decompress(response.read()).decode() == LARGE_BODY


def test_not_modified_matches_the_compressed_response(nginx: str) -> None:
    accept = {"Accept-Encoding": "gzip"}
    response = _get(nginx, "/api/preview", accept)
    etag = response.headers["ETag"]
    not_modified = _get(nginx, "/api/preview", {**accept, "If-None-Match": etag})

    assert response.headers["Content-Encoding"] == "gzip"
    assert not_modified.status == 304
    assert not_modified.headers["ETag"] == etag
    for headers in (response.headers, not_modified.headers):
        assert "Accept-Encoding" in ", ".join(headers.get_all("Vary", []))


def test_client_without_gzip_gets_plain_json(nginx: str) -> None:
    response = _get(nginx, "/api/persona")

    assert response.headers["Content-Encoding"] is None
    assert response.headers["Vary"] == "Accept-Encoding"
    assert response.read().decode() == LARGE_BODY


@pytest.mark.parametrize(
    "path, upstream_uri",
    [
        ("/api/small", "/small"),
        ("/api/stream", "/stream"),
        ("/api/csv", "/csv"),
        ("/api/auth/mobile/refresh", "/auth/mobile/refresh"),
        ("/api/oauth-provider/consent?request=a", "/oauth-provider/consent?request=a"),
    ],
)
def test_response_is_not_compressed(nginx: str, path: str, upstream_uri: str) -> None:
    response = _get(nginx, path, {"Accept-Encoding": "gzip"})

    assert response.status == 200
    assert response.headers["X-Upstream-Uri"] == upstream_uri
    assert response.headers["Content-Encoding"] is None
    assert response.headers["Content-Length"] == str(len(response.read()))


def test_encoded_response_is_not_compressed_again(nginx: str) -> None:
    response = _get(nginx, "/api/encoded", {"Accept-Encoding": "gzip, br"})

    assert response.headers.get_all("Content-Encoding") == ["br"]
    assert response.read().decode() == LARGE_BODY
