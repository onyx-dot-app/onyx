"""Stored values for the formulas of a workbook that a publish reads from the
VM. A viewer, a download preview and library_read show the stored value of a
formula cell and calculate nothing, and openpyxl saves formulas without
values."""

import functools
import posixpath
import shlex
from pathlib import Path

from onyx.server.features.sandbox.harness_base import HarnessSandbox
from onyx.server.features.sandbox.models import HarnessSandboxRef
from onyx.utils.logger import setup_logger

logger = setup_logger()


@functools.cache
def fill_formula_values_script() -> bytes:
    return Path(__file__).with_name("vm_fill_formula_values.py").read_bytes()


FILL_FORMULA_VALUES_TIMEOUT_SECONDS = 60.0
_OUTPUT_MAX_BYTES = 4096


def fill_formula_values(
    sandbox: HarnessSandbox, ref: HarnessSandboxRef, path: str
) -> None:
    """Give each formula of the .xlsx file at `path` (in the VM, relative to
    the session directory or absolute) its value, calculated with the VM's
    LibreOffice, when a formula has none. Another file is not touched. A
    failure is logged, and the file stays as it is."""
    if posixpath.splitext(path)[1].lower() != ".xlsx":
        return
    try:
        result = sandbox.run_hook_command(
            ref,
            f"exec python3 -I - {shlex.quote(path)}",
            stdin=fill_formula_values_script(),
            env={},
            timeout_seconds=FILL_FORMULA_VALUES_TIMEOUT_SECONDS,
            max_output_bytes=_OUTPUT_MAX_BYTES,
        )
    except Exception:
        logger.warning("workbook_values_failed path=%r", path, exc_info=True)
        return
    if result.completion != "exited" or result.exit_code != 0:
        logger.warning(
            "workbook_values_failed path=%r completion=%s exit_code=%s stderr=%r",
            path,
            result.completion,
            result.exit_code,
            result.stderr,
        )
