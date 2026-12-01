import io
import json
import zipfile
from collections.abc import Mapping
from typing import Final
from urllib.parse import urlparse

from pydantic import JsonValue

from onyx.error_handling.exceptions import OnyxError
from onyx.skills.bundle import (
    PLUGIN_MANIFEST_PATHS,
    TEMPLATE_SUFFIX,
    compute_bundle_manifest,
)
from onyx.skills.marketplace.models import (
    BlockedPlugin,
    CompleteMarketplace,
    FailedMarketplace,
    GitHubRepoSource,
    MarketplaceEntry,
    MarketplaceReasonCode,
    ReadyPlugin,
    RemotePlugin,
    UnsupportedPlugin,
)
from onyx.skills.models import (
    GITHUB_SKILL_MAX_COUNT,
    SKILL_NAME_MAX_LENGTH,
    SKILL_NAME_PATTERN,
)
from onyx.skills.plugin_bundle import (
    MCP_JSON_PATH,
    NO_SKILL_OR_MCP_SERVER,
    declared_skill_folders,
    has_unused_part,
    join_bundle_path,
    read_plugin_bundle,
    relative_bundle_path,
)
from onyx.utils.github import GITHUB_REPOSITORY_COMPONENT_PATTERN

MARKETPLACE_MANIFEST_PATHS: Final = (
    ".claude-plugin/marketplace.json",
    ".agents/plugins/marketplace.json",
)
PLUGIN_ENTRY_MAX_COUNT: Final = 500
_MANIFEST_MAX_BYTES: Final = 1024 * 1024
_BUNDLES_MAX_BYTES: Final = 256 * 1024 * 1024
# A fixed time makes the same files give the same zip.
_ZIP_DATE_TIME: Final = (1980, 1, 1, 0, 0, 0)
_ENTRY_FIELDS: Final = (
    "name",
    "description",
    "version",
    "author",
    "homepage",
    "repository",
    "license",
    "keywords",
    "mcpServers",
)
_BUILT_PLUGIN_JSON: Final = ".claude-plugin/plugin.json"
_GITHUB_HOSTS: Final = frozenset({"github.com", "www.github.com"})
_GIT_SOURCE_KINDS: Final = frozenset({"github", "url", "git-subdir"})


class BundleBudget:
    """The limits on all ready plugins of one marketplace, local and remote."""

    def __init__(self) -> None:
        self.skill_count = 0
        self.bundle_bytes = 0

    def add(self, plugin: ReadyPlugin) -> None:
        self.skill_count += len(plugin.bundle.skills)
        self.bundle_bytes += len(plugin.bundle.content)
        if self.skill_count > GITHUB_SKILL_MAX_COUNT:
            raise ValueError(
                f"The marketplace has more than {GITHUB_SKILL_MAX_COUNT} skills."
            )
        if self.bundle_bytes > _BUNDLES_MAX_BYTES:
            raise ValueError(
                "The marketplace plugins are larger than "
                f"{_BUNDLES_MAX_BYTES // (1024 * 1024)} MiB together."
            )


def _unique_object(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    result: dict[str, JsonValue] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"The field '{key}' is defined twice.")
        result[key] = value
    return result


_NESTED_TOO_DEEPLY: Final = "The marketplace files are nested too deeply."
SKILLS_AND_MCP_ONLY_REASON: Final = "Onyx runs only skills and MCP servers."


def _json_object(data: bytes, path: str) -> dict[str, JsonValue]:
    if len(data) > _MANIFEST_MAX_BYTES:
        raise ValueError(f"{path} is larger than 1 MiB.")
    try:
        value = json.loads(data, object_pairs_hook=_unique_object)
    except UnicodeDecodeError as exc:
        raise ValueError(f"{path} is not UTF-8 text.") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} is not valid JSON: {exc}") from exc
    except RecursionError as exc:
        raise ValueError(f"{path} is nested too deeply.") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{path} must be a JSON object.")
    return value


def _folder_files(files: Mapping[str, bytes], root: str) -> dict[str, bytes]:
    prefix = f"{root}/" if root else ""
    return {
        path.removeprefix(prefix): content
        for path, content in files.items()
        if path.startswith(prefix)
        and not path.endswith(TEMPLATE_SUFFIX)
        and "__pycache__" not in path.split("/")
    }


def _deterministic_zip(bundle_files: Mapping[str, bytes]) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, mode="w", compression=zipfile.ZIP_DEFLATED) as zip_:
        for path in sorted(bundle_files):
            info = zipfile.ZipInfo(path, date_time=_ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zip_.writestr(info, bundle_files[path])
    return output.getvalue()


def _plugin_files(
    folder_files: Mapping[str, bytes],
    entry: Mapping[str, JsonValue],
    listed_skills_only: bool,
) -> tuple[dict[str, bytes], list[str]]:
    """The files of the entry's bundle, and a warning for each skill folder
    that the entry or its plugin.json names and Onyx skips.

    An entry's `skills` folders add to the folders that plugin.json names, and
    the built plugin.json names them all. When the entry has a `skills` field
    and ``listed_skills_only`` is set, for an entry whose source is the
    marketplace root, the bundle keeps only those folders and the MCP files.
    Otherwise it keeps every file, so skills/ loads too."""
    manifest_path = next(
        (path for path in PLUGIN_MANIFEST_PATHS if path in folder_files), None
    )
    folder_manifest = (
        _json_object(folder_files[manifest_path], manifest_path)
        if manifest_path is not None
        else {}
    )
    manifest = {
        field: entry[field] for field in _ENTRY_FIELDS if field in entry
    } | folder_manifest
    declares_skills = "skills" in entry
    warnings: list[str] = []
    folders: list[str] = []
    if declares_skills:
        skill_lists = (
            [manifest["skills"], entry["skills"]]
            if "skills" in manifest
            else [entry["skills"]]
        )
        for skills in skill_lists:
            skill_folders, skills_warnings = declared_skill_folders(
                folder_files.keys(), skills
            )
            folders.extend(skill_folders)
            warnings.extend(skills_warnings)
        folders = list(dict.fromkeys(folders))
        manifest["skills"] = [f"./{folder}" for folder in folders]
    if not declares_skills or not listed_skills_only:
        bundle_files = {
            path: content
            for path, content in folder_files.items()
            if path not in PLUGIN_MANIFEST_PATHS
        }
    else:
        prefixes = tuple(f"{folder}/" for folder in folders)
        bundle_files = {
            path: content
            for path, content in folder_files.items()
            if path.startswith(prefixes)
        }
        declared_servers = manifest.get("mcpServers")
        server_files = (
            declared_servers
            if isinstance(declared_servers, list)
            else [declared_servers]
        )
        for server_file in [MCP_JSON_PATH, *server_files]:
            if not isinstance(server_file, str):
                continue
            path = server_file.removeprefix("./")
            if path in folder_files:
                bundle_files[path] = folder_files[path]
    bundle_files[_BUILT_PLUGIN_JSON] = json.dumps(
        manifest, indent=2, sort_keys=True
    ).encode()
    return bundle_files, warnings


def build_entry_bundle(
    files: Mapping[str, bytes],
    root: str,
    entry: Mapping[str, JsonValue],
    entry_key: str,
    links: frozenset[str],
    *,
    listed_skills_only: bool,
) -> ReadyPlugin | BlockedPlugin | UnsupportedPlugin:
    if len(entry_key) > SKILL_NAME_MAX_LENGTH or not SKILL_NAME_PATTERN.fullmatch(
        entry_key
    ):
        return BlockedPlugin(
            entry_key=entry_key,
            path=root,
            reason=f"The entry name '{entry_key}' must use only lowercase letters, "
            f"numbers and single hyphens, and at most {SKILL_NAME_MAX_LENGTH} "
            "characters.",
        )
    prefix = f"{root}/" if root else ""
    link = next((path for path in sorted(links) if path.startswith(prefix)), None)
    if link is not None:
        return BlockedPlugin(
            entry_key=entry_key,
            path=root,
            reason=f"The plugin has a symbolic link at '{link}'. "
            "Replace it with a regular file.",
        )
    folder_files = _folder_files(files, root)
    if not folder_files:
        return BlockedPlugin(
            entry_key=entry_key,
            path=root,
            reason=f"The plugin folder '{root or '.'}' is missing.",
        )
    warnings: list[str] = []
    bundle_files: dict[str, bytes] = {}
    try:
        bundle_files, warnings = _plugin_files(folder_files, entry, listed_skills_only)
        bundle = read_plugin_bundle(_deterministic_zip(bundle_files))
    except OnyxError as exc:
        # The detail starts with this text and goes on with the warnings. A
        # plugin that names skill folders and loads none is blocked with the
        # reasons; one that names none and has only other parts is not
        # supported.
        no_skill = exc.detail.startswith(NO_SKILL_OR_MCP_SERVER)
        declares_skills = _BUILT_PLUGIN_JSON in bundle_files and "skills" in (
            json.loads(bundle_files[_BUILT_PLUGIN_JSON])
        )
        if no_skill and (warnings or declares_skills):
            return BlockedPlugin(
                entry_key=entry_key,
                path=root,
                reason=" ".join([exc.detail, *warnings]),
            )
        if no_skill and has_unused_part(folder_files):
            return UnsupportedPlugin(
                entry_key=entry_key,
                reason=SKILLS_AND_MCP_ONLY_REASON,
                reason_code=MarketplaceReasonCode.SKILLS_AND_MCP_ONLY,
            )
        return BlockedPlugin(entry_key=entry_key, path=root, reason=exc.detail)
    except ValueError as exc:
        return BlockedPlugin(entry_key=entry_key, path=root, reason=str(exc))
    except RecursionError:
        return BlockedPlugin(entry_key=entry_key, path=root, reason=_NESTED_TOO_DEEPLY)
    return ReadyPlugin(
        entry_key=entry_key,
        path=root,
        bundle=bundle.model_copy(update={"warnings": warnings + bundle.warnings}),
        file_manifest=compute_bundle_manifest(bundle.content),
    )


def _github_repository(value: JsonValue) -> tuple[str, str] | None:
    if not isinstance(value, str):
        return None
    text = value.strip().removesuffix("/").removesuffix(".git")
    if "://" in text:
        parsed = urlparse(text)
        if parsed.scheme != "https" or parsed.hostname not in _GITHUB_HOSTS:
            return None
        text = parsed.path.strip("/").removesuffix(".git")
    parts = text.split("/")
    if len(parts) != 2 or not all(
        part not in {".", ".."} and GITHUB_REPOSITORY_COMPONENT_PATTERN.fullmatch(part)
        for part in parts
    ):
        return None
    return parts[0], parts[1]


def _unsupported_reason(kind: JsonValue, location: JsonValue) -> str:
    if not isinstance(kind, str) or kind not in _GIT_SOURCE_KINDS:
        name = kind if isinstance(kind, str) else "unknown"
        return f"Onyx cannot install a plugin from a '{name}' source."
    host = urlparse(location).hostname if isinstance(location, str) else None
    if host is not None and host not in _GITHUB_HOSTS:
        return f"Onyx gets plugins only from github.com, not from {host}."
    return "The source does not name a GitHub repository as owner/repository."


def _optional_text(source: Mapping[str, JsonValue], key: str) -> str | None:
    value = source.get(key)
    return value.strip() if isinstance(value, str) and value.strip() else None


def _remote_source(source: Mapping[str, JsonValue]) -> GitHubRepoSource | str:
    """The GitHub repository of a remote entry, or why Onyx cannot get it."""
    kind = source.get("source")
    location = source.get("repo") if kind == "github" else source.get("url")
    repository = (
        _github_repository(location)
        if isinstance(kind, str) and kind in _GIT_SOURCE_KINDS
        else None
    )
    if repository is None:
        return _unsupported_reason(kind, location)
    raw_path = source.get("path") if kind == "git-subdir" else None
    path = relative_bundle_path(raw_path) if isinstance(raw_path, str) else None
    return GitHubRepoSource(
        owner=repository[0],
        repo=repository[1],
        ref=_optional_text(source, "ref"),
        sha=_optional_text(source, "sha"),
        path=path or None,
    )


def _read_entry(
    files: Mapping[str, bytes],
    links: frozenset[str],
    base: str,
    plugin_root: str,
    entry_key: str,
    entry: dict[str, JsonValue],
) -> MarketplaceEntry:
    source = entry.get("source")
    if isinstance(source, dict):
        try:
            remote = _remote_source(source)
        except ValueError as exc:
            return BlockedPlugin(entry_key=entry_key, path=None, reason=str(exc))
        if isinstance(remote, str):
            return UnsupportedPlugin(entry_key=entry_key, reason=remote)
        return RemotePlugin(entry_key=entry_key, source=remote, entry=entry)
    if not isinstance(source, str):
        return BlockedPlugin(
            entry_key=entry_key,
            path=None,
            reason="The entry needs a 'source' folder or repository.",
        )
    try:
        relative = relative_bundle_path(source)
    except ValueError as exc:
        return BlockedPlugin(entry_key=entry_key, path=None, reason=str(exc))
    # metadata.pluginRoot applies to a bare folder name.
    if source.strip() not in {"", ".", "./"} and "/" not in source:
        relative = join_bundle_path(plugin_root, relative)
    root = join_bundle_path(base, relative)
    # For compatibility with Claude Code plugins, an entry with a 'skills'
    # field whose source is the marketplace root loads only the folders that
    # it lists.
    return build_entry_bundle(
        files, root, entry, entry_key, links, listed_skills_only=root == base
    )


def _plugin_entries(manifest: Mapping[str, JsonValue]) -> list[dict[str, JsonValue]]:
    plugins = manifest.get("plugins")
    if not isinstance(plugins, list):
        raise ValueError("The marketplace 'plugins' must be a list.")
    if len(plugins) > PLUGIN_ENTRY_MAX_COUNT:
        raise ValueError(
            f"The marketplace has more than {PLUGIN_ENTRY_MAX_COUNT} plugins."
        )
    names: set[str] = set()
    entries: list[dict[str, JsonValue]] = []
    for plugin in plugins:
        if not isinstance(plugin, dict):
            raise ValueError("Each marketplace plugin must be an object.")
        name = plugin.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Each marketplace plugin needs a 'name'.")
        if name in names:
            raise ValueError(f"Two marketplace plugins are named '{name}'.")
        names.add(name)
        entries.append(plugin)
    return entries


def read_marketplace(
    files: Mapping[str, bytes],
    folder: str | None,
    links: frozenset[str] = frozenset(),
) -> CompleteMarketplace | FailedMarketplace:
    base = folder or ""
    manifest_path = next(
        (
            join_bundle_path(base, path)
            for path in MARKETPLACE_MANIFEST_PATHS
            if join_bundle_path(base, path) in files
        ),
        None,
    )
    if manifest_path is None:
        return FailedMarketplace(
            reason=f"No {MARKETPLACE_MANIFEST_PATHS[0]} in "
            f"{f'the folder {base}' if base else 'the repository root'}."
        )
    try:
        manifest = _json_object(files[manifest_path], manifest_path)
        name = manifest.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("The marketplace needs a 'name'.")
        metadata = manifest.get("metadata", {})
        plugin_root = (
            metadata.get("pluginRoot", "") if isinstance(metadata, dict) else ""
        )
        if not isinstance(plugin_root, str):
            raise ValueError("The marketplace metadata.pluginRoot must be text.")
        plugin_root = relative_bundle_path(plugin_root)
        entries: list[MarketplaceEntry] = []
        budget = BundleBudget()
        for entry in _plugin_entries(manifest):
            key = str(entry["name"])
            result = _read_entry(files, links, base, plugin_root, key, entry)
            if isinstance(result, ReadyPlugin):
                budget.add(result)
            entries.append(result)
    except ValueError as exc:
        return FailedMarketplace(reason=str(exc))
    except RecursionError:
        return FailedMarketplace(reason=_NESTED_TOO_DEEPLY)
    return CompleteMarketplace(name=name.strip(), entries=tuple(entries))
