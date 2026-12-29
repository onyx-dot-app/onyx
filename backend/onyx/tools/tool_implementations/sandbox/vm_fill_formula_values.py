"""Runs in the sandbox VM, not in the backend: workbook_values sends this file
to the VM's python3 on stdin. Standard library only.

When a formula cell of the workbook at the path in argv[1] has no stored value
(openpyxl saves formulas without values), LibreOffice calculates every formula
and the workbook is replaced by its copy with the values. A workbook in which
each formula has a value stays as it is. Prints "filled" when it replaced the
workbook."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from xml.etree.ElementTree import iterparse

MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
SHEET_PART = re.compile(r"xl/worksheets/[^/]+\.xml")
# LibreOffice keeps the stored values of an Excel file by default. A stored
# value can be out of date, so the profile makes it calculate all formulas.
PROFILE = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" \
xmlns:xs="http://www.w3.org/2001/XMLSchema" \
xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<item oor:path="/org.openoffice.Office.Calc/Formula/Load">\
<prop oor:name="OOXMLRecalcMode" oor:op="fuse"><value>0</value></prop></item>
</oor:items>
"""


def lacks_values(path: str) -> bool:
    with zipfile.ZipFile(path) as book:
        for name in book.namelist():
            if not SHEET_PART.fullmatch(name):
                continue
            with book.open(name) as sheet:
                # The VM has no defusedxml, and the agent's own file can
                # only harm its own VM.
                for _, element in iterparse(sheet):  # noqa: S314
                    if element.tag != MAIN + "c":
                        continue
                    if element.find(MAIN + "f") is not None:
                        value = element.find(MAIN + "v")
                        if value is None or not value.text:
                            return True
                    element.clear()
    return False


def main() -> None:
    path = sys.argv[1]
    if not lacks_values(path):
        return
    scratch = tempfile.mkdtemp()
    try:
        os.makedirs(f"{scratch}/profile/user")
        with open(f"{scratch}/profile/user/registrymodifications.xcu", "w") as f:
            f.write(PROFILE)
        subprocess.run(
            [
                "soffice",
                f"-env:UserInstallation=file://{scratch}/profile",
                "--headless",
                "--calc",
                "--convert-to",
                "xlsx:Calc MS Excel 2007 XML",
                "--outdir",
                f"{scratch}/out",
                path,
            ],
            env={**os.environ, "SAL_USE_VCLPLUGIN": "svp"},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )
        # The output's extension is .xlsx, also for a source named .XLSX.
        # LibreOffice exits 0 when it cannot load the source.
        stem = os.path.splitext(os.path.basename(path))[0]
        converted = f"{scratch}/out/{stem}.xlsx"
        if not os.path.isfile(converted) or os.path.getsize(converted) == 0:
            sys.exit("LibreOffice wrote no workbook")
        # In the workbook's directory, so the replace is atomic.
        handle, staged = tempfile.mkstemp(dir=os.path.dirname(path) or ".")
        os.close(handle)
        try:
            shutil.copyfile(converted, staged)
            shutil.copymode(path, staged)
            os.replace(staged, path)
        except BaseException:
            os.unlink(staged)
            raise
        print("filled")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    main()
