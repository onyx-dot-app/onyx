"""parse_pptx_deck and read_pptx_media on small decks built with python-pptx."""

import copy
import io
import struct
import zipfile
from collections.abc import Callable
from copy import deepcopy
from typing import Any

import pytest
from PIL import Image
from pptx import Presentation
from pptx.chart.chart import Chart
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE
from pptx.enum.shapes import (
    MSO_AUTO_SHAPE_TYPE,
    MSO_CONNECTOR_TYPE,
    PP_PLACEHOLDER_TYPE,
)
from pptx.enum.text import PP_PARAGRAPH_ALIGNMENT
from pptx.oxml.ns import qn
from pptx.presentation import Presentation as PresentationType
from pptx.slide import Slide
from pptx.util import Emu, Inches, Pt

from onyx.file_processing import pptx_slides
from onyx.file_processing.pptx_slides import (
    ChartElement,
    LineElement,
    PictureElement,
    PptxDeck,
    PptxParseError,
    ShapeElement,
    TableElement,
    parse_pptx_deck,
    read_pptx_media,
)

_BLANK_LAYOUT = 6


def _deck_bytes(*build: Callable[[Slide], None]) -> bytes:
    prs: PresentationType = Presentation()
    for each in build:
        each(prs.slides.add_slide(prs.slide_layouts[_BLANK_LAYOUT]))
    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


def _parse(*build: Callable[[Slide], None]) -> PptxDeck:
    return parse_pptx_deck(io.BytesIO(_deck_bytes(*build)))


def test_text_runs_keep_their_format() -> None:
    def build(slide: Slide) -> None:
        box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1))
        paragraph = box.text_frame.paragraphs[0]
        paragraph.alignment = PP_PARAGRAPH_ALIGNMENT.CENTER
        title = paragraph.add_run()
        title.text = "Quarterly plan"
        title.font.size = Pt(40)
        title.font.bold = True
        title.font.color.rgb = RGBColor(0x25, 0x63, 0xEB)
        note = paragraph.add_run()
        note.text = " draft"
        note.font.italic = True
        second = box.text_frame.add_paragraph()
        second.text = "Second line"

    deck = _parse(build)

    assert (deck.width_emu, deck.height_emu) == (Inches(10), Inches(7.5))
    (slide,) = deck.slides
    assert slide.number == 1
    (shape,) = slide.elements
    assert isinstance(shape, ShapeElement)
    assert (shape.x, shape.y, shape.w, shape.h) == (
        Inches(1),
        Inches(1),
        Inches(6),
        Inches(1),
    )
    assert shape.text is not None
    first, second = shape.text.paragraphs
    assert first.align == "center"
    title, note = first.runs
    assert (title.text, title.size_pt, title.bold, title.color) == (
        "Quarterly plan",
        40,
        True,
        "#2563EB",
    )
    assert (note.text, note.italic, note.bold) == (" draft", True, False)
    assert [run.text for run in second.runs] == ["Second line"]


def test_shapes_lines_and_tables() -> None:
    def build(slide: Slide) -> None:
        rect = slide.shapes.add_shape(
            MSO_AUTO_SHAPE_TYPE.RECTANGLE, Inches(1), Inches(1), Inches(2), Inches(1)
        )
        rect.fill.solid()
        rect.fill.fore_color.rgb = RGBColor(0xFF, 0x00, 0x00)
        rect.line.color.rgb = RGBColor(0x00, 0x00, 0xFF)
        rect.line.width = Emu(25400)
        oval = slide.shapes.add_shape(
            MSO_AUTO_SHAPE_TYPE.OVAL, Inches(4), Inches(1), Inches(1), Inches(1)
        )
        oval.fill.solid()
        oval.fill.fore_color.rgb = RGBColor(0x00, 0x80, 0x00)
        slide.shapes.add_connector(
            MSO_CONNECTOR_TYPE.STRAIGHT, Inches(1), Inches(3), Inches(5), Inches(3)
        )
        table = slide.shapes.add_table(
            2, 2, Inches(1), Inches(4), Inches(4), Inches(1)
        ).table
        table.cell(0, 0).text = "Team"
        table.cell(0, 1).text = "Size"
        table.cell(1, 0).text = "Search"
        table.cell(1, 1).text = "6"

    (slide,) = _parse(build).slides

    rect, oval, line, table = slide.elements
    assert isinstance(rect, ShapeElement)
    assert (rect.geometry, rect.fill, rect.line, rect.line_width_emu) == (
        "rect",
        "#FF0000",
        "#0000FF",
        25400,
    )
    assert isinstance(oval, ShapeElement)
    assert (oval.geometry, oval.fill) == ("ellipse", "#008000")
    assert isinstance(line, LineElement)
    assert (line.x, line.y, line.w) == (Inches(1), Inches(3), Inches(4))
    assert isinstance(table, TableElement)
    assert len(table.col_widths) == 2
    assert [
        [cell.text.paragraphs[0].runs[0].text for cell in row] for row in table.rows
    ] == [["Team", "Size"], ["Search", "6"]]


@pytest.mark.parametrize(
    ("chart_type", "kind", "stacked"),
    [
        (XL_CHART_TYPE.COLUMN_CLUSTERED, "column", False),
        (XL_CHART_TYPE.BAR_STACKED, "bar", True),
        (XL_CHART_TYPE.PIE, "pie", False),
        (XL_CHART_TYPE.RADAR, "other", False),
    ],
)
def test_chart_data(chart_type: XL_CHART_TYPE, kind: str, stacked: bool) -> None:
    def build(slide: Slide) -> None:
        data = CategoryChartData()
        data.categories = ["Search", "Craft"]
        data.add_series("Engineers", (6, 7))
        chart = slide.shapes.add_chart(
            chart_type, Inches(1), Inches(1), Inches(4), Inches(3), data
        ).chart
        chart.has_legend = True
        chart.has_title = True
        chart.chart_title.text_frame.text = "Headcount"

    (slide,) = _parse(build).slides

    (chart,) = slide.elements
    assert isinstance(chart, ChartElement)
    assert (chart.chart_type, chart.stacked) == (kind, stacked)
    assert chart.categories == ["Search", "Craft"]
    assert [(s.name, s.values) for s in chart.series] == [("Engineers", [6.0, 7.0])]
    assert (chart.title, chart.legend) == ("Headcount", True)


def _add_chart(slide: Slide, chart_type: XL_CHART_TYPE) -> Chart:
    data = CategoryChartData()
    data.categories = ["Search", "Craft"]
    data.add_series("Engineers", (6, 7))
    frame = slide.shapes.add_chart(
        chart_type, Inches(1), Inches(1), Inches(4), Inches(3), data
    )
    return frame.chart


def test_the_declared_number_of_chart_points_is_bounded() -> None:
    def build(slide: Slide) -> None:
        chart = _add_chart(slide, XL_CHART_TYPE.LINE)
        for count in chart._chartSpace.iterfind(f".//{qn('c:ptCount')}"):
            count.set("val", "4000000000")

    (slide,) = _parse(build).slides

    (chart,) = slide.elements
    assert isinstance(chart, ChartElement)
    no_points = pptx_slides.MAX_CHART_POINTS - 2
    assert chart.categories == ["Search", "Craft", *[""] * no_points]
    (series,) = chart.series
    assert series.values == [6.0, 7.0, *[None] * no_points]


def test_the_stored_chart_points_that_are_read_are_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pptx_slides, "MAX_CHART_POINTS", 2)

    def build(slide: Slide) -> None:
        values = _add_chart(slide, XL_CHART_TYPE.LINE)._chartSpace.find(
            f".//{qn('c:val')}"
        )
        first = values.find(f".//{qn('c:pt')}")
        for _ in range(3):
            first.addprevious(deepcopy(first))

    (slide,) = _parse(build).slides

    (chart,) = slide.elements
    assert isinstance(chart, ChartElement)
    # The second value comes after the last point that is read.
    assert chart.series[0].values == [6.0, None]


@pytest.mark.parametrize("value", ["#N/A", "inf", "nan"])
def test_a_chart_point_with_no_number_is_a_gap(value: str) -> None:
    def build(slide: Slide) -> None:
        values = _add_chart(slide, XL_CHART_TYPE.LINE)._chartSpace.find(
            f".//{qn('c:val')}"
        )
        values.find(f".//{qn('c:v')}").text = value

    (slide,) = _parse(build).slides

    (chart,) = slide.elements
    assert isinstance(chart, ChartElement)
    assert chart.series[0].values == [None, 7.0]


def test_a_chart_that_cannot_be_read_does_not_lose_the_slide() -> None:
    def build(slide: Slide) -> None:
        empty = _add_chart(slide, XL_CHART_TYPE.LINE)._chartSpace
        line = empty.find(f".//{qn('c:lineChart')}")
        line.getparent().remove(line)
        area = _add_chart(slide, XL_CHART_TYPE.AREA)._chartSpace
        area.find(f".//{qn('c:areaChart')}").tag = qn("c:area3DChart")
        slide.shapes.add_textbox(
            Inches(1), Inches(1), Inches(1), Inches(1)
        ).text_frame.text = "kept"

    (slide,) = _parse(build).slides

    assert isinstance(slide.elements[-1], ShapeElement)


def test_a_table_is_bounded() -> None:
    def build(slide: Slide) -> None:
        tbl = slide.shapes.add_table(
            1, 1, Inches(1), Inches(1), Inches(4), Inches(1)
        ).table._tbl
        for _ in range(pptx_slides.MAX_TABLE_ROWS + 50):
            tbl.append(copy.deepcopy(tbl.tr_lst[0]))

    (slide,) = _parse(build).slides

    (table,) = slide.elements
    assert isinstance(table, TableElement)
    assert len(table.rows) == len(table.row_heights) == pptx_slides.MAX_TABLE_ROWS


def test_the_shapes_of_all_slides_together_are_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def table(slide: Slide) -> None:
        slide.shapes.add_table(20, 10, 0, 0, Inches(4), Inches(2))

    whole = _parse(table, table, table, table)
    one = len(whole.slides[0].elements[0].model_dump_json())
    monkeypatch.setattr(pptx_slides, "MAX_DECK_JSON_CHARS", one + 1)
    deck = _parse(table, table, table, table)
    # The slides stay, so their numbers do.
    assert [len(slide.elements) for slide in deck.slides] == [1, 0, 0, 0]


def test_a_shape_over_the_budget_of_the_deck_is_not_built(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made = 0
    real_run = pptx_slides.SlideRun

    def count_run(**fields: Any) -> pptx_slides.SlideRun:
        nonlocal made
        made += 1
        return real_run(**fields)

    def many_runs(slide: Slide) -> None:
        box = slide.shapes.add_textbox(0, 0, Inches(4), Inches(2))
        for _ in range(500):
            box.text_frame.paragraphs[0].add_run().text = "word"

    monkeypatch.setattr(pptx_slides, "SlideRun", count_run)
    monkeypatch.setattr(pptx_slides, "MAX_DECK_JSON_CHARS", 5_000)
    (slide,) = _parse(many_runs).slides
    assert slide.elements == []
    assert made < 50


def test_shapes_of_a_turned_group_turn_around_its_center() -> None:
    def build(slide: Slide) -> None:
        group = slide.shapes.add_group_shape()
        for left in (0, 300):
            shape = group.shapes.add_shape(
                MSO_AUTO_SHAPE_TYPE.RECTANGLE, Emu(left), Emu(0), Emu(100), Emu(100)
            )
            shape.fill.solid()
            shape.fill.fore_color.rgb = RGBColor(0xFF, 0x00, 0x00)
        group.rotation = 90

    (slide,) = _parse(build).slides

    # The group is 400 wide and 100 high, so its center is (200, 50).
    assert [(e.x, e.y, e.w, e.h, e.rotation) for e in slide.elements] == [
        (150, -150, 100, 100, 90),
        (150, 150, 100, 100, 90),
    ]


@pytest.mark.parametrize("show", ["0", "false"])
def test_picture_media_and_hidden_slides(show: str) -> None:
    image = io.BytesIO()
    Image.new("RGB", (8, 8), (37, 99, 235)).save(image, format="PNG")

    def picture(slide: Slide) -> None:
        image.seek(0)
        slide.shapes.add_picture(image, Inches(1), Inches(1), Inches(1), Inches(1))

    def hidden(slide: Slide) -> None:
        slide.shapes.add_textbox(
            Inches(1), Inches(1), Inches(1), Inches(1)
        ).text = "hidden"
        slide._element.set("show", show)

    content = _deck_bytes(hidden, picture)
    deck = parse_pptx_deck(io.BytesIO(content))

    (slide,) = deck.slides
    assert slide.number == 2
    (element,) = slide.elements
    assert isinstance(element, PictureElement)
    media = read_pptx_media(io.BytesIO(content), element.media)
    assert media is not None
    data, content_type = media
    assert content_type == "image/png"
    assert Image.open(io.BytesIO(data)).size == (8, 8)
    assert read_pptx_media(io.BytesIO(content), "missing.png") is None
    assert read_pptx_media(io.BytesIO(content), "../../[Content_Types].xml") is None


@pytest.mark.parametrize(
    "part",
    [
        "[Content_Types].xml",
        "ppt/presentation.xml",
        "ppt/slides/slide1.xml",
        "ppt/slides/_rels/slide1.xml.rels",
        "ppt/slideMasters/slideMaster1.xml",
        "ppt/theme/theme1.xml",
    ],
)
@pytest.mark.parametrize("xml", [b"<", b"<a/>", None])
def test_a_deck_with_a_bad_part_is_not_readable(part: str, xml: bytes | None) -> None:
    if part == "ppt/theme/theme1.xml" and xml != b"<":
        # A deck with no colors and fonts of its own is readable.
        return
    damaged = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(_deck_bytes(lambda _slide: None))) as deck,
        zipfile.ZipFile(damaged, "w") as archive,
    ):
        for name in deck.namelist():
            data = xml if name == part else deck.read(name)
            if data is not None:
                archive.writestr(name, data)
    damaged.seek(0)
    with pytest.raises(PptxParseError):
        parse_pptx_deck(damaged)


def test_a_placeholder_takes_the_style_of_its_layout() -> None:
    prs: PresentationType = Presentation()
    layout = prs.slide_layouts[0]
    level = layout.placeholders[1]._element.find(f".//{qn('a:lvl1pPr')}")
    level.find(qn("a:defRPr")).set("sz", "5100")
    slide = prs.slides.add_slide(layout)
    slide.placeholders[1].text_frame.text = "Subtitle"
    out = io.BytesIO()
    prs.save(out)

    (parsed,) = parse_pptx_deck(io.BytesIO(out.getvalue())).slides

    (shape,) = parsed.elements
    assert isinstance(shape, ShapeElement) and shape.text is not None
    assert shape.text.paragraphs[0].runs[0].size_pt == 51


def test_a_placeholder_takes_no_style_of_another_master_placeholder() -> None:
    """The index of a layout placeholder names nothing in the master."""
    prs: PresentationType = Presentation()
    layout = prs.slide_layouts[0]
    masters = {
        shape.placeholder_format.type: shape
        for shape in layout.slide_master.placeholders
    }
    footer = masters[PP_PLACEHOLDER_TYPE.FOOTER]
    masters[PP_PLACEHOLDER_TYPE.BODY]._element.find(f".//{qn('p:ph')}").set("idx", "9")
    footer._element.find(f".//{qn('p:ph')}").set("idx", "1")
    footer._element.find(f".//{qn('a:bodyPr')}").set("lIns", "777")
    slide = prs.slides.add_slide(layout)
    slide.placeholders[1].text_frame.text = "Subtitle"
    out = io.BytesIO()
    prs.save(out)

    (parsed,) = parse_pptx_deck(io.BytesIO(out.getvalue())).slides
    [shape] = [e for e in parsed.elements if isinstance(e, ShapeElement)]
    assert shape.text is not None
    assert shape.text.inset_emu[0] != 777


def test_the_placeholder_lookup_is_linear(monkeypatch: pytest.MonkeyPatch) -> None:
    prs: PresentationType = Presentation()
    layout = prs.slide_layouts[_BLANK_LAYOUT]
    slide = prs.slides.add_slide(layout)
    title = prs.slide_layouts[0].placeholders[0]._element
    for shapes, first_idx in ((layout.shapes, 1000), (slide.shapes, 5000)):
        for number in range(100):
            shape = copy.deepcopy(title)
            shape.find(f".//{qn('p:ph')}").set("idx", str(first_idx + number))
            shapes._spTree.append(shape)
    out = io.BytesIO()
    prs.save(out)
    calls = 0
    real_key = pptx_slides._placeholder_key

    def counted(shape_el: Any) -> tuple[str | None, str | None]:
        nonlocal calls
        calls += 1
        return real_key(shape_el)

    monkeypatch.setattr(pptx_slides, "_placeholder_key", counted)
    parse_pptx_deck(io.BytesIO(out.getvalue()))
    assert calls < 500


def _with_damaged_member(content: bytes, name: str) -> io.BytesIO:
    damaged = bytearray(content)
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        start = archive.getinfo(name).header_offset
    name_size, extra_size = struct.unpack_from("<HH", content, start + 26)
    data = start + 30 + name_size + extra_size
    damaged[data : data + 3] = b"\x07\xff\xff"
    return io.BytesIO(bytes(damaged))


def test_damaged_compressed_data() -> None:
    content = _deck_bytes(lambda _slide: None)
    with pytest.raises(PptxParseError):
        parse_pptx_deck(_with_damaged_member(content, "ppt/presentation.xml"))

    media = io.BytesIO()
    with zipfile.ZipFile(media, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("ppt/media/image1.png", b"image" * 100)
    damaged = _with_damaged_member(media.getvalue(), "ppt/media/image1.png")
    assert read_pptx_media(damaged, "image1.png") is None


def test_malformed_files() -> None:
    with pytest.raises(PptxParseError):
        parse_pptx_deck(io.BytesIO(b"not a zip file"))

    not_a_deck = io.BytesIO()
    with zipfile.ZipFile(not_a_deck, "w") as archive:
        archive.writestr("hello.txt", "hello")
    not_a_deck.seek(0)
    with pytest.raises(PptxParseError):
        parse_pptx_deck(not_a_deck)

    assert read_pptx_media(io.BytesIO(b"not a zip file"), "image1.png") is None
