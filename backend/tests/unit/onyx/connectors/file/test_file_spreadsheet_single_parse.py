import io
from typing import IO
from unittest.mock import patch

import openpyxl
import pytest

from onyx.connectors.file.connector import _process_file
from onyx.connectors.models import TabularSection
from onyx.file_processing import extract_file_text


@pytest.mark.parametrize("unstructured_api_key", [None, "key"])
@pytest.mark.parametrize("file_name", ["Budget.xlsx", "Budget.xlsm"])
def test_spreadsheet_is_parsed_once(
    file_name: str, unstructured_api_key: str | None
) -> None:
    workbook = openpyxl.Workbook(write_only=True)
    sheet = workbook.create_sheet("Sheet")
    sheet.append(["region", "total"])
    sheet.append(["north", 42])
    content = io.BytesIO()
    workbook.save(content)

    staged: list[bytes] = []

    def stage(csv_file: IO[bytes], _content_type: str) -> str:
        staged.append(csv_file.read())
        return "staged-file"

    with (
        patch.object(
            extract_file_text,
            "get_unstructured_api_key",
            return_value=unstructured_api_key,
        ),
        patch.object(
            extract_file_text,
            "get_image_extraction_and_analysis_enabled",
            return_value=False,
        ),
        patch.object(
            extract_file_text, "unstructured_to_text", return_value="unused"
        ) as unstructured_to_text,
        patch.object(
            extract_file_text,
            "_load_readonly_workbook",
            wraps=extract_file_text._load_readonly_workbook,
        ) as load_workbook,
    ):
        documents = _process_file(
            file_id="file-1",
            file_name=file_name,
            file=content,
            metadata=None,
            pdf_pass=None,
            file_type=None,
            stage=stage,
        )

    assert load_workbook.call_count == 1
    unstructured_to_text.assert_not_called()
    assert staged == [b"region,total\nnorth,42\n"]
    assert documents[0].sections == [
        TabularSection(
            csv_file_id="staged-file",
            link=file_name,
            heading=f"{file_name} :: Sheet",
        )
    ]
