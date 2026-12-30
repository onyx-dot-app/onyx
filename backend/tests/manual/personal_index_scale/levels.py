"""The scale levels of the personal index harness and the mock Drive corpus
of each level."""

from typing import Any

from pydantic import BaseModel

TEXT_MIME = "text/plain"
DOC_MIME = "application/vnd.google-apps.document"


class Level(BaseModel):
    name: str
    users: int
    templates: int
    purpose: str


LEVELS: dict[str, Level] = {
    level.name: level
    for level in (
        Level(name="L1", users=10, templates=2, purpose="Smoke; harness check"),
        Level(name="L2", users=100, templates=3, purpose="First knee"),
        Level(name="L3", users=1_000, templates=1, purpose="Beat and docfetching"),
        Level(name="L4", users=1_000, templates=3, purpose="Templates per user"),
        Level(name="L5", users=5_000, templates=2, purpose="Stress"),
    )
}

# Template i gets config i modulo the list: each template lists a different
# part of the account, as an admin who splits My Drive and shared files.
TEMPLATE_CONFIGS: list[dict[str, Any]] = [
    {
        "include_my_drives": True,
        "include_files_shared_with_me": True,
        "include_shared_drives": False,
    },
    {
        "include_my_drives": True,
        "include_files_shared_with_me": False,
        "include_shared_drives": False,
    },
    {
        "include_my_drives": False,
        "include_files_shared_with_me": True,
        "include_shared_drives": False,
    },
]


def corpus_for(level: Level, files_per_user: int, seed: int) -> dict[str, Any]:
    """Own files per account, with 30 % of them shared to other accounts, a
    group or the whole domain (the mock picks the target of each share).
    Text files and Google Docs need no extraction service."""
    return {
        "seed": seed,
        # One more account than users: the mock's admin account is not a
        # user of the harness.
        "num_users": level.users + 1,
        "num_groups": 0,
        "num_shared_drives": 0,
        "files_per_user": files_per_user,
        "folders_per_container": 4,
        "share_fraction": 0.3,
        "shortcut_fraction": 0,
        "mime_weights": {TEXT_MIME: 1.0, DOC_MIME: 1.0},
        "avg_content_bytes": 2_000,
    }


def latency_for(ms: float) -> dict[str, Any]:
    """Mock latency for the re-check: the permission and metadata reads take
    ``ms`` on average. Jitter 0.5 gives a spread of 0.5x to 1.5x."""
    return {
        "enabled": True,
        "token_ms": min(ms, 80),
        "metadata_ms": ms,
        "list_ms": ms,
        "content_ms": ms,
        "docs_api_ms": ms,
        "jitter": 0.5,
    }
