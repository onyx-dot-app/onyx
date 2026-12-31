"""The fork server of `SimpleJobClient` imports this module last, after the module of
the job. Do not import it in a worker, because the import has side effects.

An error here stops the fork server, and the worker then spawns its jobs."""

import gc
import os
import random
import sys
import threading

from onyx.utils.logger import close_log_files

# A child compares this with its parent, to see that the fork server still runs.
FORK_SERVER_PID = os.getpid()

_STANDARD_STREAMS = 3


def _sockets() -> set[str]:
    sockets: dict[int, str] = {}
    for fd in map(int, os.listdir("/proc/self/fd")):
        try:
            target = os.readlink(f"/proc/self/fd/{fd}")
        except FileNotFoundError:
            continue  # the descriptor of listdir itself
        if target.startswith("socket:"):
            sockets[fd] = target
    # A standard stream can be a socket.
    streams = {sockets.get(fd) for fd in range(_STANDARD_STREAMS)}
    return {target for target in sockets.values() if target not in streams}


def _check_fork_is_safe() -> None:
    if threading.active_count() > 1:
        raise RuntimeError(f"An import started a thread: {threading.enumerate()}")
    # The fork server itself listens on one socket.
    if len(sockets := _sockets()) > 1:
        raise RuntimeError(f"An import left a socket open: {sockets}")


def new_random_seeds() -> None:
    """Without this, all children draw the same numbers. Python itself does it for the
    functions of `random` only."""
    for generator in _random_generators:
        generator.seed()
    if numpy_random := sys.modules.get("numpy.random"):
        numpy_random.seed()


# The fork server writes no logs. An open file would keep the disk space of a log that
# was rotated away and deleted.
close_log_files()
_check_fork_is_safe()
# Some libraries keep a generator of their own.
_random_generators = [
    found for found in gc.get_objects() if type(found) is random.Random
]
