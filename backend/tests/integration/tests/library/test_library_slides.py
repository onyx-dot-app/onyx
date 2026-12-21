"""GET /chat/file/{id}?preview=slides and its media route serve a .pptx
deck's slides to users who can read the file, and nothing to others."""

import io
from collections.abc import Callable

from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches, Pt

from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.tests.library.conftest import LibraryDrive


def _deck() -> bytes:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1))
    run = box.text_frame.paragraphs[0].add_run()
    run.text = "Quarterly plan"
    run.font.size = Pt(40)
    run.font.bold = True
    image = io.BytesIO()
    Image.new("RGB", (8, 8), (37, 99, 235)).save(image, format="PNG")
    image.seek(0)
    slide.shapes.add_picture(image, Inches(1), Inches(3), Inches(1), Inches(1))
    data = CategoryChartData()
    data.categories = ["Search", "Craft"]
    data.add_series("Engineers", (6, 7))
    slide.shapes.add_chart(
        XL_CHART_TYPE.COLUMN_CLUSTERED,
        Inches(3),
        Inches(3),
        Inches(4),
        Inches(3),
        data,
    )
    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


def _get(path: str, user: DATestUser) -> int:
    return client.get(f"{API_SERVER_URL}{path}", headers=user.headers).status_code


def test_deck_slides_for_readers_only(
    drive: LibraryDrive, user_factory: Callable[[], DATestUser]
) -> None:
    file_id = drive.upload("plan.pptx", _deck()).file_id

    response = client.get(
        f"{API_SERVER_URL}/chat/file/{file_id}?preview=slides",
        headers=drive.owner.headers,
    )
    assert response.status_code == 200, response.text
    deck = response.json()
    assert len(deck["slides"]) == 1
    elements = deck["slides"][0]["elements"]
    texts = [
        run["text"]
        for el in elements
        if el["kind"] == "shape" and el["text"]
        for p in el["text"]["paragraphs"]
        for run in p["runs"]
    ]
    assert texts == ["Quarterly plan"]
    title = next(el for el in elements if el["kind"] == "shape")
    assert title["text"]["paragraphs"][0]["runs"][0]["size_pt"] == 40
    chart = next(el for el in elements if el["kind"] == "chart")
    assert chart["chart_type"] == "column"
    assert chart["categories"] == ["Search", "Craft"]
    assert chart["series"][0]["values"] == [6, 7]
    picture = next(el for el in elements if el["kind"] == "picture")

    media_path = f"/chat/file/{file_id}/slides/media/{picture['media']}"
    media = client.get(f"{API_SERVER_URL}{media_path}", headers=drive.owner.headers)
    assert media.status_code == 200
    assert media.headers["content-type"] == "image/png"
    cached = client.get(
        f"{API_SERVER_URL}{media_path}",
        headers={**drive.owner.headers, "If-None-Match": media.headers["etag"]},
    )
    assert cached.status_code == 304
    assert _get(f"/chat/file/{file_id}/slides/media/missing.png", drive.owner) == 404

    outsider = user_factory()
    assert _get(f"/chat/file/{file_id}?preview=slides", outsider) == 404
    assert _get(media_path, outsider) == 404


def test_slides_of_a_file_that_is_not_a_deck(drive: LibraryDrive) -> None:
    file_id = drive.upload("notes.md", b"# Notes\n").file_id

    response = client.get(
        f"{API_SERVER_URL}/chat/file/{file_id}?preview=slides",
        headers=drive.owner.headers,
    )

    assert response.status_code == 422
    assert response.json()["error_code"] == "PREVIEW_UNAVAILABLE"
