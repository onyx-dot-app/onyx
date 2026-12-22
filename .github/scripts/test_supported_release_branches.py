"""Exercise release selection against real Git refs."""

import json
import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("supported-release-branches.py").resolve()


class ReleaseBranchesTest(unittest.TestCase):
    def test_numeric_release_lines_and_remote_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:

            def git(*args: str) -> str:
                return subprocess.check_output(
                    ["git", *args], cwd=directory, text=True, stderr=subprocess.PIPE
                ).strip()

            git("init", "-q")
            git(
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.com",
                "commit",
                "--allow-empty",
                "-qm",
                "fixture",
            )
            git("remote", "add", "origin", directory)
            for branch in [
                "release/v1.8",
                "release/v1.9",
                "release/v1.10",
                "release/v2.0",
                "release/v2.1",
                "release/v99.0-rc1",
            ]:
                git("branch", branch)
            result = subprocess.check_output(
                ["python3", str(SCRIPT)], cwd=directory, text=True
            )
            self.assertEqual(
                result.splitlines(),
                ["release/v1.9", "release/v1.10", "release/v2.0", "release/v2.1"],
            )
            git("remote", "remove", "origin")
            result = subprocess.run(
                ["python3", str(SCRIPT)], cwd=directory, capture_output=True
            )
            self.assertNotEqual(result.returncode, 0)

    def test_cherry_pick_resolves_checked_positions_at_merge(self) -> None:
        github = SCRIPT.parent.parent
        template = (github / "pull_request_template.md").read_text()
        boxes = [line for line in template.splitlines() if "Cherry-pick to" in line]
        self.assertEqual(len(boxes), 3)
        body = template.replace(boxes[0], boxes[0].replace("[ ]", "[x]")).replace(
            boxes[2], boxes[2].replace("[ ]", "[X]")
        )
        workflow = (github / "workflows/post-merge-beta-cherry-pick.yml").read_text()
        gate, targets = workflow.split("        run: |\n")[1:3]
        command = textwrap.dedent(gate.split("\n      - name:", 1)[0])
        resolve = textwrap.dedent(targets.split("\n  cherry-pick:", 1)[0])
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory, "output")
            env = {
                **os.environ,
                "GITHUB_OUTPUT": str(output),
                "EVENT_NAME": "pull_request",
                "PR_NUMBER": "42",
                "MERGED_BY": "test",
                "ALLOWED_MERGERS": "test",
                "BODY": body.replace("\n", "\r\n"),
            }
            subprocess.run(
                [
                    "bash",
                    "-ec",
                    """
                gh() {
                  if [ "$2" = graphql ]; then
                    jq -n '{data:{repository:{pullRequest:{number:42, state:"MERGED", body:env.BODY, mergeCommit:{oid:"abc"}}}}}'
                  else
                    echo ahead
                  fi
                }
                """
                    + command,
                ],
                env=env,
                check=True,
            )
            result = dict(
                line.split("=", 1) for line in output.read_text().splitlines()
            )
            self.assertEqual(result["should_cherrypick"], "true")
            for versions, expected in [
                ("4.9 4.10 5.0 5.1", ["v5.1", "v4.10"]),
                ("4.10 5.0 5.1 6.0", ["v6.0", "v5.0"]),
            ]:
                output.write_text("")
                subprocess.run(
                    [
                        "bash",
                        "-eo",
                        "pipefail",
                        "-c",
                        "python3() { printf 'release/v%s\\n' $VERSIONS; }\n" + resolve,
                    ],
                    env={**env, "RANKS": result["ranks"], "VERSIONS": versions},
                    check=True,
                )
                self.assertEqual(
                    json.loads(output.read_text().split("=", 1)[1]), expected
                )


if __name__ == "__main__":
    unittest.main()
