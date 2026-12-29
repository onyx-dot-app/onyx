import io
import re
from typing import IO, Any

from pydantic import BaseModel, Field

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_processing.extract_file_text import (
    XLSX_TRUNCATION_MARKER,
    xlsx_preview_sheets,
)
from onyx.file_processing.file_types import (
    SPREADSHEET_MIME_TYPES,
    OnyxMimeTypes,
    get_bare_mime_type,
)
from onyx.file_processing.zip_limits import ZipSizeLimitError
from onyx.file_store.models import ChatFileType
from onyx.utils.csv_utils import csv_reader

# Per-sheet cap on CSV text returned for in-chat spreadsheet previews. Sheets are
# truncated (at a row boundary) beyond this to keep preview payloads bounded.
MAX_PREVIEW_CHARS_PER_SHEET = 500_000
# Cap on the CSV text of all sheets of one preview, so a workbook of many large
# sheets also gets a bounded payload.
MAX_PREVIEW_CHARS_TOTAL = 2_000_000
# Caps on the grid of one sheet: empty rows and cells take few characters, but
# the browser draws each one.
MAX_PREVIEW_ROWS_PER_SHEET = 10_000
MAX_PREVIEW_CELLS_PER_SHEET = 100_000
# The form of the parsed preview, in its ETag and in the URL that the web app
# asks for (web/src/lib/chat/svc.ts). Change both when the JSON changes: a
# browser keeps an immutable response for its URL.
SPREADSHEET_PREVIEW_FORMAT = "v2"
# Previews parse inside the request, so they get a tighter decompression budget.
MAX_PREVIEW_DECOMPRESSED_BYTES = 100 * 1024 * 1024
_TEXT_APPLICATION_MIME_TYPES = frozenset(
    {
        "application/javascript",
        "application/x-ndjson",
        "application/ndjson",
        "application/csv",
        "application/sql",
        "application/toml",
    }
)


class SpreadsheetSheetPreview(BaseModel):
    name: str
    # The values; the first row is row 1 and the first column is column A.
    csv: str
    truncated: bool
    # The formula of each formula cell in `csv`, by its address ("B2").
    formulas: dict[str, str] = Field(default_factory=dict)


class SpreadsheetPreview(BaseModel):
    sheets: list[SpreadsheetSheetPreview]


def is_spreadsheet_mime_type(mime_type: str | None) -> bool:
    return (
        mime_type is not None
        and get_bare_mime_type(mime_type) in SPREADSHEET_MIME_TYPES
    )


def _preview_row_limit(csv_text: str) -> int:
    """The most rows of a sheet that a preview shows, by its column count."""
    columns = len(next(csv_reader(io.StringIO(csv_text)), []))
    return min(
        MAX_PREVIEW_ROWS_PER_SHEET,
        max(1, MAX_PREVIEW_CELLS_PER_SHEET // max(1, columns)),
    )


def _truncate_csv_at_row_boundary(csv_text: str, max_chars: int, max_rows: int) -> str:
    """Cut CSV text to at most max_chars and max_rows, ending on a row boundary.
    Single forward pass tracking quote parity: a newline only counts as a row boundary
    when it falls outside a quoted field. If no complete row fits within the
    cap, return an empty string rather than emitting malformed CSV."""
    if len(csv_text) <= max_chars and csv_text.count("\n") < max_rows:
        return csv_text
    last_boundary = rows = 0
    in_quotes = False
    for i in range(min(max_chars, len(csv_text))):
        char = csv_text[i]
        if char == '"':
            in_quotes = not in_quotes
        elif char == "\n" and not in_quotes:
            last_boundary = i
            rows += 1
            if rows == max_rows:
                break
    else:
        if len(csv_text) <= max_chars:
            return csv_text
    return csv_text[:last_boundary]


_ADDRESS_ROW = re.compile(r"[A-Z]+(\d+)")


def _formulas_in_rows(formulas: dict[str, str], rows: int) -> dict[str, str]:
    kept: dict[str, str] = {}
    for address, formula in formulas.items():
        match = _ADDRESS_ROW.fullmatch(address)
        if match is not None and int(match.group(1)) <= rows:
            kept[address] = formula
    return kept


def parse_spreadsheet_for_preview(
    file: IO[Any], file_name: str = ""
) -> SpreadsheetPreview:
    """Convert a stored xlsx file into per-sheet CSV text suitable for rendering
    a preview table in the frontend. Sheets larger than
    MAX_PREVIEW_CHARS_PER_SHEET, or with more rows or cells than the grid
    caps, are truncated at a row boundary. Each sheet
    uses the text it keeps of MAX_PREVIEW_CHARS_TOTAL, with its formulas.
    Once the sheets reach that total, the sheet that crosses it is truncated
    the same way, later sheets are left out, and the last sheet shown is
    marked truncated. A truncated sheet keeps the formulas of the rows that
    it shows. Formulas also use the total, in sheet order: the sheet whose
    formulas cross it keeps the formulas that fit, is marked truncated, and
    later sheets are left out."""
    sheet_previews: list[SpreadsheetSheetPreview] = []
    budget = MAX_PREVIEW_CHARS_TOTAL
    try:
        sheets = xlsx_preview_sheets(
            file, file_name, max_decompressed_bytes=MAX_PREVIEW_DECOMPRESSED_BYTES
        )
    except ZipSizeLimitError as e:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(e)) from e
    for title, csv_text, formulas in sheets:
        if budget <= 0:
            if sheet_previews:
                sheet_previews[-1].truncated = True
            break
        truncated = csv_text.endswith(XLSX_TRUNCATION_MARKER)
        if truncated:
            csv_text = csv_text.removesuffix(XLSX_TRUNCATION_MARKER).rstrip("\n")
        max_rows = _preview_row_limit(csv_text)
        shown = _truncate_csv_at_row_boundary(
            csv_text, MAX_PREVIEW_CHARS_PER_SHEET, max_rows
        )
        budget_cut = len(shown) > budget
        if budget_cut:
            shown = _truncate_csv_at_row_boundary(shown, budget, max_rows)
        truncated = truncated or len(shown) < len(csv_text)
        csv_text = shown
        if truncated:
            rows = sum(1 for _ in csv_reader(io.StringIO(csv_text)))
            formulas = _formulas_in_rows(formulas, rows)
        budget -= len(csv_text)
        kept_formulas: dict[str, str] = {}
        for address, formula in formulas.items():
            if len(formula) > budget:
                truncated = budget_cut = True
                break
            kept_formulas[address] = formula
            budget -= len(formula)
        sheet_previews.append(
            SpreadsheetSheetPreview(
                name=title, csv=csv_text, truncated=truncated, formulas=kept_formulas
            )
        )
        if budget_cut:
            break
    return SpreadsheetPreview(sheets=sheet_previews)


def mime_type_to_chat_file_type(mime_type: str | None) -> ChatFileType:
    if mime_type is None:
        return ChatFileType.PLAIN_TEXT

    normalized_mime_type = get_bare_mime_type(mime_type)
    if normalized_mime_type in OnyxMimeTypes.IMAGE_MIME_TYPES:
        return ChatFileType.IMAGE

    if normalized_mime_type in OnyxMimeTypes.TABULAR_MIME_TYPES:
        return ChatFileType.TABULAR

    if normalized_mime_type in OnyxMimeTypes.DOCUMENT_MIME_TYPES:
        return ChatFileType.DOC

    return ChatFileType.PLAIN_TEXT


def is_text_mime_type(mime_type: str) -> bool:
    """Whether a file of this MIME type holds text that a model can read as
    it is: `text/*`, JSON, XML, YAML and similar."""
    normalized = get_bare_mime_type(mime_type)
    return (
        normalized.startswith("text/")
        or normalized in OnyxMimeTypes.TEXT_MIME_TYPES
        or normalized in _TEXT_APPLICATION_MIME_TYPES
        or normalized.endswith(("+json", "+xml"))
    )


def tool_output_chat_file_type(mime_type: str) -> ChatFileType:
    """The type of a file that a tool saved in a chat. Unlike
    `mime_type_to_chat_file_type`, which keeps its fallback for uploads, a
    type that is not text is BINARY, so no reader decodes audio as text."""
    file_type = mime_type_to_chat_file_type(mime_type)
    if file_type is ChatFileType.PLAIN_TEXT and not is_text_mime_type(mime_type):
        return ChatFileType.BINARY
    return file_type
