"""A container gets SIGTERM only at PID 1, and Docker kills it 10 seconds later."""

import configparser
import re
import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT: Path = Path(__file__).resolve().parents[2]
COMPOSE_FILES: list[Path] = [
    path
    for path in sorted(
        (REPO_ROOT / "deployment/docker_compose").glob("docker-compose*.yml")
    )
    # The generated files hold its commands.
    if path.name != "docker-compose.template.yml"
]
SHELLS: tuple[str, ...] = ("sh", "/bin/sh", "bash", "/bin/bash")
LOG_PROGRAM: str = "log-redirect-handler"


def argv(value: str | list[str] | None) -> list[str]:
    return shlex.split(value) if isinstance(value, str) else list(value or [])


def keeps_a_shell(service: dict[str, Any]) -> bool:
    """Whether a shell stays PID 1 and drops the signal."""
    command: list[str] = argv(service.get("entrypoint")) + argv(service.get("command"))
    if len(command) < 3 or command[0] not in SHELLS or command[1] != "-c":
        return False
    script: str = command[2]
    if "trap " in script:
        return False
    steps: list[str] = [step.strip() for step in re.split(r"&&|;|\n", script)]
    last: str = [step for step in steps if step not in ("", "fi")][-1]
    return not last.startswith("exec ")


@pytest.mark.parametrize("path", COMPOSE_FILES, ids=lambda path: path.name)
def test_shell_commands_exec_the_last_program(path: Path) -> None:
    # The merge tags of an overlay, which PyYAML does not know.
    text: str = re.sub(r"!(reset|override)\b", "", path.read_text())
    compose: dict[str, Any] = yaml.safe_load(text)
    services: dict[str, Any] = compose.get("services") or {}
    assert [name for name, spec in services.items() if keeps_a_shell(spec or {})] == []


def test_supervisord_signals_all_programs_at_once() -> None:
    config: configparser.RawConfigParser = configparser.RawConfigParser(
        inline_comment_prefixes=(";", " #")
    )
    config.read(REPO_ROOT / "backend/supervisord.conf")
    programs: set[str] = {
        section.removeprefix("program:")
        for section in config.sections()
        if section.startswith("program:")
    }
    grouped: list[str] = [
        name.strip() for name in config["group:onyx"]["programs"].split(",")
    ]
    assert sorted(grouped) == sorted(programs - {LOG_PROGRAM})
    # supervisord stops the lowest priority last. The default is 999.
    assert config.getint(f"program:{LOG_PROGRAM}", "priority") < 999

    watchdog: list[str] = shlex.split(
        config["program:supervisord_watchdog_celery_beat"]["command"]
    )
    # supervisorctl finds a grouped program only under its full name.
    assert watchdog[watchdog.index("--program") + 1] == "onyx:celery_beat"
