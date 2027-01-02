"""Check the image resolver's report and gate boundary, and the sandbox browser pin update."""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("base-image-ref.sh")
DOCKER_STUB = """case "$*" in
  "build "*|"buildx bake -f deployment/craft-runtime/docker-bake.hcl --load "*"runtime"|"pull "*) ;;
  *) exit 99 ;;
esac"""


def resolve_image(
    component: str, browser_status: int
) -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        scripts = root / ".github/scripts"
        scripts.mkdir(parents=True)
        shutil.copyfile(SCRIPT, scripts / SCRIPT.name)
        (scripts / "audit-sandbox-browser.sh").write_text(
            f'echo "browser audit ran" >&2\nexit {browser_status}\n'
        )
        docker = root / "docker"
        docker.write_text(f"#!/bin/sh\n{DOCKER_STUB}\n")
        docker.chmod(0o755)
        return subprocess.run(
            ["bash", str(scripts / SCRIPT.name), component],
            cwd=root,
            env={**os.environ, "PATH": f"{root}{os.pathsep}{os.environ['PATH']}"},
            capture_output=True,
            text=True,
            check=False,
        )


INSTALLER = SCRIPT.parents[2] / "deployment/craft-runtime/install-browser.sh"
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

    def test_a_stable_rollback_does_not_downgrade_the_pin(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            installer = Path(directory) / INSTALLER.name
            shutil.copyfile(INSTALLER, installer)
            before = installer.read_text()

            result = update_browser(installer, "1.0.0.0")

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "")
            self.assertEqual(installer.read_text(), before)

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
    def test_release_audits(self) -> None:
        workflow = (SCRIPT.parent.parent / "workflows/deployment.yml").read_text()
        runtime = workflow.split("  publish-sandbox-runtime:\n", 1)[1].split(
            "  publish-sandbox-host-agent:\n", 1
        )[0]
        self.assertEqual(
            workflow.count("uses: ./.github/workflows/build-ods-audit.yml"), 1
        )
        self.assertIn("uses: ./.github/actions/audit-sandbox-host-agent", workflow)
        self.assertIn("uses: ./.github/actions/audit-sandbox-rootfs", workflow)
        self.assertNotIn("ods-audit", runtime)
        self.assertLess(
            runtime.index("check-container.sh"), runtime.index("publish_runtime ")
        )
        self.assertIn("needs.audit-gate.result == 'failure'", workflow)
        runtime_ref = "onyxdotapp/craft-runtime@sha256:" + "a" * 64
        container_ref = "onyxdotapp/craft-runtime@sha256:" + "b" * 64
        container_arm64_ref = "onyxdotapp/craft-runtime@sha256:" + "c" * 64
        for step, images in (
            (
                "Run base image audit",
                ["web:fixture", "model:fixture", "onyx-backend-os:audit"],
            ),
            (
                "Audit sandbox images",
                [
                    runtime_ref,
                    container_arm64_ref,
                    container_ref,
                ],
            ),
        ):
            block = workflow.split(f"      - name: {step}\n", 1)[1].split(
                "\n      - ", 1
            )[0]
            commands = textwrap.dedent(block.split("        run: |\n", 1)[1])
            failures = ["", *images]
            if step == "Audit sandbox images":
                failures.append("empty-report")
            for failure in failures:
                with (
                    self.subTest(step=step, failure=failure),
                    tempfile.TemporaryDirectory() as directory,
                ):
                    root = Path(directory)
                    scripts = root / ".github/scripts"
                    scripts.mkdir(parents=True)
                    shutil.copy(SCRIPT.with_name("runtime-tags.sh"), scripts)
                    shutil.copyfile(SCRIPT, scripts / SCRIPT.name)
                    (scripts / SCRIPT.name).chmod(0o755)
                    for name, body in {
                        "docker": DOCKER_STUB,
                        "ods-audit": """echo "$*" >> calls
if [ "$FAIL_IMAGE" = empty-report ] && [ "$2" = "$CONTAINER_IMAGE" ]; then exit 2; fi
echo '{"version":"2.1.0","runs":[{"results":[{"locations":[{"physicalLocation":{"artifactLocation":{"uri":"image"}}}]}]}]}'
[ "$2" != "$FAIL_IMAGE" ]""",
                    }.items():
                        executable = root / name
                        executable.write_text(f"#!/bin/sh\n{body}\n")
                        executable.chmod(0o755)
                    result = subprocess.run(
                        ["bash", "-eo", "pipefail", "-c", commands],
                        cwd=root,
                        env={
                            **os.environ,
                            "PATH": f"{root}{os.pathsep}{os.environ['PATH']}",
                            "RUNNER_TEMP": directory,
                            "FAIL_IMAGE": failure,
                            "TEST_RUN": "false",
                            "RUNTIME_DIGEST": runtime_ref.split("@")[1],
                            "CONTAINER_DIGEST": container_ref.split("@")[1],
                            "CONTAINER_ARM64_DIGEST": container_arm64_ref.split("@")[1],
                            "CONTAINER_IMAGE": container_ref,
                            "DHI_NODE_BUILD_ARGS": "NODE_RUNTIME_IMAGE=web:fixture",
                            "DHI_PYTHON_BUILD_ARGS": "PYTHON_RUNTIME_IMAGE=model:fixture",
                        },
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(result.returncode == 0, not failure, result.stderr)
                    calls = (root / "calls").read_text().splitlines()
                    self.assertEqual([call.split()[1] for call in calls], images)
                    for call in calls:
                        self.assertIn("--fail-on=critical", call)
                        self.assertIn("--strict", call)
                    if step == "Audit sandbox images":
                        self.assertNotIn("--sandbox-npm", calls[0])
                        self.assertNotIn("--sbom", calls[0])
                        for call in calls[1:]:
                            self.assertIn("--sandbox-npm", call)
                            self.assertIn("--sbom /opt/chrome/browser.cdx.json", call)
                            self.assertIn(
                                "--update-policy s3://onyx-internal-tools/audit/updates.json",
                                call,
                            )
                        if failure == "empty-report":
                            continue
                        report = json.loads(
                            (root / "image-audit-sandbox.sarif").read_text()
                        )
                        self.assertIn(
                            "deployment/craft-runtime/Dockerfile", json.dumps(report)
                        )
                    else:
                        for component in ("web", "model-server", "backend"):
                            report = root / f"image-audit-{component}.sarif"
                            self.assertEqual(
                                json.loads(report.read_text())["version"], "2.1.0"
                            )

    def test_resolver_only_resolves_the_image(self) -> None:
        result = resolve_image("sandbox", 1)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "onyx-sandbox:audit")
        self.assertNotIn("browser audit ran", result.stderr)

    def test_craft_fc_host_agent_resolves_to_the_built_image(self) -> None:
        result = resolve_image("craft-fc-host-agent", 0)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "onyx-craft-fc-host-agent:audit")

    def test_unknown_component_keeps_its_distinct_exit_status(self) -> None:
        result = resolve_image("unknown", 0)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertNotIn("browser audit ran", result.stderr)


if __name__ == "__main__":
    unittest.main()
