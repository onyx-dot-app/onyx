import datetime
import json
import re
from collections.abc import Collection
from enum import Enum
from typing import Annotated, Any, Final, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    computed_field,
    field_validator,
)

from onyx.utils.url import McpUrlProblem

SKILL_NAME_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SKILL_NAME_MAX_LENGTH: Final = 64
SkillName = Annotated[
    str, Field(pattern=SKILL_NAME_PATTERN, max_length=SKILL_NAME_MAX_LENGTH)
]
GITHUB_SKILL_MAX_COUNT: Final[int] = 500
# Frontmatter fields Onyx does not read. A bad value is dropped, not refused.
UNUSED_FRONTMATTER_FIELDS: Final = frozenset(
    {"license", "compatibility", "metadata", "allowed-tools"}
)
_BIDI_CONTROLS: Final[re.Pattern[str]] = re.compile("[\u202a-\u202e\u2066-\u2069]")


def strip_bidi_controls(value: str) -> str:
    """Remove the bidi embedding, override and isolate characters, which can
    make shown text read differently from what it holds."""
    return _BIDI_CONTROLS.sub("", value)


class SkillMetadata(BaseModel):
    """Typed representation of Agent Skills frontmatter."""

    model_config = ConfigDict(
        extra="allow",
        frozen=True,
        populate_by_name=True,
        strict=True,
    )

    name: str
    description: str
    license: str | None = None
    compatibility: str | None = None
    metadata: dict[str, Any] | None = None
    allowed_tools: str | list[str] | None = Field(default=None, alias="allowed-tools")

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        if len(value) > SKILL_NAME_MAX_LENGTH:
            raise ValueError(f"must be at most {SKILL_NAME_MAX_LENGTH} characters")
        if not SKILL_NAME_PATTERN.fullmatch(value):
            raise ValueError(
                "must contain only lowercase letters, numbers, and single hyphens"
            )
        return value

    @field_validator("description")
    @classmethod
    def validate_description(cls, value: str) -> str:
        value = strip_bidi_controls(value)
        # The chat catalog cuts a long description, so any length is allowed.
        if not value.strip():
            raise ValueError("must not be empty")
        if "\x00" in value:
            raise ValueError("must not contain a NUL character")
        if any("\ud800" <= char <= "\udfff" for char in value):
            raise ValueError("must not contain a broken Unicode character")
        return value

    @field_validator("compatibility")
    @classmethod
    def validate_compatibility(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.strip():
            raise ValueError("must not be empty when provided")
        return value


class SkillDocument(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    metadata: SkillMetadata
    instructions_markdown: str
    frontmatter: dict[str, Any]


class AgentDefinition(BaseModel):
    """A kind of chat subagent, from a plugin's ``agents/<name>.md``: the
    frontmatter fields that Onyx honors and the Markdown body as the prompt.
    Other fields of the Claude Code format are ignored."""

    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)

    # The name a spawn call gives (``onyx.skills.naming``).
    address: str
    name: SkillName
    description: str = Field(min_length=1)
    prompt: str = Field(min_length=1)
    # The tools the agent keeps, by Onyx tool name. None: all of the chat's.
    tools: frozenset[str] | None = None
    disallowed_tools: frozenset[str] = Field(
        default=frozenset(), alias="disallowedTools"
    )
    max_turns: int | None = Field(default=None, alias="maxTurns", ge=1)

    @field_validator("tools", "disallowed_tools", mode="before")
    @classmethod
    def _tool_names(cls, value: object) -> object:
        # The format takes a comma-separated string or a list.
        names = value.split(",") if isinstance(value, str) else value
        if not isinstance(names, list):
            return value
        return [
            name.strip() if isinstance(name, str) else name
            for name in names
            if name != ""
        ]

    def offers(self, tool_names: Collection[str]) -> bool:
        """Whether the agent keeps a tool that has any of ``tool_names``, its
        names across the tool families."""
        if not self.disallowed_tools.isdisjoint(tool_names):
            return False
        return self.tools is None or not self.tools.isdisjoint(tool_names)


class SkillBundleFile(BaseModel):
    model_config = ConfigDict(frozen=True)

    path: str
    size: int


class PluginFileEntry(BaseModel):
    """One file of a plugin version's bundle, as stored in file_manifest."""

    model_config = ConfigDict(frozen=True)

    path: str
    size: int
    sha256: str


PluginActivityKind = Literal["version_saved", "review_requested", "approved", "denied"]


class PluginActivityEvent(BaseModel):
    """One event in the history of a plugin, from its version and review
    request rows."""

    model_config = ConfigDict(frozen=True)

    kind: PluginActivityKind
    # The version row, or the review request row of the other kinds.
    id: UUID
    at: datetime.datetime
    version_number: int
    # None for a request or decision whose user is gone, and for a version
    # with no recorded author.
    by_email: str | None
    # The admin's reason for a denial.
    reason: str | None = None


class FileChange(BaseModel):
    path: str
    status: Literal["added", "removed", "modified"]
    # The size in the version, or in the base for a removed file.
    size: int


def _frontmatter_string(frontmatter: dict[str, JsonValue], key: str) -> str:
    value = frontmatter.get(key)
    if not isinstance(value, str):
        raise ValueError(f"frontmatter must hold a string '{key}'")
    return value


class PluginSkillContent(BaseModel):
    """One skill in a plugin version, as written to a plugin_skill row."""

    model_config = ConfigDict(frozen=True)

    # Folder in the bundle; empty for a SKILL.md at the root.
    path: str
    # None only for a version copied from a legacy skill row.
    skill_md: str | None
    frontmatter: dict[str, JsonValue]

    @field_validator("frontmatter")
    @classmethod
    def _holds_name_and_description(
        cls, frontmatter: dict[str, JsonValue]
    ) -> dict[str, JsonValue]:
        _frontmatter_string(frontmatter, "name")
        _frontmatter_string(frontmatter, "description")
        return frontmatter

    @property
    def name(self) -> str:
        return _frontmatter_string(self.frontmatter, "name")

    @property
    def description(self) -> str:
        return _frontmatter_string(self.frontmatter, "description")


class PluginUnusedPart(str, Enum):
    COMMANDS = "commands"
    AGENTS = "agents"
    HOOKS = "hooks"
    LSP_SERVERS = "lsp_servers"
    OUTPUT_STYLES = "output_styles"
    BIN = "bin"
    THEMES = "themes"
    MONITORS = "monitors"


class PluginAuthor(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str | None = None
    email: str | None = None
    url: str | None = None


class PluginManifest(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    version: str | None = None
    description: str | None = None
    author: PluginAuthor | None = None
    homepage: str | None = None
    repository: str | None = None
    license: str | None = None
    keywords: list[str] = Field(default_factory=list)
    unused_parts: list[PluginUnusedPart] = Field(default_factory=list)


MCP_URL_TRANSPORTS: Final = frozenset({"http", "streamable-http", "sse"})


class PluginNeed(BaseModel):
    """A need names a server by URL and never refers to an integration row."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["mcp"] = "mcp"
    name: str
    url: str | None
    transport: str | None
    # Why the plugin's URL was dropped. None when it had no URL.
    url_problem: McpUrlProblem | None = None

    @computed_field
    @property
    def supported(self) -> bool:
        return self.url is not None and self.transport in MCP_URL_TRANSPORTS


# The hook events that Onyx runs. Other events of the Claude Code hook spec
# are parsed and kept as unsupported entries.
SUPPORTED_HOOK_EVENTS: Final = frozenset(
    {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"}
)
# The hook types that Onyx runs: the spec's `command`, run in the sandbox,
# and Onyx's `preset`, which sets tool arguments on the server. Other types
# of the spec (http, prompt, agent, mcp_tool) are kept as unsupported entries.
COMMAND_HOOK: Final = "command"
PRESET_HOOK: Final = "preset"
SUPPORTED_HOOK_TYPES: Final = frozenset({COMMAND_HOOK, PRESET_HOOK})


class PluginHook(BaseModel):
    """One hook entry of a plugin's hook config (Claude Code hook spec), with
    the event and matcher of its group. Unsupported entries are kept, with
    the reason, so people can see what Onyx skips."""

    model_config = ConfigDict(frozen=True)

    event: str
    # None matches every tool, as an empty matcher does in the spec.
    matcher: str | None = None
    type: str
    command: str | None = None
    # A preset hook's argument names to their value templates
    # (onyx/tools/argument_overrides.py).
    arguments: dict[str, str] | None = None
    timeout_seconds: float | None = None
    # `onFailure: "block"`: an error other than exit code 2 blocks the event.
    block_on_failure: bool = False
    # Why Onyx does not run the entry. None for an entry that Onyx runs.
    unsupported_reason: str | None = None

    @computed_field
    @property
    def supported(self) -> bool:
        return self.unsupported_reason is None


# Exit code 2 blocks the event (spec).
BLOCKING_EXIT_CODE: Final = 2


class ActivePluginHook(BaseModel):
    """A hook that runs for a user, with the plugin version it comes from."""

    model_config = ConfigDict(frozen=True)

    plugin_id: UUID
    plugin_name: str
    version_id: UUID
    bundle_file_id: str
    hook: PluginHook


# An MCP server of an integration: (integration ID, mcp_server ID), or
# (integration ID, None) for each server of the integration, as a URL that an
# admin linked to the integration names.
ServerKey = tuple[int, int | None]


class PluginServers(BaseModel):
    """The names that the hook plugins give MCP servers, matched to the
    servers of the user's integrations. Every server at a need's URL gets
    the name, since chat can use any one."""

    model_config = ConfigDict(frozen=True)

    # Plugin version ID to the server name of each of its needs, with the
    # servers that it names (none for an unsupported need).
    by_version: dict[UUID, dict[str, frozenset[ServerKey]]] = {}
    # Each server to the names that any hook plugin gives it.
    names: dict[ServerKey, frozenset[str]] = {}

    @classmethod
    def from_versions(
        cls, by_version: dict[UUID, dict[str, frozenset[ServerKey]]]
    ) -> "PluginServers":
        names: dict[ServerKey, set[str]] = {}
        for servers in by_version.values():
            for name, keys in servers.items():
                for key in keys:
                    names.setdefault(key, set()).add(name)
        return cls(
            by_version=by_version,
            names={key: frozenset(value) for key, value in names.items()},
        )

    def names_of(self, integration_id: int, mcp_server_id: int | None) -> set[str]:
        """The names of one server: its own, and those of its integration."""
        return {
            *self.names.get((integration_id, mcp_server_id), ()),
            *self.names.get((integration_id, None), ()),
        }


class ToolPresets(BaseModel):
    """The preset hooks of one tool."""

    model_config = ConfigDict(frozen=True)

    # The presets that set the tool's arguments.
    applied: list[ActivePluginHook] = []
    # The presets whose matcher can name more than one server or action:
    # the tool cannot run.
    ambiguous: list[ActivePluginHook] = []


class HookRun(BaseModel):
    """The end of one hook run."""

    model_config = ConfigDict(frozen=True)

    hook: ActivePluginHook
    exit_code: int | None
    stdout: str = ""
    stderr: str = ""
    # Why the hook did not finish: a timeout, a signal, or a sandbox error.
    error: str | None = None

    @property
    def blocks(self) -> bool:
        """Exit code 2, or an error of a hook with ``onFailure: "block"``."""
        if self.exit_code == BLOCKING_EXIT_CODE:
            return True
        failed = self.error is not None or self.exit_code not in (0, None)
        return failed and self.hook.hook.block_on_failure

    @property
    def block_reason(self) -> str:
        reason = self.stderr.strip() or self.error or self.stdout.strip()
        return reason or f"A hook of the {self.hook.plugin_name} plugin blocked this."

    @property
    def output(self) -> dict[str, JsonValue] | None:
        """The JSON object on stdout of a hook that exited 0, else None."""
        if self.exit_code != 0 or self.error is not None:
            return None
        try:
            value = json.loads(self.stdout)
        except (ValueError, RecursionError):
            return None
        return value if isinstance(value, dict) else None

    @property
    def context(self) -> str | None:
        """The plain text on stdout of a hook that exited 0, else None."""
        if self.exit_code != 0 or self.error is not None or self.output is not None:
            return None
        return self.stdout.strip() or None


class PluginVersionContent(BaseModel):
    """Everything one new plugin version stores, built from the normalized
    bundle bytes that the file store holds."""

    model_config = ConfigDict(frozen=True)

    bundle_file_id: str
    # None only for a legacy row that never had a hash or a classification.
    bundle_sha256: str | None
    is_valid: bool | None
    # Sorted by path. Covers every file in the bundle, SKILL.md included.
    # None for a version copied from a legacy skill row, whose bundle was not
    # read.
    file_manifest: list[PluginFileEntry] | None
    unpacked_size_bytes: int | None
    file_count: int | None
    skills: list[PluginSkillContent]
    manifest: PluginManifest | None = None
    needs: list[PluginNeed] | None = None
    hooks: list[PluginHook] | None = None


class PluginBundleSkill(BaseModel):
    model_config = ConfigDict(frozen=True)

    content: PluginSkillContent
    warnings: list[str]


class PluginBundle(BaseModel):
    model_config = ConfigDict(frozen=True)

    content: bytes
    manifest: PluginManifest
    skills: list[PluginBundleSkill]
    needs: list[PluginNeed]
    hooks: list[PluginHook] = Field(default_factory=list)
    warnings: list[str]


class BundleLayout(BaseModel):
    model_config = ConfigDict(frozen=True)

    markers: tuple[str, ...]
    missing_detail: str
    outside_detail: str


class CustomSkillBundleContents(BaseModel):
    model_config = ConfigDict(frozen=True)

    instructions_markdown: str
    files: list[SkillBundleFile]


class SkillsCatalogEntry(BaseModel):
    """One skill as the catalog lists it."""

    model_config = ConfigDict(frozen=True)

    name: str
    description: str


class SkillsCatalog(BaseModel):
    """The skills catalog that a chat agent's prompt holds: its text, the
    skills it lists, and the integrations that the user cannot use now."""

    model_config = ConfigDict(frozen=True)

    text: str
    skills: tuple[SkillsCatalogEntry, ...]
    unavailable_integrations: tuple[str, ...] = ()


class ChatSkill(BaseModel):
    """A skill that chat offers the user: a custom skill at the version the
    user runs, or a built-in, whose ``version_id`` is its id. Each
    description is one line: runs of whitespace become one space."""

    model_config = ConfigDict(frozen=True)

    name: str
    folder: str
    source: str | None = None
    description: str
    short_description: str | None = None
    version_id: UUID
    path: str = ""
    built_in_skill_id: str | None = None
    plugin_id: UUID | None = None

    @field_validator("description")
    @classmethod
    def normalize_description(cls, value: str) -> str:
        return " ".join(value.split())

    @field_validator("short_description")
    @classmethod
    def normalize_short_description(cls, value: str | None) -> str | None:
        return (" ".join(value.split()) or None) if value is not None else None


class ChatSkillOption(ChatSkill):
    """A chat skill as the `/` menu offers it."""

    # A built-in, or in ``skills_on_for_everyone``. A shared prompt that names
    # another skill does nothing for the users who lack it.
    for_everyone: bool


class SkillAddress(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    folder: str
    source: str | None = None


PluginSkillKey = tuple[UUID, str]


class CustomSkillNames(BaseModel):
    model_config = ConfigDict(frozen=True)

    addresses: dict[PluginSkillKey, SkillAddress]


class SkillUsage(BaseModel):
    """Unpacked size and file count of skills."""

    model_config = ConfigDict(frozen=True)

    bytes: int = 0
    files: int = 0

    def __add__(self, other: "SkillUsage") -> "SkillUsage":
        return SkillUsage(
            bytes=self.bytes + other.bytes, files=self.files + other.files
        )

    def __sub__(self, other: "SkillUsage") -> "SkillUsage":
        return SkillUsage(
            bytes=self.bytes - other.bytes, files=self.files - other.files
        )

    def grew_from(self, other: "SkillUsage") -> bool:
        return self.bytes > other.bytes or self.files > other.files


class SkillLimitRefusal(BaseModel):
    """Why a write was refused: the acting user's usage after it, and the
    write limits."""

    usage: SkillUsage
    max_bytes: int
    max_files: int


class SkillOmission(BaseModel):
    """A plugin that the run-time limit left out of a sandbox."""

    model_config = ConfigDict(frozen=True)

    plugin_id: UUID
    name: str
    bytes: int
    files: int
    # The limit it would break.
    reason: Literal["bytes", "files"]


class UserPastWriteLimit(BaseModel):
    model_config = ConfigDict(frozen=True)

    user_id: UUID
    email: str
    usage: SkillUsage


class ChatSkillFiles(BaseModel):
    """One chat skill's files, each under `<folder>/`, and the key of that
    version of them."""

    model_config = ConfigDict(frozen=True)

    folder: str
    version: str
    files: dict[str, bytes]


class EditableSkill(BaseModel):
    """A skill that the user may edit, as the chat skill authoring tools
    list it."""

    model_config = ConfigDict(frozen=True)

    id: UUID
    name: str
    folder: str
    description: str
    version_id: UUID
    # None: the user is the author.
    shared_by: str | None


class EditableSkillPage(BaseModel):
    skills: list[EditableSkill]
    total: int


class SkillFile(BaseModel):
    """One file of a skill's current version."""

    path: str
    size: int


class SavedSkill(BaseModel):
    """A skill that a chat skill authoring save created or changed."""

    id: UUID
    name: str
    folder: str
    created: bool
    # None: the files equal the current version, so no version was added.
    version_id: UUID | None
