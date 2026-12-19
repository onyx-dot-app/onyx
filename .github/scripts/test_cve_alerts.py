"""Exercise CVE image selection and the report boundary before issue sync."""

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
echo "$*" > args
echo '{"blocking":[]}'
# A completed scan can return a nonzero verdict.
test "$1" = node-images
""")
            scanner.chmod(0o755)
            for component in components:
                with self.subTest(component=component):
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
                    self.assertNotIn("--update-policy", args)
                    if component == "craft-fc":
                        self.assertIn("craft-fc --fail-on=high", args)
                    elif component != "node-images":
                        target = (
                            "sandbox" if component == "sandbox-runtime" else component
                        )
                        self.assertIn(f"image fixture:{target} ", args)
                        self.assertIn("--strict", args)

    def test_sync_requires_every_report(self) -> None:
        command = commands("Sync tracking issues").split('if [ "${DRY_RUN}"', 1)[0]
        command += 'printf "%s\\n" "${args[@]}"'
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            results = root / "results"
            results.mkdir()
            reports = ["deps.json", *(f"image-{name}.json" for name in sorted(IMAGES))]
            for name in reports:
                (results / name).write_text('{"blocking":[]}')
            # A stale artifact with the right shape must not replace a missing result.
            (results / "extra.json").write_text('{"blocking":[]}')
            run = ["bash", "-eo", "pipefail", "-c", command]
            args = subprocess.check_output(run, cwd=root, text=True).splitlines()
            self.assertCountEqual(args[1::2], [f"results/{name}" for name in reports])
            for name in reports:
                with self.subTest(name=name):
                    path = results / name
                    path.unlink()
                    failed = subprocess.run(
                        run, cwd=root, capture_output=True, text=True, check=False
                    )
                    self.assertNotEqual(failed.returncode, 0)
                    self.assertIn(name, failed.stdout)
                    path.write_text('{"blocking":[]}')
