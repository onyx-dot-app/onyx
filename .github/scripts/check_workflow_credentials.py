"""Check where workflow jobs may read credentials and which caches they use.

The Docker Hub release credentials stay in the `release` environment. A job
that has secrets or an OIDC token uses the branch-scoped GitHub cache, not the
RunsOn S3 cache that all runs share. Exit 1 lists each job that differs.
"""

import posixpath
import re
import sys
from pathlib import Path
from typing import Any

import yaml

WORKFLOWS = Path(".github/workflows")
ACTIONS = Path(".github/actions")
RELEASE_REGISTRY_ACTION = "./.github/actions/setup-release-registry"
RELEASE_SECRET_PREFIX = "deploy/docker-"
SHARED_CACHE_ACTION = "runs-on/cache"
SHARED_CACHE_LABEL = "extras=s3-cache"
# The only composite action that can use the shared cache.
SETUP_PYTHON = "setup-python-and-install-dependencies"
SECRET = re.compile(r"secrets\.(?!GITHUB_TOKEN\b)\w+")


def _uses(step: dict[str, Any]) -> str:
    """The action of a step. GitHub accepts more than one spelling of a local path."""
    uses = step.get("uses") or ""
    return "./" + posixpath.normpath(uses) if uses.startswith("./") else uses


def _reads_release_registry(step: dict[str, Any]) -> bool:
    secret_ids = (step.get("with") or {}).get("secret-ids", "")
    return _uses(step) == RELEASE_REGISTRY_ACTION or (
        RELEASE_SECRET_PREFIX in str(secret_ids)
    )


def _has_credentials(workflow: dict[Any, Any], job: dict[str, Any]) -> bool:
    permissions = job.get("permissions", workflow.get("permissions"))
    if permissions == "write-all" or (
        isinstance(permissions, dict) and permissions.get("id-token") == "write"
    ):
        return True
    return bool(SECRET.search(yaml.safe_dump([job, workflow.get("env")])))


def _uses_shared_cache(job: dict[str, Any]) -> bool:
    if SHARED_CACHE_LABEL in str(job.get("runs-on")):
        return True
    for step in job.get("steps") or []:
        uses = _uses(step)
        if uses.startswith(SHARED_CACHE_ACTION):
            return True
        if uses == f"./.github/actions/{SETUP_PYTHON}":
            if (step.get("with") or {}).get("cache") != "branch":
                return True
    return False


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
        if _has_credentials(workflow, job) and _uses_shared_cache(job):
            found.append(
                f"{name}: job {job_id} has credentials, so it must use actions/cache "
                f"(`cache: branch` in {SETUP_PYTHON}) and no `{SHARED_CACHE_LABEL}`"
            )
    return found


def main() -> int:
    found: list[str] = []
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        workflow = yaml.safe_load(path.read_text())
        if isinstance(workflow, dict):
            found.extend(problems(path.name, workflow))
    found.extend(
        f"{path}: only {SETUP_PYTHON} may use {SHARED_CACHE_ACTION}"
        for path in sorted(ACTIONS.glob("**/action.y*ml"))
        if path.parent.name != SETUP_PYTHON and SHARED_CACHE_ACTION in path.read_text()
    )
    for problem in found:
        print(problem)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
