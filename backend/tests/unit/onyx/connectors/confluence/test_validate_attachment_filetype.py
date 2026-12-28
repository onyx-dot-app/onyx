import pytest

from onyx.connectors.confluence.utils import validate_attachment_filetype


@pytest.mark.parametrize(
    ("title", "media_type", "expected"),
    [
        ("diagram", "image/png", True),
        ("anim.png", "image/gif", False),
        ("report.pdf", "application/pdf", True),
        ("photo.jpg", "application/octet-stream", True),
        ("archive.zip", "application/zip", False),
        ("notes", "text/plain", False),
        # process_attachment routes images by the lowercase prefix only, so the
        # title extension decides for an uppercase image media type.
        ("diagram", "IMAGE/PNG", False),
        ("diagram.png", "IMAGE/PNG", True),
    ],
)
def test_validate_attachment_filetype(
    title: str, media_type: str, expected: bool
) -> None:
    attachment = {"title": title, "metadata": {"mediaType": media_type}}
    assert validate_attachment_filetype(attachment) is expected
