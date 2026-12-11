"""Exercise the backend Playwright updater and its diff validator."""

import hashlib
import http.server
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from types import ModuleType
from unittest import mock

SCRIPTS = Path(__file__).parent.resolve()
ROOT = SCRIPTS.parents[1]
LOCKED_FILES = (
    "pyproject.toml",
    "uv.lock",
    "backend/requirements/default.txt",
    "backend/requirements/dev.txt",
)


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        name.replace("-", "_"), SCRIPTS / f"{name}.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


updater = load("update-backend-playwright")


def run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=root, capture_output=True, text=True, check=False)


def bump(path: str, text: str, old: str, new: str) -> str:
    """The file as the updater writes it for a Playwright release `new`."""
    swap = lambda m: hashlib.sha256(m[0].encode()).hexdigest()  # noqa: E731
    if path == "pyproject.toml":
        return text.replace(f'"playwright=={old}"', f'"playwright=={new}"')
    if path == "uv.lock":
        text = text.replace(
            f'{{ name = "playwright", specifier = "=={old}" }}',
            f'{{ name = "playwright", specifier = "=={new}" }}',
        )
        block = re.search(
            r'\[\[package\]\]\nname = "playwright"\n.*?\n\n', text, re.DOTALL
        )
        assert block is not None
        updated = re.sub(r"(?<=sha256:)[0-9a-f]{64}", swap, block[0].replace(old, new))
        return text.replace(block[0], updated)
    block = re.search(
        rf"^playwright=={re.escape(old)} \\\n(?:    --hash.*\n)+", text, re.MULTILINE
    )
    if block is None:
        return text
    updated = re.sub(r"(?<=sha256:)[0-9a-f]{64}", swap, block[0].replace(old, new))
    return text.replace(block[0], updated)


class VerifierTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        run(self.root, "git", "init", "-b", "main")
        run(self.root, "git", "config", "user.name", "Test")
        run(self.root, "git", "config", "user.email", "test@example.com")
        for path in LOCKED_FILES:
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / path, self.root / path)
        (self.root / "README.md").write_text("readme\n")
        run(self.root, "git", "add", ".")
        run(self.root, "git", "commit", "-m", "initial")
        pin = re.search(
            r'"playwright==([0-9.]+)"', (ROOT / "pyproject.toml").read_text()
        )
        assert pin is not None
        self.old = pin[1]

    def update(self, new: str, skip: tuple[str, ...] = ()) -> None:
        for path in LOCKED_FILES:
            if path not in skip:
                target = self.root / path
                target.write_text(bump(path, target.read_text(), self.old, new))

    def verify(self) -> subprocess.CompletedProcess[str]:
        run(self.root, "git", "commit", "-qam", "update")
        return run(
            self.root,
            "python3",
            str(SCRIPTS / "verify-playwright-pin.py"),
            "HEAD~1",
            "HEAD",
        )

    def test_accepts_a_version_increase(self) -> None:
        self.update("999.0.0")
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_accepts_reordered_resolution_markers(self) -> None:
        self.update("999.0.0")
        lock = self.root / "uv.lock"
        lines = lock.read_text().splitlines(keepends=True)
        first = lines.index("resolution-markers = [\n") + 1
        lines[first], lines[first + 1] = lines[first + 1], lines[first]
        lock.write_text("".join(lines))
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_rejects_a_version_decrease(self) -> None:
        self.update("0.0.1")
        self.assertIn("must increase the version", self.verify().stderr)

    def test_accepts_a_change_to_a_package_playwright_depends_on(self) -> None:
        self.update("999.0.0")
        lock = self.root / "uv.lock"
        lock.write_text(
            re.sub(
                r'(name = "greenlet"\nversion = ")[^"]+',
                r"\g<1>0.0.0",
                lock.read_text(),
                count=1,
            )
        )
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stderr)

    def other_package(self) -> str:
        """A package that Playwright does not depend on."""
        default = (self.root / "backend/requirements/default.txt").read_text()
        names = re.findall(r"^([a-z0-9-]+)==", default, re.MULTILINE)
        return next(n for n in names if n not in ("playwright", "greenlet", "pyee"))

    def test_rejects_another_lock_change(self) -> None:
        self.update("999.0.0")
        lock = self.root / "uv.lock"
        name = re.escape(self.other_package())
        lock.write_text(
            re.sub(
                rf'(name = "{name}"\nversion = ")[^"]+',
                r"\g<1>0.0.0",
                lock.read_text(),
                count=1,
            )
        )
        self.assertIn("uv.lock may change only Playwright", self.verify().stderr)

    def test_rejects_another_requirement_change(self) -> None:
        self.update("999.0.0")
        default = self.root / "backend/requirements/default.txt"
        name = self.other_package()
        default.write_text(
            re.sub(
                rf"^{re.escape(name)}==[^ ]+",
                f"{name}==0.0.0",
                default.read_text(),
                count=1,
                flags=re.MULTILINE,
            )
        )
        self.assertIn("default.txt may change only Playwright", self.verify().stderr)

    def test_rejects_a_deleted_requirements_file(self) -> None:
        self.update("999.0.0")
        run(self.root, "git", "rm", "-qf", "backend/requirements/default.txt")
        self.assertIn("must keep every requirements file", self.verify().stderr)

    def test_rejects_a_change_to_an_unhashed_line(self) -> None:
        self.update("999.0.0")
        default = self.root / "backend/requirements/default.txt"
        default.write_text(default.read_text() + "-e ./somewhere\n")
        self.assertIn("default.txt may change only Playwright", self.verify().stderr)

    def test_rejects_another_file(self) -> None:
        self.update("999.0.0")
        (self.root / "README.md").write_text("changed\n")
        self.assertIn("must change only pyproject.toml", self.verify().stderr)

    def test_rejects_a_requirements_file_left_behind(self) -> None:
        self.update("999.0.0", skip=("backend/requirements/dev.txt",))
        self.assertIn("dev.txt must list the Playwright version", self.verify().stderr)

    def test_rejects_requirement_hashes_that_differ_from_the_lock(self) -> None:
        self.update("999.0.0")
        default = self.root / "backend/requirements/default.txt"
        default.write_text(
            re.sub(
                r"(?<=^playwright==999\.0\.0 \\\n    --hash=sha256:)[0-9a-f]{64}",
                "0" * 64,
                default.read_text(),
                flags=re.MULTILINE,
            )
        )
        self.assertIn(
            "default.txt must list the Playwright version and hashes",
            self.verify().stderr,
        )


class RangeHandler(http.server.BaseHTTPRequestHandler):
    """Serve one wheel and honor byte ranges, as PyPI's file host does."""

    body = b""

    def do_GET(self) -> None:
        match = re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers.get("Range", ""))
        if match is None:
            self.send_error(400)
            return
        chunk = self.body[int(match[1]) : int(match[2]) + 1]
        self.send_response(206)
        self.send_header("Content-Length", str(len(chunk)))
        self.end_headers()
        self.wfile.write(chunk)

    def log_message(self, format: str, *args: object) -> None:
        pass


class UpdaterTests(unittest.TestCase):
    def test_reads_the_headless_shell_version_from_a_remote_wheel(self) -> None:
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as wheel:
            wheel.writestr("playwright/driver/package/cli.js", os.urandom(300_000))
            wheel.writestr(
                updater.BROWSERS_JSON,
                json.dumps(
                    {
                        "browsers": [
                            {"name": "chromium", "browserVersion": "150.0.1.2"},
                            {
                                "name": "chromium-headless-shell",
                                "browserVersion": "150.0.1.3",
                            },
                            {"name": "ffmpeg", "revision": "1011"},
                        ]
                    }
                ),
            )
        RangeHandler.body = archive.getvalue()
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), RangeHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}/playwright.whl"
        self.assertEqual(
            updater.chromium_in_wheel(url, len(RangeHandler.body)), "150.0.1.3"
        )

    def run_task(self, latest: str, chromium: dict[str, str]) -> tuple[Path, str]:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        (root / "pyproject.toml").write_text(
            'dependencies = [\n    "playwright==1.65.2",\n    "pytest-playwright==0.7.2",\n]\n'
        )
        (root / "backend/requirements").mkdir(parents=True)
        (root / "backend/requirements/default.txt").write_text("")
        (root / "backend/requirements/dev.txt").write_text("")
        binaries = root / "bin"
        binaries.mkdir()
        (binaries / "uv").write_text('#!/bin/sh\necho "$*" >> "$UV_CALLS"\n')
        (binaries / "uv").chmod(0o755)
        calls = root / "uv-calls"
        calls.touch()
        rationale = root / "rationale.md"
        cwd = Path.cwd()
        os.chdir(root)
        self.addCleanup(os.chdir, cwd)
        with (
            mock.patch.object(updater, "latest_release", return_value=latest),
            mock.patch.object(
                updater, "bundled_chromium", side_effect=chromium.__getitem__
            ),
            mock.patch.dict(
                os.environ,
                {"PATH": f"{binaries}:{os.environ['PATH']}", "UV_CALLS": str(calls)},
            ),
            mock.patch(
                "sys.argv", ["update", "--write", "--rationale-file", str(rationale)]
            ),
        ):
            updater.main()
        return root, calls.read_text()

    def test_bumps_the_pin_and_regenerates_the_lock_and_requirements(self) -> None:
        root, calls = self.run_task(
            "1.66.0", {"1.65.2": "149.0.1.0", "1.66.0": "150.0.1.3"}
        )
        self.assertIn('"playwright==1.66.0"', (root / "pyproject.toml").read_text())
        self.assertIn(
            '"pytest-playwright==0.7.2"', (root / "pyproject.toml").read_text()
        )
        self.assertEqual(
            calls.splitlines(),
            [
                "lock --upgrade-package playwright",
                "export --no-emit-project --no-default-groups --group backend -o backend/requirements/default.txt",
                "export --no-emit-project --no-default-groups --group dev -o backend/requirements/dev.txt",
            ],
        )
        self.assertIn("150.0.1.3", (root / "rationale.md").read_text())

    def test_leaves_the_pin_when_the_bundled_chromium_is_not_newer(self) -> None:
        root, calls = self.run_task(
            "1.65.3", {"1.65.2": "150.0.1.3", "1.65.3": "150.0.1.3"}
        )
        self.assertIn('"playwright==1.65.2"', (root / "pyproject.toml").read_text())
        self.assertEqual(calls, "")
        self.assertFalse((root / "rationale.md").exists())


if __name__ == "__main__":
    unittest.main()
