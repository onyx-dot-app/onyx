import hashlib
import hmac
import json
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.configs.app_configs import WEB_DOMAIN
from onyx.db.models import Marketplace
from onyx.integrations.github_auth import github_authorization_for
from onyx.skills.marketplace.provider import marketplace_config
from onyx.utils.github import GitHubHookCleanup, GitHubSource, delete_github_hook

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
    reads. An empty ``ref`` or ``HEAD`` is the repository's default branch."""
    try:
        payload = json.loads(body)
        pushed = payload["ref"]
        default_branch = payload["repository"]["default_branch"]
    except (ValueError, KeyError, TypeError):
        return False
    if not isinstance(pushed, str):
        return False
    if ref in ("", "HEAD"):
        return pushed == f"refs/heads/{default_branch}"
    return pushed in {f"refs/heads/{ref}", f"refs/tags/{ref}"}


def push_hook_cleanup(
    marketplace: Marketplace, db_session: Session
) -> GitHubHookCleanup | None:
    """Call before the marketplace delete. None when there is no hook or the
    login has no GitHub connection."""
    if marketplace.webhook_id is None or marketplace.login_user_id is None:
        return None
    authorization = github_authorization_for(marketplace.login_user_id, db_session)
    if authorization is None:
        return None
    config = marketplace_config(marketplace)
    return GitHubHookCleanup(
        source=GitHubSource(owner=config.owner, repo=config.repo),
        hook_id=marketplace.webhook_id,
        authorization=authorization,
    )


def delete_push_hooks(cleanups: list[GitHubHookCleanup]) -> None:
    for cleanup in cleanups:
        delete_github_hook(cleanup.source, cleanup.authorization, cleanup.hook_id)
