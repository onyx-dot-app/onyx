"""Update the backend's Playwright when a newer release bundles a newer Chromium.

Task script for reusable-agent-task-pr.yml. It runs in the checkout of the
target branch: it rewrites the pin in pyproject.toml, relocks Playwright, and
exports backend/requirements the way the uv-export pre-commit hooks do.
"""

import argparse
import io
import json
import re
import subprocess
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

PYPI = "https://pypi.org/pypi/playwright"
VERSION = re.compile(r"[0-9]+(?:\.[0-9]+)*")
PIN = re.compile(r'"playwright==([0-9]+(?:\.[0-9]+)*)"')
BROWSERS_JSON = "playwright/driver/package/browsers.json"
# The dependency groups and files of the uv-export pre-commit hooks.
EXPORTS = {
    "backend": "backend/requirements/default.txt",
    "dev": "backend/requirements/dev.txt",
    "ee": "backend/requirements/ee.txt",
    "model_server": "backend/requirements/model_server.txt",
}


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def fetch(request: urllib.request.Request) -> tuple[int, bytes]:
    """The status and body of a request, retried on network errors."""
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310 — PyPI https URLs
                return response.status, response.read()
        except (urllib.error.URLError, TimeoutError):
            if attempt == 2:
                raise
            time.sleep(5 * 2**attempt)
    raise AssertionError("unreachable")


def pypi(path: str) -> Any:
    request = urllib.request.Request(f"{PYPI}{path}/json")  # noqa: S310 — fixed https endpoint
    return json.loads(fetch(request)[1])


def latest_release() -> str:
    releases: dict[str, list[dict[str, Any]]] = pypi("")["releases"]
    return max(
        (
            version
            for version, files in releases.items()
            if VERSION.fullmatch(version) and any(not f["yanked"] for f in files)
        ),
        key=version_key,
    )


class RemoteFile(io.RawIOBase):
    """A remote file read by HTTP range requests, so a wheel is not downloaded."""

    def __init__(self, url: str, size: int) -> None:
        super().__init__()
        self.url = url
        self.size = size
        self.position = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.position

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        origin = {io.SEEK_SET: 0, io.SEEK_CUR: self.position, io.SEEK_END: self.size}
        self.position = origin[whence] + offset
        return self.position

    def readinto(self, buffer: Any) -> int:
        end = min(self.position + len(buffer), self.size)
        if end <= self.position:
            return 0
        status, data = fetch(
            urllib.request.Request(  # noqa: S310 — a file URL PyPI lists
                self.url, headers={"Range": f"bytes={self.position}-{end - 1}"}
            )
        )
        if status != 206:
            raise OSError(f"{self.url} does not serve byte ranges")
        buffer[: len(data)] = data
        self.position += len(data)
        return len(data)


def chromium_in_wheel(url: str, size: int) -> str:
    """The headless shell version in a Playwright wheel's browsers.json."""
    remote = io.BufferedReader(RemoteFile(url, size), buffer_size=1 << 16)
    with zipfile.ZipFile(remote) as wheel:
        browsers = json.loads(wheel.read(BROWSERS_JSON))["browsers"]
    versions = {
        b["name"]: b["browserVersion"] for b in browsers if "browserVersion" in b
    }
    return versions.get("chromium-headless-shell") or versions["chromium"]


def bundled_chromium(version: str) -> str:
    wheel = next(
        f
        for f in pypi(f"/{version}")["urls"]
        if f["packagetype"] == "bdist_wheel" and not f["yanked"]
    )
    return chromium_in_wheel(wheel["url"], wheel["size"])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", required=True)
    parser.add_argument("--rationale-file", type=Path, required=True)
    args = parser.parse_args()

    pyproject = Path("pyproject.toml")
    text = pyproject.read_text()
    pins = PIN.findall(text)
    if len(pins) != 1:
        raise SystemExit("pyproject.toml must pin playwright exactly once")
    current = pins[0]
    latest = latest_release()
    if version_key(latest) <= version_key(current):
        return
    current_chromium, latest_chromium = (
        bundled_chromium(current),
        bundled_chromium(latest),
    )
    if version_key(latest_chromium) <= version_key(current_chromium):
        print(f"Playwright {latest} bundles no newer Chromium than {current_chromium}")
        return

    pyproject.write_text(PIN.sub(f'"playwright=={latest}"', text))
    subprocess.run(["uv", "lock", "--upgrade-package", "playwright"], check=True)
    for group, output in EXPORTS.items():
        if Path(output).exists():
            subprocess.run(
                [
                    "uv",
                    "export",
                    "--no-emit-project",
                    "--no-default-groups",
                    "--group",
                    group,
                    "-o",
                    output,
                ],
                check=True,
            )
    args.rationale_file.write_text(
        f"\nUpdate Playwright from {current} to {latest}. Its Chromium headless shell "
        f"goes from {current_chromium} to {latest_chromium}. The backend image audit "
        "scans this browser, so a critical advisory in the old build blocks releases "
        "until this merges.\n"
    )


if __name__ == "__main__":
    main()
