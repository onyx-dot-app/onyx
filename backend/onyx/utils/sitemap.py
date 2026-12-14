import re
import xml.etree.ElementTree as ET
from typing import Set
from urllib.parse import urljoin

from pydantic import BaseModel, ConfigDict, Field

from onyx.utils.logger import setup_logger
from onyx.utils.url import ssrf_safe_get

logger = setup_logger()

MAX_SITEMAP_INDEX_DEPTH = 3
MAX_SITEMAPS_FETCHED = 50


class _SitemapCrawl(BaseModel):
    model_config = ConfigDict(strict=True)

    visited: set[str] = Field(default_factory=set)
    shallowest_depth: dict[str, int] = Field(default_factory=dict)
    cached_child_sitemaps: dict[str, list[str]] = Field(default_factory=dict)
    skipped_sitemaps: set[str] = Field(default_factory=set)

    @property
    def skipped(self) -> int:
        return len(self.skipped_sitemaps)


def _get_sitemap_locations_from_robots(
    base_url: str, allow_private_network: bool = False, allow_loopback: bool = False
) -> Set[str]:
    """Extract sitemap URLs from robots.txt"""
    sitemap_urls: set[str] = set()
    try:
        robots_url = urljoin(base_url, "/robots.txt")
        resp = ssrf_safe_get(
            robots_url,
            timeout=10,
            allow_private_network=allow_private_network,
            block_loopback_and_link_local=not allow_loopback,
            block_link_local_only=True,
        )
        if resp.status_code == 200:
            for line in resp.text.splitlines():
                if line.lower().startswith("sitemap:"):
                    sitemap_url = line.split(":", 1)[1].strip()
                    sitemap_urls.add(sitemap_url)
    except Exception as e:
        logger.warning("Error fetching robots.txt: %s", e)
    return sitemap_urls


def _extract_urls_from_sitemap(
    sitemap_url: str,
    crawl: _SitemapCrawl,
    allow_private_network: bool = False,
    depth: int = 0,
    allow_loopback: bool = False,
) -> Set[str]:
    """Extract URLs from a sitemap XML file."""
    urls: set[str] = set()
    if sitemap_url in crawl.visited:
        prev_depth = crawl.shallowest_depth.get(sitemap_url, 0)
        if depth >= prev_depth or sitemap_url not in crawl.cached_child_sitemaps:
            return urls
        crawl.shallowest_depth[sitemap_url] = depth
        for child_url in crawl.cached_child_sitemaps[sitemap_url]:
            urls.update(
                _extract_urls_from_sitemap(
                    child_url,
                    crawl,
                    allow_private_network,
                    depth + 1,
                    allow_loopback,
                )
            )
        return urls
    if depth > MAX_SITEMAP_INDEX_DEPTH or len(crawl.visited) >= MAX_SITEMAPS_FETCHED:
        crawl.skipped_sitemaps.add(sitemap_url)
        return urls
    crawl.visited.add(sitemap_url)
    crawl.shallowest_depth[sitemap_url] = depth
    crawl.skipped_sitemaps.discard(sitemap_url)

    try:
        resp = ssrf_safe_get(
            sitemap_url,
            timeout=10,
            allow_private_network=allow_private_network,
            block_loopback_and_link_local=not allow_loopback,
            block_link_local_only=True,
        )
        if resp.status_code != 200:
            return urls

        # TODO(security): switch to defusedxml.ElementTree. Modern xml.etree
        # disables DTD/external-entity processing by default, but element-
        # expansion (billion-laughs) DoS is still possible on attacker-
        # controlled sitemap content.
        root = ET.fromstring(resp.content)  # noqa: S314

        namespace = re.match(r"\{.*\}", root.tag)
        ns = namespace.group(0) if namespace else ""

        effective_url = (
            resp.url if isinstance(resp.url, str) and resp.url else sitemap_url
        )
        if root.tag == f"{ns}sitemapindex":
            child_sitemaps = [
                urljoin(effective_url, loc_text)
                for sitemap in root.findall(f".//{ns}loc")
                if (loc_text := sitemap.text.strip() if sitemap.text else "")
            ]
            crawl.cached_child_sitemaps[sitemap_url] = child_sitemaps
            for child_url in child_sitemaps:
                sub_urls = _extract_urls_from_sitemap(
                    child_url,
                    crawl,
                    allow_private_network,
                    depth + 1,
                    allow_loopback,
                )
                urls.update(sub_urls)
        else:
            for url in root.findall(f".//{ns}loc"):
                loc_text = url.text.strip() if url.text else ""
                if loc_text:
                    urls.add(urljoin(effective_url, loc_text))

    except Exception as e:
        logger.warning("Error processing sitemap %s: %s", sitemap_url, e)

    return urls


def list_pages_for_site(
    site: str, allow_private_network: bool = False, allow_loopback: bool = False
) -> list[str]:
    """Get list of pages from a site's sitemaps"""
    site = site.rstrip("/")
    all_urls = set()
    crawl = _SitemapCrawl()

    sitemap_paths = ["/sitemap.xml", "/sitemap_index.xml"]
    for path in sitemap_paths:
        sitemap_url = urljoin(site, path)
        all_urls.update(
            _extract_urls_from_sitemap(
                sitemap_url,
                crawl,
                allow_private_network,
                allow_loopback=allow_loopback,
            )
        )

    sitemap_locations = _get_sitemap_locations_from_robots(
        site, allow_private_network, allow_loopback
    )
    for sitemap_url in sitemap_locations:
        all_urls.update(
            _extract_urls_from_sitemap(
                sitemap_url,
                crawl,
                allow_private_network,
                allow_loopback=allow_loopback,
            )
        )

    if crawl.skipped:
        logger.warning(
            "Sitemap discovery for %s skipped %d sitemap(s) after reaching its "
            "limits (depth %d, %d fetched); some pages may not be indexed",
            site,
            crawl.skipped,
            MAX_SITEMAP_INDEX_DEPTH,
            MAX_SITEMAPS_FETCHED,
        )
    return list(all_urls)
