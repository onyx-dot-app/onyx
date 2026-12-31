"""These tests start a real supervisord, because the subject is what a program sees when
it is a fork of supervisord and not a new interpreter."""

import configparser
import gzip
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from onyx.background.supervisord_preload import _program_arguments

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="the background container runs Linux"
)

BACKEND_DIR = Path(__file__).resolve().parents[4]
WAIT_SECONDS = 60.0

PLAIN = "from supervisor.supervisord import main; main()"
PRELOAD = "from onyx.background.supervisord_preload import main; main({modules!r})"
# Loaded in no new interpreter, so it shows that a program is a fork.
MARKER_MODULE = "colorsys"

PROBE = """
import gc, json, os, signal, sys, time
import __main__
fds = {}
for fd in os.listdir("/proc/self/fd"):
    try:
        fds[fd] = os.readlink(f"/proc/self/fd/{fd}").split(":")[0]
    except FileNotFoundError:
        pass
umask = os.umask(0)
os.umask(umask)
report = {
    "forked": "colorsys" in sys.modules,
    "pid": os.getpid(),
    "frozen_objects": gc.get_freeze_count(),
    "oom_score_adj": int(open("/proc/self/oom_score_adj").read()),
    "same": {
        "argv": sys.argv,
        "orig_argv": sys.orig_argv[1:],
        "path": sys.path,
        "cwd": os.getcwd(),
        "env": dict(sorted(os.environ.items())),
        "main_file": __main__.__file__,
        "main_name": __name__,
        "main_spec": repr(__main__.__spec__),
        "handlers": {
            str(s): repr(signal.getsignal(s)).split(" at ")[0]
            for s in sorted(signal.valid_signals())
        },
        "mask": sorted(signal.pthread_sigmask(signal.SIG_BLOCK, [])),
        "leads_its_group": os.getpgrp() == os.getpid(),
        "parent_is_supervisord": os.getppid() == int(open(sys.argv[2]).read()),
        "fds": fds,
        "umask": umask,
        "line_buffering": [sys.stdout.line_buffering, sys.stderr.line_buffering],
        "comm": open("/proc/self/comm").read(),
    },
    "cmdline": open("/proc/self/cmdline").read().split("\\0"),
}
with open(sys.argv[1] + ".tmp", "w") as f:
    json.dump(report, f)
os.rename(sys.argv[1] + ".tmp", sys.argv[1])
print("probe is ready", flush=True)
time.sleep(600)
"""


def _wait_for(condition: Callable[[], Any], what: str) -> Any:
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        if result := condition():
            return result
        threading.Event().wait(0.05)
    raise AssertionError(f"Timed out: {what}")


class Supervisor:
    def __init__(
        self,
        directory: Path,
        code: str,
        programs: str,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        self.directory: Path = directory
        self.log: Path = directory / "supervisord.log"
        self.conf: Path = directory / "supervisord.conf"
        bin_dir = directory / "bin"
        bin_dir.mkdir()
        celery = bin_dir / "celery"
        celery.write_text(f"#!{sys.executable}\n{PROBE}")
        celery.chmod(0o755)
        (directory / "probe.py").write_text(PROBE)
        # A short path, because the path of a unix socket has a limit of 108 bytes.
        self.conf.write_text(
            textwrap.dedent(f"""
            [supervisord]
            nodaemon=true
            logfile={self.log}
            pidfile={directory}/supervisord.pid
            childlogdir={directory}
            [supervisorctl]
            serverurl=unix://{directory}/s.sock
            [unix_http_server]
            file={directory}/s.sock
            [rpcinterface:supervisor]
            supervisor.rpcinterface_factory = supervisor.rpcinterface:make_main_rpcinterface
            """)
            + textwrap.dedent(programs)
        )
        env = {
            "PATH": f"{bin_dir}:{Path(sys.executable).parent}:{os.environ['PATH']}",
            "PYTHONPATH": str(BACKEND_DIR),
            "HOME": str(directory),
            "LOG_TO_FILE": "false",
            **(extra_env or {}),
        }
        with open(directory / "stdout.log", "w") as stdout:
            self.process: subprocess.Popen[bytes] = subprocess.Popen(
                [sys.executable, "-c", code, "-c", str(self.conf)],
                cwd=directory,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=subprocess.STDOUT,
            )

    def ctl(self, *args: str) -> str:
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "supervisor.supervisorctl",
                "-c",
                str(self.conf),
                *args,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=WAIT_SECONDS,
        ).stdout

    def report(self, name: str) -> dict[str, Any]:
        path = self.directory / name
        _wait_for(path.exists, f"{name}: {self.output()}")
        return json.loads(path.read_text())

    def output(self) -> str:
        return (self.directory / "stdout.log").read_text()

    def wait_for_log(self, pattern: str) -> str:
        match = _wait_for(
            lambda: (
                re.search(pattern, self.log.read_text()) if self.log.exists() else None
            ),
            f"{pattern} in {self.output()}",
        )
        return match.group(0)

    def stop(self) -> int:
        if self.process.poll() is None:
            self.process.terminate()
        try:
            return self.process.wait(timeout=WAIT_SECONDS)
        finally:
            self.process.kill()


@pytest.fixture
def start(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[Callable[..., Supervisor]]:
    started: list[Supervisor] = []

    def _start(
        code: str, programs: str, extra_env: dict[str, str] | None = None
    ) -> Supervisor:
        supervisor = Supervisor(tmp_path_factory.mktemp("s"), code, programs, extra_env)
        started.append(supervisor)
        return supervisor

    yield _start
    for supervisor in started:
        supervisor.stop()


def _preload(*modules: str) -> str:
    return PRELOAD.format(modules=modules or (MARKER_MODULE,))


def _program(name: str, command: str, extra: str = "") -> str:
    return (
        f"[program:{name}]\ncommand={command}\nredirect_stderr=true\n"
        f"stopasgroup=true\nstartsecs=0\nstdout_logfile=%(here)s/{name}.log\n{extra}\n"
    )


def _probe(name: str, extra: str = "") -> str:
    return _program(name, f"python probe.py {name}.json supervisord.pid", extra)


CELERY_PROBE = _program(
    "celery_probe",
    "celery celery_probe.json supervisord.pid --hostname=primary@%%n",
)


@pytest.mark.parametrize("extra_env", [{}, {"PYTHONSAFEPATH": "1"}])
def test_a_program_sees_what_a_new_interpreter_sees(
    start: Callable[..., Supervisor], extra_env: dict[str, str]
) -> None:
    programs = _probe("script") + CELERY_PROBE
    plain = start(PLAIN, programs, extra_env)
    forked = start(_preload(), programs, extra_env)

    for name in ("script.json", "celery_probe.json"):
        expected, actual = plain.report(name), forked.report(name)
        assert not expected["forked"]
        assert actual["forked"]
        # A collection copies the shared memory of each object that is not frozen.
        assert actual["frozen_objects"] > 0
        # The two supervisors differ only in their directory.
        expected_same = json.loads(
            json.dumps(expected["same"]).replace(
                str(plain.directory), str(forked.directory)
            )
        )
        assert actual["same"] == expected_same

    # monitor_process_memory looks for this argument.
    cmdline = forked.report("celery_probe.json")["cmdline"]
    assert cmdline[0] == "celery"
    assert "--hostname=primary@%n" in cmdline


def test_programs_draw_different_random_numbers(
    start: Callable[..., Supervisor], tmp_path: Path
) -> None:
    (tmp_path / "own_generator.py").write_text(
        "import random\ngenerator = random.Random()\n"
    )
    (tmp_path / "draw.py").write_text(
        "import random, numpy\n"
        "from own_generator import generator\n"
        "print(random.random(), numpy.random.random(), generator.random())\n"
    )
    supervisor = start(
        f"import sys; sys.path.append({str(tmp_path)!r}); "
        + _preload("numpy.random", "own_generator"),
        "".join(
            _program(name, f"python {tmp_path}/draw.py", "autorestart=false")
            for name in ("one", "two")
        ),
    )
    draws = []
    for name in ("one", "two"):
        supervisor.wait_for_log(f"exited: {name}")
        draws.append((supervisor.directory / f"{name}.log").read_text().split())

    assert len(draws[0]) == len(draws[1]) == 3
    assert not set(draws[0]) & set(draws[1])


def test_the_kernel_stops_each_program_before_supervisord(
    start: Callable[..., Supervisor],
) -> None:
    supervisor = start(
        _preload(), _probe("forked") + _probe("new", 'environment=LOG_LEVEL="debug"')
    )
    forked, new = supervisor.report("forked.json"), supervisor.report("new.json")
    path = Path(f"/proc/{supervisor.process.pid}/oom_score_adj")

    assert forked["forked"] and not new["forked"]
    assert forked["oom_score_adj"] == new["oom_score_adj"]
    assert forked["oom_score_adj"] > int(path.read_text())


def test_exit_statuses_do_not_change(
    start: Callable[..., Supervisor], tmp_path: Path
) -> None:
    scripts = {
        "ok": "",
        "code": "import sys; sys.exit(3)",
        "negative": "import sys; sys.exit(-1)",
        "large": "import sys; sys.exit(2**31 + 5)",
        "message": "import sys; sys.exit('bad settings')",
        "crash": "raise ValueError('crashed at its start')",
        "sigkill": "import os; os.kill(os.getpid(), 9)",
        "atexit": "import atexit, sys; atexit.register(print, 'said goodbye'); sys.exit(4)",
        "thread": "import threading, time; threading.Thread(target=lambda: (time.sleep(0.3), print('thread done'))).start()",
    }
    programs = ""
    for name, script in scripts.items():
        (tmp_path / f"{name}.py").write_text(script)
        programs += _program(name, f"python {tmp_path}/{name}.py", "autorestart=false")

    seen: list[tuple[dict[str, str], dict[str, str]]] = []
    for code in (PLAIN, _preload()):
        supervisor = start(code, programs)
        statuses = {
            name: supervisor.wait_for_log(
                rf"(exited: {name} \(.*?;|exited: {name} .*?\))"
            )
            for name in scripts
        }
        last_lines = {
            name: (supervisor.directory / f"{name}.log").read_text()[-40:]
            for name in scripts
        }
        seen.append((statuses, last_lines))

    assert seen[0] == seen[1]
    assert "exit status 3" in seen[1][0]["code"]
    assert "SIGKILL" in seen[1][0]["sigkill"]
    assert seen[1][1]["thread"] == "thread done\n"


class _SentryServer(BaseHTTPRequestHandler):
    events: list[bytes] = []

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        self.events.append(body)
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        pass


def test_sentry_gets_the_error_of_a_program_that_crashes_at_its_start(
    start: Callable[..., Supervisor],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sentry sends in a thread, so the event needs the exit callbacks."""
    events: list[bytes] = []
    monkeypatch.setattr(_SentryServer, "events", events)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _SentryServer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        (tmp_path / "crash.py").write_text(
            "import sentry_sdk\n"
            f"sentry_sdk.init(dsn='http://key@127.0.0.1:{server.server_port}/1')\n"
            "raise ValueError('crashed at its start')\n"
        )
        supervisor = start(
            _preload(MARKER_MODULE, "sentry_sdk"),
            _program("crash", f"python {tmp_path}/crash.py", "autorestart=false"),
        )
        supervisor.wait_for_log(r"exited: crash \(exit status 1")
    finally:
        server.shutdown()
        server.server_close()
    assert any(b"crashed at its start" in event for event in events)


def test_supervisord_restarts_and_stops_a_forked_program(
    start: Callable[..., Supervisor],
) -> None:
    supervisor = start(_preload(), _probe("probe", "autorestart=true"))
    report_file = supervisor.directory / "probe.json"
    pids = [supervisor.report("probe.json")["pid"]]

    restarts: list[Callable[[], object]] = [
        lambda: os.kill(pids[-1], signal.SIGKILL),
        lambda: os.kill(pids[-1], signal.SIGTERM),
        lambda: supervisor.ctl("restart", "probe"),
    ]
    for restart in restarts:
        report_file.unlink()
        restart()
        report = supervisor.report("probe.json")
        assert report["forked"]
        assert report["pid"] not in pids
        pids.append(report["pid"])

    assert supervisor.stop() == 0
    for pid in pids:
        assert not Path(f"/proc/{pid}").exists()


def test_a_program_with_its_own_settings_is_a_new_interpreter(
    start: Callable[..., Supervisor], tmp_path: Path
) -> None:
    """A preloaded module read its settings before the fork, and can also set some."""
    (tmp_path / "sets_env.py").write_text(
        "import os\nos.environ['FROM_IMPORT'] = '1'\n"
    )
    code = f"import sys; sys.path.append({str(tmp_path)!r}); " + _preload(
        MARKER_MODULE, "sets_env"
    )
    supervisor = start(
        code,
        _probe("shared")
        + _probe("other", 'environment=LOG_LEVEL="debug"')
        + _probe("equal", 'environment=FROM_IMPORT="1"'),
    )
    shared, other, equal = (
        supervisor.report(f"{name}.json") for name in ("shared", "other", "equal")
    )

    assert shared["forked"]
    assert shared["same"]["env"]["FROM_IMPORT"] == "1"
    assert not other["forked"]
    assert other["same"]["env"]["LOG_LEVEL"] == "debug"
    assert "['LOG_LEVEL']" in (supervisor.directory / "other.log").read_text()
    assert "FROM_IMPORT" not in other["same"]["env"]
    assert not equal["forked"]
    assert equal["same"]["env"]["FROM_IMPORT"] == "1"


@pytest.mark.parametrize(
    "module",
    [
        "raise ImportError('broken')",
        "raise SystemExit(1)",
        "import threading, time\n"
        "threading.Thread(target=time.sleep, args=(600,), daemon=True).start()",
        "import socket\nconnection = socket.socket()",
    ],
)
def test_an_unsafe_preload_starts_the_plain_supervisord(
    start: Callable[..., Supervisor], tmp_path: Path, module: str
) -> None:
    (tmp_path / "unsafe_module.py").write_text(
        f"import os\nos.environ['X']='1'\n{module}"
    )
    code = f"import sys; sys.path.append({str(tmp_path)!r}); " + _preload(
        MARKER_MODULE, "unsafe_module"
    )
    supervisor = start(code, _probe("probe"))
    report = supervisor.report("probe.json")

    assert not report["forked"]
    assert "X" not in report["same"]["env"]
    assert "Could not preload" in supervisor.output()


def test_an_import_that_hangs_starts_the_plain_supervisord(
    start: Callable[..., Supervisor], tmp_path: Path
) -> None:
    # select() waits in a system call, so no signal handler or exception can end it.
    (tmp_path / "hangs.py").write_text("import select\nselect.select([], [], [])\n")
    code = (
        f"import sys; sys.path.append({str(tmp_path)!r}); "
        "import onyx.background.supervisord_preload as p; "
        "p._PRELOAD_LIMIT_SECONDS = 1.0; p.main(('hangs',))"
    )
    supervisor = start(code, _probe("probe"))

    assert not supervisor.report("probe.json")["forked"]
    assert "The preload did not end" in supervisor.output()


# OpenBLAS stops its own threads before a fork. Without them, the count shows the native
# threads of each other library.
PRELOAD_REPORT = """
import contextvars, gc, json, os, random, threading
from onyx.background import supervisord_preload
supervisord_preload.preload(supervisord_preload.PRELOADED_MODULES)

import sys
import celery._state
import celery.signals
from onyx.db.engine.sql_engine import SqlEngine
from onyx.utils import variable_functionality
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR
lock_types = (type(threading.Lock()), type(threading.RLock()))
gc.unfreeze()
print(json.dumps({
    "numpy_random": "numpy.random" in sys.modules,
    "onyx_random_generators": [
        f"{module}.{name}"
        for module in list(sys.modules) if module.startswith(("onyx.", "ee."))
        for name, value in vars(sys.modules[module]).items()
        if isinstance(value, random.Random)
    ],
    "held_locks": sum(
        "unlocked" not in repr(lock)
        for lock in {
            id(value): value
            for owner in gc.get_objects()
            for value in gc.get_referents(owner)
            if isinstance(value, lock_types)
        }.values()
    ),
    "threads": len(os.listdir("/proc/self/task")),
    "task_modules": sorted(
        m for m in sys.modules
        if ".background.celery.apps" in m or ".background.celery.versioned_apps" in m
        or (".celery.tasks." in m and not m.endswith("beat_schedule"))
    ),
    "task_registrations": sorted(
        f.__module__ for f in celery._state._on_app_finalizers
        if f.__module__ != "celery.app.builtins"
    ),
    "signal_receivers": sorted(
        name for name in celery.signals.__all__
        if getattr(celery.signals, name).receivers
    ),
    "enterprise_edition": variable_functionality.global_version.is_ee_version(),
    "versioned_lookups":
        variable_functionality.fetch_versioned_implementation.cache_info().currsize,
    "engine": SqlEngine._engine is not None,
    "tenant": CURRENT_TENANT_ID_CONTEXTVAR in contextvars.copy_context(),
}))
"""


def test_the_preloaded_modules_leave_nothing_that_a_fork_can_share() -> None:
    """preload() itself raises on a Python thread, an open file or an open socket."""
    result = subprocess.run(
        [sys.executable, "-c", PRELOAD_REPORT],
        cwd=BACKEND_DIR,
        env={
            **os.environ,
            "OPENBLAS_NUM_THREADS": "1",
            # An import that starts Sentry would share its connection and its thread.
            "SENTRY_DSN": "http://key@127.0.0.1:9/1",
            "PYTHONPATH": str(BACKEND_DIR),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.splitlines()[-1]) == {
        "numpy_random": False,
        "onyx_random_generators": [],
        "held_locks": 0,
        "threads": 1,
        "task_modules": [],
        "task_registrations": [],
        "signal_receivers": [],
        "enterprise_edition": False,
        "versioned_lookups": 0,
        "engine": False,
        "tenant": False,
    }


def test_each_background_program_shares_the_preloaded_modules() -> None:
    config = configparser.RawConfigParser()
    config.read(BACKEND_DIR / "supervisord.conf")
    own_interpreter = {
        section.removeprefix("program:")
        for section in config.sections()
        if section.startswith("program:")
        and _program_arguments("/bin/x", shlex.split(config[section]["command"]))
        is None
    }
    # The watchdog loads few modules, and the log handler is not Python.
    assert own_interpreter == {
        "supervisord_watchdog_celery_beat",
        "log-redirect-handler",
    }
