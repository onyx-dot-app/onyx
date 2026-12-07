from enum import Enum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

from onyx.configs.app_configs import INDEX_BATCH_SIZE
from onyx.connectors.connector_config import ConnectorConfig
from onyx.connectors.field_policy import FieldClass, FieldPolicy, ScopeOpaque
from onyx.server.playground import (
    PlaygroundRestrictedFeature,
    is_restricted_in_playground,
)
from shared_configs.configs import IS_PLAYGROUND, PLAYGROUND_SITEMAP_PAGES_PER_CONNECTOR

_OPAQUE_SCOPE = FieldPolicy(FieldClass.SCOPE, scope=ScopeOpaque())
_BEHAVIOR = FieldPolicy(FieldClass.BEHAVIOR)


class WEB_CONNECTOR_VALID_SETTINGS(str, Enum):
    # Given a base site, index everything under that path
    RECURSIVE = "recursive"
    # Given a URL, index only the given page
    SINGLE = "single"
    # Given a sitemap.xml URL, parse all the pages in it
    SITEMAP = "sitemap"
    # Removed: read URLs from a server-side file. Kept so stored configs still
    # parse; selecting it raises UPLOAD_MODE_REMOVED_MESSAGE.
    UPLOAD = "upload"


UPLOAD_MODE_REMOVED_MESSAGE = (
    "The web connector 'upload' mode is no longer supported. "
    "Use the File connector or a sitemap URL instead."
)

RECURSIVE_MODE_PLAYGROUND_MESSAGE = (
    "This is a playground limit. A recursive crawl is not available here: "
    "index one page or a sitemap. Your own Onyx has it."
)


# Pages a sitemap may list. None: no limit.
SITEMAP_PAGE_LIMIT: int | None = (
    PLAYGROUND_SITEMAP_PAGES_PER_CONNECTOR if IS_PLAYGROUND else None
)


def sitemap_too_large_message(pages: int, limit: int) -> str:
    return (
        f"This is a playground limit. The sitemap lists {pages} pages, and "
        f"the playground indexes a sitemap of up to {limit} pages. Use a "
        "smaller sitemap or a single page, or talk to sales to raise it."
    )


def is_recursive_crawl_refused(web_connector_type: str) -> bool:
    """A recursive crawl is not available on the playground."""
    return web_connector_type == WEB_CONNECTOR_VALID_SETTINGS.RECURSIVE.value and (
        is_restricted_in_playground(PlaygroundRestrictedFeature.RECURSIVE_CRAWL)
    )


class UrlRewriteRule(BaseModel):
    """A single URL prefix rewrite: any fetched URL starting with ``source``
    has that prefix replaced by ``target`` before the document is stored."""

    source: str
    target: str


class WebConnectorConfig(ConnectorConfig):
    model_config = ConfigDict(extra="allow")

    # Document ids are the page URLs. A new base URL (e.g. http to https or a
    # new host) usually gives new ids for the same pages: re-index and prune.
    base_url: Annotated[str, FieldPolicy(FieldClass.IDENTITY)]
    # The default is validated too, so a config without the key is refused
    # where the recursive mode is not available.
    web_connector_type: Annotated[
        WEB_CONNECTOR_VALID_SETTINGS, _OPAQUE_SCOPE, Field(validate_default=True)
    ] = WEB_CONNECTOR_VALID_SETTINGS.RECURSIVE
    mintlify_cleanup: Annotated[bool, _BEHAVIOR] = True
    batch_size: Annotated[int, FieldPolicy(FieldClass.COSMETIC)] = INDEX_BATCH_SIZE
    # Changes the page text. It can also find more links to crawl, but a
    # re-index of the pages already found is the main effect.
    scroll_before_scraping: Annotated[bool, _BEHAVIOR] = False
    # Rewritten URLs are the document ids.
    url_rewrites: Annotated[
        list[UrlRewriteRule] | None, FieldPolicy(FieldClass.IDENTITY)
    ] = None

    @field_validator("web_connector_type")
    @classmethod
    def _reject_unavailable_modes(
        cls, value: WEB_CONNECTOR_VALID_SETTINGS
    ) -> WEB_CONNECTOR_VALID_SETTINGS:
        if value == WEB_CONNECTOR_VALID_SETTINGS.UPLOAD:
            raise ValueError(UPLOAD_MODE_REMOVED_MESSAGE)
        if is_recursive_crawl_refused(value):
            raise ValueError(RECURSIVE_MODE_PLAYGROUND_MESSAGE)
        return value
