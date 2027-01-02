"""supervisord that loads the code of the background programs one time.

Each background program loads almost the same modules. Here supervisord loads them before
it starts the programs, and a program starts as a fork of supervisord, so all programs
share that memory. supervisord manages them as before: each one is its own process and
its direct child.

A program starts with its command from the config file, as a new interpreter, when a fork
could give it other settings or an unsafe state.
"""

import atexit
import ctypes
import gc
import importlib
import os
import random
import signal
import sys
import threading
import time
from types import ModuleType
from typing import NoReturn

from supervisor import supervisord
from supervisor.options import ServerOptions

from onyx.utils.logger import close_log_files, setup_logger

logger = setup_logger()

# Most programs load these modules, or load what these modules import. A module that
# defines Celery tasks or a Celery app must not be here: it registers tasks and signal
# handlers in every program.
PRELOADED_MODULES: tuple[str, ...] = (
    "celery.apps.beat",
    "celery.apps.worker",
    "celery.bin.celery",
    "onyx.connectors.capability_checks.registry",
    "onyx.indexing.indexing_pipeline",
    "onyx.llm.litellm_singleton",
    "onyx.tools.tool_implementations.web_search.providers",
)

# supervisord sets these variables for each program. No code reads them at import.
_SUPERVISOR_ENV_PREFIX = "SUPERVISOR_"

# The places of arg_start and arg_end in /proc/<pid>/stat, counted after the process name.
_STAT_ARG_START = 45
_STAT_ARG_END = 46

# An exit status has 8 bits. os._exit() raises on a larger number, but sys.exit() does not.
_EXIT_STATUS_MASK = 0xFF

# Longer than the slowest start that we measured (46 s, with a DNS server that does not
# answer). An import that hangs must not keep all programs from their start.
_PRELOAD_LIMIT_SECONDS = 180.0

# supervisord is as large as a worker, so when memory runs out the kernel could stop it,
# and all programs with it. Each program gets this much more than supervisord, in 1/1000
# of the memory limit, so the kernel stops a program first.
_PROGRAM_OOM_SCORE_ADDITION = 100
_MAX_OOM_SCORE_ADJ = 1000

_random_generators: list[random.Random] = []


def _open_files() -> set[str]:
    files: set[str] = set()
    for fd in os.listdir("/proc/self/fd"):
        try:
            files.add(f"{fd}: {os.readlink(f'/proc/self/fd/{fd}')}")
        except FileNotFoundError:
            continue  # the descriptor of listdir itself
    return files


def _start_plain_supervisord(env: dict[str, str]) -> NoReturn:
    os.execve(  # noqa: S606
        sys.executable,
        [sys.executable, "-m", "supervisor.supervisord", *sys.argv[1:]],
        env,
    )


def _give_up_preload(env: dict[str, str]) -> None:
    logger.error(
        "The preload did not end after %s s. Each program loads its own modules.",
        _PRELOAD_LIMIT_SECONDS,
    )
    _start_plain_supervisord(env)


def preload(modules: tuple[str, ...]) -> None:
    """Raises if a fork of this process is not safe after the imports."""
    files_before = _open_files()
    # exec works from a thread too, also while the main thread waits in a system call.
    limit = threading.Timer(
        _PRELOAD_LIMIT_SECONDS, _give_up_preload, args=(dict(os.environ),)
    )
    limit.start()
    try:
        for module in modules:
            importlib.import_module(module)
    finally:
        limit.cancel()
        limit.join()
    close_log_files()

    if threading.active_count() > 1:
        raise RuntimeError(f"An import started a thread: {threading.enumerate()}")
    if new_files := _open_files() - files_before:
        raise RuntimeError(f"An import left a file or a socket open: {new_files}")

    # Some libraries keep a generator of their own.
    _random_generators.extend(
        found for found in gc.get_objects() if type(found) is random.Random
    )

    # A collection writes to each object that it scans, and a write copies the page.
    gc.collect()
    gc.freeze()


def _program_arguments(filename: str, argv: list[str]) -> list[str] | None:
    """sys.argv of the program, or None if the command is not a script that can run in
    this interpreter."""
    if argv[0] == "celery":
        return [filename, *argv[1:]]
    if argv[0] == "python" and len(argv) > 1 and argv[1].endswith(".py"):
        return argv[1:]
    return None


def _set_process_title(argv: list[str]) -> None:
    """monitor_process_memory and operators find a program by its command line."""
    with open("/proc/self/stat", "rb") as stat:
        # The process name can contain spaces, so count from its closing parenthesis.
        fields = stat.read().rpartition(b")")[2].split()
    arg_start, arg_end = int(fields[_STAT_ARG_START]), int(fields[_STAT_ARG_END])
    size = arg_end - arg_start
    if arg_start and size > 0:
        title = "\0".join(argv).encode()[: size - 1]
        ctypes.memmove(arg_start, title.ljust(size, b"\0"), size)
    with open("/proc/self/comm", "w") as comm:
        comm.write(argv[0])


def _let_kernel_stop_program_first() -> None:
    try:
        with open("/proc/self/oom_score_adj", "r+") as f:
            score = int(f.read()) + _PROGRAM_OOM_SCORE_ADDITION
            f.seek(0)
            f.write(str(min(score, _MAX_OOM_SCORE_ADJ)))
    except OSError:
        logger.warning("Could not set oom_score_adj.", exc_info=True)


def _reset_process_state(argv: list[str], program_argv: list[str]) -> None:
    """Undo what a new interpreter would not have."""
    for number in signal.valid_signals():
        if callable(signal.getsignal(number)):
            signal.signal(number, signal.SIG_DFL)
    signal.signal(signal.SIGINT, signal.default_int_handler)

    # Without new seeds, all programs draw the same random numbers.
    for generator in _random_generators:
        generator.seed()
    if numpy_random := sys.modules.get("numpy.random"):
        numpy_random.seed()

    # stdout was maybe a terminal. In the program it is a pipe.
    sys.stdout.reconfigure(  # ty: ignore[unresolved-attribute]
        line_buffering=os.isatty(1)
    )

    sys.argv = program_argv
    sys.orig_argv = [sys.executable, *program_argv]
    if not sys.flags.safe_path:
        sys.path[0] = os.path.dirname(os.path.realpath(program_argv[0]))

    try:
        _set_process_title(argv)
    except Exception:
        logger.warning("Could not set the process title.", exc_info=True)


def _run_script(path: str) -> None:
    """runpy.run_path() also changes sys.argv, and removes the module at the end."""
    module = ModuleType("__main__")
    module.__file__ = os.path.abspath(path)
    sys.modules["__main__"] = module
    with open(path, "rb") as script:
        code = compile(script.read(), module.__file__, "exec", dont_inherit=True)
    exec(code, module.__dict__)  # noqa: S102


def _exit_code(error: SystemExit) -> int:
    if error.code is None:
        return 0
    if isinstance(error.code, int):
        return error.code & _EXIT_STATUS_MASK
    print(error.code, file=sys.stderr)
    return 1


def _run_program(argv: list[str], program_argv: list[str]) -> NoReturn:
    """Run the script as `python <script>` does. The stack below belongs to supervisord,
    so the process must end here."""
    code = 1
    try:
        _reset_process_state(argv, program_argv)
        _run_script(program_argv[0])
        code = 0
    except SystemExit as e:
        code = _exit_code(e)
    except BaseException as e:
        sys.excepthook(type(e), e, e.__traceback__)
    try:
        # The steps of a normal interpreter exit, in the same order.
        threading._shutdown()  # ty: ignore[unresolved-attribute]
        atexit._run_exitfuncs()
        sys.stdout.flush()
        sys.stderr.flush()
    finally:
        os._exit(code)


class PreloadedServerOptions(ServerOptions):
    env_before_preload: dict[str, str] = {}
    env_after_preload: dict[str, str] = {}

    def execve(self, filename: str, argv: list[str], env: dict[str, str]) -> None:
        """supervisord calls this in the forked child, as the last step of a start."""
        _let_kernel_stop_program_first()
        supervisor_env = {
            name: value
            for name, value in env.items()
            if name.startswith(_SUPERVISOR_ENV_PREFIX)
        }
        program_argv = _program_arguments(filename, argv)
        if program_argv is not None:
            # The preloaded modules read their settings from the environment at import.
            expected_env = self.env_before_preload | supervisor_env
            if env == expected_env:
                os.environ.clear()
                os.environ.update(self.env_after_preload | supervisor_env)
                _run_program(argv, program_argv)
            logger.warning(
                "This program does not share memory with the others, because "
                "supervisord.conf changes these variables for it: %s",
                sorted(
                    name
                    for name in env.keys() | expected_env.keys()
                    if env.get(name) != expected_env.get(name)
                ),
            )
        super().execve(filename, argv, env)


def main(modules: tuple[str, ...] = PRELOADED_MODULES) -> None:
    # As process 1 of a container, Python ignores SIGTERM without a handler.
    # supervisord installs its own handlers later.
    signal.signal(signal.SIGTERM, lambda *_: os._exit(128 + signal.SIGTERM))

    env_before = dict(os.environ)
    start = time.monotonic()
    try:
        preload(modules)
    except (Exception, SystemExit):
        logger.exception("Could not preload. Each program loads its own modules.")
        _start_plain_supervisord(env_before)
    print(
        f"supervisord_preload: {len(sys.modules)} modules in "
        f"{time.monotonic() - start:.1f} s",
        flush=True,
    )

    PreloadedServerOptions.env_before_preload = env_before
    PreloadedServerOptions.env_after_preload = dict(os.environ)
    # Some modules set variables at import. A new interpreter must not get them.
    os.environ.clear()
    os.environ.update(env_before)
    supervisord.ServerOptions = PreloadedServerOptions  # ty: ignore[invalid-assignment]
    supervisord.main()


if __name__ == "__main__":
    main()
