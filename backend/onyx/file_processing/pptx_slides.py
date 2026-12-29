"""A PowerPoint deck as positioned shapes, text runs, tables and chart data,
for the browser to draw each slide without a PDF conversion."""

import colorsys
import math
import posixpath
import re
import zipfile
import zlib
from collections.abc import Callable, Iterator, Mapping
from itertools import islice
from typing import IO, Any, Literal, Protocol, overload

from pptx import Presentation
from pptx.chart.chart import Chart
from pptx.exc import PackageNotFoundError
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import qn
from pptx.shapes.base import BaseShape
from pptx.shapes.graphfrm import GraphicFrame
from pptx.shapes.group import GroupShape
from pptx.slide import Slide, SlideLayout, SlideMaster
from pydantic import BaseModel

from onyx.file_processing.file_types import guess_mime_type
from onyx.file_processing.zip_limits import (
    ZipSizeLimitError,
    assert_zip_container_within_limits,
    read_zip_member,
)
from onyx.file_store.serving import INLINE_SAFE_IMAGE_MIME_TYPES

MAX_DECK_DECOMPRESSED_BYTES = 200 * 1024 * 1024
MAX_SLIDES = 300
MAX_SHAPES_PER_SLIDE = 400
MAX_MEDIA_BYTES = 25 * 1024 * 1024
MAX_CHART_POINTS = 500
MAX_CHART_SERIES = 100
MAX_TABLE_ROWS = 200
MAX_TABLE_COLUMNS = 100
# Cap on the JSON of all elements of a deck: each slide draws the shapes of its
# layout again, so the caps of one slide do not bound a deck.
MAX_DECK_JSON_CHARS = 10_000_000
# About what the JSON of a paragraph or a run takes beside its text and font.
_TEXT_PART_JSON_CHARS = 100

DEFAULT_FONT_PT = 18.0
EMU_PER_PT = 12700
# A text box's default insets (0.1in sides, 0.05in top and bottom)
DEFAULT_INSET_X = 91440
DEFAULT_INSET_Y = 45720

# The picture types that the deck route serves inline. A browser draws a BMP
# and runs no script in it.
DECK_PICTURE_MIME_TYPES = INLINE_SAFE_IMAGE_MIME_TYPES | {"image/bmp"}
_MEDIA_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")

_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_NS = {"a": _A, "p": _P}


class _Element(Protocol):
    """The lxml element calls this module makes."""

    @property
    def tag(self) -> str: ...

    @property
    def attrib(self) -> Mapping[str, str]: ...

    @property
    def text(self) -> str | None: ...

    @overload
    def get(self, key: str) -> str | None: ...

    @overload
    def get(self, key: str, default: str) -> str: ...

    def find(
        self, path: str, namespaces: Mapping[str, str] | None = None
    ) -> "_Element | None": ...

    def findall(
        self, path: str, namespaces: Mapping[str, str] | None = None
    ) -> list["_Element"]: ...

    def iterfind(
        self, path: str, namespaces: Mapping[str, str] | None = None
    ) -> Iterator["_Element"]: ...

    def __iter__(self) -> Iterator["_Element"]: ...

    def __len__(self) -> int: ...

    def __getitem__(self, index: int) -> "_Element": ...


# What a read of a damaged, encrypted or unsupported zip member raises.
_ZIP_READ_ERRORS = (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError)


class PptxParseError(ValueError):
    """The file is not a deck this module can read."""


class SlideRun(BaseModel):
    text: str
    size_pt: float
    bold: bool = False
    italic: bool = False
    underline: bool = False
    color: str | None = None
    font: str | None = None


class SlideParagraph(BaseModel):
    runs: list[SlideRun]
    align: Literal["left", "center", "right", "justify"] = "left"
    level: int = 0
    # The bullet character, or "1." style numbers as "#"
    bullet: str | None = None
    bullet_color: str | None = None
    indent_emu: int = 0
    space_before_pt: float = 0
    # An empty paragraph keeps its line height
    empty_size_pt: float = DEFAULT_FONT_PT


class SlideText(BaseModel):
    paragraphs: list[SlideParagraph]
    anchor: Literal["top", "middle", "bottom"] = "top"
    inset_emu: tuple[int, int, int, int] = (
        DEFAULT_INSET_X,
        DEFAULT_INSET_Y,
        DEFAULT_INSET_X,
        DEFAULT_INSET_Y,
    )
    wrap: bool = True
    vertical: bool = False


class _Box(BaseModel):
    x: int
    y: int
    w: int
    h: int
    rotation: float = 0


class ShapeElement(_Box):
    kind: Literal["shape"] = "shape"
    geometry: Literal["rect", "roundRect", "ellipse", "other"] = "rect"
    fill: str | None = None
    line: str | None = None
    line_width_emu: int = 0
    text: SlideText | None = None


class LineElement(_Box):
    kind: Literal["line"] = "line"
    flip_h: bool = False
    flip_v: bool = False
    color: str | None = None
    width_emu: int = 12700


class PictureElement(_Box):
    kind: Literal["picture"] = "picture"
    media: str


class TableCell(BaseModel):
    text: SlideText
    fill: str | None = None
    row_span: int = 1
    col_span: int = 1
    # Covered by a merged cell
    spanned: bool = False


class TableElement(_Box):
    kind: Literal["table"] = "table"
    col_widths: list[int]
    row_heights: list[int]
    rows: list[list[TableCell]]


class ChartSeries(BaseModel):
    name: str
    values: list[float | None]
    color: str | None = None


class ChartElement(_Box):
    kind: Literal["chart"] = "chart"
    chart_type: Literal["column", "bar", "line", "pie", "doughnut", "area", "other"]
    stacked: bool = False
    title: str | None = None
    categories: list[str]
    series: list[ChartSeries]
    data_labels: bool = False
    legend: bool = False


SlideElement = ShapeElement | LineElement | PictureElement | TableElement | ChartElement


class DeckSlide(BaseModel):
    number: int
    background: str | None
    elements: list[SlideElement]


class PptxDeck(BaseModel):
    width_emu: int
    height_emu: int
    # The theme's accent colors, for series with no color of their own
    accents: list[str]
    slides: list[DeckSlide]


# ---------------------------------------------------------------- colors


def _hex(rgb: tuple[float, float, float]) -> str:
    return "#" + "".join(f"{round(max(0, min(1, c)) * 255):02X}" for c in rgb)


def _parse_hex(value: str) -> tuple[float, float, float]:
    return (
        int(value[0:2], 16) / 255,
        int(value[2:4], 16) / 255,
        int(value[4:6], 16) / 255,
    )


def _apply_mods(rgb: tuple[float, float, float], color_el: _Element) -> str:
    h, lum, s = colorsys.rgb_to_hls(*rgb)
    r, g, b = rgb
    for mod in color_el:
        tag = mod.tag.split("}")[-1]
        val = int(mod.get("val", "100000")) / 100000
        if tag == "lumMod":
            lum *= val
        elif tag == "lumOff":
            lum += val
        else:
            continue
        r, g, b = colorsys.hls_to_rgb(h, max(0, min(1, lum)), s)
    for mod in color_el:
        tag = mod.tag.split("}")[-1]
        val = int(mod.get("val", "100000")) / 100000
        if tag == "tint":
            r, g, b = (c + (1 - c) * (1 - val) for c in (r, g, b))
        elif tag == "shade":
            r, g, b = (c * val for c in (r, g, b))
    return _hex((r, g, b))


_PRESET_COLORS = {
    "black": "000000",
    "white": "FFFFFF",
    "red": "FF0000",
    "green": "008000",
    "blue": "0000FF",
    "yellow": "FFFF00",
    "gray": "808080",
}


class _Theme:
    """A master's color scheme, color map and fonts."""

    def __init__(self, master: SlideMaster) -> None:
        self.scheme: dict[str, str] = {}
        self.major_font: str | None = None
        self.minor_font: str | None = None
        try:
            theme_el = _parse_part(master.part.part_related_by(RT.THEME).blob)
        except KeyError:
            theme_el = None
        if theme_el is not None:
            for scheme in theme_el.iterfind(".//a:clrScheme", _NS):
                for slot in scheme:
                    name = slot.tag.split("}")[-1]
                    color = slot[0] if len(slot) else None
                    if color is None:
                        continue
                    value = color.get("lastClr") or color.get("val")
                    if value:
                        self.scheme[name] = value
                break
            major = theme_el.find(".//a:majorFont/a:latin", _NS)
            minor = theme_el.find(".//a:minorFont/a:latin", _NS)
            self.major_font = major.get("typeface") if major is not None else None
            self.minor_font = minor.get("typeface") if minor is not None else None
        clr_map = master._element.find(qn("p:clrMap"))
        self.clr_map: dict[str, str] = (
            dict(clr_map.attrib)
            if clr_map is not None
            else {"bg1": "lt1", "tx1": "dk1", "bg2": "lt2", "tx2": "dk2"}
        )

    def mapped(self, name: str) -> str | None:
        value = self.scheme.get(self.clr_map.get(name, name))
        return f"#{value}" if value and len(value) == 6 else None

    def accents(self) -> list[str]:
        return [
            "#" + self.scheme[f"accent{i}"]
            for i in range(1, 7)
            if f"accent{i}" in self.scheme
        ]

    def font(self, typeface: str | None) -> str | None:
        if typeface is None:
            return None
        if typeface.startswith("+mj"):
            return self.major_font
        if typeface.startswith("+mn"):
            return self.minor_font
        return typeface

    def color(
        self, color_el: _Element | None, placeholder: str | None = None
    ) -> str | None:
        """The hex color of an a:srgbClr, a:schemeClr, a:sysClr or a:prstClr."""
        if color_el is None:
            return None
        tag = color_el.tag.split("}")[-1]
        value: str | None = None
        if tag == "srgbClr":
            value = color_el.get("val")
        elif tag == "sysClr":
            value = color_el.get("lastClr")
        elif tag == "prstClr":
            value = _PRESET_COLORS.get(color_el.get("val", ""))
        elif tag == "schemeClr":
            name = color_el.get("val", "")
            if name == "phClr":
                return placeholder
            name = self.clr_map.get(name, name)
            value = self.scheme.get(name)
        if not value or len(value) != 6:
            return None
        try:
            return _apply_mods(_parse_hex(value), color_el)
        except ValueError:
            return None

    def solid_fill(self, parent: _Element | None) -> str | None:
        """The color of `parent`'s a:solidFill, else its gradient's first stop."""
        if parent is None:
            return None
        solid = parent.find("a:solidFill", _NS)
        if solid is not None and len(solid):
            return self.color(solid[0])
        stop = parent.find("a:gradFill/a:gsLst/a:gs", _NS)
        if stop is not None and len(stop):
            return self.color(stop[0])
        return None


def _parse_part(blob: bytes) -> _Element:
    from pptx.oxml import parse_xml

    return parse_xml(blob)


# ------------------------------------------------------------ text styles


TextAlign = Literal["left", "center", "right", "justify"]
TextAnchor = Literal["top", "middle", "bottom"]
ChartKind = Literal["column", "bar", "line", "pie", "doughnut", "area", "other"]

_ALIGN: dict[str, TextAlign] = {
    "l": "left",
    "ctr": "center",
    "r": "right",
    "just": "justify",
}
ShapeGeometry = Literal["rect", "roundRect", "ellipse", "other"]
_GEOMETRY: dict[str, ShapeGeometry] = {
    "rect": "rect",
    "roundRect": "roundRect",
    "ellipse": "ellipse",
    "snip1Rect": "rect",
    "flowChartProcess": "rect",
}
_ANCHOR: dict[str, TextAnchor] = {"t": "top", "ctr": "middle", "b": "bottom"}


class _TextStyles:
    """The lvlNpPr chain a paragraph inherits from, nearest first."""

    def __init__(self, levels: list[_Element | None]) -> None:
        self.levels = levels

    def chain(self, level: int) -> list[_Element]:
        tag = f"a:lvl{level + 1}pPr"
        out: list[_Element] = []
        for lst in self.levels:
            if lst is None:
                continue
            found = lst.find(tag, _NS)
            if found is not None:
                out.append(found)
        return out


def _placeholder_type(shape_el: _Element) -> str | None:
    ph = shape_el.find("p:nvSpPr/p:nvPr/p:ph", _NS)
    if ph is None:
        return None
    return ph.get("type", "body")


def _placeholder_key(shape_el: _Element) -> tuple[str | None, str | None]:
    ph = shape_el.find("p:nvSpPr/p:nvPr/p:ph", _NS)
    if ph is None:
        return None, None
    return ph.get("type", "body"), ph.get("idx")


class _Placeholders:
    """The first placeholder of a layout or master by its index and by its type."""

    def __init__(self, tree: _Element, *, is_master: bool) -> None:
        self.is_master = is_master
        self._by_idx: dict[str, _Element] = {}
        self._by_type: dict[str, _Element] = {}
        for sp in tree.iterfind(".//p:sp", _NS):
            ph_type, idx = _placeholder_key(sp)
            if ph_type is None:
                continue
            self._by_type.setdefault(ph_type, sp)
            if idx is not None:
                self._by_idx.setdefault(idx, sp)

    def find(self, ph_type: str, idx: str | None) -> _Element | None:
        found = None if idx is None else self._by_idx.get(idx)
        if found is None:
            found = self._by_type.get(ph_type)
        if found is None:
            same_type = {"ctrTitle": "title", "subTitle": "body"}
            found = self._by_type.get(same_type.get(ph_type, ""))
        return found


def _shape_styles(
    shape_el: _Element, owners: list[_Placeholders], master: SlideMaster
) -> tuple[_TextStyles, list[_Element]]:
    """The text styles a shape inherits, and the shapes it inherits from.
    `owners` are the placeholders of the layout, then of the master."""
    lists: list[_Element | None] = [shape_el.find("p:txBody/a:lstStyle", _NS)]
    sources: list[_Element] = []
    ph_type, idx = _placeholder_key(shape_el)
    if ph_type is not None:
        for owner in owners:
            # An index links a slide to its layout only.
            found = owner.find(ph_type, None if owner.is_master else idx)
            if found is not None:
                lists.append(found.find("p:txBody/a:lstStyle", _NS))
                sources.append(found)
    tx_styles = master._element.find("p:txStyles", _NS)
    if tx_styles is not None:
        if ph_type in ("title", "ctrTitle"):
            lists.append(tx_styles.find("p:titleStyle", _NS))
        elif ph_type is not None and ph_type not in ("dt", "ftr", "sldNum"):
            lists.append(tx_styles.find("p:bodyStyle", _NS))
        else:
            lists.append(tx_styles.find("p:otherStyle", _NS))
    return _TextStyles(lists), sources


def _first(elements: list[_Element], path: str) -> _Element | None:
    for el in elements:
        found = el.find(path, _NS)
        if found is not None:
            return found
    return None


def _first_attr(elements: list[_Element | None], attr: str) -> str | None:
    for el in elements:
        if el is not None and el.get(attr) is not None:
            return el.get(attr)
    return None


def _run_props(
    rpr: _Element | None,
    chain: list[_Element],
    end_props: _Element | None,
    theme: _Theme,
    font_color: str | None,
    font_scale: float,
) -> tuple[float, bool, bool, bool, str | None, str | None]:
    def_rprs = [el.find("a:defRPr", _NS) for el in chain]
    props: list[_Element | None] = [rpr, end_props, *def_rprs]
    size = _first_attr(props, "sz")
    size_pt = (int(size) / 100 if size else DEFAULT_FONT_PT) * font_scale
    bold = _first_attr(props, "b") in ("1", "true")
    italic = _first_attr(props, "i") in ("1", "true")
    underline = (_first_attr(props, "u") or "none") != "none"
    color: str | None = None
    for el in props:
        if el is None:
            continue
        fill = el.find("a:solidFill", _NS)
        if fill is not None and len(fill):
            color = theme.color(fill[0])
            break
    typeface: str | None = None
    for el in props:
        if el is None:
            continue
        latin = el.find("a:latin", _NS)
        if latin is not None and latin.get("typeface"):
            typeface = latin.get("typeface")
            break
    return (
        size_pt,
        bold,
        italic,
        underline,
        color or font_color,
        theme.font(typeface),
    )


def _text_frame(
    tx_body: _Element | None,
    styles: _TextStyles,
    theme: _Theme,
    font_color: str | None,
    sources: list[_Element],
    spend: Callable[[int], None],
) -> SlideText | None:
    """`spend` gets the size of each paragraph and run before the next one is
    made, and raises when the deck has no room for it."""
    if tx_body is None:
        return None
    body_prs: list[_Element | None] = [tx_body.find("a:bodyPr", _NS)] + [
        src.find("p:txBody/a:bodyPr", _NS) for src in sources
    ]
    body_pr = body_prs[0]
    autofit = body_pr.find("a:normAutofit", _NS) if body_pr is not None else None
    font_scale = (
        int(autofit.get("fontScale", "100000")) / 100000 if autofit is not None else 1
    )
    paragraphs: list[SlideParagraph] = []
    has_text = False
    for p in tx_body.findall("a:p", _NS):
        spend(_TEXT_PART_JSON_CHARS)
        ppr = p.find("a:pPr", _NS)
        level = int(ppr.get("lvl", "0")) if ppr is not None else 0
        chain = ([ppr] if ppr is not None else []) + styles.chain(level)
        end_props = p.find("a:endParaRPr", _NS)
        runs: list[SlideRun] = []
        for child in p:
            tag = child.tag.split("}")[-1]
            if tag == "br":
                spend(_TEXT_PART_JSON_CHARS)
                runs.append(SlideRun(text="\n", size_pt=DEFAULT_FONT_PT * font_scale))
                continue
            if tag not in ("r", "fld"):
                continue
            text_el = child.find("a:t", _NS)
            text = text_el.text if text_el is not None and text_el.text else ""
            if not text:
                continue
            size, bold, italic, underline, color, font = _run_props(
                child.find("a:rPr", _NS), chain, None, theme, font_color, font_scale
            )
            spend(_TEXT_PART_JSON_CHARS + len(text) + len(font or ""))
            runs.append(
                SlideRun(
                    text=text,
                    size_pt=size,
                    bold=bold,
                    italic=italic,
                    underline=underline,
                    color=color,
                    font=font,
                )
            )
        has_text = has_text or any(run.text.strip() for run in runs)
        empty_size = _run_props(None, chain, end_props, theme, font_color, font_scale)[
            0
        ]
        align = _ALIGN.get(_first_attr(list(chain), "algn") or "l", "left")
        bullet: str | None = None
        bullet_color: str | None = None
        for el in chain:
            if el.find("a:buNone", _NS) is not None:
                break
            char = el.find("a:buChar", _NS)
            if char is not None:
                bullet = char.get("char", "•")
                break
            if el.find("a:buAutoNum", _NS) is not None:
                bullet = "#"
                break
        if bullet is not None:
            clr = _first(chain, "a:buClr")
            bullet_color = theme.color(clr[0]) if clr is not None and len(clr) else None
        mar_l = _first_attr(list(chain), "marL")
        spc = _first(chain, "a:spcBef/a:spcPts")
        paragraphs.append(
            SlideParagraph(
                runs=runs,
                align=align,
                level=level,
                bullet=bullet if runs else None,
                bullet_color=bullet_color,
                indent_emu=int(mar_l) if mar_l else 0,
                space_before_pt=int(spc.get("val", "0")) / 100
                if spc is not None
                else 0,
                empty_size_pt=empty_size,
            )
        )
    if not has_text:
        return None
    anchor = _ANCHOR.get(_first_attr(body_prs, "anchor") or "t", "top")

    def inset(attr: str, default: int) -> int:
        value = _first_attr(body_prs, attr)
        return int(value) if value is not None else default

    return SlideText(
        paragraphs=paragraphs,
        anchor=anchor,
        inset_emu=(
            inset("lIns", DEFAULT_INSET_X),
            inset("tIns", DEFAULT_INSET_Y),
            inset("rIns", DEFAULT_INSET_X),
            inset("bIns", DEFAULT_INSET_Y),
        ),
        wrap=(_first_attr(body_prs, "wrap") or "square") != "none",
        vertical=(_first_attr(body_prs, "vert") or "horz") != "horz",
    )


# --------------------------------------------------------------- shapes


class _Transform:
    """Maps a group's child coordinates to slide coordinates. `rotation` is
    the turn of the group in degrees, clockwise around `center`, which is in
    the coordinates of `outer`."""

    def __init__(
        self,
        sx: float = 1,
        sy: float = 1,
        dx: float = 0,
        dy: float = 0,
        *,
        rotation: float = 0,
        center: tuple[float, float] = (0, 0),
        outer: "_Transform | None" = None,
    ) -> None:
        self._own = (sx, sy, dx, dy)
        self._own_rotation, self._center, self._outer = rotation, center, outer
        # The scale and the turn of this group and of the groups around it.
        self.sx: float = sx * (outer.sx if outer else 1)
        self.sy: float = sy * (outer.sy if outer else 1)
        self.rotation: float = rotation + (outer.rotation if outer else 0)

    def _center_of(self, x: float, y: float) -> tuple[float, float]:
        sx, sy, dx, dy = self._own
        x, y = x * sx + dx, y * sy + dy
        if self._own_rotation:
            cx, cy = self._center
            angle = math.radians(self._own_rotation)
            cos, sin = math.cos(angle), math.sin(angle)
            x, y = (
                cx + (x - cx) * cos - (y - cy) * sin,
                cy + (x - cx) * sin + (y - cy) * cos,
            )
        return self._outer._center_of(x, y) if self._outer else (x, y)

    def box(self, x: int, y: int, w: int, h: int) -> tuple[int, int, int, int]:
        """The box before its own turn: a box turns around its center."""
        cx, cy = self._center_of(x + w / 2, y + h / 2)
        w_out, h_out = w * self.sx, h * self.sy
        return (
            round(cx - w_out / 2),
            round(cy - h_out / 2),
            round(w_out),
            round(h_out),
        )

    def inner(self, group_el: _Element) -> "_Transform":
        xfrm = group_el.find("p:grpSpPr/a:xfrm", _NS)
        if xfrm is None:
            return self
        off, ext = xfrm.find("a:off", _NS), xfrm.find("a:ext", _NS)
        ch_off, ch_ext = xfrm.find("a:chOff", _NS), xfrm.find("a:chExt", _NS)
        if off is None or ext is None or ch_off is None or ch_ext is None:
            return self
        cw, ch = int(ch_ext.get("cx", "0")), int(ch_ext.get("cy", "0"))
        sx = int(ext.get("cx", "0")) / cw if cw else 1
        sy = int(ext.get("cy", "0")) / ch if ch else 1
        x, y = int(off.get("x", "0")), int(off.get("y", "0"))
        return _Transform(
            sx,
            sy,
            x - int(ch_off.get("x", "0")) * sx,
            y - int(ch_off.get("y", "0")) * sy,
            rotation=int(xfrm.get("rot", "0")) / 60000,
            center=(x + int(ext.get("cx", "0")) / 2, y + int(ext.get("cy", "0")) / 2),
            outer=self,
        )


def _style_color(shape_el: _Element, ref: str, theme: _Theme) -> str | None:
    """The color a shape's p:style gives its fill, line or font."""
    ref_el = shape_el.find(f"p:style/a:{ref}", _NS)
    if ref_el is None or ref_el.get("idx") == "0" or not len(ref_el):
        return None
    return theme.color(ref_el[0])


def _shape_fill(
    sp_pr: _Element | None, shape_el: _Element, theme: _Theme
) -> str | None:
    if sp_pr is not None:
        if sp_pr.find("a:noFill", _NS) is not None:
            return None
        color = theme.solid_fill(sp_pr)
        if color is not None:
            return color
        if sp_pr.find("a:grpFill", _NS) is not None:
            return None
    return _style_color(shape_el, "fillRef", theme)


def _shape_line(
    sp_pr: _Element | None, shape_el: _Element, theme: _Theme
) -> tuple[str | None, int]:
    ln = sp_pr.find("a:ln", _NS) if sp_pr is not None else None
    width = int(ln.get("w", "9525")) if ln is not None and ln.get("w") else 9525
    if ln is not None:
        if ln.find("a:noFill", _NS) is not None:
            return None, 0
        color = theme.solid_fill(ln)
        if color is not None:
            return color, width
    return _style_color(shape_el, "lnRef", theme), width


def _picture_media(shape: BaseShape) -> str | None:
    blip = shape._element.find(".//a:blip", _NS)
    if blip is None:
        return None
    r_id = blip.get(qn("r:embed"))
    if not r_id:
        return None
    try:
        partname = str(shape.part.related_part(r_id).partname)
    except KeyError:
        return None
    if not partname.startswith("/ppt/media/"):
        return None
    name = posixpath.basename(partname)
    return name if deck_picture_type(name) is not None else None


_CHART_KINDS: dict[str, ChartKind] = {
    "COLUMN": "column",
    "BAR": "bar",
    "LINE": "line",
    "PIE": "pie",
    "DOUGHNUT": "doughnut",
    "AREA": "area",
}


def _chart_type_name(chart: Chart) -> str:
    # python-pptx prints an enum value as "COLUMN_CLUSTERED (51)"
    return str(chart.chart_type).split(" ", 1)[0] if chart.chart_type else ""


def _cached_points(source: _Element | None) -> list[str | None]:
    """The first points that a chart stores; None for a point with no value.
    python-pptx makes as many points as the file declares, which can be any
    number."""
    if source is None:
        return []
    count_el = source.find(f".//{qn('c:ptCount')}")
    count = int(count_el.get("val", "0")) if count_el is not None else 0
    points: list[str | None] = [None] * max(0, min(count, MAX_CHART_POINTS))
    # The first level of the categories holds their own labels.
    level = source.find(f".//{qn('c:lvl')}")
    stored = (source if level is None else level).iterfind(f".//{qn('c:pt')}")
    for point in islice(stored, MAX_CHART_POINTS):
        index = int(point.get("idx", "-1"))
        value = point.find(qn("c:v"))
        if 0 <= index < len(points) and value is not None:
            points[index] = value.text
    return points


def _series_values(series_el: _Element) -> list[float | None]:
    source = series_el.find(qn("c:val"))
    if source is None:
        source = series_el.find(qn("c:yVal"))
    return [_chart_value(value) for value in _cached_points(source)]


def _chart_value(text: str | None) -> float | None:
    """A chart point's number; None, a gap, for a blank or an Excel error
    such as `#N/A`."""
    try:
        value = float(text) if text else None
    except ValueError:
        return None
    return value if value is not None and math.isfinite(value) else None


def _chart(chart: Chart, theme: _Theme, box: _Box) -> ChartElement:
    type_name = _chart_type_name(chart).removeprefix("THREE_D_")
    kind: ChartKind = next(
        (
            value
            for prefix, value in _CHART_KINDS.items()
            if type_name.startswith(prefix)
        ),
        "other",
    )
    plot = chart.plots[0] if len(chart.plots) else None
    first_series = next(iter(plot.series), None) if plot is not None else None
    categories = (
        [
            label or ""
            for label in _cached_points(first_series._element.find(qn("c:cat")))
        ]
        if first_series is not None
        else []
    )
    series: list[ChartSeries] = []
    for each_plot in chart.plots:
        series.extend(
            ChartSeries(
                name=s.name or "",
                values=_series_values(s._element),
                color=theme.solid_fill(s._element.find(qn("c:spPr"))),
            )
            for s in islice(each_plot.series, MAX_CHART_SERIES - len(series))
        )
    title: str | None = None
    if chart.has_title and chart.chart_title.has_text_frame:
        title = chart.chart_title.text_frame.text or None
    return ChartElement(
        **box.model_dump(),
        chart_type=kind,
        stacked="STACKED" in type_name,
        title=title,
        categories=categories,
        series=series,
        data_labels=bool(plot is not None and plot.has_data_labels),
        legend=chart.has_legend,
    )


class _DeckFull(Exception):
    """The next element would go over the deck's budget."""


class _DeckBudget:
    """The JSON characters that the elements of a deck can still take."""

    def __init__(self) -> None:
        self.left = MAX_DECK_JSON_CHARS
        self._element_left = self.left

    def start_element(self) -> None:
        self._element_left = self.left

    def spend_in_element(self, chars: int) -> None:
        """Counts a part of an element while it is built, so that one element
        cannot fill the memory before `add` gets it."""
        self._element_left -= chars
        if self._element_left < 0:
            raise _DeckFull

    def add(self, chars: int) -> None:
        if chars > self.left:
            raise _DeckFull
        self.left -= chars


class _Walker:
    def __init__(
        self,
        theme: _Theme,
        layout: SlideLayout | None,
        master: SlideMaster,
        budget: _DeckBudget,
    ) -> None:
        self.budget = budget
        self.theme = theme
        self.master = master
        self.placeholders = [
            _Placeholders(owner._element, is_master=owner is master)
            for owner in (layout, master)
            if owner is not None
        ]
        self.elements: list[SlideElement] = []

    def full(self) -> bool:
        return len(self.elements) >= MAX_SHAPES_PER_SLIDE or self.budget.left <= 0

    def _add(self, element: SlideElement) -> None:
        self.budget.add(len(element.model_dump_json()))
        self.elements.append(element)

    def walk(self, shapes: Any, transform: _Transform, skip_placeholders: bool) -> None:
        for shape in shapes:
            if self.full():
                return
            self.budget.start_element()
            try:
                self._shape(shape, transform, skip_placeholders)
            except _DeckFull:
                self.budget.left = 0
                return
            except (
                ValueError,
                LookupError,
                AttributeError,
                TypeError,
                # A chart type that python-pptx does not read.
                NotImplementedError,
            ):
                # One odd shape does not lose the slide.
                continue

    def _box(
        self, shape: BaseShape, transform: _Transform
    ) -> tuple[int, int, int, int]:
        x, y = shape.left or 0, shape.top or 0
        w, h = shape.width or 0, shape.height or 0
        return transform.box(int(x), int(y), int(w), int(h))

    def _shape(
        self, shape: BaseShape, transform: _Transform, skip_placeholders: bool
    ) -> None:
        el = shape._element
        tag = el.tag.split("}")[-1]
        if isinstance(shape, GroupShape):
            self.walk(shape.shapes, transform.inner(el), skip_placeholders)
            return
        if skip_placeholders and _placeholder_type(el) is not None:
            return
        x, y, w, h = self._box(shape, transform)
        rotation = (float(shape.rotation or 0) + transform.rotation) % 360
        sp_pr = el.find("p:spPr", _NS)
        if tag == "cxnSp":
            color, width = _shape_line(sp_pr, el, self.theme)
            xfrm = sp_pr.find("a:xfrm", _NS) if sp_pr is not None else None
            self._add(
                LineElement(
                    x=x,
                    y=y,
                    w=w,
                    h=h,
                    rotation=rotation,
                    flip_h=xfrm is not None and xfrm.get("flipH") == "1",
                    flip_v=xfrm is not None and xfrm.get("flipV") == "1",
                    color=color,
                    width_emu=width or 12700,
                )
            )
            return
        if tag == "pic":
            media = _picture_media(shape)
            if media:
                self._add(
                    PictureElement(x=x, y=y, w=w, h=h, rotation=rotation, media=media)
                )
            return
        if isinstance(shape, GraphicFrame):
            if shape.has_chart:
                self._add(_chart(shape.chart, self.theme, _Box(x=x, y=y, w=w, h=h)))
            elif shape.has_table:
                self._add(self._table(shape, x, y, w, h, transform))
            return
        if tag != "sp":
            return
        styles, sources = _shape_styles(el, self.placeholders, self.master)
        font_color = _style_color(el, "fontRef", self.theme) or self.theme.mapped("tx1")
        text = _text_frame(
            el.find("p:txBody", _NS),
            styles,
            self.theme,
            font_color,
            sources,
            self.budget.spend_in_element,
        )
        fill = _shape_fill(sp_pr, el, self.theme)
        line, line_width = _shape_line(sp_pr, el, self.theme)
        if text is None and fill is None and line is None:
            return
        prst = el.find("p:spPr/a:prstGeom", _NS)
        prst_name = prst.get("prst", "rect") if prst is not None else "rect"
        if el.find("p:spPr/a:custGeom", _NS) is not None:
            prst_name = "other"
        geometry = _GEOMETRY.get(prst_name, "other")
        if geometry == "other" and fill is None and line is None:
            geometry = "rect"
        self._add(
            ShapeElement(
                x=x,
                y=y,
                w=w,
                h=h,
                rotation=rotation,
                geometry=geometry,
                fill=fill,
                line=line,
                line_width_emu=line_width if line else 0,
                text=text,
            )
        )

    def _table(
        self,
        shape: GraphicFrame,
        x: int,
        y: int,
        w: int,
        h: int,
        transform: _Transform,
    ) -> TableElement:
        tbl = shape.table._tbl
        # `table.rows[i]` finds each row again, so a loop over it is quadratic.
        shown_rows = tbl.tr_lst[:MAX_TABLE_ROWS]
        styles = _TextStyles([])
        rows: list[list[TableCell]] = []
        for row in shown_rows:
            cells: list[TableCell] = []
            for tc in row.tc_lst[:MAX_TABLE_COLUMNS]:
                text = _text_frame(
                    tc.find(qn("a:txBody")),
                    styles,
                    self.theme,
                    self.theme.mapped("tx1"),
                    [],
                    self.budget.spend_in_element,
                ) or SlideText(paragraphs=[])
                tc_pr = tc.find(qn("a:tcPr"))
                cells.append(
                    TableCell(
                        text=text,
                        fill=self.theme.solid_fill(tc_pr),
                        row_span=int(tc.get("rowSpan", "1")),
                        col_span=int(tc.get("gridSpan", "1")),
                        spanned=tc.get("hMerge") == "1" or tc.get("vMerge") == "1",
                    )
                )
            rows.append(cells)
        return TableElement(
            x=x,
            y=y,
            w=w,
            h=h,
            col_widths=[
                round(int(column.w) * transform.sx)
                for column in tbl.tblGrid.gridCol_lst[:MAX_TABLE_COLUMNS]
            ],
            row_heights=[round(int(row.h) * transform.sy) for row in shown_rows],
            rows=rows,
        )


def _background(
    slide: Slide, layout: SlideLayout | None, master: SlideMaster, theme: _Theme
) -> str | None:
    for owner in (slide, layout, master):
        if owner is None:
            continue
        bg = owner._element.find("p:cSld/p:bg", _NS)
        if bg is None:
            continue
        bg_pr = bg.find("p:bgPr", _NS)
        if bg_pr is not None:
            return theme.solid_fill(bg_pr)
        bg_ref = bg.find("p:bgRef", _NS)
        if bg_ref is not None and len(bg_ref):
            return theme.color(bg_ref[0])
    return theme.mapped("bg1")


def _is_false(flag: str | None) -> bool:
    """Whether an XML boolean, which has two spellings, is there and false."""
    return flag in ("0", "false")


def _shows_master_shapes(owner: Slide | SlideLayout) -> bool:
    return not _is_false(owner._element.get("showMasterSp"))


def parse_pptx_deck(file: IO[Any]) -> PptxDeck:
    """The deck in `file`. Raises PptxParseError for a file that is not a
    readable .pptx, and ZipSizeLimitError for one that unpacks too large."""
    assert_zip_container_within_limits(
        file, max_total_bytes=MAX_DECK_DECOMPRESSED_BYTES
    )
    try:
        return _parse_deck(file)
    except (
        PackageNotFoundError,
        *_ZIP_READ_ERRORS,
        # lxml's error for a part that is not XML.
        SyntaxError,
        # A part that is missing or has a different root element.
        LookupError,
        AttributeError,
        TypeError,
        ValueError,
    ) as e:
        raise PptxParseError(str(e)) from e


def _parse_deck(file: IO[Any]) -> PptxDeck:
    presentation = Presentation(file)
    width = int(presentation.slide_width or 12192000)
    height = int(presentation.slide_height or 6858000)
    themes: dict[int, _Theme] = {}
    slides: list[DeckSlide] = []
    accents: list[str] = []
    budget = _DeckBudget()
    for number, slide in enumerate(presentation.slides, start=1):
        if len(slides) >= MAX_SLIDES:
            break
        if _is_false(slide._element.get("show")):
            continue
        layout = slide.slide_layout
        master = layout.slide_master
        theme = themes.get(id(master))
        if theme is None:
            theme = themes[id(master)] = _Theme(master)
        if not accents:
            accents = theme.accents()
        walker = _Walker(theme, layout, master, budget)
        if _shows_master_shapes(slide):
            if _shows_master_shapes(layout):
                walker.walk(master.shapes, _Transform(), skip_placeholders=True)
            walker.walk(layout.shapes, _Transform(), skip_placeholders=True)
        walker.walk(slide.shapes, _Transform(), skip_placeholders=False)
        slides.append(
            DeckSlide(
                number=number,
                background=_background(slide, layout, master, theme),
                elements=walker.elements,
            )
        )
    return PptxDeck(width_emu=width, height_emu=height, accents=accents, slides=slides)


def deck_picture_type(name: str) -> str | None:
    """The content type of the deck picture `name`, or None for a name that
    is not a web image of a deck."""
    if not _MEDIA_NAME.match(name):
        return None
    content_type = guess_mime_type(name)
    return content_type if content_type in DECK_PICTURE_MIME_TYPES else None


def read_pptx_media(file: IO[Any], name: str) -> tuple[bytes, str] | None:
    """An image of the deck in `file` and its content type, or None when
    the deck has no such image or it is not a web image."""
    content_type = deck_picture_type(name)
    if content_type is None:
        return None
    try:
        with zipfile.ZipFile(file) as archive:
            try:
                info = archive.getinfo(f"ppt/media/{name}")
            except KeyError:
                return None
            return read_zip_member(
                archive, info, max_bytes=MAX_MEDIA_BYTES
            ), content_type
    except (*_ZIP_READ_ERRORS, ZipSizeLimitError):
        return None
