"""
Utility to validate and block disposable/temporary email addresses.

This module fetches a list of known disposable email domains from a remote source
and caches them for performance. It's used during user registration to prevent
abuse from temporary email services.
"""

import json

from onyx.auth.domain_blocklist import RemoteDomainBlocklist, normalize_domains
from onyx.configs.app_configs import DISPOSABLE_EMAIL_DOMAINS_URL

FALLBACK_DISPOSABLE_DOMAINS = frozenset(
    {
        "trashlify.com",
        "10minutemail.com",
        "guerrillamail.com",
        "mailinator.com",
        "tempmail.com",
        "chat-tempmail.com",
        "throwaway.email",
        "yopmail.com",
        "temp-mail.org",
        "getnada.com",
        "maildrop.cc",
    }
)


def _parse_json_list(body: bytes) -> set[str]:
    """The list is a JSON array of domains."""
    domains_list = json.loads(body)
    if not isinstance(domains_list, list):
        raise ValueError(f"Expected a JSON list of domains, got {type(domains_list)}")
    if not all(isinstance(domain, str) for domain in domains_list):
        raise ValueError("Expected only strings in the JSON list of domains")
    return normalize_domains(domains_list)


def disposable_domain_blocklist() -> RemoteDomainBlocklist:
    """A new, empty cache of the disposable-domain list."""
    return RemoteDomainBlocklist(
        name="disposable email",
        url=DISPOSABLE_EMAIL_DOMAINS_URL,
        fallback_domains=FALLBACK_DISPOSABLE_DOMAINS,
        parse=_parse_json_list,
    )


_blocklist = disposable_domain_blocklist()


def is_disposable_email(email: str) -> bool:
    """
    Check if an email address uses a disposable/temporary domain.

    Args:
        email: The email address to check

    Returns:
        True if the email uses a disposable domain, False otherwise
    """
    return _blocklist.contains_email_domain(email)


def refresh_disposable_domains() -> None:
    """
    Force a refresh of the disposable domains list.

    This can be called manually if you want to update the list
    without waiting for the cache to expire. Unlike normal cache
    expiry, this blocks until the refresh completes.
    """
    _blocklist.refresh_now()
