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

    def test_cherry_pick_uses_only_checked_versions_from_open_time(self) -> None:
        github = SCRIPT.parent.parent

        def first_run(workflow: str) -> str:
            source = (github / "workflows" / workflow).read_text()
            return textwrap.dedent(
                source.split("        run: |\n", 1)[1].split("\n  cherry-pick:\n", 1)[0]
            )

        with tempfile.TemporaryDirectory() as directory:
            env = {
                **os.environ,
                "RUNNER_TEMP": directory,
                "GITHUB_OUTPUT": f"{directory}/output",
                "EVENT_NAME": "pull_request",
                "PR_NUMBER": "42",
                "MERGED_BY": "test",
                "ALLOWED_MERGERS": "test",
                "BODY": (github / "pull_request_template.md").read_text(),
            }

            def run(command: str) -> None:
                subprocess.run(
                    ["bash", "-eo", "pipefail", "-c", command], env=env, check=True
                )

            run(
                """
                python3() { printf 'release/v%s\\n' 4.9 4.10 5.0 5.1; }
                gh() {
                  if [ "$2" != -X ]; then
                    jq -n '{state:"open", body:env.BODY}'
                  fi
                }
                """
                + first_run("pr-cherry-pick-options.yml")
            )
            body = json.loads(Path(directory, "body.json").read_text())["body"]
            boxes = [line for line in body.splitlines() if "Please cherry-pick" in line]
            self.assertEqual(
                boxes,
                [
                    f"- [ ] Please cherry-pick this PR to release/v{v}"
                    for v in ("5.1", "5.0", "4.10")
                ],
            )
            env["BODY"] = (
                body.replace(boxes[0], boxes[0].replace("[ ]", "[x]"))
                .replace(boxes[2], boxes[2].replace("[ ]", "[X]"))
                .replace("\n", "\r\n")
            )
            run(
                """
                gh() {
                  if [ "$2" = graphql ]; then
                    jq -n '{data:{repository:{pullRequest:{number:42, state:"MERGED", body:env.BODY, mergeCommit:{oid:"abc"}}}}}'
                  else
                    echo ahead
                  fi
                }
                """
                + first_run("post-merge-beta-cherry-pick.yml")
            )
            output = Path(env["GITHUB_OUTPUT"]).read_text().splitlines()
            self.assertIn('releases=["v4.10","v5.1"]', output)
            self.assertIn("should_cherrypick=true", output)


if __name__ == "__main__":
    unittest.main()
