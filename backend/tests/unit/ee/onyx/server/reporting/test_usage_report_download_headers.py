"""Download headers for generated usage reports."""

from io import BytesIO
from unittest.mock import MagicMock, patch

from ee.onyx.server.reporting.usage_export_api import read_usage_report


def test_report_name_cannot_add_content_disposition_parameters() -> None:
    report_name = 'report.zip"; filename=evil.html; x="ä'

    with (
        patch(
            "ee.onyx.server.reporting.usage_export_api.get_usage_report_data",
            return_value=BytesIO(b"zip-bytes"),
        ),
        # The name that an admin gave the report is the file name, so it is
        # the text that must not reach the header as it is.
        patch(
            "ee.onyx.server.reporting.usage_export_api.usage_report_download_name",
            return_value=report_name,
        ),
        patch("ee.onyx.server.reporting.usage_export_api.emit_audit_event"),
    ):
        response = read_usage_report(
            report_name=report_name, user=MagicMock(), db_session=MagicMock()
        )

    assert response.headers["content-disposition"] == (
        'attachment; filename="report.zip_; filename=evil.html; x=__"; '
        "filename*=UTF-8''report.zip_%3B%20filename%3Devil.html%3B%20x%3D_%C3%A4"
    )
