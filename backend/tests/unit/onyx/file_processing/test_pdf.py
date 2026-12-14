"""Unit tests for pypdf-dependent PDF processing functions.

Tests cover:
- read_pdf_file: text extraction, metadata, encrypted PDFs, image extraction
- pdf_to_text: convenience wrapper
- is_pdf_protected: password protection detection
- count_pdf_embedded_images + the shared image filter chain (dedup by object
  identity, transparency masks, sub-content-size artifacts, inline images)

Fixture PDFs live in ./fixtures/ and are pre-built so the test layer has no
dependency on pypdf internals; the image-bearing ones are regenerated with
./fixtures/generate_image_fixtures.py.
"""

import importlib.util
import subprocess
import sys
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from pypdfium2 import PdfiumError

from onyx.file_processing import extract_file_text, pdf_image_utils, pdfium_text
from onyx.file_processing.extract_file_text import pdf_to_text, read_pdf_file
from onyx.file_processing.password_validation import is_pdf_protected
from onyx.file_processing.pdf_image_utils import count_pdf_embedded_images
from onyx.utils.b64 import get_image_type_from_bytes
from onyx.utils.process_isolation import IsolatedProcessCrashed

FIXTURES = Path(__file__).parent / "fixtures"


def _load(name: str) -> BytesIO:
    return BytesIO((FIXTURES / name).read_bytes())


# ── read_pdf_file ────────────────────────────────────────────────────────


class TestReadPdfFile:
    def test_basic_text_extraction(self) -> None:
        text, _, images = read_pdf_file(_load("simple.pdf"))
        assert "Hello World" in text
        assert images == []

    def test_multi_page_text_extraction(self) -> None:
        text, _, _ = read_pdf_file(_load("multipage.pdf"))
        assert "Page one content" in text
        assert "Page two content" in text

    def test_text_extraction_uses_pdfium(self) -> None:
        """Text extraction goes through pypdfium2 (GIL-releasing), not pypdf,
        one text for each page."""
        pages = pdfium_text.extract_pdf_pages_pdfium(
            (FIXTURES / "multipage.pdf").read_bytes(), None
        )
        assert len(pages) == 2
        assert "Page one content" in pages[0]
        assert "Page two content" in pages[1]

    @pytest.mark.parametrize(
        "isolation_failure",
        [
            # pypdf is more lenient than PDFium and reads some PDFs it rejects.
            PdfiumError("Failed to load document (PDFium: Data format error)."),
            # A malformed PDF can hard-abort PDFium (SIGABRT); the isolation layer
            # surfaces that as a crash, not a Python exception.
            IsolatedProcessCrashed(6),
        ],
        ids=["pdfium_error", "native_crash"],
    )
    def test_text_extraction_falls_back_to_pypdf_on_isolation_failure(
        self, monkeypatch: pytest.MonkeyPatch, isolation_failure: Exception
    ) -> None:
        """PDFium runs in an isolated subprocess; whether it raises a PdfiumError
        or hard-crashes, extraction must fall back to pypdf so the document is
        still indexed instead of dropped or failing the whole attempt."""

        def _fail(*_args: object, **_kwargs: object) -> str:
            raise isolation_failure

        monkeypatch.setattr(extract_file_text, "run_in_isolated_process", _fail)
        text, _, _ = read_pdf_file(_load("multipage.pdf"))
        assert "Page one content" in text
        assert "Page two content" in text

    def test_image_extraction_survives_isolation_failure(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """When isolated text extraction fails, the in-process image extraction
        must still run. A text-extraction crash must not drop the embedded images
        (they're parsed separately, after the fallback)."""

        def _crash(*_args: object, **_kwargs: object) -> str:
            raise IsolatedProcessCrashed(6)

        monkeypatch.setattr(extract_file_text, "run_in_isolated_process", _crash)
        _, _, images = read_pdf_file(_load("with_image.pdf"), extract_images=True)
        assert len(images) >= 1

    def test_metadata_extraction(self) -> None:
        _, pdf_metadata, _ = read_pdf_file(_load("with_metadata.pdf"))
        assert pdf_metadata.get("Title") == "My Title"
        assert pdf_metadata.get("Author") == "Jane Doe"

    def test_encrypted_pdf_with_correct_password(self) -> None:
        text, _, _ = read_pdf_file(_load("encrypted.pdf"), pdf_pass="pass123")
        assert "Secret Content" in text

    def test_encrypted_pdf_without_password(self) -> None:
        text, _, _ = read_pdf_file(_load("encrypted.pdf"))
        assert text == ""

    def test_encrypted_pdf_with_wrong_password(self) -> None:
        text, _, _ = read_pdf_file(_load("encrypted.pdf"), pdf_pass="wrong")
        assert text == ""

    def test_owner_password_only_pdf_extracts_text(self) -> None:
        """A PDF encrypted with only an owner password (no user password)
        should still yield its text content. Regression for #9754."""
        text, _, _ = read_pdf_file(_load("owner_protected.pdf"))
        assert "Hello World" in text

    def test_empty_pdf(self) -> None:
        text, _, _ = read_pdf_file(_load("empty.pdf"))
        assert text.strip() == ""

    def test_invalid_pdf_returns_empty(self) -> None:
        text, _, images = read_pdf_file(BytesIO(b"this is not a pdf"))
        assert text == ""
        assert images == []

    def test_image_extraction_disabled_by_default(self) -> None:
        _, _, images = read_pdf_file(_load("with_image.pdf"))
        assert images == []

    def test_image_extraction_collects_images(self) -> None:
        _, _, images = read_pdf_file(_load("with_image.pdf"), extract_images=True)
        assert len(images) == 1
        img_bytes, img_name = images[0]
        assert len(img_bytes) > 0
        assert img_name  # non-empty name

    @pytest.mark.parametrize("mode", ["1", "RGBA"], ids=["tiff", "jpeg2000"])
    def test_pdf_images_are_ready_for_summarization(self, mode: str) -> None:
        # Pillow writes bilevel images as CCITT and RGBA images as JPEG 2000.
        pdf = BytesIO()
        Image.new(mode, (64, 64), "white").save(pdf, format="PDF")
        pdf.seek(0)

        _, _, images = read_pdf_file(pdf, extract_images=True)

        [(data, name)] = images
        assert get_image_type_from_bytes(data) == "image/png"
        assert name.endswith(".png")

    def test_image_callback_streams_instead_of_collecting(self) -> None:
        """With image_callback, images are streamed via callback and not accumulated."""
        collected: list[tuple[bytes, str]] = []

        def callback(data: bytes, name: str) -> None:
            collected.append((data, name))

        _, _, images = read_pdf_file(
            _load("with_image.pdf"), extract_images=True, image_callback=callback
        )
        # Callback received the image
        assert len(collected) == 1
        assert len(collected[0][0]) > 0
        # Returned list is empty when callback is used
        assert images == []

    def test_image_callback_failure_keeps_text(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A failing image store (e.g. S3 AccessDenied) must not discard the text."""
        monkeypatch.setattr(
            extract_file_text,
            "iter_pdf_extracted_images",
            lambda *_args: iter([(b"img", "page_1_image_0.png")]),
        )

        def callback(_data: bytes, _name: str) -> None:
            raise PermissionError("AccessDenied")

        text, _, _ = read_pdf_file(
            _load("simple.pdf"), extract_images=True, image_callback=callback
        )
        assert "Hello World" in text

    def test_image_cap_skips_images_above_limit(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """When the embedded-image cap is exceeded, remaining images are skipped.

        The cap protects the user-file-processing worker from OOMing on PDFs
        with thousands of embedded images. Setting the cap to 0 should yield
        zero extracted images even though the fixture has one.
        """
        monkeypatch.setattr(extract_file_text, "MAX_EMBEDDED_IMAGES_PER_FILE", 0)
        _, _, images = read_pdf_file(_load("with_image.pdf"), extract_images=True)
        assert images == []

    def test_image_cap_at_limit_extracts_up_to_cap(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A cap >= image count behaves identically to the uncapped path."""
        monkeypatch.setattr(extract_file_text, "MAX_EMBEDDED_IMAGES_PER_FILE", 100)
        _, _, images = read_pdf_file(_load("with_image.pdf"), extract_images=True)
        assert len(images) == 1

    def test_image_cap_with_callback_stops_streaming_at_limit(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The cap also short-circuits the streaming callback path."""
        monkeypatch.setattr(extract_file_text, "MAX_EMBEDDED_IMAGES_PER_FILE", 0)
        collected: list[tuple[bytes, str]] = []

        def callback(data: bytes, name: str) -> None:
            collected.append((data, name))

        read_pdf_file(
            _load("with_image.pdf"), extract_images=True, image_callback=callback
        )
        assert collected == []


# ── count_pdf_embedded_images ────────────────────────────────────────────


class TestCountPdfEmbeddedImages:
    def test_returns_count_for_normal_pdf(self) -> None:
        assert count_pdf_embedded_images(_load("with_image.pdf"), cap=10) == 1

    def test_short_circuits_above_cap(self) -> None:
        # with_image.pdf has 1 image. cap=0 means "anything > 0 is over cap" —
        # function returns on first increment as the over-cap sentinel.
        assert count_pdf_embedded_images(_load("with_image.pdf"), cap=0) == 1

    def test_returns_zero_for_pdf_without_images(self) -> None:
        assert count_pdf_embedded_images(_load("simple.pdf"), cap=10) == 0

    def test_returns_zero_for_invalid_pdf(self) -> None:
        assert count_pdf_embedded_images(BytesIO(b"not a pdf"), cap=10) == 0

    def test_returns_zero_for_password_locked_pdf(self) -> None:
        # encrypted.pdf has an open password; we can't inspect without it, so
        # the helper returns 0 — callers rely on the password-protected check
        # that runs earlier in the upload pipeline.
        assert count_pdf_embedded_images(_load("encrypted.pdf"), cap=10) == 0

    def test_inspects_owner_password_only_pdf(self) -> None:
        # owner_protected.pdf is encrypted but has no open password. It should
        # decrypt with an empty string and count images normally. The fixture
        # has zero images, so 0 is a real count (not the "bail on encrypted"
        # path).
        assert count_pdf_embedded_images(_load("owner_protected.pdf"), cap=10) == 0

    def test_preserves_file_position(self) -> None:
        pdf = _load("with_image.pdf")
        pdf.seek(42)
        count_pdf_embedded_images(pdf, cap=10)
        assert pdf.tell() == 42


# ── embedded-image filtering ─────────────────────────────────────────────


class TestPdfImageFiltering:
    """Count and extraction share one filter chain: unique image objects
    only, minus transparency masks and sub-content-size artifacts."""

    @pytest.fixture(autouse=True)
    def _pin_filter_thresholds(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Isolate from an env-overridden MIN_EMBEDDED_IMAGE_DIMENSION_PX."""
        monkeypatch.setattr(
            pdf_image_utils,
            "_DEFAULT_FILTERS",
            (
                pdf_image_utils.TransparencyMaskFilter(),
                pdf_image_utils.MinDimensionFilter(16),
            ),
        )

    @pytest.mark.parametrize(
        "fixture",
        [
            # 1 content image + 30 one-px-tall scanline strips
            "shredded_strips.pdf",
            # 1 content image + the /ImageMask stencil it uses as its /Mask
            "stencil_mask.pdf",
            # 1 painted /ImageMask stencil no other image references — real
            # content (e.g. a scanned signature), so it must survive
            "standalone_stencil.pdf",
            # a stencil on page 1 referenced only by an image on page 2 —
            # the mask must be excluded despite the late reference
            "late_mask_reference.pdf",
            # 1 image referenced by 3 pages plus a nested form (6 references)
            "shared_resources.pdf",
            # one content-sized and one 4x4 inline (BI/ID/EI) image
            "inline_image.pdf",
        ],
    )
    def test_only_the_content_image_survives(self, fixture: str) -> None:
        assert count_pdf_embedded_images(_load(fixture), cap=500) == 1
        _, _, images = read_pdf_file(_load(fixture), extract_images=True)
        assert len(images) == 1

    def test_fixture_generator_runs(self, tmp_path: Path) -> None:
        """The checked-in fixtures are a cache; regenerating them keeps the
        generator's pypdf usage covered so a pypdf bump fails loudly here."""
        spec = importlib.util.spec_from_file_location(
            "generate_image_fixtures", FIXTURES / "generate_image_fixtures.py"
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.generate_all(tmp_path)
        regenerated = BytesIO((tmp_path / "shredded_strips.pdf").read_bytes())
        assert count_pdf_embedded_images(regenerated, cap=500) == 1


# ── pdf_to_text ──────────────────────────────────────────────────────────


class TestPdfToText:
    def test_returns_text(self) -> None:
        assert "Hello World" in pdf_to_text(_load("simple.pdf"))

    def test_with_password(self) -> None:
        assert "Secret Content" in pdf_to_text(
            _load("encrypted.pdf"), pdf_pass="pass123"
        )

    def test_encrypted_without_password_returns_empty(self) -> None:
        assert pdf_to_text(_load("encrypted.pdf")) == ""


# ── is_pdf_protected ─────────────────────────────────────────────────────


class TestIsPdfProtected:
    def test_unprotected_pdf(self) -> None:
        assert is_pdf_protected(_load("simple.pdf")) is False

    def test_protected_pdf(self) -> None:
        assert is_pdf_protected(_load("encrypted.pdf")) is True

    def test_owner_password_only_is_not_protected(self) -> None:
        """A PDF with only an owner password (permission restrictions) but no
        user password should NOT be considered protected — any viewer can open
        it without prompting for a password."""
        assert is_pdf_protected(_load("owner_protected.pdf")) is False

    def test_preserves_file_position(self) -> None:
        pdf = _load("simple.pdf")
        pdf.seek(42)
        is_pdf_protected(pdf)
        assert pdf.tell() == 42


def test_pdfium_text_module_has_light_imports() -> None:
    """Each PDF's child process imports the module of the function it runs.
    That module must not pull in ``extract_file_text``, which costs about a
    CPU-second for each PDF."""
    code = (
        "import sys\n"
        "import onyx.file_processing.pdfium_text\n"
        "heavy = [m for m in ('onyx.file_processing.extract_file_text', "
        "'openpyxl', 'chardet') if m in sys.modules]\n"
        "assert not heavy, heavy\n"
    )
    # The child does not get pytest's sys.path, so run it from the directory
    # that holds the onyx package.
    backend_dir = Path(pdfium_text.__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=backend_dir,
    )
    assert result.returncode == 0, result.stderr
