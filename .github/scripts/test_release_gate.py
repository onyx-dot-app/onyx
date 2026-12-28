"""Run the release gate with the job results GitHub passes to it."""

import json
import os
import re
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

WORKFLOW = (Path(__file__).parents[1] / "workflows/deployment.yml").read_text()


def job(name: str) -> str:
    return re.split(
        r"^  [\w-]+:$",
        WORKFLOW.split(f"\n  {name}:\n", 1)[1],
        maxsplit=1,
        flags=re.MULTILINE,
    )[0]


def jobs() -> list[str]:
    return re.findall(r"^  ([\w-]+):$", WORKFLOW.split("\njobs:\n")[1], re.MULTILINE)


def needs(name: str) -> list[str]:
    block = job(name)
    if inline := re.search(r"^    needs: \[(.+)\]$", block, re.MULTILINE):
        return inline[1].split(", ")
    if single := re.search(r"^    needs: ([\w-]+)$", block, re.MULTILINE):
        return [single[1]]
    if listed := re.search(r"^    needs:\n((?:      - .+\n)+)", block, re.MULTILINE):
        return re.findall(r"- ([\w-]+)", listed[1])
    return []


def depends_on_gate(name: str) -> bool:
    return any(need == "audit-gate" or depends_on_gate(need) for need in needs(name))


def runs(name: str, results: dict[str, str], outputs: dict[str, str]) -> bool:
    """Evaluate the `if` of a job. It must have a status function, because GitHub
    otherwise adds a check that fails when any ancestor was skipped."""
    condition = re.search(
        r"^    if: (?:>-\n((?:      .+\n)+)|(.+))", job(name), re.MULTILINE
    )
    assert condition, f"{name} has no condition"
    expression = " ".join((condition[1] or condition[2]).split())
    assert "cancelled()" in expression or "always()" in expression, name
    for pattern, value in (
        (r"!cancelled\(\)|always\(\)", "True"),
        (r"needs\.([\w-]+)\.result", r"results['\1']"),
        (r"needs\.determine-builds\.outputs\.([\w-]+)", r"outputs.get('\1', '')"),
        (r"inputs\.desktop", "False"),
        (r"&&", "and"),
        (r"\|\|", "or"),
    ):
        expression = re.sub(pattern, value, expression)
    # The expression comes from our own workflow file.
    return bool(eval(expression, {}, {"results": results, "outputs": outputs}))  # noqa: S307


class ReleaseGateTests(unittest.TestCase):
    def test_only_selected_audits_may_run(self) -> None:
        gate = job("audit-gate")
        self.assertIn("if: always()", gate)
        command = textwrap.dedent(
            gate.split("        run: |\n", 1)[1].split("\n  #", 1)[0]
        )
        for runtime, firecracker in (
            ("false", "false"),
            ("true", "false"),
            ("true", "true"),
        ):
            results = {
                "determine-builds": {
                    "result": "success",
                    "outputs": {
                        "build-sandbox": runtime,
                        "publish-sandbox-firecracker": firecracker,
                    },
                },
                "audit-dependencies": {"result": "success"},
                "audit-application-images": {"result": "success"},
                "audit-sandbox-runtime": {
                    "result": "success" if runtime == "true" else "skipped"
                },
                "audit-sandbox-host-agent": {
                    "result": "success" if firecracker == "true" else "skipped"
                },
                "audit-sandbox-rootfs": {
                    "result": "success" if firecracker == "true" else "skipped"
                },
                "verify-sandbox-rootfs": {
                    "result": "success" if firecracker == "true" else "skipped"
                },
            }
            self.assertCountEqual(
                re.findall(r"^      - ([\w-]+)$", gate, re.MULTILINE), results
            )
            cases = [(results, True)]
            cases.extend(
                ({**results, name: {**info, "result": result}}, False)
                for name, info in results.items()
                for result in ("success", "failure", "cancelled", "skipped")
                if result != info["result"]
            )
            cases.append(
                (
                    {
                        **results,
                        "determine-builds": {"result": "success", "outputs": {}},
                    },
                    False,
                )
            )
            for needs, expected in cases:
                with self.subTest(needs=needs):
                    proc = subprocess.run(
                        ["bash", "-eo", "pipefail", "-c", command],
                        env={**os.environ, "RESULTS": json.dumps(needs)},
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(proc.returncode == 0, expected, proc.stderr)

    def test_only_publication_waits_for_audits(self) -> None:
        for component in ("web", "web-cloud", "backend", "model-server"):
            for arch in ("amd64", "arm64"):
                build = job(f"build-{component}-{arch}")
                self.assertNotIn("audit-gate", build)
                self.assertIn("push-by-digest=true", build)
            merge = job(f"merge-{component}")
            self.assertIn("      - audit-gate\n", merge)
            self.assertNotIn("always()", merge)
        for component in ("runtime", "host-agent", "rootfs"):
            name = f"sandbox-{component}"
            self.assertNotIn("audit-gate", job(f"build-{name}"))
            self.assertIn(f"build-{name}", job(f"audit-{name}"))
            publish = job(f"publish-{name}")
            self.assertIn("audit-gate", publish)
            self.assertIn(f"needs.build-{name}.outputs.", publish)
            self.assertNotIn("ods-audit", publish)
        arm64 = "build-sandbox-container-arm64"
        self.assertNotIn("audit-gate", job(arm64))
        for name in ("audit-sandbox-runtime", "publish-sandbox-runtime"):
            self.assertIn(arm64, needs(name))
            self.assertIn(f"needs.{arm64}.outputs.digest", job(name))
        check = "check-sandbox-container-arm64"
        self.assertIn("check-container.sh", job(check))
        self.assertIn(check, needs("publish-sandbox-runtime"))
        self.assertNotIn(check, needs("audit-gate"))
        verify_rootfs = job("verify-sandbox-rootfs")
        self.assertNotIn("audit-gate", verify_rootfs)
        self.assertIn("build-sandbox-rootfs", verify_rootfs)
        self.assertIn("audit-sandbox-rootfs", verify_rootfs)
        self.assertIn("verify-sandbox-rootfs", job("audit-gate"))
        self.assertIn("verified: true", job("publish-sandbox-rootfs"))
        for name in (
            "build-sandbox-host-agent",
            "build-sandbox-rootfs",
            "audit-sandbox-host-agent",
            "audit-sandbox-rootfs",
            "verify-sandbox-rootfs",
            "publish-sandbox-host-agent",
            "publish-sandbox-rootfs",
        ):
            self.assertIn(
                "test-run: ${{ needs.determine-builds.outputs.is-test-run == 'true' }}",
                job(name),
            )
        self.assertIn(
            "inputs.firecracker",
            job("determine-builds"),
        )
        self.assertIn(
            "firecracker-test-tag",
            job("determine-builds"),
        )
        for name in (
            "build-sandbox-host-agent",
            "build-sandbox-rootfs",
            "verify-sandbox-rootfs",
            "publish-sandbox-runtime",
            "publish-sandbox-host-agent",
            "publish-sandbox-rootfs",
        ):
            self.assertIn(
                "needs.determine-builds.outputs.firecracker-test-tag",
                job(name),
            )
        for name in ("create-release", "publish-docs"):
            self.assertIn("audit-gate", job(name))

    def test_publishers_need_the_gate_and_their_builds(self) -> None:
        # These two report a failure, so they run after a failed gate.
        reporters = {"notify-slack-on-failure", "dispatch-cve-alerts"}
        publishers = {name for name in jobs() if depends_on_gate(name)} - reporters
        self.assertLessEqual(
            {f"merge-{c}" for c in ("web", "web-cloud", "backend", "model-server")}
            | {f"publish-sandbox-{c}" for c in ("runtime", "host-agent", "rootfs")}
            | {"create-release", "build-desktop", "publish-docs", "promote-edge"},
            publishers,
        )
        outputs = {
            "build-desktop": "true",
            "edge-candidate": "true",
            "is-cloud-tag": "true",
            "is-latest": "true",
        }
        for name in sorted(publishers):
            passed = dict.fromkeys(needs(name), "success")
            with self.subTest(job=name):
                # The gate accepts audits that the plan skipped, so a passed gate
                # and passed builds are enough.
                self.assertTrue(runs(name, passed, outputs))
            # A failed determine-builds also fails the gate, so it needs no case.
            for need in passed.keys() - {"determine-builds"}:
                for result in ("failure", "cancelled", "skipped"):
                    with self.subTest(job=name, need=need, result=result):
                        self.assertFalse(runs(name, {**passed, need: result}, outputs))

    def test_failure_notifier_covers_every_job(self) -> None:
        # check-version-tag has its own notifier.
        excluded = {
            "check-version-tag",
            "notify-slack-on-tag-check-failure",
            "notify-slack-on-failure",
        }
        self.assertCountEqual(needs("notify-slack-on-failure"), set(jobs()) - excluded)

    def test_runtime_stages_both_variants_without_tags(self) -> None:
        build = job("build-sandbox-runtime")
        stage = textwrap.dedent(build.split("        run: |\n", 1)[1])
        runtime = "sha256:" + "a" * 64
        container = "sha256:" + "b" * 64
        ecr = "registry.example:5000/test"
        for test_run, repo in (("true", ecr), ("false", "onyxdotapp/craft-runtime")):
            for digest in (container, None, "invalid"):
                with (
                    self.subTest(test=test_run, digest=digest),
                    tempfile.TemporaryDirectory() as folder,
                ):
                    root = Path(folder)
                    metadata = {"runtime": {"containerimage.digest": runtime}}
                    if digest:
                        metadata["container"] = {"containerimage.digest": digest}
                    (root / "runtime.json").write_text(json.dumps(metadata))
                    output = root / "output"
                    # Resolve the actual Bake plan without contacting a registry.
                    result = subprocess.run(
                        [
                            "bash",
                            "-c",
                            'docker() { command docker "$@" --print; }\n' + stage,
                        ],
                        cwd=Path(__file__).resolve().parents[2],
                        env={
                            **os.environ,
                            "TEST_RUN": test_run,
                            "RUNNER_TEMP": folder,
                            "GITHUB_OUTPUT": str(output),
                            "RUNS_ON_ECR_CACHE": ecr,
                            "BASE_IMAGE_REGISTRY": "mirror.example",
                            "NO_CACHE": "false",
                            "SANDBOX_BUILD_ID": "123-2",
                            "IMAGE_VERSION": "v6.1.0",
                        },
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(
                        result.returncode == 0, digest == container, result.stderr
                    )
                    if digest != container:
                        continue
                    self.assertEqual(
                        output.read_text().splitlines(),
                        [f"runtime={runtime}", f"container={container}"],
                    )
                    targets = json.loads(result.stdout)["target"]
                    self.assertCountEqual(targets, ["runtime", "container"])
                    for target in targets.values():
                        self.assertFalse(target.get("tags"))
                        self.assertEqual(
                            target["labels"]["app.onyx.sandbox-build"], "123-2"
                        )
                        (export,) = target["output"]
                        self.assertEqual(export["name"], repo)
                        self.assertEqual(export["push-by-digest"], "true")
                        self.assertEqual(export["push"], "true")
