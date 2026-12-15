"""Check the image resolver's report and gate boundary, and the sandbox browser pin update."""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path

SCRIPT = Path(__file__).with_name("base-image-ref.sh")
BACKEND_BROWSER = "/app/.cache/ms-playwright/browser.cdx.json"
SANDBOX_BROWSER = "/opt/chrome/browser.cdx.json"
# The browser audit arguments each gated os stage passes after its image.
BROWSER_AUDITS = {
    "backend": BACKEND_BROWSER,
    "sandbox": f"{SANDBOX_BROWSER} --require-stable",
}


def resolve_image(
    component: str, browser_status: int, gate: bool
) -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        scripts = root / ".github/scripts"
        scripts.mkdir(parents=True)
        shutil.copyfile(SCRIPT, scripts / SCRIPT.name)
        (scripts / "audit-browser-sbom.sh").write_text(
            f'echo "browser audit ran: $*" >&2\nexit {browser_status}\n'
        )
        docker = root / "docker"
        docker.write_text('#!/bin/sh\n[ "$1" = build ] || exit 99\n')
        docker.chmod(0o755)
        arguments = ["bash", str(scripts / SCRIPT.name), component]
        if not gate:
            arguments.append("--report")
        return subprocess.run(
            arguments,
            cwd=root,
            env={**os.environ, "PATH": f"{root}{os.pathsep}{os.environ['PATH']}"},
            capture_output=True,
            text=True,
            check=False,
        )


def grype_match(
    vulnerability: str, severity: str, related: str | None = None
) -> dict[str, object]:
    return {
        "vulnerability": {"id": vulnerability, "severity": severity},
        "relatedVulnerabilities": [{"id": related}] if related else [],
        "artifact": {"name": "chrome", "version": "1", "type": "UnknownPackage"},
    }


def audit_browser(
    version: str,
    sbom: str,
    *flags: str,
    stable: str | None = None,
    cpe: str | None = "matching",
    matches: list[dict[str, object]] | None = None,
    ignores: Sequence[dict[str, str]] | None = (),
    ignore_url: str | None = "",
) -> subprocess.CompletedProcess[str]:
    """Run the browser audit against a fake image, Grype, allowlist and Chrome feed.

    cpe "matching" means the inventory's correct CPE and None leaves it out. ignores
    None makes the allowlist unreadable. ignore_url "" points the audit at the
    fake allowlist file, and None keeps its default S3 location, served by a
    fake aws.
    """
    with tempfile.TemporaryDirectory() as directory:
        root: Path = Path(directory)
        component: dict[str, str] = {"name": "chrome", "version": version}
        if cpe == "matching":
            cpe = f"cpe:2.3:a:google:chrome:{version}:*:*:*:*:*:*:*"
        if cpe is not None:
            component["cpe"] = cpe
        inventory: Path = root / "browser.cdx.json"
        inventory.write_text(json.dumps({"components": [component]}))
        report: Path = root / "report.json"
        report.write_text(json.dumps({"matches": matches or []}))
        allowlist: Path = root / "ignores.json"
        if ignores is not None:
            allowlist.write_text(json.dumps({"ignores": list(ignores)}))
        fakes: dict[str, str] = {
            "docker": 'case "$1" in\n'
            "create) echo test-container;;\n"
            'cp) [ "$2" = "test-container:$TEST_SBOM" ] && cp "$TEST_INVENTORY" "$3";;\n'
            'run) echo "grype ran" >&2; cat "$TEST_REPORT";;\n'
            "rm) ;;\n"
            "*) exit 99;;\nesac",
            "aws": 'echo "aws $*" >&2\ncp "$TEST_ALLOWLIST" "$5"',
            "curl": "echo '"
            + json.dumps({"channels": {"Stable": {"version": stable or version}}})
            + "'",
        }
        for name, body in fakes.items():
            executable: Path = root / name
            executable.write_text(f"#!/bin/sh\n{body}\n")
            executable.chmod(0o755)
        env: dict[str, str] = {
            **os.environ,
            "PATH": f"{root}{os.pathsep}{os.environ['PATH']}",
            "TEST_SBOM": sbom,
            "TEST_INVENTORY": str(inventory),
            "TEST_REPORT": str(report),
            "TEST_ALLOWLIST": str(allowlist),
        }
        env.pop("AUDIT_IGNORE_URL", None)
        if ignore_url is not None:
            env["AUDIT_IGNORE_URL"] = ignore_url or str(allowlist)
        return subprocess.run(
            [
                "bash",
                str(SCRIPT.with_name("audit-browser-sbom.sh")),
                "test-image",
                sbom,
                *flags,
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )


INSTALLER = (
    SCRIPT.parents[2]
    / "backend/onyx/server/features/build/sandbox/image/install-browser.sh"
)
ARCHIVES = {"linux64": b"amd64 archive", "linux-arm64": b"arm64 archive"}


def update_browser(installer: Path, stable: str) -> subprocess.CompletedProcess[str]:
    """Run the pin update against a fake Chrome for Testing."""
    root = installer.parent
    stable_response = json.dumps({"channels": {"Stable": {"version": stable}}})
    cases = "".join(
        f"*/{stable}/{platform}/chrome-{platform}.zip) printf '{body.decode()}'; exit 0;;\n"
        for platform, body in ARCHIVES.items()
    )
    curl = root / "curl"
    curl.write_text(
        '#!/bin/sh\nfor arg in "$@"; do case "$arg" in\n'
        f"*/last-known-good-versions.json) echo '{stable_response}'; exit 0;;\n"
        f"{cases}"
        "esac; done\nexit 22\n"
    )
    curl.chmod(0o755)
    return subprocess.run(
        ["bash", str(SCRIPT.with_name("update-sandbox-browser.sh")), str(installer)],
        env={**os.environ, "PATH": f"{root}{os.pathsep}{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=False,
    )


class BrowserUpdateTests(unittest.TestCase):
    def test_a_stale_pin_moves_to_stable_with_both_archive_hashes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            installer = Path(directory) / INSTALLER.name
            shutil.copyfile(INSTALLER, installer)
            before = installer.read_text().splitlines()

            result = update_browser(installer, "999.0.1.2")

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "999.0.1.2")
            after = installer.read_text().splitlines()
            changed = [
                new for old, new in zip(before, after, strict=True) if old != new
            ]
            self.assertEqual(
                changed,
                [
                    "version=999.0.1.2",
                    f"    checksum={hashlib.sha256(ARCHIVES['linux64']).hexdigest()}",
                    f"    checksum={hashlib.sha256(ARCHIVES['linux-arm64']).hexdigest()}",
                ],
            )

            # A current pin is a no-op: nothing changes and nothing prints.
            result = update_browser(installer, "999.0.1.2")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "")
            self.assertEqual(installer.read_text().splitlines(), after)

    def test_an_installer_missing_a_pin_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            installer = Path(directory) / INSTALLER.name
            arm64_pin = [
                line
                for line in INSTALLER.read_text().splitlines()
                if "checksum=" in line
            ][1]
            installer.write_text(INSTALLER.read_text().replace(arm64_pin + "\n", ""))

            result = update_browser(installer, "999.0.1.2")

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Could not pin", result.stderr)


class ImageResolverTests(unittest.TestCase):
    def test_browser_inventory_requires_the_version_specific_chrome_cpe(self) -> None:
        version = "157.0.8103.38"
        expected_cpe = f"cpe:2.3:a:google:chrome:{version}:*:*:*:*:*:*:*"
        for cpe in (
            None,
            "",
            expected_cpe.replace("google", "other"),
            expected_cpe.replace(version, "156.0.8078.79"),
            expected_cpe,
        ):
            with self.subTest(cpe=cpe):
                result = audit_browser(
                    version,
                    SANDBOX_BROWSER,
                    "--require-stable",
                    stable=version,
                    cpe=cpe,
                )
                if cpe == expected_cpe:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("grype ran", result.stderr)
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertNotIn("grype ran", result.stderr)

    def test_browser_audit_explains_each_failure_before_the_scan(self) -> None:
        version = "157.0.8103.38"
        for name, cpe, stable, diagnostic in (
            ("no CPE", None, version, "Invalid browser inventory"),
            (
                "unreadable stable version",
                "matching",
                "unknown",
                "Could not read the current stable Chrome version",
            ),
            ("stale browser", "matching", "158.0.0.0", "is older than current stable"),
        ):
            with self.subTest(name):
                result = audit_browser(
                    version,
                    SANDBOX_BROWSER,
                    "--require-stable",
                    stable=stable,
                    cpe=cpe,
                )
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(diagnostic, result.stderr)
                self.assertNotIn("grype ran", result.stderr)

    def test_the_stable_chrome_check_accepts_stable_or_newer(self) -> None:
        for stable, passes in (
            ("157.0.8103.38", True),
            ("157.0.8103.9", True),
            ("156.0.9999.99", True),
            ("157.0.8103.40", False),
            ("158.0.0.0", False),
        ):
            with self.subTest(stable=stable):
                result = audit_browser(
                    "157.0.8103.38",
                    SANDBOX_BROWSER,
                    "--require-stable",
                    stable=stable,
                )
                self.assertEqual(result.returncode == 0, passes, result.stderr)
                self.assertEqual("grype ran" in result.stderr, passes)

    def test_the_stable_chrome_check_is_opt_in(self) -> None:
        for flags, passes in (((), True), (("--require-stable",), False)):
            with self.subTest(flags=flags):
                result = audit_browser(
                    "145.0.7632.6", BACKEND_BROWSER, *flags, stable="999.0.0.0"
                )
                self.assertEqual(result.returncode == 0, passes, result.stderr)
                self.assertEqual("grype ran" in result.stderr, passes)

    def test_only_allowlisted_critical_findings_pass(self) -> None:
        critical: dict[str, object] = grype_match(
            "CVE-2026-1", "Critical", related="GHSA-1"
        )
        high: dict[str, object] = grype_match("CVE-2026-2", "High")
        for name, matches, ignores, passes in (
            ("no findings", [], [], True),
            ("below critical", [high], [], True),
            ("critical", [critical, high], [], False),
            ("allowlisted id", [critical], [{"id": "cve-2026-1"}], True),
            ("allowlisted related id", [critical], [{"id": "GHSA-1"}], True),
            ("other id", [critical], [{"id": "CVE-2026-2"}], False),
            (
                "expired entry",
                [critical],
                [{"id": "CVE-2026-1", "expires": "2000-01-01"}],
                False,
            ),
            (
                "entry valid through a later date",
                [critical],
                [{"id": "CVE-2026-1", "expires": "2999-01-01"}],
                True,
            ),
            (
                "entry for another ecosystem",
                [critical],
                [{"id": "CVE-2026-1", "ecosystem": "npm"}],
                False,
            ),
            (
                "entry for the browser's ecosystem",
                [critical],
                [{"id": "CVE-2026-1", "ecosystem": "unknownpackage"}],
                True,
            ),
            ("unreadable allowlist", [critical], None, False),
        ):
            with self.subTest(name):
                result: subprocess.CompletedProcess[str] = audit_browser(
                    "159.0.8154.6", BACKEND_BROWSER, matches=matches, ignores=ignores
                )
                self.assertEqual(result.returncode == 0, passes, result.stderr)
                self.assertIn("grype ran", result.stderr)

    def test_the_allowlist_comes_from_the_audit_s3_location(self) -> None:
        result: subprocess.CompletedProcess[str] = audit_browser(
            "159.0.8154.6",
            BACKEND_BROWSER,
            matches=[grype_match("CVE-2026-1", "Critical")],
            ignores=[{"id": "CVE-2026-1"}],
            ignore_url=None,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "aws s3 cp --quiet s3://onyx-internal-tools/audit/ignores.json",
            result.stderr,
        )

    def test_release_collects_os_reports_before_failing_the_browser_gate(self) -> None:
        workflow = SCRIPT.parent.parent / "workflows/deployment.yml"
        lines = workflow.read_text().splitlines()
        step = lines.index("      - name: Run base image audit")
        start = lines.index("        run: |", step) + 1
        commands: list[str] = []
        for line in lines[start:]:
            if line and not line.startswith("          "):
                break
            commands.append(line[10:])

        for browser_status in (0, 1, 2):
            with (
                self.subTest(browser_status=browser_status),
                tempfile.TemporaryDirectory() as directory,
            ):
                root = Path(directory)
                scripts = root / ".github/scripts"
                scripts.mkdir(parents=True)
                resolver = scripts / SCRIPT.name
                shutil.copyfile(SCRIPT, resolver)
                resolver.chmod(0o755)
                (scripts / "audit-browser-sbom.sh").write_text(
                    f'echo "browser audit ran: $*" >&2\nexit {browser_status}\n'
                )
                for name, body in {
                    "docker": '[ "$1" = build ] || exit 99',
                    "uv": 'echo \'{"version":"2.1.0","runs":[]}\'',
                }.items():
                    executable = root / name
                    executable.write_text(f"#!/bin/sh\n{body}\n")
                    executable.chmod(0o755)
                result = subprocess.run(
                    ["bash", "-e", "-o", "pipefail", "-c", "\n".join(commands)],
                    cwd=root,
                    env={
                        **os.environ,
                        "PATH": f"{root}{os.pathsep}{os.environ['PATH']}",
                        "DHI_NODE_BUILD_ARGS": "NODE_RUNTIME_IMAGE=web:fixture",
                        "DHI_PYTHON_BUILD_ARGS": "PYTHON_RUNTIME_IMAGE=model:fixture",
                    },
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(
                    result.returncode, int(browser_status != 0), result.stderr
                )
                self.assertIn(
                    f"browser audit ran: onyx-backend-os:audit {BACKEND_BROWSER}\n",
                    result.stderr,
                )
                self.assertIn(
                    f"browser audit ran: onyx-sandbox-os:audit {SANDBOX_BROWSER} --require-stable\n",
                    result.stderr,
                )
                for component in ("web", "model-server", "backend", "sandbox"):
                    report = root / f"image-audit-{component}.sarif"
                    self.assertEqual(json.loads(report.read_text())["version"], "2.1.0")

    def test_report_collection_does_not_run_the_browser_gate(self) -> None:
        for component in BROWSER_AUDITS:
            for status in (1, 2, 3):
                with self.subTest(component=component, browser_status=status):
                    result = resolve_image(component, status, gate=False)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(
                        result.stdout.strip(), f"onyx-{component}-os:audit"
                    )
                    self.assertNotIn("browser audit ran", result.stderr)

    def test_browser_failures_cannot_be_mistaken_for_unknown_components(self) -> None:
        for component in BROWSER_AUDITS:
            for status in (1, 2, 3):
                with self.subTest(component=component, browser_status=status):
                    result = resolve_image(component, status, gate=True)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertEqual(result.stdout, "")
                    self.assertIn("browser audit ran", result.stderr)

    def test_clean_browser_gate_returns_the_image(self) -> None:
        for component, arguments in BROWSER_AUDITS.items():
            with self.subTest(component=component):
                result = resolve_image(component, 0, gate=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), f"onyx-{component}-os:audit")
                self.assertEqual(
                    result.stderr,
                    f"browser audit ran: onyx-{component}-os:audit {arguments}\n",
                )

    def test_unknown_component_keeps_its_distinct_exit_status(self) -> None:
        result = resolve_image("unknown", 0, gate=True)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertNotIn("browser audit ran", result.stderr)


if __name__ == "__main__":
    unittest.main()
