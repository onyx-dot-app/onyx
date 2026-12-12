"""TEST_INTEGRATION_CATALOG_PATH replaces the bundled catalog file."""

import json
import os
import subprocess
import sys
from pathlib import Path

MOCK_VENDOR_CATALOG = (
    Path(__file__).resolve().parents[3]
    / "integration"
    / "mock_services"
    / "mcp_test_server"
    / "mock_vendor_catalog.json"
)
_PRINT_CATALOG = (
    "import json\n"
    "from onyx.integrations.integration_catalog import CATALOG\n"
    "print(json.dumps({key: [p.url for p in entry.products]"
    " for key, entry in CATALOG.items()}))"
)


def _catalog_urls(path: str | None) -> dict[str, list[str]]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key != "TEST_INTEGRATION_CATALOG_PATH"
    }
    if path is not None:
        env["TEST_INTEGRATION_CATALOG_PATH"] = path
    completed = subprocess.run(
        [sys.executable, "-c", _PRINT_CATALOG],
        cwd=Path(__file__).resolve().parents[4],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    return json.loads(completed.stdout.strip().splitlines()[-1])


def test_the_setting_loads_the_mock_vendor_catalog() -> None:
    assert _catalog_urls(str(MOCK_VENDOR_CATALOG)) == {
        "google_workspace": [
            "http://host.docker.internal:8096/mail/mcp",
            "http://host.docker.internal:8096/files/mcp",
        ]
    }


def test_without_the_setting_the_bundled_catalog_loads() -> None:
    urls = _catalog_urls(None)
    assert "linear" in urls
    assert all("host.docker.internal" not in url for url in urls["google_workspace"])
