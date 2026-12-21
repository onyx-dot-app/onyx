"""Check where workflow jobs may read credentials.

The Docker Hub release credentials stay in the `release` environment. Exit 1
lists each job that reads them elsewhere.
"""

import posixpath
import sys
from pathlib import Path
from typing import Any

import yaml

WORKFLOWS = Path(".github/workflows")
RELEASE_REGISTRY_ACTION = "./.github/actions/setup-release-registry"
RELEASE_SECRET_PREFIX = "deploy/docker-"


def _uses(step: dict[str, Any]) -> str:
    """The action of a step. GitHub accepts more than one spelling of a local path."""
    uses = step.get("uses") or ""
    return "./" + posixpath.normpath(uses) if uses.startswith("./") else uses


def _reads_release_registry(step: dict[str, Any]) -> bool:
    secret_ids = (step.get("with") or {}).get("secret-ids", "")
    return _uses(step) == RELEASE_REGISTRY_ACTION or (
        RELEASE_SECRET_PREFIX in str(secret_ids)
    )


def problems(name: str, workflow: dict[Any, Any]) -> list[str]:
    found: list[str] = []
    for job_id, job in (workflow.get("jobs") or {}).items():
        steps = job.get("steps") or []
        environment = job.get("environment")
        if isinstance(environment, dict):
            environment = environment.get("name")
        if environment != "release" and any(map(_reads_release_registry, steps)):
            found.append(
                f"{name}: job {job_id} reads the Docker Hub release credentials, "
                "so it must set `environment: release`"
            )
    return found


def main() -> int:
    found: list[str] = []
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        workflow = yaml.safe_load(path.read_text())
        if isinstance(workflow, dict):
            found.extend(problems(path.name, workflow))
    for problem in found:
        print(problem)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
