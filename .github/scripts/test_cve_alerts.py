"""Exercise CVE image selection and the report boundary before issue sync."""

import json
import os
import re
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).parents[1] / "workflows/cve-alerts.yml"
IMAGES = {
    "web",
    "backend",
    "model-server",
    "node-images",
    "sandbox-runtime",
    "sandbox-container",
    "craft-fc-host-agent",
    "sandbox-rootfs",
    "craft-fc",
}


def commands(step: str) -> str:
    workflow = WORKFLOW.read_text()
    block = workflow.split(f"      - name: {step}\n", 1)[1].split("\n      - ", 1)[0]
    return textwrap.dedent(block.split("        run: |\n", 1)[1])


class CVEAlertsTests(unittest.TestCase):
    def test_scan_matrix(self) -> None:
        workflow = (
            WORKFLOW.read_text()
            .split("  scan-images:\n", 1)[1]
            .split("    steps:", 1)[0]
        )
        components = re.findall(r"- component: (\S+)", workflow)
        self.assertCountEqual(components, IMAGES)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            resolver = root / ".github/scripts/base-image-ref.sh"
            resolver.parent.mkdir(parents=True)
            resolver.write_text('#!/bin/bash\necho "fixture:$1"\n')
            resolver.chmod(0o755)
            scanner = root / "ods-audit"
            scanner.write_text("""#!/bin/bash
echo "$*" >> args
echo '{"blocking":[]}'
# A completed scan can return a nonzero verdict.
test "$1" = node-images
""")
            scanner.chmod(0o755)
            for component in components:
                with self.subTest(component=component):
                    (root / "args").write_text("")
                    subprocess.run(
                        [
                            "bash",
                            "-eo",
                            "pipefail",
                            "-c",
                            commands("Scan the image or its pinned components"),
                        ],
                        cwd=root,
                        env={
                            **os.environ,
                            "RUNNER_TEMP": folder,
                            "COMPONENT": component,
                        },
                        check=True,
                    )
                    self.assertTrue((root / f"image-{component}.json").is_file())
                    args = (root / "args").read_text()
                    self.assertEqual(
                        "/opt/chrome/browser.cdx.json" in args,
                        component == "sandbox-container",
                    )
                    self.assertEqual(
                        "--sandbox-npm" in args, component == "sandbox-container"
                    )
                    if component == "sandbox-container":
                        self.assertTrue((root / "image-sandbox-npm.json").is_file())
                        self.assertEqual(args.count("--sandbox-npm"), 1)
                        self.assertIn("--sbom-only", args)
                    self.assertNotIn("--update-policy", args)
                    if component == "craft-fc":
                        self.assertIn("craft-fc --fail-on=high", args)
                    elif component != "node-images":
                        target = (
                            "sandbox" if component == "sandbox-runtime" else component
                        )
                        self.assertIn(f"image fixture:{target} ", args)
                        self.assertIn("--strict", args)

    def test_image_triage(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            gh = root / "gh"
            gh.write_text("""#!/bin/bash
echo '[{"number":1,"title":"Bump tar from 1 to 2","headRefName":"app"}]'
""")
            gh.chmod(0o755)
            for branch, only in [("main", True), ("release/v1", True), ("main", False)]:
                subprocess.run(
                    ["bash", "-eo", "pipefail", "-c", commands("Pick the base branch")],
                    cwd=root,
                    env={
                        **os.environ,
                        "RUNNER_TEMP": folder,
                        "GITHUB_OUTPUT": str(root / "out"),
                        "PATH": folder + os.pathsep + os.environ["PATH"],
                        "PACKAGE": "tar",
                        "ECOSYSTEM": "npm",
                        "GITHUB_REF_NAME": branch,
                        "ALERT": json.dumps({"image_only": only}),
                    },
                    check=True,
                )
                self.assertEqual(
                    json.loads((root / "triage/base.json").read_text()),
                    {"ref": branch, "pr": None} if only else {"ref": "app", "pr": 1},
                )

    def test_independent_container_reports(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            resolver = root / ".github/scripts/base-image-ref.sh"
            resolver.parent.mkdir(parents=True)
            resolver.write_text("#!/bin/bash\necho fixture\n")
            resolver.chmod(0o755)
            scanner = root / "ods-audit"
            scanner.write_text("""#!/bin/bash
if [[ "$*" == *"$FAIL"* ]]; then exit 1; fi
echo '{"blocking":[]}'
""")
            scanner.chmod(0o755)
            for flag, valid, invalid in [
                ("--sandbox-npm", "container", "npm"),
                ("/opt/chrome", "npm", "container"),
            ]:
                result = subprocess.run(
                    [
                        "bash",
                        "-eo",
                        "pipefail",
                        "-c",
                        commands("Scan the image or its pinned components"),
                    ],
                    cwd=root,
                    env={
                        **os.environ,
                        "RUNNER_TEMP": folder,
                        "COMPONENT": "sandbox-container",
                        "FAIL": flag,
                    },
                    check=False,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue((root / f"image-sandbox-{valid}.json").is_file())
                self.assertFalse((root / f"image-sandbox-{invalid}.json").exists())

    def test_partial_sync_preserves_issues(self) -> None:
        workflow = WORKFLOW.read_text()
        command = commands("Sync tracking issues")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            results = root / "results"
            results.mkdir()
            scanner = root / "ods-audit"
            scanner.write_text("""#!/bin/bash
printf '%s\\n' "$@" > args
echo '[{"key":"npm/example","advisories":[{"id":"test"}]}]' | tee failing.json
""")
            scanner.chmod(0o755)
            reports = [
                "deps.json",
                "image-sandbox-npm.json",
                *(f"image-{name}.json" for name in sorted(IMAGES)),
            ]
            for name in reports:
                (results / name).write_text('{"blocking":null}')
            (results / "extra.json").write_text('{"blocking":[]}')

            def sync(complete: bool, missing: str = "") -> None:
                output = root / "outputs"
                output.write_text("")
                subprocess.run(
                    ["bash", "-eo", "pipefail", "-c", command],
                    cwd=root,
                    env={
                        **os.environ,
                        "GITHUB_REF_NAME": "main",
                        "DRY_RUN": "true",
                        "RUNNER_TEMP": folder,
                        "GITHUB_OUTPUT": str(output),
                        "GITHUB_STEP_SUMMARY": str(root / "summary"),
                        "SCANS_PASSED": "true" if complete else "false",
                    },
                    capture_output=True,
                    text=True,
                    check=True,
                )
                args = (root / "args").read_text().splitlines()
                self.assertCountEqual(
                    [args[i + 1] for i, arg in enumerate(args) if arg == "--results"],
                    [f"results/{name}" for name in reports if name != missing],
                )
                self.assertIn("--dry-run", args)
                self.assertIn("npm/example", output.read_text())
                self.assertEqual("--keep-open" in args, bool(missing) or not complete)
                self.assertIn(
                    f"incomplete={str(bool(missing) or not complete).lower()}",
                    output.read_text(),
                )

            sync(True)
            sync(False)
            for name in reports:
                with self.subTest(name=name):
                    path = results / name
                    path.unlink()
                    sync(True, name)
                    path.write_text('{"blocking":[]}')
            for bad in ("", "{}", "invalid", '{"blocking":false}'):
                (results / "deps.json").write_text(bad)
                sync(False, "deps.json")
            for name in reports:
                (results / name).unlink()
            (root / "args").unlink()
            with self.assertRaises(subprocess.CalledProcessError):
                sync(False)
            self.assertFalse((root / "args").exists())
        self.assertNotIn('ISSUE_REFERENCE: "Closes #', workflow)
        self.assertIn("!cancelled() && needs.build-audit.result == 'success'", workflow)
        self.assertIn("steps.sync.outputs.incomplete == 'true'", workflow)

    def test_reused_cherry_pick(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "triage").mkdir()
            (root / "triage/note.md").write_text("New note\n")
            pr = root / "body"
            pr.write_text("Original\nCloses #123\nCloses #12\n")
            script = commands("Cherry-pick the fix from main")
            script = script[script.index('test -n "${url}"') :]
            for _ in range(2):
                subprocess.run(
                    [
                        "bash",
                        "-eo",
                        "pipefail",
                        "-c",
                        """gh() {
  if [[ "$2" == view ]]; then cat body; else cp cp-body.md body; fi
}
"""
                        + script,
                    ],
                    cwd=root,
                    env={
                        **os.environ,
                        "RUNNER_TEMP": folder,
                        "url": "test",
                        "ISSUE": "12",
                        "ISSUE_REFERENCE": "Tracking issue #12.",
                        "REVIEWER": "test",
                        "GITHUB_OUTPUT": str(root / "out"),
                    },
                    check=True,
                )
            self.assertIn("Original\nCloses #123\n", pr.read_text())
            self.assertNotIn("Closes #12\n", pr.read_text())
            self.assertEqual(pr.read_text().count("New note"), 1)
