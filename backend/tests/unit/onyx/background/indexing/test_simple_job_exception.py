"""A job sends its error text through a pipe that the worker reads after the job ends."""

from collections.abc import Callable

import pytest

from onyx.background.indexing.job_client import SimpleJobClient, SimpleJobException

_WAIT_SECONDS = 60


def _raise_error(message: str) -> None:
    raise RuntimeError(message)


def _raise_job_exception(message: str) -> None:
    raise SimpleJobException(message, code=250)


@pytest.mark.parametrize(
    "job_function, exit_code", [(_raise_error, 255), (_raise_job_exception, 250)]
)
# The second character takes 4 bytes in the pipe.
@pytest.mark.parametrize("character", ["x", "\U0001f600"])
def test_a_job_with_a_large_error_text_ends(
    job_function: Callable, exit_code: int, character: str
) -> None:
    message = f"first words {character * 200_000} last words"
    job = SimpleJobClient().submit(job_function, message)
    assert job is not None and job.process is not None

    job.process.join(timeout=_WAIT_SECONDS)
    ended = not job.process.is_alive()
    job.process.kill()

    assert ended
    assert job.process.exitcode == exit_code
    error = job.exception()
    assert error.startswith("Traceback")
    assert "first words" in error
    assert "characters omitted" in error
    assert error.rstrip().endswith("last words")


def test_a_short_error_text_is_complete() -> None:
    job = SimpleJobClient().submit(_raise_error, "the connector failed")
    assert job is not None and job.process is not None

    job.process.join(timeout=_WAIT_SECONDS)

    error = job.exception()
    assert "omitted" not in error
    assert error.rstrip().endswith("RuntimeError: the connector failed")
