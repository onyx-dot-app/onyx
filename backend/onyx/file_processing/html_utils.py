import re
from copy import copy
from io import BytesIO
from typing import IO

import bs4
from pydantic import BaseModel, ConfigDict

from onyx.configs.app_configs import (
    HTML_BASED_CONNECTOR_TRANSFORM_LINKS_STRATEGY,
    PARSE_WITH_TRAFILATURA,
    WEB_CONNECTOR_IGNORED_CLASSES,
    WEB_CONNECTOR_IGNORED_ELEMENTS,
)
from onyx.configs.constants import HtmlBasedConnectorTransformLinksStrategy
from onyx.utils.logger import setup_logger

logger = setup_logger()

MINTLIFY_UNWANTED = ["sticky", "hidden"]
_ANCHOR_ELEMENT = "a"
_HREF_ATTRIBUTE = "href"
_PRE_ELEMENT = "pre"
_TABLE_ELEMENT = "table"


class ParsedHTML(BaseModel):
    model_config = ConfigDict(strict=True)

    title: str | None
    cleaned_text: str


def _normalize_whitespace(document: str) -> str:
    document = re.sub(r" +", " ", document)
    document = re.sub(r" +[\n\r]", "\n", document)
    document = re.sub(r"[\n\r]+", "\n", document)
    return document


def _normalize_segments(segments: list[tuple[bool, str]]) -> str:
    normalized = [
        (is_pre, content if is_pre else _normalize_whitespace(content))
        for is_pre, content in segments
    ]

    while normalized and not normalized[0][0]:
        stripped = normalized[0][1].lstrip()
        if stripped:
            normalized[0] = (False, stripped)
            break
        normalized.pop(0)

    while normalized and not normalized[-1][0]:
        stripped = normalized[-1][1].rstrip()
        if stripped:
            normalized[-1] = (False, stripped)
            break
        normalized.pop()

    return "".join(content for _, content in normalized)


def strip_excessive_newlines_and_spaces(document: str) -> str:
    return _normalize_whitespace(document).strip()


def strip_newlines(document: str) -> str:
    # HTML might contain newlines which are just whitespaces to a browser
    return re.sub(r"[\n\r]+", " ", document)


def format_element_text(
    element_text: str, link_href: str | None, preserve_newlines: bool = False
) -> str:
    element_text_formatted = (
        element_text if preserve_newlines else strip_newlines(element_text)
    )

    if (
        not link_href
        or HTML_BASED_CONNECTOR_TRANSFORM_LINKS_STRATEGY
        == HtmlBasedConnectorTransformLinksStrategy.STRIP
    ):
        return element_text_formatted

    return f"[{element_text_formatted}]({link_href})"


def _get_ancestor_link_href(
    element: bs4.element.PageElement, in_table: bool
) -> str | None:
    if in_table:
        return None

    link = element.find_parent(_ANCHOR_ELEMENT)
    if not link:
        return None

    href = link.get(_HREF_ATTRIBUTE)
    return href[0] if isinstance(href, list) else href


def parse_html_with_trafilatura(html_content: str) -> str:
    """Parse HTML content using trafilatura."""
    import trafilatura
    from trafilatura.settings import use_config

    config = use_config()
    config.set("DEFAULT", "include_links", "True")
    config.set("DEFAULT", "include_tables", "True")
    config.set("DEFAULT", "include_images", "True")
    config.set("DEFAULT", "include_formatting", "True")

    extracted_text = trafilatura.extract(html_content, config=config)
    return strip_excessive_newlines_and_spaces(extracted_text) if extracted_text else ""


def format_document_soup(
    document: bs4.BeautifulSoup, table_cell_separator: str = "\t"
) -> str:
    """Format html to a flat text document.

    The following goals:
    - Newlines from within the HTML are removed (as browser would ignore them as well).
    - Repeated newlines/spaces are removed (as browsers would ignore them).
    - Newlines only before and after headlines and paragraphs or when explicit (br or pre tag)
    - Table columns/rows are separated by newline
    - List elements are separated by newline and start with a hyphen
    """
    segments: list[tuple[bool, list[str]]] = []
    list_element_start = False
    last_added_newline = False

    def _append_segment(content: str, is_pre: bool = False) -> None:
        if not content:
            return
        if segments and segments[-1][0] == is_pre:
            segments[-1][1].append(content)
        else:
            segments.append((is_pre, [content]))

    for e in document.descendants:
        if isinstance(e, bs4.element.NavigableString):
            if isinstance(e, (bs4.element.Comment, bs4.element.Doctype)):
                continue
            in_table = e.find_parent(_TABLE_ELEMENT) is not None
            in_pre = e.find_parent(_PRE_ELEMENT) is not None
            preserve_pre = in_pre and not in_table
            element_text = e.text
            if in_table:
                # Tables are represented in natural language with rows separated by newlines
                # Can't have newlines then in the table elements
                element_text = element_text.replace("\n", " ").strip()

            # Some tags are translated to spaces but in the logic underneath this section, we
            # translate them to newlines as a browser should render them such as with br
            # This logic here avoids a space after newline when it shouldn't be there.
            if not preserve_pre and last_added_newline and element_text.startswith(" "):
                element_text = element_text[1:]
                last_added_newline = False

            if element_text:
                content_to_add = format_element_text(
                    element_text,
                    _get_ancestor_link_href(e, in_table),
                    preserve_newlines=preserve_pre,
                )

                # Don't join separate elements without any spacing outside standalone pre blocks
                if (
                    not preserve_pre
                    and segments
                    and not segments[-1][1][-1][-1].isspace()
                    and content_to_add
                    and not content_to_add[0].isspace()
                ):
                    _append_segment(" ")

                _append_segment(content_to_add, is_pre=preserve_pre)

                list_element_start = False
        elif isinstance(e, bs4.element.Tag):
            in_table = e.find_parent(_TABLE_ELEMENT) is not None
            if e.name == "tr" and in_table:
                _append_segment("\n")
            elif e.name in ["td", "th"] and in_table:
                _append_segment(table_cell_separator)
            elif in_table:
                # don't handle other cases while in table
                pass
            elif e.name in ["p", "div", "pre"]:
                if not list_element_start:
                    _append_segment("\n")
            elif e.name in ["h1", "h2", "h3", "h4"]:
                _append_segment("\n")
                list_element_start = False
                last_added_newline = True
            elif e.name == "br":
                _append_segment("\n", is_pre=e.find_parent(_PRE_ELEMENT) is not None)
                list_element_start = False
                last_added_newline = True
            elif e.name == "li":
                _append_segment("\n- ")
                list_element_start = True

    return _normalize_segments([(is_pre, "".join(parts)) for is_pre, parts in segments])


def parse_html_page_basic(text: str | BytesIO | IO[bytes]) -> str:
    soup = bs4.BeautifulSoup(text, "lxml")
    return format_document_soup(soup)


def web_html_cleanup(
    page_content: str | bs4.BeautifulSoup,
    mintlify_cleanup_enabled: bool = True,
    additional_element_types_to_discard: list[str] | None = None,
) -> ParsedHTML:
    if isinstance(page_content, str):
        soup = bs4.BeautifulSoup(page_content, "lxml")
    else:
        soup = page_content

    title_tag = soup.find("title")
    title = None
    if title_tag and title_tag.text:
        title = title_tag.text
        title_tag.extract()

    unwanted_classes = copy(WEB_CONNECTOR_IGNORED_CLASSES)
    if mintlify_cleanup_enabled:
        unwanted_classes.extend(MINTLIFY_UNWANTED)
    for undesired_element in unwanted_classes:
        [
            tag.extract()
            for tag in soup.find_all(
                class_=lambda x, cls=undesired_element: x and cls in x.split()
            )
        ]

    for undesired_tag in WEB_CONNECTOR_IGNORED_ELEMENTS:
        [tag.extract() for tag in soup.find_all(undesired_tag)]

    if additional_element_types_to_discard:
        for undesired_tag in additional_element_types_to_discard:
            [tag.extract() for tag in soup.find_all(undesired_tag)]

    soup_string = str(soup)
    page_text = ""

    if PARSE_WITH_TRAFILATURA:
        try:
            page_text = parse_html_with_trafilatura(soup_string)
            if not page_text:
                raise ValueError("Empty content returned by trafilatura.")
        except Exception as e:
            logger.info("Trafilatura parsing failed: %s. Falling back on bs4.", e)
            page_text = format_document_soup(soup)
    else:
        page_text = format_document_soup(soup)

    # 200B is ZeroWidthSpace which we don't care for
    cleaned_text = page_text.replace("\u200b", "")

    return ParsedHTML(title=title, cleaned_text=cleaned_text)
