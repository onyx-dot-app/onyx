"""Child entry for ``onyx.utils.process_isolation``: read pickled (callable, args,
kwargs) requests from stdin, run each one, and write its pickled result to stdout.
stderr is a pipe that carries nothing: its other end closes when the parent dies.

Run as ``python -m onyx.utils.isolated_runner`` so it works even when the caller is
a daemon (the indexing worker), which can't spawn multiprocessing children.
"""

import fcntl
import os
import pickle
import select
import struct
import sys
from typing import IO

STATUS_OK = "ok"
STATUS_EXC = "exc"
STATUS_UNRELAYABLE = "unrelayable"

_LENGTH = struct.Struct("!Q")


def write_message(stream: IO[bytes], payload: bytes) -> None:
    stream.write(_LENGTH.pack(len(payload)))
    stream.write(payload)
    stream.flush()


def read_message(stream: IO[bytes]) -> bytes:
    """Raises EOFError when the other side is gone."""
    header = stream.read(_LENGTH.size)
    if len(header) < _LENGTH.size:
        raise EOFError
    (length,) = _LENGTH.unpack(header)
    payload = stream.read(length)
    if len(payload) < length:
        raise EOFError
    return payload


def _die_with_parent(parent_pipe: int) -> None:
    """Has the kernel kill this process (SIGIO) when the parent's end of the pipe
    closes. The pipe must carry no data, because data raises the signal too.

    A callee that hangs never sees the end of stdin, and one that holds the GIL stops
    a watcher thread. PR_SET_PDEATHSIG does not fit: it fires when the parent's thread
    ends, and the threads that start children are short-lived."""
    if sys.platform != "linux":
        return
    fcntl.fcntl(parent_pipe, fcntl.F_SETOWN, os.getpid())
    flags = fcntl.fcntl(parent_pipe, fcntl.F_GETFL)
    fcntl.fcntl(parent_pipe, fcntl.F_SETFL, flags | os.O_ASYNC)
    # The parent may have died before the signal was on.
    hangup = select.poll()
    hangup.register(parent_pipe, 0)
    if hangup.poll(0):
        os._exit(1)


def _run(request: bytes) -> bytes:
    fn, args, kwargs = pickle.loads(request)  # noqa: S301
    try:
        payload = (STATUS_OK, fn(*args, **kwargs))
    except Exception as e:
        payload = (STATUS_EXC, e)

    try:
        return pickle.dumps(payload)
    except Exception:
        # Result or exception didn't pickle; relay its repr so the parent still raises.
        return pickle.dumps((STATUS_UNRELAYABLE, repr(payload[1])))


def main() -> None:
    _die_with_parent(os.dup(2))
    # Keep private copies of the real stdin and stdout for the messages, then point
    # the standard streams at devnull so imports or native-lib chatter can't corrupt
    # them.
    requests = os.fdopen(os.dup(0), "rb")
    results = os.fdopen(os.dup(1), "wb")
    devnull = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(devnull, fd)
    os.close(devnull)

    while True:
        try:
            request = read_message(requests)
        except EOFError:
            return
        write_message(results, _run(request))


if __name__ == "__main__":
    main()
