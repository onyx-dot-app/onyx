"""The origins that the sandbox browser uses without asking."""

from urllib.parse import urlsplit

MAX_BROWSER_ALLOWED_SITES = 200


def browser_site_origins(sites: list[str]) -> list[str]:
    """The sites as sorted origins (scheme://host[:port]), without repeats.
    Raises ValueError for a site that is not an http or https origin."""
    origins: set[str] = set()
    for site in sites:
        parts = urlsplit(site.strip())
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError(f"Not a site: {site!r}")
        if parts.path not in ("", "/") or parts.query or parts.fragment:
            raise ValueError(f"A site has no path: {site!r}")
        origins.add(f"{parts.scheme}://{parts.netloc.lower()}")
    if len(origins) > MAX_BROWSER_ALLOWED_SITES:
        raise ValueError(f"At most {MAX_BROWSER_ALLOWED_SITES} sites")
    return sorted(origins)
