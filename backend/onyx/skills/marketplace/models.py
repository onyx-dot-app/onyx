from enum import Enum
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, JsonValue, field_validator

from onyx.skills.models import PluginBundle, PluginFileEntry, PluginUnusedPart
from onyx.utils.github import GITHUB_REPOSITORY_COMPONENT_PATTERN


class GitHubMarketplaceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    owner: str
    repo: str
    folder: str | None = None
    ref: str | None = None

    @field_validator("owner", "repo")
    @classmethod
    def _validate_component(cls, value: str) -> str:
        if value in {".", ".."} or not GITHUB_REPOSITORY_COMPONENT_PATTERN.fullmatch(
            value
        ):
            raise ValueError("Use a valid GitHub owner and repository name.")
        # GitHub names ignore case, so one form lets the unique indexes match.
        return value.lower()

    @field_validator("folder")
    @classmethod
    def _validate_folder(cls, value: str | None) -> str | None:
        folder = (value or "").strip().strip("/")
        if not folder:
            return None
        if "\\" in folder or any(part in {"", ".", ".."} for part in folder.split("/")):
            raise ValueError(
                "Use a folder path in the repository, with no '.' or '..'."
            )
        return folder

    @field_validator("ref")
    @classmethod
    def _validate_ref(cls, value: str | None) -> str | None:
        ref = (value or "").strip()
        if not ref:
            return None
        if (
            ref == "@"
            or ".." in ref
            or "@{" in ref
            or ref.endswith(".")
            or any(
                ord(char) < 33 or ord(char) == 127 or char in "~^:?*[\\" for char in ref
            )
            or any(
                not part or part.startswith(".") or part.endswith(".lock")
                for part in ref.split("/")
            )
        ):
            raise ValueError("Use a branch, tag or full commit SHA.")
        return ref

    @property
    def repository(self) -> str:
        return f"{self.owner}/{self.repo}"


class GitHubRepoSource(BaseModel):
    model_config = ConfigDict(frozen=True)

    owner: str
    repo: str
    ref: str | None = None
    sha: str | None = None
    path: str | None = None


class ReadyPlugin(BaseModel):
    """A built plugin, with its bundle bytes."""

    model_config = ConfigDict(frozen=True)

    status: Literal["ok"] = "ok"
    entry_key: str
    path: str
    bundle: PluginBundle
    file_manifest: list[PluginFileEntry]
    skill_paths: list[str]


class ReadyEntry(BaseModel):
    """A ready plugin after the sync stored or compared it, without bytes."""

    model_config = ConfigDict(frozen=True)

    status: Literal["ok"] = "ok"
    entry_key: str
    path: str
    file_manifest: list[PluginFileEntry]
    skill_paths: list[str]


class MarketplaceReasonCode(str, Enum):
    """A reason the web translates. ``reason`` keeps the English text."""

    SKILLS_AND_MCP_ONLY = "skills_and_mcp_only"
    SYNC_LIMIT = "sync_limit"


class BlockedPlugin(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: Literal["blocked"] = "blocked"
    entry_key: str
    path: str | None
    reason: str
    reason_code: MarketplaceReasonCode | None = None
    # GitHub could not answer now, so a later sync can read the entry.
    retry: bool = False


class UnsupportedPlugin(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: Literal["not_supported"] = "not_supported"
    entry_key: str
    reason: str
    reason_code: MarketplaceReasonCode | None = None
    unused_parts: list[PluginUnusedPart] = []


class LocalPlugin(BaseModel):
    """An entry in the marketplace repository, built when the caller reads it."""

    model_config = ConfigDict(frozen=True)

    status: Literal["local"] = "local"
    entry_key: str
    root: str
    entry: dict[str, JsonValue]
    listed_skills_only: bool


class RemotePlugin(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: Literal["remote"] = "remote"
    entry_key: str
    source: GitHubRepoSource
    entry: dict[str, JsonValue]


MarketplaceEntry = LocalPlugin | BlockedPlugin | UnsupportedPlugin | RemotePlugin


class CompleteMarketplace(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: Literal["complete"] = "complete"
    name: str
    entries: tuple[MarketplaceEntry, ...]


class FailedMarketplace(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: Literal["failed"] = "failed"
    reason: str


class MarketplaceEntryStatus(str, Enum):
    OK = "ok"
    BLOCKED = "blocked"
    NOT_SUPPORTED = "not_supported"
    # A preview does not read other repositories; the sync checks them.
    CHECKED_DURING_SYNC = "checked_during_sync"


class MarketplaceEntryResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: str
    path: str | None
    status: MarketplaceEntryStatus
    reason: str | None = None
    reason_code: MarketplaceReasonCode | None = None
    unused_parts: list[PluginUnusedPart] = []
    # Stored, so a run that keeps this result unread still knows it.
    retry: bool = False

    @classmethod
    def from_stored(cls, item: dict[str, object]) -> Self:
        """Use the saved reason text when its translation code has been retired."""
        code = item.get("reason_code")
        if isinstance(code, str) and code not in MarketplaceReasonCode:
            item = {**item, "reason_code": None}
        return cls.model_validate(item)


class MarketplaceSyncStatus(str, Enum):
    APPLIED = "applied"
    FAILED = "failed"


class CurrentSyncedPlugin(BaseModel):
    model_config = ConfigDict(frozen=True)

    plugin_id: UUID
    name: str
    file_manifest: list[PluginFileEntry] | None
    skill_paths: list[str]


class SyncPlan(BaseModel):
    model_config = ConfigDict(frozen=True)

    create: list[str]
    add_version: dict[str, UUID]
    delete_plugin_ids: list[UUID]
    results: list[MarketplaceEntryResult]


class MarketplaceSyncResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: MarketplaceSyncStatus
    created: list[UUID] = []
    versioned: list[UUID] = []
    deleted: list[UUID] = []
    blocked: list[str] = []
    cleanup_file_ids: list[str] = []
    # The sync deferred entries after it built or fetched at least one.
    more_to_store: bool = False
    # GitHub could not answer now for at least one entry.
    retry: bool = False


class ReadBudget(BaseModel):
    """What one read of a marketplace may spend. A ready bundle that Onyx does
    not hold yet costs its unpacked bytes plus a ZIP file record for each
    file, so many empty files also use up the budget."""

    model_config = ConfigDict(frozen=True)

    max_bytes: int
    # No fetch batch or local entry starts after this.
    seconds: float
    # A fetch batch that started in time stops building after this; its
    # other entries are deferred. None builds the batch in full.
    build_seconds: float | None = None
