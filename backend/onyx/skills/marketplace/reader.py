import io
import json
import math
import re
import shlex
import zipfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import suppress
from functools import partial
from time import monotonic
from typing import Final
from urllib.parse import urlparse

from pydantic import JsonValue

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.skills.bundle import (
    PLUGIN_MANIFEST_PATHS,
    ZIP_FILE_RECORD_BYTES,
    compute_bundle_manifest,
)
from onyx.skills.ingest_from_github import (
    RepositoryArchive,
    copy_repository_paths,
    first_repository_file,
    is_repository_folder,
    listed_skill_paths,
    read_repository_archive,
    repository_file_paths,
)
from onyx.skills.marketplace.compare import needs_version
from onyx.skills.marketplace.models import (
    BlockedPlugin,
    CompleteMarketplace,
    CurrentSyncedPlugin,
    FailedMarketplace,
    GitHubRepoSource,
    LocalPlugin,
    MarketplaceEntry,
    MarketplaceReasonCode,
    ReadBudget,
    ReadyEntry,
    ReadyPlugin,
    RemotePlugin,
    UnsupportedPlugin,
)
from onyx.skills.marketplace.provider import GitHubMarketplaceAdapter
from onyx.skills.metadata import is_storable_json
from onyx.skills.naming import name_error
from onyx.skills.plugin_bundle import (
    MCP_JSON_PATH,
    NoSkillOrMcpServerError,
    declared_skill_folders,
    join_bundle_path,
    read_plugin_bundle,
    relative_bundle_path,
    skills_field_folders,
    unused_parts,
)
from onyx.skills.plugin_hooks import HOOKS_JSON_PATH
from onyx.utils.github import GITHUB_REPOSITORY_COMPONENT_PATTERN
from onyx.utils.threadpool_concurrency import run_calls_in_parallel

MARKETPLACE_MANIFEST_PATHS: Final = (
    ".claude-plugin/marketplace.json",
    ".agents/plugins/marketplace.json",
)
_RETRY_ERRORS: Final = (
    OnyxErrorCode.RATE_LIMITED,
    OnyxErrorCode.BAD_GATEWAY,
    OnyxErrorCode.GATEWAY_TIMEOUT,
)
_MANIFEST_MAX_BYTES: Final = 1024 * 1024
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
    "hooks",
)
_BUILT_PLUGIN_JSON: Final = ".claude-plugin/plugin.json"
_GITHUB_HOSTS: Final = frozenset({"github.com", "www.github.com"})
_GIT_SOURCE_KINDS: Final = frozenset({"github", "url", "git-subdir"})
# Remote repositories fetched at once; each worker holds one archive.
REMOTE_REPOSITORY_FETCH_WORKERS: Final = 4
HEARTBEAT_SECONDS: Final = 30.0
LOCAL_COMPARE_BATCH: Final = 32

BuiltEntry = ReadyPlugin | BlockedPlugin | UnsupportedPlugin
Heartbeat = Callable[[], None]


def no_heartbeat() -> None:
    return None


def _unique_object(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    result: dict[str, JsonValue] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"The field '{key}' is defined twice.")
        result[key] = value
    return result


# Where a hook command reads a path from the plugin's files, and the shell
# characters that end that path in a command word.
_PLUGIN_ROOT: Final = re.compile(r"\$\{?CLAUDE_PLUGIN_ROOT\}?/")
_PATH_END: Final = re.compile(r"[;|&<>()`$]")
# The script of ``bash -c '...'`` is a command of its own: its words are read
# too, this many levels deep. Other words, such as a quoted file name with a
# space, are not split again.
_SHELLS: Final = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
_COMMAND_OPTION: Final = re.compile(r"-[A-Za-z]*c[A-Za-z]*")
_MAX_SHELL_DEPTH: Final = 3
# Hook configs nest event, group and hook; deeper values are not hooks.
_MAX_HOOK_CONFIG_DEPTH: Final = 16
_NESTED_TOO_DEEPLY: Final = "The marketplace files are nested too deeply."
SKILLS_AND_MCP_ONLY_REASON: Final = (
    "Onyx runs only skills, commands, command hooks and MCP servers."
)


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
    if not is_storable_json(value):
        raise ValueError(
            f"{path} cannot contain a NUL character or an unpaired surrogate."
        )
    return value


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
    repository: RepositoryArchive,
    root: str,
    entry: Mapping[str, JsonValue],
    listed_skills_only: bool,
) -> tuple[dict[str, bytes], dict[str, JsonValue], list[str]]:
    """The files of the entry's bundle, its built plugin.json fields, and a
    warning for each skill folder that the entry or its plugin.json names and
    Onyx skips. Only the paths that the bundle keeps are read, with their
    symbolic links followed, so links elsewhere in the repository do not
    matter.

    An entry's `skills` folders add to the folders that plugin.json names, and
    the built plugin.json names them all. When the entry has a `skills` field
    and ``listed_skills_only`` is set, for an entry whose source is the
    marketplace root, the bundle keeps only those folders, the MCP files and
    plugin.json. Otherwise it keeps the whole folder, so skills/ loads too."""
    listed_only = listed_skills_only and "skills" in entry
    hook_paths: set[str] = set()
    if not listed_only and not is_repository_folder(repository, root):
        raise ValueError(f"The plugin folder '{root or '.'}' is missing.")
    manifest_file = first_repository_file(repository, root, PLUGIN_MANIFEST_PATHS)
    folder_files = (
        {}
        if listed_only
        else copy_repository_paths(
            repository, root, [""], excluded=PLUGIN_MANIFEST_PATHS
        )
    )
    folder_manifest = (
        _json_object(manifest_file[1], manifest_file[0]) if manifest_file else {}
    )
    manifest = {
        field: entry[field] for field in _ENTRY_FIELDS if field in entry
    } | folder_manifest
    warnings: list[str] = []
    folders: list[str] = []
    server_paths: set[str] = set()
    if "skills" in entry:
        skill_lists = (
            [manifest["skills"], entry["skills"]]
            if "skills" in manifest
            else [entry["skills"]]
        )
        if listed_only:
            declared_servers = manifest.get("mcpServers")
            server_files = (
                declared_servers
                if isinstance(declared_servers, list)
                else [declared_servers]
            )
            server_paths = {MCP_JSON_PATH}
            for server_file in server_files:
                if isinstance(server_file, str):
                    with suppress(ValueError):
                        server_paths.add(relative_bundle_path(server_file))
            # Hook configs too: hooks/hooks.json and the files that 'hooks'
            # names.
            hook_configs = {HOOKS_JSON_PATH}
            declared_hooks = manifest.get("hooks")
            for hook_file in (
                declared_hooks if isinstance(declared_hooks, list) else [declared_hooks]
            ):
                if isinstance(hook_file, str):
                    with suppress(ValueError):
                        hook_configs.add(relative_bundle_path(hook_file))
            hook_configs.discard("")
            server_paths |= hook_configs
            server_paths.discard("")
            hook_values: list[JsonValue] = []
            for content in copy_repository_paths(
                repository,
                root,
                repository_file_paths(repository, root, sorted(hook_configs)),
            ).values():
                # read_plugin_bundle reports a config that does not parse.
                with suppress(ValueError, RecursionError):
                    hook_values.append(json.loads(content))
            # Inline configs: an object, or objects in a list.
            hook_values += [
                value
                for value in (
                    declared_hooks
                    if isinstance(declared_hooks, list)
                    else [declared_hooks]
                )
                if isinstance(value, dict)
            ]
            hook_paths = _plugin_root_paths(hook_values)
            kept = listed_skill_paths(
                repository,
                root,
                [
                    result[1]
                    for skills in skill_lists
                    for result in skills_field_folders(skills)
                    if isinstance(result, tuple)
                ],
            )
            folder_files = copy_repository_paths(
                repository,
                root,
                dict.fromkeys(
                    [
                        *kept,
                        *repository_file_paths(repository, root, sorted(server_paths)),
                        *sorted(hook_paths),
                    ]
                ),
            )
        for skills in skill_lists:
            skill_folders, skills_warnings = declared_skill_folders(
                folder_files.keys(), skills
            )
            folders.extend(skill_folders)
            warnings.extend(skills_warnings)
        folders = list(dict.fromkeys(folders))
        manifest["skills"] = [f"./{folder}" for folder in folders]
    if not listed_only:
        bundle_files = folder_files
    else:
        prefixes = tuple(f"{folder}/" for folder in [*folders, *hook_paths])
        bundle_files = {
            path: content
            for path, content in folder_files.items()
            if path.startswith(prefixes) or path in server_paths | hook_paths
        }
    bundle_files[_BUILT_PLUGIN_JSON] = json.dumps(
        manifest, indent=2, sort_keys=True
    ).encode()
    return bundle_files, manifest, warnings


def build_entry_bundle(
    repository: RepositoryArchive,
    root: str,
    entry: Mapping[str, JsonValue],
    entry_key: str,
    *,
    listed_skills_only: bool,
) -> BuiltEntry:
    if (error := name_error(entry_key, f"entry name '{entry_key}'")) is not None:
        return BlockedPlugin(entry_key=entry_key, path=root, reason=error)
    bundle_files: dict[str, bytes] = {}
    manifest: dict[str, JsonValue] = {}
    warnings: list[str] = []
    try:
        bundle_files, manifest, warnings = _plugin_files(
            repository, root, entry, listed_skills_only
        )
        bundle = read_plugin_bundle(_deterministic_zip(bundle_files))
    except NoSkillOrMcpServerError as exc:
        # A plugin that names skill folders and loads none is blocked with the
        # reasons; one that names none and has only other parts is not
        # supported.
        if warnings or "skills" in manifest:
            return BlockedPlugin(
                entry_key=entry_key,
                path=root,
                reason=" ".join([exc.detail, *warnings]),
            )
        parts = unused_parts(bundle_files, {**entry, **manifest})
        if parts:
            return UnsupportedPlugin(
                entry_key=entry_key,
                reason=SKILLS_AND_MCP_ONLY_REASON,
                reason_code=MarketplaceReasonCode.SKILLS_AND_MCP_ONLY,
                unused_parts=parts,
            )
        return BlockedPlugin(entry_key=entry_key, path=root, reason=exc.detail)
    except OnyxError as exc:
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
        skill_paths=sorted(skill.content.path for skill in bundle.skills),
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
    if source.strip() not in {"", ".", "./"} and "/" not in source:
        relative = join_bundle_path(plugin_root, relative)
    root = join_bundle_path(base, relative)
    # For compatibility with Claude Code plugins, an entry with a 'skills'
    # field whose source is the marketplace root loads only the folders that
    # it lists.
    return LocalPlugin(
        entry_key=entry_key, root=root, entry=entry, listed_skills_only=root == base
    )


def _plugin_entries(manifest: Mapping[str, JsonValue]) -> list[dict[str, JsonValue]]:
    plugins = manifest.get("plugins")
    if not isinstance(plugins, list):
        raise ValueError("The marketplace 'plugins' must be a list.")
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
    repository: RepositoryArchive, folder: str | None
) -> CompleteMarketplace | FailedMarketplace:
    """The entries of the marketplace manifest. ``build_entries`` builds the
    local and remote ones."""
    base = folder or ""
    try:
        manifest_file = first_repository_file(
            repository, base, MARKETPLACE_MANIFEST_PATHS
        )
        if manifest_file is None:
            return FailedMarketplace(
                reason=f"No {MARKETPLACE_MANIFEST_PATHS[0]} in "
                f"{f'the folder {base}' if base else 'the repository root'}."
            )
        manifest_path, manifest_bytes = manifest_file
        manifest = _json_object(manifest_bytes, join_bundle_path(base, manifest_path))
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
        entries = [
            _read_entry(base, plugin_root, str(entry["name"]), entry)
            for entry in _plugin_entries(manifest)
        ]
    except ValueError as exc:
        return FailedMarketplace(reason=str(exc))
    except RecursionError:
        return FailedMarketplace(reason=_NESTED_TOO_DEEPLY)
    return CompleteMarketplace(name=name.strip(), entries=tuple(entries))


def read_marketplace_archive(
    adapter: GitHubMarketplaceAdapter,
    folder: str | None,
    heartbeat: Heartbeat = no_heartbeat,
) -> tuple[str, RepositoryArchive, CompleteMarketplace | FailedMarketplace]:
    """The commit, files and manifest entries of the marketplace repository.
    Other repositories are not read."""
    revision = adapter.resolve_revision()
    heartbeat()
    # Downloaded on a worker, so this thread renews the lock meanwhile.
    [archive] = run_calls_in_parallel(
        [partial(adapter.fetch, revision)],
        poll=heartbeat,
        poll_seconds=HEARTBEAT_SECONDS,
    )
    heartbeat()
    repository = read_repository_archive(archive)
    del archive
    heartbeat()
    return revision, repository, read_marketplace(repository, folder)


def _fetch_remote(
    adapter: GitHubMarketplaceAdapter, source: GitHubRepoSource
) -> RepositoryArchive | OnyxError:
    """The files of one remote repository, or why Onyx could not read them.
    Runs on a fetch worker."""
    try:
        return adapter.fetch_remote(source)
    except OnyxError as exc:
        return exc


def build_entries(
    entries: Sequence[MarketplaceEntry],
    repository: RepositoryArchive,
    adapter: GitHubMarketplaceAdapter | None,
    budget: ReadBudget,
    load_current: Callable[[Sequence[str]], Mapping[str, CurrentSyncedPlugin]],
    heartbeat: Heartbeat = no_heartbeat,
    *,
    started: float,
) -> Iterator[BuiltEntry | ReadyEntry | LocalPlugin | RemotePlugin]:
    """Yields each entry as it is built, so the caller holds one bundle and
    one fetch batch at a time. ``load_current`` loads the stored plugins of
    each fetch batch, or of up to LOCAL_COMPARE_BATCH local entries, and the
    read drops them after the batch. A ready bundle that its stored plugin
    already holds comes back as a ReadyEntry without bytes. A local or remote
    entry that comes back unbuilt was deferred: the read stopped before it, at
    the first new ready bundle that would pass ``budget.max_bytes``, or
    ``budget.seconds`` after the ``monotonic`` time ``started``. A fetch
    batch that started in time is built until ``budget.build_seconds`` after
    ``started``. Every later local or remote entry is deferred too.
    Without an ``adapter``, no other repository is fetched and every remote
    entry is deferred.
    Local entries and the ones the manifest settled come first, then remote
    ones by repository, each in catalog order. Pass the only reference to
    ``repository``, so its files are freed after the local entries."""
    deadline = started + budget.seconds
    build_deadline = started + (
        budget.build_seconds if budget.build_seconds is not None else math.inf
    )
    spent = 0
    stopped = False

    def out_of_budget() -> bool:
        nonlocal stopped
        stopped = stopped or monotonic() > deadline
        return stopped

    def admit(
        built: BuiltEntry, current: Mapping[str, CurrentSyncedPlugin]
    ) -> BuiltEntry | ReadyEntry | None:
        nonlocal spent, stopped
        heartbeat()
        if not isinstance(built, ReadyPlugin):
            return built
        if not needs_version(built, current.get(built.entry_key)):
            return ReadyEntry(
                entry_key=built.entry_key,
                path=built.path,
                file_manifest=built.file_manifest,
                skill_paths=built.skill_paths,
            )
        cost = sum(
            item.size + ZIP_FILE_RECORD_BYTES + len(item.path.encode())
            for item in built.file_manifest
        )
        if spent + cost > budget.max_bytes:
            stopped = True
            return None
        spent += cost
        return built

    by_repository: dict[GitHubRepoSource, list[RemotePlugin]] = {}
    in_repository: list[MarketplaceEntry] = []
    for entry in entries:
        if isinstance(entry, RemotePlugin):
            by_repository.setdefault(
                entry.source.model_copy(update={"path": None}), []
            ).append(entry)
        else:
            in_repository.append(entry)
    for start in range(0, len(in_repository), LOCAL_COMPARE_BATCH):
        chunk = in_repository[start : start + LOCAL_COMPARE_BATCH]
        current = (
            {}
            if out_of_budget()
            else load_current(
                [entry.entry_key for entry in chunk if isinstance(entry, LocalPlugin)]
            )
        )
        for entry in chunk:
            if not isinstance(entry, LocalPlugin) or out_of_budget():
                yield entry
                continue
            heartbeat()
            yield (
                admit(
                    build_entry_bundle(
                        repository,
                        entry.root,
                        entry.entry,
                        entry.entry_key,
                        listed_skills_only=entry.listed_skills_only,
                    ),
                    current,
                )
                or entry
            )
        del current
    del repository
    groups = list(by_repository.items())
    for start in range(0, len(groups), REMOTE_REPOSITORY_FETCH_WORKERS):
        batch = groups[start : start + REMOTE_REPOSITORY_FETCH_WORKERS]
        if adapter is None or out_of_budget():
            yield from (remote for _, group in batch for remote in group)
            continue
        heartbeat()
        current = load_current(
            [remote.entry_key for _, group in batch for remote in group]
        )
        archives = run_calls_in_parallel(
            [partial(_fetch_remote, adapter, source) for source, _ in batch],
            max_workers=REMOTE_REPOSITORY_FETCH_WORKERS,
            poll=heartbeat,
            poll_seconds=HEARTBEAT_SECONDS,
        )
        for _, group in batch:
            # Each archive is freed once its entries are built, so the next
            # batch downloads with none of these in memory.
            files = archives.pop(0)
            for remote in group:
                stopped = stopped or monotonic() > build_deadline
                if stopped:
                    yield remote
                    continue
                heartbeat()
                yield (
                    admit(
                        BlockedPlugin(
                            entry_key=remote.entry_key,
                            path=None,
                            reason=f"{remote.source.owner}/{remote.source.repo}: "
                            f"{files.detail}",
                            retry=files.error_code in _RETRY_ERRORS,
                        )
                        if isinstance(files, OnyxError)
                        else build_entry_bundle(
                            files,
                            remote.source.path or "",
                            remote.entry,
                            remote.entry_key,
                            listed_skills_only=False,
                        ),
                        current,
                    )
                    or remote
                )
            del files
        del current


def _shell_scripts(words: Sequence[str]) -> list[str]:
    """The scripts that ``words`` give a shell with ``-c``, as in
    ``bash -c 'python3 "$CLAUDE_PLUGIN_ROOT/hooks/check.py"'``."""
    return [
        words[index]
        for index in range(2, len(words))
        if _COMMAND_OPTION.fullmatch(words[index - 1])
        and any(word.rsplit("/", 1)[-1] in _SHELLS for word in words[: index - 1])
    ]


def _plugin_root_paths(hook_configs: Sequence[JsonValue]) -> set[str]:
    """The paths in the plugin that the commands of hook configs reach
    through CLAUDE_PLUGIN_ROOT, such as the script of ``python3
    "${CLAUDE_PLUGIN_ROOT}/hooks/my check.py"``. Only ``command`` fields
    count, and a quoted path keeps its spaces."""
    commands: list[str] = []
    stack: list[tuple[JsonValue, int]] = [(config, 0) for config in hook_configs]
    while stack:
        value, depth = stack.pop()
        if depth > _MAX_HOOK_CONFIG_DEPTH:
            continue
        if isinstance(value, dict):
            command = value.get("command")
            if isinstance(command, str):
                commands.append(command)
            stack += [(item, depth + 1) for item in value.values()]
        elif isinstance(value, list):
            stack += [(item, depth + 1) for item in value]
    paths: set[str] = set()
    words: list[str] = []
    strings = [(command, 0) for command in commands]
    while strings:
        text, depth = strings.pop()
        try:
            split = shlex.split(text)
        except ValueError:
            split = text.split()
        words += split
        if depth < _MAX_SHELL_DEPTH:
            strings += [(payload, depth + 1) for payload in _shell_scripts(split)]
    # A path that a word gives but the plugin lacks copies nothing.
    for word in words:
        for match in _PLUGIN_ROOT.finditer(word):
            path = _PATH_END.split(word[match.end() :], maxsplit=1)[0]
            with suppress(ValueError):
                paths.add(relative_bundle_path(path))
    paths.discard("")
    return paths
