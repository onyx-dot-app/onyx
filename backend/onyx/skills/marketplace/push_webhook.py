import hashlib
import hmac
import json
from uuid import UUID

from onyx.configs.app_configs import WEB_DOMAIN

PUSH_ROUTE_PREFIX = "/marketplaces/github-push"
# GitHub caps a webhook payload at 25 MB.
PUSH_MAX_BODY_BYTES = 25 * 1024 * 1024


def push_webhook_url(tenant_id: str, marketplace_id: UUID) -> str:
    return (
        f"{WEB_DOMAIN.rstrip('/')}/api{PUSH_ROUTE_PREFIX}/{tenant_id}/{marketplace_id}"
    )


def push_signature(secret: str, body: bytes) -> str:
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def signature_valid(secret: str, body: bytes, signature: str | None) -> bool:
    # Bytes, because compare_digest raises on a str that is not ASCII.
    return signature is not None and hmac.compare_digest(
        push_signature(secret, body).encode(),
        signature.encode("utf-8", "surrogateescape"),
    )


def push_matches_ref(body: bytes, ref: str) -> bool:
    """Whether a push event moved the branch or tag that the marketplace
    reads. An empty ``ref`` is the repository's default branch."""
    try:
        payload = json.loads(body)
        pushed = payload["ref"]
        tracked = ref or payload["repository"]["default_branch"]
    except (ValueError, KeyError, TypeError):
        return False
    return isinstance(pushed, str) and pushed in {
        f"refs/heads/{tracked}",
        f"refs/tags/{tracked}",
    }
