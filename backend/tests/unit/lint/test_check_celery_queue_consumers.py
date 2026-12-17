"""The Celery queue consumer check flags a queue with no worker or two, a
worker map that names no app, a Helm -Q list that differs from the map, and a
launcher that repeats a queue list. The shapes come from this codebase."""

from pathlib import Path

import pytest
from lint import check_celery_queue_consumers
from lint.check_celery_queue_consumers import (
    CONSTANTS_PATH,
    HELM_TEMPLATES_DIR,
    VERSIONED_APPS_DIR,
    Problem,
    check,
    fix,
)

_CONSTANTS = """\
class OnyxCeleryQueues:
    PRIMARY = "celery"
    VESPA_METADATA_SYNC = "vespa_metadata_sync"
    CONNECTOR_DELETION = "connector_deletion"
    CONNECTOR_PRUNING = "connector_pruning"


class OnyxCeleryWorker(StrEnum):
    PRIMARY = "primary"
    LIGHT = "light"
    HEAVY = "heavy"


CELERY_WORKER_QUEUES: dict[OnyxCeleryWorker, tuple[str, ...]] = {
    OnyxCeleryWorker.PRIMARY: (OnyxCeleryQueues.PRIMARY,),
    OnyxCeleryWorker.LIGHT: (
        OnyxCeleryQueues.VESPA_METADATA_SYNC,
        OnyxCeleryQueues.CONNECTOR_DELETION,
    ),
    OnyxCeleryWorker.HEAVY: (OnyxCeleryQueues.CONNECTOR_PRUNING,),
}
"""


def _template(worker: str, queues: str | None) -> str:
    queue_args = f'              "-Q",\n              "{queues}",\n' if queues else ""
    return f"""\
spec:
  template:
    spec:
      containers:
        - name: celery-worker-{worker}
          command:
            [
              "celery",
              "-A",
              "onyx.background.celery.versioned_apps.{worker}",
              "worker",
              {{{{- with .Values.celery_worker_{worker}.logLevel }}}}
              {{{{ printf "--loglevel=%s" . | quote }}}},
              {{{{- end }}}}
              "--hostname={worker}@%n",
{queue_args}              "--without-gossip",
            ]
"""


_SUPERVISORD = """\
[program:celery_worker_primary]
command=celery -A onyx.background.celery.versioned_apps.primary worker --without-gossip
    --hostname=primary@%%n
stdout_logfile=/var/log/celery_worker_primary.log

[program:celery_worker_light]
command=celery -A onyx.background.celery.versioned_apps.light worker --without-gossip
    --hostname=light@%%n
stdout_logfile=/var/log/celery_worker_light.log

[program:celery_beat]
command=celery -A onyx.background.celery.versioned_apps.beat beat
"""


def _files() -> dict[str, str]:
    return {
        CONSTANTS_PATH: _CONSTANTS,
        f"{VERSIONED_APPS_DIR}/__init__.py": "",
        f"{VERSIONED_APPS_DIR}/beat.py": "",
        f"{VERSIONED_APPS_DIR}/client.py": "",
        f"{VERSIONED_APPS_DIR}/primary.py": "",
        f"{VERSIONED_APPS_DIR}/light.py": "",
        f"{VERSIONED_APPS_DIR}/heavy.py": "",
        f"{HELM_TEMPLATES_DIR}/celery-worker-primary.yaml": _template(
            "primary", "celery"
        ),
        f"{HELM_TEMPLATES_DIR}/celery-worker-light.yaml": _template(
            "light", "vespa_metadata_sync,connector_deletion"
        ),
        f"{HELM_TEMPLATES_DIR}/celery-worker-heavy.yaml": _template(
            "heavy", "connector_pruning"
        ),
        f"{HELM_TEMPLATES_DIR}/celery-worker-light-hpa.yaml": "kind: HorizontalPodAutoscaler\n",
        "backend/supervisord.conf": _SUPERVISORD,
    }


def _messages(problems: list[Problem]) -> list[str]:
    return [f"{problem.location}: {problem.message}" for problem in problems]


def test_a_complete_map_passes() -> None:
    assert check(_files()) == []


def test_a_declared_queue_with_no_worker_fails() -> None:
    # llm_model_update was declared and never consumed; connector_hierarchy_fetching
    # was sent to for months before any worker consumed it.
    constants = _CONSTANTS.replace(
        '    CONNECTOR_PRUNING = "connector_pruning"\n',
        '    CONNECTOR_PRUNING = "connector_pruning"\n'
        '    CONNECTOR_HIERARCHY_FETCHING = "connector_hierarchy_fetching"\n',
    )

    assert _messages(check(_files() | {CONSTANTS_PATH: constants})) == [
        f"{CONSTANTS_PATH}:6: queue connector_hierarchy_fetching "
        "(OnyxCeleryQueues.CONNECTOR_HIERARCHY_FETCHING) has no worker in "
        "CELERY_WORKER_QUEUES. Tasks sent to it stay in the broker. Add it to one "
        "worker, or delete the constant if nothing sends to it."
    ]


def test_a_queue_with_two_workers_fails() -> None:
    constants = _CONSTANTS.replace(
        "OnyxCeleryWorker.HEAVY: (OnyxCeleryQueues.CONNECTOR_PRUNING,)",
        "OnyxCeleryWorker.HEAVY: (OnyxCeleryQueues.CONNECTOR_PRUNING, OnyxCeleryQueues.CONNECTOR_DELETION)",
    )
    files = _files() | {CONSTANTS_PATH: constants}

    assert _messages(check(files)) == [
        f"{CONSTANTS_PATH}:4: queue connector_deletion "
        "(OnyxCeleryQueues.CONNECTOR_DELETION) is listed for workers light, heavy. "
        "Give each queue exactly one worker, the one whose app registers its tasks.",
        f"{HELM_TEMPLATES_DIR}/celery-worker-heavy.yaml:17: the -Q list for worker "
        "heavy differs from CELERY_WORKER_QUEUES. Missing: connector_deletion. "
        "Extra: none. Run python3 backend/lint/check_celery_queue_consumers.py --fix.",
    ]


def test_an_annotated_queue_with_no_worker_fails() -> None:
    constants = _CONSTANTS.replace(
        '    CONNECTOR_PRUNING = "connector_pruning"\n',
        '    CONNECTOR_PRUNING = "connector_pruning"\n'
        '    CONNECTOR_HIERARCHY_FETCHING: str = "connector_hierarchy_fetching"\n',
    )

    assert _messages(check(_files() | {CONSTANTS_PATH: constants})) == [
        f"{CONSTANTS_PATH}:6: queue connector_hierarchy_fetching "
        "(OnyxCeleryQueues.CONNECTOR_HIERARCHY_FETCHING) has no worker in "
        "CELERY_WORKER_QUEUES. Tasks sent to it stay in the broker. Add it to one "
        "worker, or delete the constant if nothing sends to it."
    ]


def test_a_map_entry_that_is_not_a_declared_queue_fails() -> None:
    constants = _CONSTANTS.replace(
        "OnyxCeleryWorker.HEAVY: (OnyxCeleryQueues.CONNECTOR_PRUNING,)",
        "OnyxCeleryWorker.HEAVY: (OnyxCeleryQueues.CONNECTOR_PRUNING, OnyxCeleryQueues.SANDBOX)",
    )

    assert _messages(check(_files() | {CONSTANTS_PATH: constants})) == [
        f"{CONSTANTS_PATH}:20: CELERY_WORKER_QUEUES['heavy'] lists "
        "OnyxCeleryQueues.SANDBOX, which is not declared."
    ]


def test_a_malformed_map_entry_fails() -> None:
    constants = _CONSTANTS.replace(
        "OnyxCeleryWorker.HEAVY: (OnyxCeleryQueues.CONNECTOR_PRUNING,)",
        'OnyxCeleryWorker.HEAVY: "connector_pruning"',
    )

    assert (
        f"{CONSTANTS_PATH}:20: CELERY_WORKER_QUEUES['heavy'] must be a non-empty "
        "tuple of OnyxCeleryQueues.<NAME> values."
    ) in _messages(check(_files() | {CONSTANTS_PATH: constants}))


def test_a_worker_without_a_versioned_app_fails() -> None:
    files = _files()
    del files[f"{VERSIONED_APPS_DIR}/heavy.py"]

    assert _messages(check(files)) == [
        f"{CONSTANTS_PATH}:14: CELERY_WORKER_QUEUES has worker heavy, but "
        f"{VERSIONED_APPS_DIR}/heavy.py does not exist. Name each OnyxCeleryWorker "
        "member after its versioned app module."
    ]


def test_a_versioned_app_without_queues_fails() -> None:
    files = _files() | {f"{VERSIONED_APPS_DIR}/monitoring.py": ""}

    assert _messages(check(files)) == [
        f"{VERSIONED_APPS_DIR}/monitoring.py: worker monitoring has no entry in "
        "CELERY_WORKER_QUEUES. Add its queues there."
    ]


def test_a_queue_missing_from_helm_fails() -> None:
    files = _files() | {
        f"{HELM_TEMPLATES_DIR}/celery-worker-light.yaml": _template(
            "light", "vespa_metadata_sync"
        )
    }

    assert _messages(check(files)) == [
        f"{HELM_TEMPLATES_DIR}/celery-worker-light.yaml:17: the -Q list for worker "
        "light differs from CELERY_WORKER_QUEUES. Missing: connector_deletion. "
        "Extra: none. Run python3 backend/lint/check_celery_queue_consumers.py --fix."
    ]


def test_an_undeclared_queue_in_helm_fails() -> None:
    files = _files() | {
        f"{HELM_TEMPLATES_DIR}/celery-worker-primary.yaml": _template(
            "primary", "celery,periodic_tasks"
        )
    }

    assert _messages(check(files)) == [
        f"{HELM_TEMPLATES_DIR}/celery-worker-primary.yaml:17: the -Q list for worker "
        "primary differs from CELERY_WORKER_QUEUES. Missing: none. Extra: "
        "periodic_tasks (not in OnyxCeleryQueues). Run python3 "
        "backend/lint/check_celery_queue_consumers.py --fix."
    ]


def test_a_malformed_helm_list_fails() -> None:
    files = _files() | {
        f"{HELM_TEMPLATES_DIR}/celery-worker-light.yaml": _template(
            "light", "vespa_metadata_sync, connector_deletion"
        )
    }

    assert _messages(check(files)) == [
        f"{HELM_TEMPLATES_DIR}/celery-worker-light.yaml:17: the -Q value "
        '"vespa_metadata_sync, connector_deletion" for worker light is not a '
        "comma-separated list of queue names. Run python3 "
        "backend/lint/check_celery_queue_consumers.py --fix."
    ]


def test_a_helm_worker_without_a_list_or_template_fails() -> None:
    files = _files() | {
        f"{HELM_TEMPLATES_DIR}/celery-worker-light.yaml": _template("light", None)
    }
    del files[f"{HELM_TEMPLATES_DIR}/celery-worker-heavy.yaml"]

    assert _messages(check(files)) == [
        f"{HELM_TEMPLATES_DIR}/celery-worker-light.yaml:10: the light worker command "
        "has no -Q list. Helm keeps -Q so that an older image consumes the same "
        'queues. Add "-Q", "vespa_metadata_sync,connector_deletion".',
        f"{HELM_TEMPLATES_DIR}: no template runs worker heavy. Add a Deployment "
        "template whose command runs onyx.background.celery.versioned_apps.heavy "
        "with -Q.",
    ]


def test_a_helm_command_with_two_queue_lists_fails() -> None:
    template = _template("light", "vespa_metadata_sync,connector_deletion").replace(
        '              "-Q",\n',
        '              "-Q",\n              "vespa_metadata_sync",\n              "-Q",\n',
    )
    files = _files() | {f"{HELM_TEMPLATES_DIR}/celery-worker-light.yaml": template}

    assert _messages(check(files)) == [
        f"{HELM_TEMPLATES_DIR}/celery-worker-light.yaml:10: the light worker command "
        'passes -Q or --queues 2 times. Pass one list: "-Q", '
        '"vespa_metadata_sync,connector_deletion".'
    ]
    assert fix(files) == {}


def test_a_queue_flag_after_the_worker_command_is_not_its_list() -> None:
    template = (
        _template("light", "vespa_metadata_sync,connector_deletion")
        + '        - name: sidecar\n          command: ["tool", "-Q", "other"]\n'
    )
    files = _files() | {f"{HELM_TEMPLATES_DIR}/celery-worker-light.yaml": template}

    assert check(files) == []


def test_a_queue_flag_after_an_inline_worker_command_is_not_its_list() -> None:
    template = """\
spec:
  template:
    spec:
      containers:
        - name: celery-worker-light
          command: ["celery", "-A", "onyx.background.celery.versioned_apps.light", "worker", "--without-gossip", "-Q", "vespa_metadata_sync,connector_deletion"]
        - name: sidecar
          command: ["tool", "-Q", "other"]
"""
    files = _files() | {f"{HELM_TEMPLATES_DIR}/celery-worker-light.yaml": template}

    assert check(files) == []


def test_a_launcher_that_passes_queues_fails() -> None:
    supervisord = _SUPERVISORD.replace(
        "--hostname=light@%%n\n",
        "--hostname=light@%%n\n    -Q vespa_metadata_sync\n",
    )
    dev_script = """\
cmd_worker_docprocessing = [
    "celery",
    "-A",
    "onyx.background.celery.versioned_apps.docprocessing",
    "worker",
    "--queues=docprocessing,port",
    "--without-gossip",
]
"""
    files = _files() | {
        "backend/supervisord.conf": supervisord,
        "backend/scripts/dev_run_background_jobs.py": dev_script,
    }

    assert _messages(check(files)) == [
        "backend/supervisord.conf:9: the light worker command passes -Q. Remove it; "
        "the worker reads its queues from CELERY_WORKER_QUEUES.",
        "backend/scripts/dev_run_background_jobs.py:6: the docprocessing worker "
        "command passes --queues. Remove it; the worker reads its queues from "
        "CELERY_WORKER_QUEUES.",
    ]


def test_a_worker_command_with_gossip_on_fails() -> None:
    template = _template("light", "vespa_metadata_sync,connector_deletion").replace(
        '              "--without-gossip",\n', ""
    )
    supervisord = _SUPERVISORD.replace(
        "versioned_apps.primary worker --without-gossip",
        "versioned_apps.primary worker",
    )
    files = _files() | {
        f"{HELM_TEMPLATES_DIR}/celery-worker-light.yaml": template,
        "backend/supervisord.conf": supervisord,
    }

    assert _messages(check(files)) == [
        f"{HELM_TEMPLATES_DIR}/celery-worker-light.yaml:10: the light worker command "
        "does not pass --without-gossip. With gossip on, a busy worker's event loop "
        "can stop reading other workers' heartbeats and fail its liveness probe. "
        "Add --without-gossip.",
        "backend/supervisord.conf:2: the primary worker command does not pass "
        "--without-gossip. With gossip on, a busy worker's event loop can stop "
        "reading other workers' heartbeats and fail its liveness probe. Add "
        "--without-gossip.",
    ]


def test_fix_rewrites_only_the_helm_lists_that_differ() -> None:
    files = _files() | {
        f"{HELM_TEMPLATES_DIR}/celery-worker-primary.yaml": _template(
            "primary", "celery,periodic_tasks"
        ),
        f"{HELM_TEMPLATES_DIR}/celery-worker-light.yaml": _template(
            "light", "connector_deletion"
        ),
    }

    fixed = fix(files)

    assert fixed == {
        f"{HELM_TEMPLATES_DIR}/celery-worker-primary.yaml": _template(
            "primary", "celery"
        ),
        f"{HELM_TEMPLATES_DIR}/celery-worker-light.yaml": _template(
            "light", "vespa_metadata_sync,connector_deletion"
        ),
    }
    assert check(files | fixed) == []


@pytest.mark.parametrize(
    "heavy",
    [
        'OnyxCeleryWorker.HEAVY: "connector_pruning"',
        "OnyxCeleryWorker.HEAVY: (OnyxCeleryQueues.CONNECTOR_PRUNING, OnyxCeleryQueues.CONNECTOR_DELETION)",
        "OnyxCeleryWorker.HEAVY: (OnyxCeleryQueues.CONNECTOR_DELETION,)",
    ],
)
def test_fix_leaves_helm_alone_when_the_map_has_problems(
    heavy: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = _files() | {
        CONSTANTS_PATH: _CONSTANTS.replace(
            "OnyxCeleryWorker.HEAVY: (OnyxCeleryQueues.CONNECTOR_PRUNING,)", heavy
        ),
        f"{HELM_TEMPLATES_DIR}/celery-worker-primary.yaml": _template(
            "primary", "celery,periodic_tasks"
        ),
    }
    for path, text in files.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
    monkeypatch.setattr(check_celery_queue_consumers, "_REPO_DIR", tmp_path)

    assert check_celery_queue_consumers.main(["--fix"]) == 1
    for path in files:
        if path.startswith(HELM_TEMPLATES_DIR):
            assert (tmp_path / path).read_text() == files[path]
