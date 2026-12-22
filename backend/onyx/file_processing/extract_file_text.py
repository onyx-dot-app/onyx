import csv
import gc
import io
import json
import os
import re
import tempfile
import time
import unicodedata
import zipfile
from collections.abc import Callable, Iterator, Sequence
from email.header import decode_header
from email.header import make_header
from email.message import Message
from email.parser import Parser as EmailParser
from io import BytesIO
from typing import IO, TYPE_CHECKING, Any, NamedTuple, Optional, cast
from zipfile import BadZipFile

import chardet
import openpyxl
from openpyxl.worksheet._read_only import ReadOnlyWorksheet

from onyx.configs.app_configs import (
    MAX_EMBEDDED_IMAGES_PER_FILE,
    MAX_XLSX_CELLS_PER_SHEET,
    PDF_TEXT_EXTRACTION_TIMEOUT_SECONDS,
)
from onyx.configs.constants import ONYX_METADATA_FILENAME
from onyx.configs.llm_configs import get_image_extraction_and_analysis_enabled
from onyx.file_processing.file_types import (
    PRESENTATION_MIME_TYPE,
    SPREADSHEET_MIME_TYPES,
    WORD_PROCESSING_MIME_TYPE,
    OnyxFileExtensions,
    OnyxMimeTypes,
    get_file_ext,
)
from onyx.file_processing.html_utils import parse_html_page_basic
from onyx.file_processing.pdf_image_utils import iter_pdf_extracted_images
from onyx.file_processing.pdfium_text import (
    TEXT_SECTION_SEPARATOR,
    extract_pdf_pages_pdfium,
)
from onyx.file_processing.unstructured import (
    get_unstructured_api_key,
    unstructured_to_text,
)
from onyx.file_processing.zip_limits import (
    assert_zip_container_within_limits,
    assert_zip_within_limits,
    read_zip_member,
)
from onyx.utils.logger import setup_logger
from onyx.utils.process_isolation import IsolatedProcessError, run_in_isolated_process

if TYPE_CHECKING:
    from markitdown import MarkItDown
logger = setup_logger()

# A PDF font without a Unicode map gives private use code points, not text.
# Embedding models count these as many tokens, and search cannot match them.
_MAX_PRIVATE_USE_RATIO = 0.5


def _is_unmapped_glyph_text(text: str) -> bool:
    visible = 0
    private_use = 0
    for char in text:
        if char.isspace():
            continue
        visible += 1
        if unicodedata.category(char) == "Co":
            private_use += 1
    return private_use > visible * _MAX_PRIVATE_USE_RATIO


# A full collection costs about 0.1 s in a loaded worker. One follows every
# spreadsheet (openpyxl leaves cycles) and otherwise at most one per interval,
# which bounds the cyclic garbage the other parsers leave in a long-lived worker.
GC_COLLECT_INTERVAL_SECONDS = 10.0
_last_gc_collect_at = 0.0

_MARKITDOWN_CONVERTER: Optional["MarkItDown"] = None

KNOWN_OPENPYXL_BUGS = [
    "Value must be either numerical or a string containing a wildcard",
    "File contains no valid workbook part",
    "Unable to read workbook: could not read stylesheet from None",
    "Colors must be aRGB hex values",
    "Max value is",
    "There is no item named",
]


def get_markitdown_converter() -> "MarkItDown":
    global _MARKITDOWN_CONVERTER

    if _MARKITDOWN_CONVERTER is None:
        from markitdown import MarkItDown

        # Patch this function to effectively no-op because we were seeing this
        # module take an inordinate amount of time to convert charts to markdown,
        # making some powerpoint files with many or complicated charts nearly
        # unindexable.
        from markitdown.converters._pptx_converter import PptxConverter

        setattr(  # noqa: B010
            PptxConverter,
            "_convert_chart_to_markdown",
            lambda self, chart: "\n\n[chart omitted]\n\n",  # noqa: ARG005
        )
        _MARKITDOWN_CONVERTER = MarkItDown(enable_plugins=False)
    return _MARKITDOWN_CONVERTER


def is_text_file(file: IO[bytes]) -> bool:
    """
    checks if the first 1024 bytes only contain printable or whitespace characters
    if it does, then we say it's a plaintext file
    """
    raw_data = file.read(1024)
    file.seek(0)
    text_chars = bytearray({7, 8, 9, 10, 12, 13, 27} | set(range(0x20, 0x100)) - {0x7F})
    return all(c in text_chars for c in raw_data)


def detect_encoding(file: IO[bytes]) -> str:
    """Detect the character encoding of a binary file.

    Tries UTF-8 first — if the bytes decode cleanly, they are definitively UTF-8
    (UTF-8 is self-validating). Falls back to chardet only when UTF-8 fails, since
    chardet can misidentify valid UTF-8 text (e.g. Cyrillic) as a legacy encoding
    like windows-1251, producing mojibake. Defaults to utf-8 if chardet gives up.

    Resets the file cursor to 0 after sampling so callers can still read the full file.
    """
    raw_data = file.read(50000)
    file.seek(0)
    try:
        raw_data.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        # utf-8 failed — bytes are genuinely non-UTF-8, let chardet guess
        encoding = chardet.detect(raw_data)["encoding"] or "utf-8"
        return encoding


def is_macos_resource_fork_file(file_name: str) -> bool:
    return os.path.basename(file_name).startswith("._") and file_name.startswith(
        "__MACOSX"
    )


def to_bytesio(stream: IO[bytes]) -> BytesIO:
    if isinstance(stream, BytesIO):
        return stream
    data = stream.read()  # consumes the stream!
    return BytesIO(data)


def load_files_from_zip(
    zip_file_io: IO,
    ignore_macos_resource_fork_files: bool = True,
    ignore_dirs: bool = True,
) -> Iterator[tuple[zipfile.ZipInfo, IO[Any]]]:
    """
    Iterates through files in a zip archive, yielding (ZipInfo, file handle) pairs.
    Raises ZipSizeLimitError if the archive exceeds the decompression limits.
    """
    with zipfile.ZipFile(zip_file_io, "r") as zip_file:
        assert_zip_within_limits(zip_file)
        for file_info in zip_file.infolist():
            if ignore_dirs and file_info.is_dir():
                continue

            if (
                ignore_macos_resource_fork_files
                and is_macos_resource_fork_file(file_info.filename)
            ) or file_info.filename == ONYX_METADATA_FILENAME:
                continue

            # zipfile caps each read at the declared size checked above.
            with zip_file.open(file_info.filename, "r") as subfile:
                # Try to match by exact filename first
                yield file_info, subfile


def _extract_onyx_metadata(line: str) -> dict | None:
    """
    Example: first line has:
        <!-- ONYX_METADATA={"title": "..."} -->
      or
        #ONYX_METADATA={"title":"..."}
    """
    html_comment_pattern = r"<!--\s*ONYX_METADATA=\{(.*?)\}\s*-->"
    hashtag_pattern = r"#ONYX_METADATA=\{(.*?)\}"

    html_comment_match = re.search(html_comment_pattern, line)
    hashtag_match = re.search(hashtag_pattern, line)

    if html_comment_match:
        json_str = html_comment_match.group(1)
    elif hashtag_match:
        json_str = hashtag_match.group(1)
    else:
        return None

    try:
        return json.loads("{" + json_str + "}")
    except json.JSONDecodeError:
        return None


def read_text_file(
    file: IO,
    encoding: str = "utf-8",
    errors: str = "replace",
    ignore_onyx_metadata: bool = True,
) -> tuple[str, dict]:
    """
    For plain text files. Optionally extracts Onyx metadata from the first line.
    """
    metadata = {}
    file_content_raw = ""
    for ind, line in enumerate(file):
        try:
            line = line.decode(encoding) if isinstance(line, bytes) else line
        except UnicodeDecodeError:
            line = (
                line.decode(encoding, errors=errors)
                if isinstance(line, bytes)
                else line
            )

        # optionally parse metadata in the first line
        if ind == 0 and not ignore_onyx_metadata:
            potential_meta = _extract_onyx_metadata(line)
            if potential_meta is not None:
                metadata = potential_meta
                continue

        file_content_raw += line

    return file_content_raw, metadata


def pdf_to_text(
    file: IO[Any], pdf_pass: str | None = None, isolate_pdfium: bool = True
) -> str:
    """
    Extract text from a PDF. For embedded images, a more complex approach is needed.
    This is a minimal approach returning text only.
    """
    text, _, _ = read_pdf_file(file, pdf_pass, isolate_pdfium=isolate_pdfium)
    return text


def read_pdf_file(
    file: IO[Any],
    pdf_pass: str | None = None,
    extract_images: bool = False,
    image_callback: Callable[[bytes, str], None] | None = None,
    isolate_pdfium: bool = True,
) -> tuple[str, dict[str, Any], Sequence[tuple[bytes, str]]]:
    """
    Returns the text, basic PDF metadata, and optionally extracted images.

    ``isolate_pdfium=False`` is for a caller that is itself a child process
    under a deadline: a child of a child is orphaned when the outer one is
    killed, so PDFium runs in the caller's process instead.
    """
    pages, metadata, images = _read_pdf_pages(
        file, pdf_pass, extract_images, image_callback, isolate_pdfium
    )
    return TEXT_SECTION_SEPARATOR.join(pages), metadata, images


def _read_pdf_pages(
    file: IO[Any],
    pdf_pass: str | None,
    extract_images: bool,
    image_callback: Callable[[bytes, str], None] | None,
    isolate_pdfium: bool,
) -> tuple[list[str], dict[str, Any], Sequence[tuple[bytes, str]]]:
    """read_pdf_file with the text of each page. A PDF that cannot be read
    gives no pages."""
    from pypdf import PdfReader
    from pypdf.errors import PdfStreamError
    from pypdfium2 import PdfiumError

    metadata: dict[str, Any] = {}
    extracted_images: list[tuple[bytes, str]] = []
    try:
        file_bytes = file.read()
        pdf_reader = PdfReader(io.BytesIO(file_bytes))

        decrypt_password: str | None = None
        if pdf_reader.is_encrypted:
            # Try the explicit password first, then fall back to an empty
            # string.  Owner-password-only PDFs (permission restrictions but
            # no open password) decrypt successfully with "".
            # See https://github.com/onyx-dot-app/onyx/issues/9754
            passwords = [p for p in [pdf_pass, ""] if p is not None]
            decrypt_success = False
            for pw in passwords:
                try:
                    if pdf_reader.decrypt(pw) != 0:
                        decrypt_success = True
                        decrypt_password = pw
                        break
                except Exception:
                    pass

            if not decrypt_success:
                logger.error(
                    "Encrypted PDF could not be decrypted, returning empty text."
                )
                return [], metadata, []

        if pdf_reader.metadata is not None:
            for key, value in pdf_reader.metadata.items():
                clean_key = key.lstrip("/")
                if isinstance(value, str) and value.strip():
                    metadata[clean_key] = value
                elif isinstance(value, list) and all(
                    isinstance(item, str) for item in value
                ):
                    metadata[clean_key] = ", ".join(value)

        # PDFium can hard-abort or hang on a malformed PDF (uncatchable in-process),
        # so run it isolated; a crash, timeout, or PdfiumError falls back to pypdf.
        try:
            if isolate_pdfium:
                pages = run_in_isolated_process(
                    extract_pdf_pages_pdfium,
                    file_bytes,
                    decrypt_password,
                    timeout=PDF_TEXT_EXTRACTION_TIMEOUT_SECONDS,
                )
            else:
                pages = extract_pdf_pages_pdfium(file_bytes, decrypt_password)
        except (PdfiumError, IsolatedProcessError) as pdfium_err:
            logger.warning(
                "PDFium text extraction failed (%s); falling back to pypdf",
                pdfium_err,
            )
            pages = [page.extract_text() for page in pdf_reader.pages]

        unmapped = [_is_unmapped_glyph_text(page) for page in pages]
        if any(unmapped):
            logger.warning(
                "Dropping the text of %s of %s PDF pages: the fonts have no Unicode map",
                sum(unmapped),
                len(pages),
            )
            pages = [
                "" if is_unmapped else page
                for page, is_unmapped in zip(pages, unmapped, strict=True)
            ]

        if extract_images:
            # Images are best-effort: a failure here must not discard the text.
            try:
                images = iter_pdf_extracted_images(
                    pdf_reader, MAX_EMBEDDED_IMAGES_PER_FILE
                )
                if image_callback is None:
                    extracted_images.extend(images)
                else:
                    for img_bytes, image_name in images:
                        image_callback(img_bytes, image_name)
            except Exception:
                logger.exception("Failed to extract pdf images")

        return pages, metadata, extracted_images

    except PdfStreamError as e:
        # Malformed/truncated PDF content — a per-document content issue, not
        # a platform bug. The function returns empty text and the connector
        # continues with the next doc; no need to ship a stack trace to
        # Sentry for every corrupt file we encounter.
        logger.warning("Invalid PDF file, skipping content extraction: %s", e)
    except Exception as e:
        # Unknown PDF parsing failure — elevate just the message, not a
        # traceback, for the same reason. Callers treat empty text as a
        # non-fatal skip.
        logger.warning("Failed to read PDF, skipping content extraction: %s", e)

    return [], metadata, []


def extract_docx_images(docx_bytes: IO[Any]) -> Iterator[tuple[bytes, str]]:
    """
    Given the bytes of a docx file, extract all the images.
    Returns a list of tuples (image_bytes, image_name).
    """
    try:
        with zipfile.ZipFile(docx_bytes) as z:
            assert_zip_within_limits(z)
            for name in z.namelist():
                if name.startswith("word/media/"):
                    yield (read_zip_member(z, z.getinfo(name)), name.split("/")[-1])
    except Exception:
        logger.exception("Failed to extract all docx images")


def count_docx_embedded_images(file: IO[Any], cap: int) -> int:
    """Return the number of embedded images in a docx, short-circuiting at cap+1.

    Mirrors count_pdf_embedded_images so upload validation can apply the same
    per-file/per-batch caps. Returns a value > cap once the count exceeds the
    cap so callers do not iterate every media entry just to report a number.
    Always restores the file pointer to its original position before returning.
    """
    try:
        start_pos = file.tell()
    except Exception:
        start_pos = None
    try:
        if start_pos is not None:
            file.seek(0)
        count = 0
        with zipfile.ZipFile(file) as z:
            for name in z.namelist():
                if name.startswith("word/media/"):
                    count += 1
                    if count > cap:
                        return count
        return count
    except Exception:
        logger.warning("Failed to count embedded images in docx", exc_info=True)
        return 0
    finally:
        if start_pos is not None:
            try:
                file.seek(start_pos)
            except Exception:
                pass


def read_docx_file(
    file: IO[Any],
    file_name: str = "",
    extract_images: bool = False,
    image_callback: Callable[[bytes, str], None] | None = None,
) -> tuple[str, Sequence[tuple[bytes, str]]]:
    """
    Extract text from a docx.
    Return (text_content, list_of_images).

    The caller can choose to provide a callback to handle images with the intent
    of avoiding materializing the list of images in memory.
    The images list returned is empty in this case.
    """
    md = get_markitdown_converter()
    from markitdown import (
        FileConversionException,
        StreamInfo,
        UnsupportedFormatException,
    )

    assert_zip_container_within_limits(file)
    try:
        doc = md.convert(
            to_bytesio(file), stream_info=StreamInfo(mimetype=WORD_PROCESSING_MIME_TYPE)
        )
    except (
        BadZipFile,
        ValueError,
        FileConversionException,
        UnsupportedFormatException,
    ) as e:
        logger.warning(
            "Failed to extract docx %s: %s. Attempting to read as text file.",
            file_name or "docx file",
            e,
        )

        # May be an invalid docx, but still a valid text file
        file.seek(0)
        encoding = detect_encoding(file)
        text_content_raw, _ = read_text_file(
            file, encoding=encoding, ignore_onyx_metadata=False
        )
        return text_content_raw or "", []

    file.seek(0)

    if extract_images:
        if image_callback is None:
            return doc.markdown, list(extract_docx_images(to_bytesio(file)))
        # If a callback is provided, iterate and stream images without accumulating
        try:
            for img_file_bytes, img_file_name in extract_docx_images(to_bytesio(file)):
                image_callback(img_file_bytes, img_file_name)
        except Exception:
            logger.exception("Failed to stream docx images")
    return doc.markdown, []


def extract_pptx_images(pptx_bytes: IO[Any]) -> Iterator[tuple[bytes, str]]:
    """
    Given the bytes of a pptx file, extract all the images.
    Returns an iterator of tuples (image_bytes, image_name).
    """
    try:
        with zipfile.ZipFile(pptx_bytes) as z:
            assert_zip_within_limits(z)
            for name in z.namelist():
                if name.startswith("ppt/media/"):
                    yield (read_zip_member(z, z.getinfo(name)), name.split("/")[-1])
    except Exception:
        logger.exception("Failed to extract all pptx images")


def pptx_to_text(file: IO[Any], file_name: str = "") -> str:
    md = get_markitdown_converter()
    from markitdown import (
        FileConversionException,
        StreamInfo,
        UnsupportedFormatException,
    )

    stream_info = StreamInfo(
        mimetype=PRESENTATION_MIME_TYPE, filename=file_name or None, extension=".pptx"
    )
    assert_zip_container_within_limits(file)
    try:
        presentation = md.convert(to_bytesio(file), stream_info=stream_info)
    except (
        BadZipFile,
        ValueError,
        FileConversionException,
        UnsupportedFormatException,
    ) as e:
        error_str = f"Failed to extract text from {file_name or 'pptx file'}: {e}"
        logger.warning(error_str)
        return ""
    return presentation.markdown


def read_pptx_file(
    file: IO[Any],
    file_name: str = "",
    extract_images: bool = False,
    image_callback: Callable[[bytes, str], None] | None = None,
) -> tuple[str, Sequence[tuple[bytes, str]]]:
    """
    Extract text and optionally images from a pptx.
    Return (text_content, list_of_images).
    """
    text = pptx_to_text(file, file_name=file_name)

    file.seek(0)

    if extract_images:
        if image_callback is None:
            return text, list(extract_pptx_images(to_bytesio(file)))
        try:
            for img_file_bytes, img_file_name in extract_pptx_images(to_bytesio(file)):
                image_callback(img_file_bytes, img_file_name)
        except Exception:
            logger.exception("Failed to stream pptx images")
    return text, []


def _columns_to_keep(col_has_data: bytearray, max_empty: int) -> list[int]:
    """Keep non-empty columns, plus runs of up to ``max_empty`` empty columns
    between them. Trailing empty columns are dropped."""
    kept: list[int] = []
    empty_buffer: list[int] = []
    for c, has in enumerate(col_has_data):
        if has:
            kept.extend(empty_buffer[:max_empty])
            kept.append(c)
            empty_buffer = []
        else:
            empty_buffer.append(c)
    return kept


XLSX_TRUNCATION_MARKER = "[truncated: sheet exceeded cell limit]"


def _sheet_to_csv(rows: Iterator[tuple[Any, ...]]) -> str:
    """Stream worksheet rows into CSV text without materializing a dense matrix.

    Empty rows are never stored. Column occupancy is tracked as a ``bytearray``
    bitmap so column trimming needs no transpose or copy. Runs of empty
    rows/columns longer than 2 are collapsed; shorter runs are preserved.

    Rows are stored as sparse ``(column, value)`` pairs. Scanning stops once
    ``MAX_XLSX_CELLS_PER_SHEET`` cell positions (padding included) have been
    seen, so sparse wide rows cannot bypass the cap; the output gets a
    truncation marker row appended so downstream indexing sees that the sheet
    was cut off.
    """
    MAX_EMPTY_ROWS_IN_OUTPUT = 2
    MAX_EMPTY_COLS_IN_OUTPUT = 2

    non_empty_rows: list[tuple[int, list[tuple[int, str]]]] = []
    col_has_data = bytearray()
    total_cells = 0
    truncated = False

    for row_idx, row_vals in enumerate(rows):
        total_cells += len(row_vals)
        cells: list[tuple[int, str]] = []
        for i, v in enumerate(row_vals):
            if v is None or v == "":
                continue
            text = str(v)
            if text:
                cells.append((i, text))

        if cells:
            non_empty_rows.append((row_idx, cells))
            last_col = cells[-1][0]
            if last_col >= len(col_has_data):
                col_has_data.extend(b"\x00" * (last_col + 1 - len(col_has_data)))
            for i, _ in cells:
                col_has_data[i] = 1

        if total_cells > MAX_XLSX_CELLS_PER_SHEET:
            truncated = True
            break

    if not non_empty_rows:
        return ""

    keep_cols = _columns_to_keep(col_has_data, MAX_EMPTY_COLS_IN_OUTPUT)
    if not keep_cols:
        return ""

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    blank_row = [""] * len(keep_cols)
    output_col = {c: i for i, c in enumerate(keep_cols)}
    last_idx = -1
    for row_idx, cells in non_empty_rows:
        gap = row_idx - last_idx - 1
        if gap > 0:
            for _ in range(min(gap, MAX_EMPTY_ROWS_IN_OUTPUT)):
                writer.writerow(blank_row)
        out_row = list(blank_row)
        for c, text in cells:
            out_row[output_col[c]] = text
        writer.writerow(out_row)
        last_idx = row_idx

    if truncated:
        writer.writerow([XLSX_TRUNCATION_MARKER])

    return buf.getvalue().rstrip("\n")


def _load_readonly_workbook(
    file: IO[Any], file_name: str, max_decompressed_bytes: int | None = None
) -> openpyxl.Workbook | None:
    """Load a read-only workbook, returning None (and logging) for the BadZipFile
    / known-openpyxl-bug cases the xlsx indexers treat as skip-and-continue rather
    than a hard failure. Raises ZipSizeLimitError if the container exceeds the
    decompression limits."""
    assert_zip_container_within_limits(file, max_total_bytes=max_decompressed_bytes)
    try:
        return openpyxl.load_workbook(file, read_only=True, data_only=True)
    except BadZipFile as e:
        error_str = f"Failed to extract text from {file_name or 'xlsx file'}: {e}"
        if file_name.startswith("~"):
            logger.debug(error_str + " (this is expected for files with ~)")
        else:
            logger.warning(error_str)
        return None
    except Exception as e:
        if any(s in str(e) for s in KNOWN_OPENPYXL_BUGS):
            logger.warning(
                "Failed to extract text from %s. This happens due to a bug in openpyxl. %s",
                file_name or "xlsx file",
                e,
            )
            return None
        raise


def xlsx_sheet_extraction(
    file: IO[Any], file_name: str = "", max_decompressed_bytes: int | None = None
) -> list[tuple[str, str]]:
    """
    Converts each sheet in the excel file to a csv condensed string.
    Returns a string and the worksheet title for each worksheet

    Returns a list of (csv_text, sheet)
    """
    workbook = _load_readonly_workbook(file, file_name, max_decompressed_bytes)
    if workbook is None:
        return []

    sheets: list[tuple[str, str]] = []
    try:
        for sheet in workbook.worksheets:
            ro_sheet = cast(ReadOnlyWorksheet, sheet)
            ro_sheet.reset_dimensions()
            csv_text = _sheet_to_csv(ro_sheet.iter_rows(values_only=True))
            sheets.append((csv_text.strip(), ro_sheet.title))
    finally:
        workbook.close()

    return sheets


class StreamedSheet(NamedTuple):
    """One worksheet rendered to CSV, staged in the file store, and referenced
    by `csv_file_id`."""

    title: str
    csv_file_id: str


def _row_has_content(row: tuple[Any, ...]) -> bool:
    return any(v is not None and v != "" for v in row)


def _cell(value: Any) -> str:
    return "" if value is None else str(value)


def stage_xlsx_sheets(
    file: IO[bytes],
    stage: Callable[[IO[bytes], str], str],
    file_name: str = "",
) -> list[StreamedSheet]:
    """Stream each non-empty worksheet to a temp CSV row by row (never holding a
    full sheet in memory), then stage it via `stage` and reference it by
    `csv_file_id`. Empty rows are dropped; columns are not trimmed."""
    sheets: list[StreamedSheet] = []
    workbook = _load_readonly_workbook(file, file_name)
    if workbook is None:
        return sheets
    try:
        for sheet in workbook.worksheets:
            ro_sheet = cast(ReadOnlyWorksheet, sheet)
            ro_sheet.reset_dimensions()
            with tempfile.TemporaryFile(mode="w+", encoding="utf-8", newline="") as tmp:
                writer = csv.writer(tmp, lineterminator="\n")
                for row in ro_sheet.iter_rows(values_only=True):
                    if _row_has_content(row):
                        writer.writerow([_cell(v) for v in row])
                tmp.flush()
                binary = cast(IO[bytes], tmp.buffer)
                if binary.seek(0, io.SEEK_END) == 0:
                    continue
                binary.seek(0)
                sheets.append(StreamedSheet(ro_sheet.title, stage(binary, "text/csv")))
    finally:
        workbook.close()
    return sheets


def xlsx_to_text(file: IO[Any], file_name: str = "") -> str:
    sheets = xlsx_sheet_extraction(file, file_name)
    return TEXT_SECTION_SEPARATOR.join(
        csv_text for csv_text, _title in sheets if csv_text
    )


# Which .eml attachments are worth opening, and how large is too large. Both are module
# constants so a deployment can narrow them. Every entry must be one
# extract_file_text_locally actually parses -- .htm is deliberately absent because it is
# in no extension set, so it would fall through to the raw-text reader and index markup.
# test_the_allowlist_only_promises_what_the_parser_handles pins that.
EML_ATTACHMENT_EXTENSIONS = {
    ".pdf",
    ".docx",
    ".pptx",
    ".xlsx",
    ".xlsm",
    ".html",
    ".txt",
    ".csv",
}
EML_ATTACHMENT_MAX_BYTES = 25 * 1024 * 1024


def _decode_email_part(part: Message) -> str | None:
    """Text of one MIME part, with its transfer encoding removed.

    ``get_payload()`` with no ``decode=True`` returns the *encoded* string, so a
    ``Content-Transfer-Encoding: base64`` part — most mail from Outlook and Exchange —
    is indexed as base64. Nothing raises: the document count is right, the chunks are
    the right size, and the index is full of gibberish.

    Falls back to the previous behaviour if decoding raises, so no message that indexes
    today stops indexing.
    """
    try:
        payload = part.get_payload(decode=True)
    except Exception as decode_error:
        logger.warning("EML part could not be decoded: %s", decode_error)
        payload = None

    if isinstance(payload, bytes):
        charset = part.get_content_charset() or "utf-8"
        try:
            return payload.decode(charset, errors="replace")
        except LookupError:
            # An unknown charset label is not a reason to lose the part.
            return payload.decode("utf-8", errors="replace")

    raw = part.get_payload()
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list):
        return "".join(item for item in raw if isinstance(item, str)) or None
    logger.warning("Unexpected payload type: %s", type(raw))
    return None


def _extract_email_attachments(message: Message) -> Iterator[tuple[str, str]]:
    """Yield ``(filename, text)`` for each readable attachment.

    One non-recursive pass. Nested ``.eml`` is deliberately not followed — one level
    only, so a mail chain cannot expand without bound. An attachment that cannot be read
    is logged and skipped rather than failing the whole message.
    """
    for part in message.walk():
        name = part.get_filename()
        if not name:
            continue
        extension = get_file_ext(name)
        if extension not in EML_ATTACHMENT_EXTENSIONS:
            continue

        try:
            blob = part.get_payload(decode=True)
        except Exception as attachment_error:
            logger.warning(
                "EML attachment %s could not be decoded: %s", name, attachment_error
            )
            continue

        if not isinstance(blob, bytes) or not blob:
            continue
        if len(blob) > EML_ATTACHMENT_MAX_BYTES:
            logger.warning(
                "EML attachment %s skipped: %d bytes over the %d limit",
                name,
                len(blob),
                EML_ATTACHMENT_MAX_BYTES,
            )
            continue

        try:
            # extract_file_text_locally, not extract_file_text: the latter reads the
            # Unstructured key from the database, and eml_to_text is itself reached from
            # extract_file_text, so recursing into it would make an attachment cost a DB
            # round trip and re-enter the path that called us.
            attachment_text = extract_file_text_locally(
                io.BytesIO(blob), name, extension=extension
            )
        except Exception as extract_error:
            logger.warning(
                "EML attachment %s could not be read: %s", name, extract_error
            )
            continue

        if attachment_text and attachment_text.strip():
            yield name, attachment_text


EML_ENVELOPE_FIELDS = ("From", "To", "Cc", "Date", "Subject")


def _envelope_headers(message: Message) -> str:
    """The message's own headers, decoded, one field per line.

    Without these the only ``From:`` an extracted email can contain is body text: the quoted
    header block of an earlier message in the thread. The nearest sender to a sentence is then
    the wrong one, which is worse than having no sender at all.
    """
    lines: list[str] = []
    for field in EML_ENVELOPE_FIELDS:
        raw = message.get(field)
        if not raw:
            continue
        try:
            # RFC 2047 encoded-words are common in real mail and index as mojibake undecoded.
            value = str(make_header(decode_header(raw)))
        except Exception:
            value = str(raw)
        # Folded headers arrive with embedded newlines, which would break one field per line.
        value = " ".join(value.split())
        if value:
            lines.append(f"{field}: {value}")
    return "\n".join(lines)


def eml_to_text(file: IO[Any]) -> str:
    encoding = detect_encoding(file)
    text_file = io.TextIOWrapper(file, encoding=encoding)
    parser = EmailParser()
    try:
        message = parser.parse(text_file)
    finally:
        try:
            # Keep underlying upload handle open for downstream consumers.
            raw_file = text_file.detach()
        except Exception as detach_error:
            logger.warning(
                "Failed to detach TextIOWrapper for EML upload, using original file: %s",
                detach_error,
            )
            raw_file = file
        try:
            raw_file.seek(0)
        except Exception:
            pass

    text_content: list[str] = []
    html_content: list[str] = []
    for part in message.walk():
        content_type = part.get_content_type()
        # A part with an attachment disposition is handled by the attachment pass below.
        # Without this an attached .txt or .html would be read twice.
        disposition = str(part.get("Content-Disposition") or "")
        is_attachment = disposition.lower().strip().startswith("attachment")

        if content_type.startswith("text/plain") and not is_attachment:
            decoded = _decode_email_part(part)
            if decoded is not None:
                text_content.append(decoded)
        elif content_type.startswith("text/html") and not is_attachment:
            decoded = _decode_email_part(part)
            if decoded is not None:
                html_content.append(decoded)

    # HTML is a fallback, not a preference: ordinary multipart/alternative mail keeps the
    # behaviour it has today, and HTML-only mail stops indexing as nothing.
    if not text_content and html_content:
        text_content = [parse_html_page_basic(io.StringIO(html)) for html in html_content]

    for name, attachment_text in _extract_email_attachments(message):
        text_content.append(f"[attachment: {name}]\n{attachment_text}")

    # The envelope leads the document, so a message's own sender is the nearest attribution to
    # its own content rather than the quoted headers of the mail it replies to.
    #
    # Prepended HERE, after the HTML fallback, not before it: that fallback fires on
    # `not text_content`, so an envelope added earlier would make an HTML-only message look like
    # it already had a body and its actual content would be dropped.
    envelope = _envelope_headers(message)
    if envelope:
        text_content = [envelope] + text_content

    return TEXT_SECTION_SEPARATOR.join(text_content)


def epub_to_text(file: IO[Any]) -> str:
    with zipfile.ZipFile(file) as epub:
        assert_zip_within_limits(epub)
        text_content = []
        for item in epub.infolist():
            if item.filename.endswith(".xhtml") or item.filename.endswith(".html"):
                html_file: BytesIO = BytesIO(read_zip_member(epub, item))
                text_content.append(parse_html_page_basic(html_file))
        return TEXT_SECTION_SEPARATOR.join(text_content)


def file_io_to_text(file: IO[Any]) -> str:
    encoding = detect_encoding(file)
    file_content, _ = read_text_file(file, encoding=encoding)
    return file_content


def extract_file_text(
    file: IO[Any],
    file_name: str,
    break_on_unprocessable: bool = True,
    extension: str | None = None,
) -> str:
    """
    Legacy function that returns *only text*, ignoring embedded images.
    For backward-compatibility in code that only wants text.

    NOTE: Ignoring seems to be defined as returning an empty string for files it can't
    handle (such as images).
    """
    try:
        if get_unstructured_api_key():
            try:
                return unstructured_to_text(file, file_name)
            except Exception as unstructured_error:
                logger.error(
                    "Failed to process with Unstructured: %s. Falling back to normal processing.",
                    str(unstructured_error),
                )
        return extract_file_text_locally(file, file_name, extension)

    except Exception as e:
        if break_on_unprocessable:
            raise RuntimeError(
                f"Failed to process file {file_name or 'Unknown'}: {str(e)}"
            ) from e
        logger.warning("Failed to process file %s: %s", file_name or "Unknown", str(e))
        return ""


def extract_file_text_locally(
    file: IO[Any],
    file_name: str,
    extension: str | None = None,
    isolate_pdfium: bool = True,
) -> str:
    """Text by extension from the in-process parsers only.

    Never reaches the database or Redis (the Unstructured key lives there), so
    it can run in a child process that has neither. Raises on a file no parser
    accepts. See ``read_pdf_file`` for ``isolate_pdfium``.
    """
    extension_to_function: dict[str, Callable[[IO[Any]], str]] = {
        ".pdf": lambda f: pdf_to_text(f, isolate_pdfium=isolate_pdfium),
        ".docx": lambda f: read_docx_file(f, file_name)[0],  # no images
        ".pptx": lambda f: pptx_to_text(f, file_name),
        ".xlsx": lambda f: xlsx_to_text(f, file_name),
        ".xlsm": lambda f: xlsx_to_text(f, file_name),
        ".eml": eml_to_text,
        ".epub": epub_to_text,
        ".html": parse_html_page_basic,
    }
    if extension is None:
        extension = get_file_ext(file_name)

    if extension in OnyxFileExtensions.TEXT_AND_DOCUMENT_EXTENSIONS:
        func = extension_to_function.get(extension, file_io_to_text)
        file.seek(0)
        return func(file)

    file.seek(0)
    if is_text_file(file):
        return file_io_to_text(file)

    raise ValueError("Unknown file extension or not recognized as text data")


class PagedText(NamedTuple):
    """The text of a file, by page when its format has pages: a PDF's pages,
    a PowerPoint file's slides or a spreadsheet's sheets. Any other file is
    one text and `paged` is False."""

    pages: list[str]
    paged: bool


# The marker that markitdown writes before each slide of a PowerPoint file.
_SLIDE_MARKER = re.compile(r"^<!-- Slide number: \d+ -->$\n?", re.MULTILINE)


def extract_text_pages(file: IO[Any], file_name: str) -> PagedText:
    """The text of a file by page, from the parsers that extract_file_text
    uses: Unstructured when an admin set its key, which gives no pages, and
    otherwise, or when Unstructured fails, the local parser for the file's
    extension. A file that no parser reads, or whose content a parser
    rejects, gives no text. An OSError (I/O, network, timeout) or a
    MemoryError raises, so the caller caches nothing and can retry."""
    use_unstructured = bool(get_unstructured_api_key())
    try:
        if use_unstructured:
            try:
                return PagedText([unstructured_to_text(file, file_name)], paged=False)
            except Exception as unstructured_error:
                logger.error(
                    "Failed to process with Unstructured: %s. Falling back to normal processing.",
                    unstructured_error,
                )
        extension = get_file_ext(file_name)
        file.seek(0)
        if extension == ".pdf":
            pages, _, _ = _read_pdf_pages(
                file,
                pdf_pass=None,
                extract_images=False,
                image_callback=None,
                isolate_pdfium=True,
            )
            return PagedText(pages, paged=True)
        if extension == ".pptx":
            before_first, *slides = _SLIDE_MARKER.split(pptx_to_text(file, file_name))
            if not slides:
                return PagedText([before_first], paged=False)
            # Any text before the first marker belongs to the first slide.
            return PagedText([before_first + slides[0], *slides[1:]], paged=True)
        if extension in OnyxFileExtensions.SPREADSHEET_EXTENSIONS:
            return PagedText(
                [csv_text for csv_text, _ in xlsx_sheet_extraction(file, file_name)],
                paged=True,
            )
        return PagedText(
            [extract_file_text_locally(file, file_name, extension)], paged=False
        )
    except (OSError, MemoryError):
        raise
    except Exception as e:
        logger.warning("Failed to extract text from %s: %s", file_name, e)
        return PagedText([""], paged=False)


class ExtractionResult(NamedTuple):
    """Structured result from text and image extraction from various file types."""

    text_content: str
    embedded_images: Sequence[tuple[bytes, str]]
    metadata: dict[str, Any]


def extract_result_from_text_file(file: IO[Any]) -> ExtractionResult:
    encoding = detect_encoding(file)
    text_content_raw, file_metadata = read_text_file(
        file, encoding=encoding, ignore_onyx_metadata=False
    )
    return ExtractionResult(
        text_content=text_content_raw,
        embedded_images=[],
        metadata=file_metadata,
    )


def extract_text_and_images(
    file: IO[Any],
    file_name: str,
    pdf_pass: str | None = None,
    content_type: str | None = None,
    image_callback: Callable[[bytes, str], None] | None = None,
) -> ExtractionResult:
    """
    Primary new function for the updated connector.
    Returns structured extraction result with text content, embedded images, and metadata.

    Args:
        file: File-like object to extract content from.
        file_name: Name of the file (used to determine extension/type).
        pdf_pass: Optional password for encrypted PDFs.
        content_type: Optional MIME type override for the file.
        image_callback: Optional callback for streaming image extraction. When provided,
            embedded images are passed to this callback one at a time as (bytes, filename)
            instead of being accumulated in the returned ExtractionResult.embedded_images
            list. This is a memory optimization for large documents with many images -
            the caller can process/store each image immediately rather than holding all
            images in memory. When using a callback, ExtractionResult.embedded_images
            will be an empty list.

    Returns:
        ExtractionResult containing text_content, embedded_images (empty if callback used),
        and metadata extracted from the file.
    """
    res = _extract_text_and_images(
        file, file_name, pdf_pass, content_type, image_callback
    )
    _collect_garbage_if_due(file_name, content_type)

    return res


def _collect_garbage_if_due(file_name: str, content_type: str | None) -> None:
    global _last_gc_collect_at
    now = time.monotonic()
    if (
        not _is_spreadsheet(file_name, content_type)
        and now - _last_gc_collect_at < GC_COLLECT_INTERVAL_SECONDS
    ):
        return
    # Racing threads may both collect. The duplicate is harmless.
    _last_gc_collect_at = now
    logger.info("Unreachable objects: %s", gc.collect())


def _is_spreadsheet(file_name: str, content_type: str | None) -> bool:
    return (
        get_file_ext(file_name) in OnyxFileExtensions.SPREADSHEET_EXTENSIONS
        or content_type in SPREADSHEET_MIME_TYPES
    )


def _extract_text_and_images(
    file: IO[Any],
    file_name: str,
    pdf_pass: str | None = None,
    content_type: str | None = None,
    image_callback: Callable[[bytes, str], None] | None = None,
) -> ExtractionResult:
    file.seek(0)

    if get_unstructured_api_key():
        try:
            text_content = unstructured_to_text(file, file_name)
            return ExtractionResult(
                text_content=text_content, embedded_images=[], metadata={}
            )
        except Exception as e:
            logger.error(
                "Failed to process with Unstructured: %s. Falling back to normal processing.",
                str(e),
            )
            file.seek(0)  # Reset file pointer just in case

    # When we upload a document via a connector or MyDocuments, we extract and store the content of files
    # with content types in UploadMimeTypes.DOCUMENT_MIME_TYPES as plain text files.
    # As a result, the file name extension may differ from the original content type.
    # We process files with a plain text content type first to handle this scenario.
    if content_type in OnyxMimeTypes.TEXT_MIME_TYPES:
        return extract_result_from_text_file(file)

    try:
        extension = get_file_ext(file_name)
        # One setting read per file. With extraction off, no image is decoded
        # for any format, which is what lets upload validation skip its caps.
        extract_images = get_image_extraction_and_analysis_enabled()

        if extension == ".docx":
            text_content, images = read_docx_file(
                file,
                file_name,
                extract_images=extract_images,
                image_callback=image_callback,
            )
            return ExtractionResult(
                text_content=text_content, embedded_images=images, metadata={}
            )

        if extension == ".pdf":
            text_content, pdf_metadata, images = read_pdf_file(
                file,
                pdf_pass,
                extract_images=extract_images,
                image_callback=image_callback,
            )
            return ExtractionResult(
                text_content=text_content, embedded_images=images, metadata=pdf_metadata
            )

        if extension == ".pptx":
            text_content, images = read_pptx_file(
                file,
                file_name,
                extract_images=extract_images,
                image_callback=image_callback,
            )
            return ExtractionResult(
                text_content=text_content, embedded_images=images, metadata={}
            )

        if extension in OnyxFileExtensions.SPREADSHEET_EXTENSIONS:
            return ExtractionResult(
                text_content=xlsx_to_text(file, file_name=file_name),
                embedded_images=[],
                metadata={},
            )

        if extension == ".eml":
            return ExtractionResult(
                text_content=eml_to_text(file), embedded_images=[], metadata={}
            )

        if extension == ".epub":
            return ExtractionResult(
                text_content=epub_to_text(file), embedded_images=[], metadata={}
            )

        if extension == ".html":
            return ExtractionResult(
                text_content=parse_html_page_basic(file),
                embedded_images=[],
                metadata={},
            )

        if extension in OnyxFileExtensions.PLAIN_TEXT_EXTENSIONS:
            return extract_result_from_text_file(file)

        # If it's an image file or something else, we do not parse embedded images from them
        # just return empty text
        return ExtractionResult(text_content="", embedded_images=[], metadata={})

    except Exception as e:
        logger.exception("Failed to extract text/images from %s: %s", file_name, e)
        return ExtractionResult(text_content="", embedded_images=[], metadata={})


def docx_to_txt_filename(file_path: str) -> str:
    return file_path.rsplit(".", 1)[0] + ".txt"
