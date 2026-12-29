from pathlib import Path
from typing import cast
from unittest.mock import MagicMock
from uuid import uuid4

import openpyxl
import pytest
from openpyxl.worksheet.worksheet import Worksheet

from onyx.server.features.sandbox.harness_base import HarnessSandboxError
from onyx.server.features.sandbox.models import HarnessSandboxRef, HookCommandResult
from onyx.tools.tool_implementations.sandbox import (
    vm_fill_formula_values,
    workbook_values,
)

REF = HarnessSandboxRef(tenant_id="tenant", sandbox_id=uuid4(), session_id=uuid4())


def _workbook(path: Path, *, formula: bool) -> Path:
    book = openpyxl.Workbook()
    sheet = cast(Worksheet, book.active)
    sheet.append(["Units", 4])
    sheet.append(["Total", "=B1*2" if formula else 8])
    book.save(path)
    return path


def test_an_openpyxl_formula_has_no_stored_value(tmp_path: Path) -> None:
    assert vm_fill_formula_values.lacks_values(
        str(_workbook(tmp_path / "formula.xlsx", formula=True))
    )
    assert not vm_fill_formula_values.lacks_values(
        str(_workbook(tmp_path / "plain.xlsx", formula=False))
    )


def test_a_workbook_with_all_its_values_stays_as_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _workbook(tmp_path / "plain.xlsx", formula=False)
    before = path.read_bytes()
    monkeypatch.setattr(vm_fill_formula_values.sys, "argv", ["-", str(path)])
    run = MagicMock()
    monkeypatch.setattr(vm_fill_formula_values.subprocess, "run", run)

    vm_fill_formula_values.main()

    run.assert_not_called()
    assert path.read_bytes() == before


def test_only_an_xlsx_file_is_filled_and_a_failure_keeps_the_file() -> None:
    sandbox = MagicMock()
    workbook_values.fill_formula_values(sandbox, REF, "report.csv")
    workbook_values.fill_formula_values(sandbox, REF, "macros.xlsm")
    sandbox.run_hook_command.assert_not_called()

    sandbox.run_hook_command.return_value = HookCommandResult(
        completion="exited", exit_code=1, stdout="", stderr="no", truncated=False
    )
    workbook_values.fill_formula_values(sandbox, REF, "Budget.XLSX")
    sandbox.run_hook_command.side_effect = HarnessSandboxError("sandbox gone")
    workbook_values.fill_formula_values(sandbox, REF, "budget.xlsx")

    assert [call.args[1] for call in sandbox.run_hook_command.call_args_list] == [
        "exec python3 -I - Budget.XLSX",
        "exec python3 -I - budget.xlsx",
    ]


@pytest.mark.parametrize("name", ["report.xlsx", "Report.XLSX"])
def test_a_fill_keeps_the_files_beside_the_workbook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    path = _workbook(tmp_path / "book.xlsx", formula=True).rename(tmp_path / name)
    sibling = tmp_path / "report.xlsx.values"
    sibling.write_bytes(b"mine")
    path.chmod(0o640)

    def convert(command: list[str], **_kwargs: object) -> None:
        out = Path(command[command.index("--outdir") + 1])
        out.mkdir()
        # LibreOffice names the output with the extension of --convert-to.
        (out / f"{path.stem}.xlsx").write_bytes(b"filled")

    monkeypatch.setattr(vm_fill_formula_values.sys, "argv", ["-", str(path)])
    monkeypatch.setattr(vm_fill_formula_values.subprocess, "run", convert)

    vm_fill_formula_values.main()

    assert path.read_bytes() == b"filled"
    assert path.stat().st_mode & 0o777 == 0o640
    assert sibling.read_bytes() == b"mine"
    assert {file.name for file in tmp_path.iterdir()} == {path.name, sibling.name}
