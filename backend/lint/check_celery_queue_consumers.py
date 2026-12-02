#!/usr/bin/env python3
"""Fail when a Celery queue has no single worker, or a worker command repeats
the queue list.

`CELERY_WORKER_QUEUES` in `backend/onyx/configs/constants.py` gives each
worker its queues, and each worker config reads it. A task sent to a queue that
no worker consumes stays in the broker with no error anywhere. The check reads
the files only and flags:

- Q1: an `OnyxCeleryQueues` value in no worker, or in more than one.
- Q2: a worker with no versioned app module, or a worker versioned app with no
  entry.
- Q3: a worker with no Helm template, or a Helm `-Q` list that differs from the
  map. Helm keeps `-Q` because a chart can run an older image. `--fix`
  rewrites the list.
- Q4: a `-Q` or `--queues` argument in a launcher that ships with the code, which
  must let the worker read the map.

Usage, from the repo root:
    python3 backend/lint/check_celery_queue_consumers.py [--fix]
"""

# The hook runs the system python3, which can be older than the backend's.
from __future__ import annotations

import argparse
import ast
import re
from pathlib import Path
from typing import NamedTuple

_REPO_DIR = Path(__file__).resolve().parents[2]
CONSTANTS_PATH = "backend/onyx/configs/constants.py"
VERSIONED_APPS_DIR = "backend/onyx/background/celery/versioned_apps"
HELM_TEMPLATES_DIR = "deployment/helm/charts/onyx/templates"
LAUNCHER_PATHS = (
    "backend/supervisord.conf",
    "backend/scripts/dev_run_background_jobs.py",
    ".vscode/launch.json",
    ".zed/debug.json",
    ".zed/tasks.json",
    ".zed/process-compose.k8s.yaml",
)
# Versioned apps that run no worker.
_NOT_WORKERS = ("__init__", "beat", "client")

_APP = re.compile(r"versioned_apps\.(\w+)")
_HELM_WORKER = re.compile(
    r'"onyx\.background\.celery\.versioned_apps\.(\w+)",\s*"worker"'
)
_HELM_QUEUES = re.compile(r'"-Q",\s*"([^"]*)"')
_QUEUE_FLAG = re.compile(r"(?<![\w-])(?:-Q|--queues)(?![\w-])")
_QUEUE_LIST = re.compile(r"[a-z0-9_]+(?:,[a-z0-9_]+)*")
_FIX = "Run python3 backend/lint/check_celery_queue_consumers.py --fix."


class Problem(NamedTuple):
    location: str
    message: str


class Owner(NamedTuple):
    # queue value -> (constant name, line)
    queues: dict[str, tuple[str, int]]
    # worker -> queue values, in map order
    workers: dict[str, list[str]]
    line: int
    problems: list[Problem]


def _line(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def read_owner(source: str) -> Owner:
    """The declared queues and the worker map of constants.py."""
    tree = ast.parse(source)
    queues: dict[str, tuple[str, int]] = {}
    names: dict[str, str] = {}
    workers: dict[str, list[str]] = {}
    problems: list[Problem] = []
    mapping: ast.expr | None = None
    mapping_line = 0
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "OnyxCeleryQueues":
            for statement in node.body:
                if (
                    isinstance(statement, ast.Assign)
                    and len(statement.targets) == 1
                    and isinstance(statement.targets[0], ast.Name)
                    and isinstance(statement.value, ast.Constant)
                    and isinstance(statement.value.value, str)
                ):
                    name = statement.targets[0].id
                    names[name] = statement.value.value
                    queues[statement.value.value] = (name, statement.lineno)
        target = node.target if isinstance(node, ast.AnnAssign) else None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        if (
            isinstance(node, ast.Assign | ast.AnnAssign)
            and isinstance(target, ast.Name)
            and target.id == "CELERY_WORKER_QUEUES"
        ):
            mapping = node.value
            mapping_line = node.lineno
    if not isinstance(mapping, ast.Dict):
        problems.append(
            Problem(
                location=CONSTANTS_PATH,
                message="CELERY_WORKER_QUEUES is missing or is not a dict literal "
                "of worker name to a tuple of OnyxCeleryQueues values.",
            )
        )
        return Owner(queues=queues, workers=workers, line=0, problems=problems)
    for key, value in zip(mapping.keys, mapping.values, strict=True):
        location = f"{CONSTANTS_PATH}:{value.lineno}"
        if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
            problems.append(
                Problem(
                    location=location,
                    message="each CELERY_WORKER_QUEUES key must be a worker name string.",
                )
            )
            continue
        worker = key.value
        if not isinstance(value, ast.Tuple | ast.List) or not value.elts:
            problems.append(
                Problem(
                    location=location,
                    message=f"CELERY_WORKER_QUEUES[{worker!r}] must be a non-empty "
                    "tuple of OnyxCeleryQueues.<NAME> values.",
                )
            )
            continue
        workers[worker] = []
        for element in value.elts:
            if not (
                isinstance(element, ast.Attribute)
                and isinstance(element.value, ast.Name)
                and element.value.id == "OnyxCeleryQueues"
            ):
                problems.append(
                    Problem(
                        location=f"{CONSTANTS_PATH}:{element.lineno}",
                        message=f"CELERY_WORKER_QUEUES[{worker!r}] lists "
                        f"{ast.unparse(element)}. List OnyxCeleryQueues.<NAME> values only.",
                    )
                )
            elif element.attr not in names:
                problems.append(
                    Problem(
                        location=f"{CONSTANTS_PATH}:{element.lineno}",
                        message=f"CELERY_WORKER_QUEUES[{worker!r}] lists "
                        f"OnyxCeleryQueues.{element.attr}, which is not declared.",
                    )
                )
            else:
                workers[worker].append(names[element.attr])
    return Owner(queues=queues, workers=workers, line=mapping_line, problems=problems)


def _helm_lists(text: str) -> list[tuple[str, int, re.Match[str] | None]]:
    """(worker, line of its command, its -Q match) for each worker command."""
    commands = list(_HELM_WORKER.finditer(text))
    result: list[tuple[str, int, re.Match[str] | None]] = []
    for index, command in enumerate(commands):
        end = commands[index + 1].start() if index + 1 < len(commands) else len(text)
        queues = _HELM_QUEUES.search(text, command.end(), end)
        result.append((command.group(1), _line(text, command.start()), queues))
    return result


def check(files: dict[str, str]) -> list[Problem]:
    """`files` maps a path relative to the repo root to its text."""
    owner = read_owner(files[CONSTANTS_PATH])
    problems = list(owner.problems)
    owner_location = f"{CONSTANTS_PATH}:{owner.line}"

    # Q1
    consumers: dict[str, list[str]] = {queue: [] for queue in owner.queues}
    for worker, queues in owner.workers.items():
        for queue in queues:
            consumers[queue].append(worker)
    for queue, workers in consumers.items():
        name, line = owner.queues[queue]
        location = f"{CONSTANTS_PATH}:{line}"
        if not workers:
            problems.append(
                Problem(
                    location=location,
                    message=f"queue {queue} (OnyxCeleryQueues.{name}) has no worker "
                    "in CELERY_WORKER_QUEUES. Tasks sent to it stay in the broker. "
                    "Add it to one worker, or delete the constant if nothing sends "
                    "to it.",
                )
            )
        elif len(workers) > 1:
            problems.append(
                Problem(
                    location=location,
                    message=f"queue {queue} (OnyxCeleryQueues.{name}) is listed for "
                    f"workers {', '.join(workers)}. Give each queue exactly one "
                    "worker, the one whose app registers its tasks.",
                )
            )

    # Q2
    apps = {
        Path(path).stem
        for path in files
        if path.startswith(f"{VERSIONED_APPS_DIR}/") and path.endswith(".py")
    }
    problems.extend(
        Problem(
            location=owner_location,
            message=f"CELERY_WORKER_QUEUES has worker {worker}, but "
            f"{VERSIONED_APPS_DIR}/{worker}.py does not exist. Use the "
            "versioned app module name as the key.",
        )
        for worker in owner.workers
        if worker not in apps
    )
    problems.extend(
        Problem(
            location=f"{VERSIONED_APPS_DIR}/{app}.py",
            message=f"worker {app} has no entry in CELERY_WORKER_QUEUES. "
            "Add its queues there.",
        )
        for app in sorted(apps - set(owner.workers) - set(_NOT_WORKERS))
    )

    # Q3
    templated: set[str] = set()
    for path, text in sorted(files.items()):
        if not path.startswith(f"{HELM_TEMPLATES_DIR}/"):
            continue
        for worker, line, queues in _helm_lists(text):
            templated.add(worker)
            if worker not in owner.workers:
                problems.append(
                    Problem(
                        location=f"{path}:{line}",
                        message=f"the template runs worker {worker}, which "
                        "CELERY_WORKER_QUEUES does not have.",
                    )
                )
                continue
            expected = ",".join(owner.workers[worker])
            if queues is None:
                problems.append(
                    Problem(
                        location=f"{path}:{line}",
                        message=f"the {worker} worker command has no -Q list. Helm "
                        "keeps -Q so that an older image consumes the same queues. "
                        f'Add "-Q", "{expected}".',
                    )
                )
                continue
            location = f"{path}:{_line(text, queues.start(1))}"
            value = queues.group(1)
            if not _QUEUE_LIST.fullmatch(value):
                problems.append(
                    Problem(
                        location=location,
                        message=f'the -Q value "{value}" for worker {worker} is not a '
                        f"comma-separated list of queue names. {_FIX}",
                    )
                )
                continue
            listed = value.split(",")
            missing = [q for q in owner.workers[worker] if q not in listed]
            extra = [
                f"{q} (not in OnyxCeleryQueues)" if q not in owner.queues else q
                for q in listed
                if q not in owner.workers[worker]
            ]
            if missing or extra:
                problems.append(
                    Problem(
                        location=location,
                        message=f"the -Q list for worker {worker} differs from "
                        f"CELERY_WORKER_QUEUES. Missing: {', '.join(missing) or 'none'}. "
                        f"Extra: {', '.join(extra) or 'none'}. {_FIX}",
                    )
                )
    problems.extend(
        Problem(
            location=HELM_TEMPLATES_DIR,
            message=f"no template runs worker {worker}. Add a Deployment "
            "template whose command runs "
            f"onyx.background.celery.versioned_apps.{worker} with -Q.",
        )
        for worker in owner.workers
        if worker not in templated
    )

    # Q4
    for path in LAUNCHER_PATHS:
        text = files.get(path)
        if text is None:
            continue
        commands = list(_APP.finditer(text))
        for index, command in enumerate(commands):
            end = (
                commands[index + 1].start() if index + 1 < len(commands) else len(text)
            )
            problems.extend(
                Problem(
                    location=f"{path}:{_line(text, flag.start())}",
                    message=f"the {command.group(1)} worker command passes "
                    f"{flag.group(0)}. Remove it; the worker reads its queues "
                    "from CELERY_WORKER_QUEUES.",
                )
                for flag in _QUEUE_FLAG.finditer(text, command.end(), end)
            )
    return problems


def fix(files: dict[str, str]) -> dict[str, str]:
    """The Helm templates whose -Q lists change to match the map."""
    owner = read_owner(files[CONSTANTS_PATH])
    fixed: dict[str, str] = {}
    for path, text in files.items():
        if not path.startswith(f"{HELM_TEMPLATES_DIR}/"):
            continue
        new_text = text
        # Right to left, so earlier offsets stay valid.
        for worker, _, queues in reversed(_helm_lists(text)):
            if queues is None or worker not in owner.workers:
                continue
            expected = ",".join(owner.workers[worker])
            new_text = (
                new_text[: queues.start(1)] + expected + new_text[queues.end(1) :]
            )
        if new_text != text:
            fixed[path] = new_text
    return fixed


def _read_files() -> dict[str, str]:
    paths = [
        _REPO_DIR / CONSTANTS_PATH,
        *(_REPO_DIR / VERSIONED_APPS_DIR).glob("*.py"),
        *(_REPO_DIR / HELM_TEMPLATES_DIR).glob("*.yaml"),
        *(_REPO_DIR / path for path in LAUNCHER_PATHS),
    ]
    return {
        path.relative_to(_REPO_DIR).as_posix(): path.read_text()
        for path in paths
        if path.is_file()
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--fix",
        action="store_true",
        help="rewrite the Helm -Q lists to match CELERY_WORKER_QUEUES",
    )
    args = parser.parse_args(argv)
    files = _read_files()
    if args.fix:
        for path, text in fix(files).items():
            (_REPO_DIR / path).write_text(text)
            files[path] = text
            print(f"Rewrote the -Q list in {path}.")
    problems = check(files)
    if not problems:
        return 0
    print("Each Celery queue needs exactly one worker in CELERY_WORKER_QUEUES:")
    for problem in problems:
        print(f"  {problem.location}: {problem.message}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
