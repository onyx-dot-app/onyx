import logging
from collections.abc import Iterator
from logging.handlers import RotatingFileHandler
from pathlib import Path

import pytest

from onyx.utils.logger import reopen_log_files


@pytest.fixture
def file_logger(tmp_path: Path) -> Iterator[logging.Logger]:
    logger = logging.getLogger("test_reopen_log_files")
    logger.propagate = False
    handler = RotatingFileHandler(tmp_path / "job.log", maxBytes=1000, backupCount=2)
    logger.addHandler(handler)
    yield logger
    logger.removeHandler(handler)
    handler.close()


def test_a_write_after_a_rotation_goes_to_the_current_file(
    tmp_path: Path, file_logger: logging.Logger
) -> None:
    """A forked process inherits the open file. Another process can rotate that file
    before the fork."""
    current = tmp_path / "job.log"
    rotated = tmp_path / "job.log.1"
    file_logger.error("before")
    current.rename(rotated)
    current.write_text("")

    reopen_log_files()
    file_logger.error("after")

    assert rotated.read_text() == "before\n"
    assert current.read_text() == "after\n"
