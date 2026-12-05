import json
import re
import zipfile
from collections.abc import Iterable, Mapping, Set
from typing import Final

from pydantic import JsonValue, ValidationError

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.skills.bundle import (
    PLUGIN_BUNDLE_LAYOUT,
    PLUGIN_MANIFEST_PATHS,
    SKILL_MD_NAME,
    check_skill_md_size,
    normalize_custom_bundle,
    open_bundle_zip,
)
from onyx.skills.metadata import (
    SKILLS_DIR,
    frontmatter_for_jsonb,
    parse_skill_document,
)
from onyx.skills.models import (
    PluginAuthor,
    PluginBundle,
    PluginBundleSkill,
    PluginHook,
    PluginManifest,
    PluginNeed,
    PluginSkillContent,
    PluginUnusedPart,
    strip_bidi_controls,
)
from onyx.skills.naming import name_error
from onyx.tools.tool_hooks.models import MAX_HOOK_SCRIPT_CHARS
from onyx.utils.url import mcp_server_url_problem, normalize_mcp_server_url

MCP_JSON_PATH: Final = ".mcp.json"
_JSON_MAX_BYTES: Final = 1024 * 1024
NO_SKILL_OR_MCP_SERVER: Final = (
    "This plugin has no skill and no MCP server. Onyx uses only skills "
    f"in {SKILLS_DIR}/<name>/{SKILL_MD_NAME} or in the folders that 'skills' "
    f"in plugin.json names, and MCP servers in {MCP_JSON_PATH} or plugin.json."
)
_SKILLS_FIELD_SHAPE: Final = "Onyx skips a 'skills' value that is not a folder path."

HOOKS_JSON_PATH: Final = "hooks/hooks.json"
PRE_TOOL_USE_EVENT: Final = "PreToolUse"
PYTHON_HOOK_TYPE: Final = "python"
MAX_PLUGIN_HOOKS: Final = 50
# A character of UTF-8 has at most 4 bytes.
_HOOK_SCRIPT_MAX_BYTES: Final = 4 * MAX_HOOK_SCRIPT_CHARS
# Claude Code reads a matcher with other characters as a regex.
_EXACT_TOOL_NAME_RE: Final = re.compile(r"[A-Za-z0-9_-]+")
_MCP_MATCHER_PREFIX: Final = "mcp__"

_UNUSED_PART_PATHS: Final[Mapping[PluginUnusedPart, tuple[str, ...]]] = {
    PluginUnusedPart.COMMANDS: ("commands/",),
    PluginUnusedPart.AGENTS: ("agents/",),
    PluginUnusedPart.HOOKS: ("hooks/",),
    PluginUnusedPart.LSP_SERVERS: (".lsp.json",),
    PluginUnusedPart.OUTPUT_STYLES: ("output-styles/",),
    PluginUnusedPart.BIN: ("bin/",),
    PluginUnusedPart.THEMES: ("themes/",),
    PluginUnusedPart.MONITORS: ("monitors/",),
}
_UNUSED_PART_KEYS: Final[Mapping[PluginUnusedPart, str]] = {
    PluginUnusedPart.COMMANDS: "commands",
    PluginUnusedPart.AGENTS: "agents",
    PluginUnusedPart.HOOKS: "hooks",
    PluginUnusedPart.LSP_SERVERS: "lspServers",
    PluginUnusedPart.OUTPUT_STYLES: "outputStyles",
    PluginUnusedPart.THEMES: "themes",
    PluginUnusedPart.MONITORS: "monitors",
}


class NoSkillOrMcpServerError(OnyxError):
    """The bundle has no skill and no MCP server. The detail starts with
    ``NO_SKILL_OR_MCP_SERVER`` and goes on with the warnings."""


def unused_parts(
    file_paths: Iterable[str], manifest: Mapping[str, JsonValue]
) -> list[PluginUnusedPart]:
    """The commands, agents, hooks and other parts Onyx does not run that the
    plugin has, as files or as manifest keys."""
    paths = list(file_paths)
    return [
        part
        for part, prefixes in _UNUSED_PART_PATHS.items()
        if any(path.startswith(prefixes) for path in paths)
        or _UNUSED_PART_KEYS.get(part) in manifest
    ]


def _invalid(detail: str) -> OnyxError:
    return OnyxError(OnyxErrorCode.INVALID_INPUT, detail)


def join_bundle_path(*parts: str) -> str:
    return "/".join(part for part in parts if part)


def relative_bundle_path(value: str) -> str:
    """A path in the plugin or repository, without "./" and "." parts."""
    stripped = value.strip()
    parts = [part for part in stripped.split("/") if part not in {"", "."}]
    if stripped.startswith("/") or "\\" in stripped or ".." in parts:
        raise ValueError(f"The path '{value}' must stay in the repository.")
    return "/".join(parts)


def skills_field_folders(declared: JsonValue) -> list[tuple[str, str] | str]:
    """For each entry of a 'skills' field in order, the entry and the folder
    path it names, or a warning when Onyx skips the entry because it is not a
    folder path in the plugin. A repeated folder is left out."""
    entries = [declared] if isinstance(declared, str) else declared
    if not isinstance(entries, list):
        return [_SKILLS_FIELD_SHAPE]
    results: list[tuple[str, str] | str] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, str) or not entry.strip():
            results.append(_SKILLS_FIELD_SHAPE)
            continue
        try:
            folder = relative_bundle_path(entry)
        except ValueError as exc:
            results.append(f"Onyx skips the skill folder '{entry}'. {exc}")
            continue
        if folder not in seen:
            seen.add(folder)
            results.append((entry, folder))
    return results


def declared_skill_folders(
    paths: Set[str], declared: JsonValue
) -> tuple[list[str], list[str]]:
    """The skill folders that a 'skills' field names, and a warning for each
    entry that Onyx skips. Each entry is a folder that holds SKILL.md, or a
    folder of <name>/SKILL.md folders; "." is the plugin root. A bad entry
    skips only itself. A SKILL.md at the plugin root is skipped, because each
    skill of a plugin needs a folder of its own."""
    # One pass over the paths, so each entry costs a lookup, not a scan.
    skill_folders = {
        path.removesuffix(f"/{SKILL_MD_NAME}")
        for path in paths
        if path.endswith(f"/{SKILL_MD_NAME}")
    }
    children: dict[str, list[str]] = {}
    for skill_folder in sorted(skill_folders):
        parent, _, _ = skill_folder.rpartition("/")
        children.setdefault(parent, []).append(skill_folder)
    folders: list[str] = []
    warnings: list[str] = []
    for result in skills_field_folders(declared):
        if isinstance(result, str):
            warnings.append(result)
            continue
        entry, folder = result
        if folder in skill_folders:
            folders.append(folder)
            continue
        folder_children = children.get(folder, [])
        if not folder and SKILL_MD_NAME in paths:
            warnings.append(
                f"Onyx skips {SKILL_MD_NAME} at the plugin root. Move it into a "
                "folder of its own."
            )
        elif not folder_children:
            warnings.append(
                f"Onyx skips the skill folder '{entry}'. It has no {SKILL_MD_NAME}."
            )
        folders.extend(folder_children)
    return folders, warnings


def _read_json(bundle_zip: zipfile.ZipFile, path: str) -> JsonValue:
    info = bundle_zip.getinfo(path)
    if info.file_size > _JSON_MAX_BYTES:
        raise _invalid(f"{path} is larger than 1 MiB.")
    try:
        value = json.loads(bundle_zip.read(info))
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        raise _invalid(f"{path} is not valid JSON: {exc}") from exc
    pending: list[JsonValue] = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            if "\x00" in item:
                raise _invalid(f"{path} cannot contain a NUL character.")
        elif isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, dict):
            pending.extend(item.keys())
            pending.extend(item.values())
    return value


def _text(value: JsonValue) -> str | None:
    if not isinstance(value, str):
        return None
    return strip_bidi_controls(value).strip() or None


def _optional_string(manifest: Mapping[str, JsonValue], key: str) -> str | None:
    value = manifest.get(key)
    if isinstance(value, dict):
        return _text(value.get("url"))
    return _text(value)


def _author(value: JsonValue) -> PluginAuthor | None:
    if (name := _text(value)) is not None:
        return PluginAuthor(name=name)
    if isinstance(value, dict):
        author = PluginAuthor(
            **{
                key: item
                for key in ("name", "email", "url")
                if (item := _text(value.get(key))) is not None
            }
        )
        if author != PluginAuthor():
            return author
    return None


def _manifest(
    raw: Mapping[str, JsonValue], file_paths: list[str], manifest_path: str
) -> PluginManifest:
    name = raw.get("name")
    if not isinstance(name, str) or not name:
        raise _invalid(f"{manifest_path} needs a 'name'.")
    if (
        error := name_error(name, f"plugin name '{name}' in {manifest_path}")
    ) is not None:
        raise _invalid(error)
    keywords = raw.get("keywords")
    return PluginManifest(
        name=name,
        version=_optional_string(raw, "version"),
        description=_optional_string(raw, "description"),
        author=_author(raw.get("author")),
        homepage=_optional_string(raw, "homepage"),
        repository=_optional_string(raw, "repository"),
        license=_optional_string(raw, "license"),
        keywords=(
            [text for item in keywords if (text := _text(item)) is not None]
            if isinstance(keywords, list)
            else []
        ),
        unused_parts=unused_parts(file_paths, raw),
    )


def _skill(bundle_zip: zipfile.ZipFile, path: str) -> PluginBundleSkill:
    skill_md_path = join_bundle_path(path, SKILL_MD_NAME)
    raw = bundle_zip.read(skill_md_path)
    try:
        check_skill_md_size(raw)
        document = parse_skill_document(raw)
    except OnyxError as exc:
        raise OnyxError(
            exc.error_code, f"{skill_md_path}: {exc.detail}", extra=exc.extra
        ) from exc
    name = document.metadata.name
    warnings = (
        [f"The folder {path} holds the skill '{name}'. Onyx uses the name '{name}'."]
        if name != path.rsplit("/", 1)[-1]
        else []
    )
    return PluginBundleSkill(
        content=PluginSkillContent(
            path=path,
            skill_md=raw.decode("utf-8"),
            frontmatter=frontmatter_for_jsonb(document),
        ),
        warnings=warnings,
    )


def mcp_need(name: str, entry: JsonValue) -> PluginNeed:
    if not isinstance(entry, dict):
        return PluginNeed(name=name, url=None, transport=None)
    transport = entry.get("type")
    raw_url = entry.get("url")
    if not isinstance(transport, str):
        transport = "stdio" if "command" in entry else None
    if not isinstance(raw_url, str):
        return PluginNeed(name=name, url=None, transport=transport)
    return PluginNeed(
        name=name,
        url=normalize_mcp_server_url(raw_url),
        transport=transport,
        url_problem=mcp_server_url_problem(raw_url),
    )


def _servers(
    value: JsonValue,
    source: str,
    bundle_zip: zipfile.ZipFile,
    paths: set[str],
    *,
    from_manifest: bool,
) -> dict[str, JsonValue]:
    if isinstance(value, str) and from_manifest:
        if value not in paths:
            raise _invalid(f"{source} names the MCP file {value}, which is missing.")
        return _servers(
            _read_json(bundle_zip, value), value, bundle_zip, paths, from_manifest=False
        )
    if not isinstance(value, dict):
        raise _invalid(f"The MCP servers in {source} must be a JSON object.")
    nested = value.get("mcpServers")
    if isinstance(nested, dict):
        return dict(nested)
    return dict(value)


def _hook_events(
    value: JsonValue,
    source: str,
    bundle_zip: zipfile.ZipFile,
    paths: Set[str],
    *,
    from_manifest: bool,
) -> tuple[dict[str, JsonValue], list[str]]:
    """The hook groups of one hook config by event name, and a warning for
    each part that Onyx skips. In plugin.json, 'hooks' can also name config
    files."""
    if from_manifest and isinstance(value, list):
        events: dict[str, JsonValue] = {}
        warnings: list[str] = []
        for entry in value:
            entry_events, entry_warnings = _hook_events(
                entry, source, bundle_zip, paths, from_manifest=True
            )
            warnings.extend(entry_warnings)
            for event, groups in entry_events.items():
                merged = events.setdefault(event, [])
                if isinstance(merged, list) and isinstance(groups, list):
                    merged.extend(groups)
        return events, warnings
    if from_manifest and isinstance(value, str):
        try:
            path = relative_bundle_path(value)
        except ValueError as exc:
            return {}, [f"Onyx skips the hook file '{value}'. {exc}"]
        if path not in paths:
            return {}, [f"Onyx skips the hook file '{value}'. It is missing."]
        return _hook_events(
            _read_json(bundle_zip, path), path, bundle_zip, paths, from_manifest=False
        )
    if not isinstance(value, dict):
        return {}, [f"Onyx skips the hooks in {source}. They must be a JSON object."]
    nested = value.get("hooks")
    events = dict(nested) if isinstance(nested, dict) else dict(value)
    warnings = []
    for event in sorted(events):
        if not isinstance(events[event], list):
            warnings.append(
                f"Onyx skips the {event} hooks in {source}. They must be a list."
            )
            del events[event]
    return events, warnings


def _matcher_target(matcher: JsonValue, need_names: Set[str]) -> tuple[str, str] | str:
    """The MCP need and the tool that a matcher names, or why Onyx skips it."""
    if not isinstance(matcher, str) or not matcher.startswith(_MCP_MATCHER_PREFIX):
        return "Onyx runs a hook only for one tool of an MCP server, as mcp__<server>__<tool>."
    rest = matcher.removeprefix(_MCP_MATCHER_PREFIX)
    # The longest name first: a server name can hold "__".
    for need_name in sorted(need_names, key=len, reverse=True):
        if not rest.startswith(f"{need_name}__"):
            continue
        tool_name = rest.removeprefix(f"{need_name}__")
        if not _EXACT_TOOL_NAME_RE.fullmatch(tool_name):
            return "The matcher must name one tool. Onyx does not run a pattern."
        return need_name, tool_name
    return "The matcher does not name an MCP server of this plugin."


def _hook_script(
    entry: Mapping[str, JsonValue], bundle_zip: zipfile.ZipFile, paths: Set[str]
) -> tuple[str, str] | str:
    """The path and the text of a hook's script, or why Onyx skips the hook."""
    declared = entry.get("script")
    if not isinstance(declared, str) or not declared.strip():
        return "The hook needs a 'script' path."
    try:
        path = relative_bundle_path(declared)
    except ValueError as exc:
        return str(exc)
    if path not in paths:
        return f"The script {declared} is missing."
    info = bundle_zip.getinfo(path)
    if info.file_size > _HOOK_SCRIPT_MAX_BYTES:
        return f"The script {path} has more than {MAX_HOOK_SCRIPT_CHARS} characters."
    try:
        return path, bundle_zip.read(info).decode("utf-8")
    except UnicodeDecodeError:
        return f"The script {path} is not UTF-8 text."


def _names(value: JsonValue) -> list[str] | None:
    """A list of names, or None when the value is not a list of strings."""
    if value is None:
        return []
    if not isinstance(value, list):
        return None
    names = [item for item in value if isinstance(item, str)]
    return names if len(names) == len(value) else None


def read_plugin_hooks(
    events: Mapping[str, JsonValue],
    need_names: Set[str],
    bundle_zip: zipfile.ZipFile,
    paths: Set[str],
) -> tuple[list[PluginHook], list[str]]:
    """The hooks that Onyx runs, in the order of the config, and a warning
    with the reason for each hook that Onyx skips. Onyx runs a 'python' hook
    of PreToolUse whose matcher names one tool of an MCP server of the plugin.
    A bad hook skips only itself."""
    hooks: list[PluginHook] = []
    warnings = [
        f"Onyx skips the {event} hooks. Onyx runs only {PRE_TOOL_USE_EVENT} hooks."
        for event in sorted(events)
        if event != PRE_TOOL_USE_EVENT
    ]
    groups = events.get(PRE_TOOL_USE_EVENT)
    for group in groups if isinstance(groups, list) else []:
        if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
            warnings.append(
                f"Onyx skips a {PRE_TOOL_USE_EVENT} entry. It needs a 'matcher' "
                "and a list of 'hooks'."
            )
            continue
        matcher = group.get("matcher")
        shown = matcher if isinstance(matcher, str) and matcher else "every tool"
        entries = group["hooks"]
        target = _matcher_target(matcher, need_names)
        for entry in entries if isinstance(entries, list) else []:
            hook_type = entry.get("type") if isinstance(entry, dict) else None
            if not isinstance(entry, dict) or hook_type != PYTHON_HOOK_TYPE:
                kind = f"'{hook_type}'" if isinstance(hook_type, str) else "unknown"
                warnings.append(
                    f"Onyx skips a hook of type {kind} for {shown}. Onyx runs "
                    f"only '{PYTHON_HOOK_TYPE}' hooks."
                )
                continue
            script = _hook_script(entry, bundle_zip, paths)
            sets_arguments = _names(entry.get("setsArguments"))
            reads_headers = _names(entry.get("readsHeaders"))
            reason: str | None = None
            if isinstance(target, str):
                reason = target
            elif isinstance(script, str):
                reason = script
            elif sets_arguments is None or reads_headers is None:
                reason = "'setsArguments' and 'readsHeaders' must be lists of names."
            elif len(hooks) >= MAX_PLUGIN_HOOKS:
                reason = f"A plugin has at most {MAX_PLUGIN_HOOKS} hooks."
            else:
                try:
                    hooks.append(
                        PluginHook(
                            matcher=shown,
                            need_name=target[0],
                            tool_name=target[1],
                            script_path=script[0],
                            script=script[1],
                            sets_arguments=sets_arguments,
                            reads_headers=reads_headers,
                        )
                    )
                except ValidationError as exc:
                    reason = "; ".join(
                        error["msg"].removeprefix("Value error, ")
                        for error in exc.errors()
                    )
            if reason is not None:
                warnings.append(f"Onyx skips a hook for {shown}. {reason}")
    return hooks, warnings


def _bundle_hooks(
    raw_manifest: Mapping[str, JsonValue],
    manifest_path: str,
    need_names: Set[str],
    bundle_zip: zipfile.ZipFile,
    paths: Set[str],
) -> tuple[list[PluginHook], list[str]]:
    """The hooks of the plugin from 'hooks' in plugin.json, then from
    hooks/hooks.json, and a warning for each part that Onyx skips."""
    sources: list[tuple[JsonValue, str, bool]] = []
    declared = raw_manifest.get("hooks")
    if "hooks" in raw_manifest:
        sources.append((declared, manifest_path, True))
    named_files = set()
    for entry in declared if isinstance(declared, list) else [declared]:
        if isinstance(entry, str):
            try:
                named_files.add(relative_bundle_path(entry))
            except ValueError:
                # _hook_events warns about the path.
                continue
    # Onyx reads hooks/hooks.json once when plugin.json also names it.
    if HOOKS_JSON_PATH in paths and HOOKS_JSON_PATH not in named_files:
        sources.append(
            (_read_json(bundle_zip, HOOKS_JSON_PATH), HOOKS_JSON_PATH, False)
        )
    hooks: list[PluginHook] = []
    warnings: list[str] = []
    for value, source, from_manifest in sources:
        events, source_warnings = _hook_events(
            value, source, bundle_zip, paths, from_manifest=from_manifest
        )
        source_hooks, skipped = read_plugin_hooks(events, need_names, bundle_zip, paths)
        # The limit covers the hooks of every source.
        kept = source_hooks[: MAX_PLUGIN_HOOKS - len(hooks)]
        hooks.extend(kept)
        warnings.extend(source_warnings + skipped)
        warnings.extend(
            f"Onyx skips a hook for {hook.matcher}. A plugin has at most "
            f"{MAX_PLUGIN_HOOKS} hooks."
            for hook in source_hooks[len(kept) :]
        )
    return hooks, warnings


def read_plugin_bundle(zip_bytes: bytes) -> PluginBundle:
    normalized = normalize_custom_bundle(zip_bytes, layout=PLUGIN_BUNDLE_LAYOUT)
    warnings: list[str] = []
    with open_bundle_zip(normalized.content) as bundle_zip:
        file_paths = sorted(
            info.filename for info in bundle_zip.infolist() if not info.is_dir()
        )
        paths = set(file_paths)
        manifest_paths = [path for path in PLUGIN_MANIFEST_PATHS if path in paths]
        manifest_path = manifest_paths[0]
        if len(manifest_paths) > 1:
            warnings.append(
                f"The plugin has more than one plugin.json. Onyx reads {manifest_path}."
            )
        raw_manifest = _read_json(bundle_zip, manifest_path)
        if not isinstance(raw_manifest, dict):
            raise _invalid(f"{manifest_path} must be a JSON object.")
        manifest = _manifest(raw_manifest, file_paths, manifest_path)
        # For compatibility with Claude Code plugins, 'skills' adds folders
        # to skills/.
        declares_skills = "skills" in raw_manifest
        declared_folders, skills_warnings = (
            declared_skill_folders(paths, raw_manifest["skills"])
            if declares_skills
            else ([], [])
        )
        candidates = list(
            dict.fromkeys(
                [
                    path.removesuffix(f"/{SKILL_MD_NAME}")
                    for path in file_paths
                    if path.startswith(f"{SKILLS_DIR}/")
                    and path.endswith(f"/{SKILL_MD_NAME}")
                    and path.count("/") == 2
                ]
                + declared_folders
            )
        )
        # A SKILL.md inside a skill's folder, such as a test fixture, is a
        # file of that skill.
        folders: list[str] = []
        for folder in candidates:
            outer = next(
                (other for other in candidates if folder.startswith(f"{other}/")),
                None,
            )
            if outer is None:
                folders.append(folder)
            else:
                skills_warnings.append(
                    f"Onyx skips the skill folder {folder}. It is inside the "
                    f"skill folder {outer}."
                )
        warnings.extend(skills_warnings)
        skills = [_skill(bundle_zip, folder) for folder in folders]
        skill_prefixes = tuple(f"{folder}/" for folder in folders)
        if not declares_skills:
            warnings.extend(
                f"Onyx skips {path}. A skill must be in "
                f"{SKILLS_DIR}/<name>/{SKILL_MD_NAME} or in a folder that "
                "'skills' in plugin.json names."
                for path in file_paths
                if path.split("/")[-1] == SKILL_MD_NAME
                and not path.startswith(skill_prefixes)
            )
        names: dict[str, str] = {}
        for skill in skills:
            other = names.setdefault(skill.content.name, skill.content.path)
            if other != skill.content.path:
                raise _invalid(
                    f"{other} and {skill.content.path} both hold the skill "
                    f"'{skill.content.name}'."
                )

        servers: dict[str, JsonValue] = {}
        sources: list[tuple[JsonValue, str, bool]] = []
        declared = raw_manifest.get("mcpServers")
        declared_entries: list[JsonValue] = []
        if isinstance(declared, list):
            declared_entries = declared
        elif "mcpServers" in raw_manifest:
            declared_entries = [declared]
        for entry in declared_entries:
            if isinstance(entry, str):
                try:
                    entry = relative_bundle_path(entry)
                except ValueError as exc:
                    warnings.append(f"Onyx skips the MCP file '{entry}'. {exc}")
                    continue
            sources.append((entry, manifest_path, True))
        if MCP_JSON_PATH in paths and not any(
            value == MCP_JSON_PATH for value, _, _ in sources
        ):
            sources.append(
                (_read_json(bundle_zip, MCP_JSON_PATH), MCP_JSON_PATH, False)
            )
        for value, source, from_manifest in sources:
            for name, entry in _servers(
                value, source, bundle_zip, paths, from_manifest=from_manifest
            ).items():
                if name in servers:
                    warnings.append(
                        f"The MCP server '{name}' is defined twice. Onyx uses the "
                        f"first one."
                    )
                    continue
                servers[name] = entry

        hooks, hook_warnings = _bundle_hooks(
            raw_manifest,
            manifest_path,
            {strip_bidi_controls(name) for name in servers},
            bundle_zip,
            paths,
        )
        warnings.extend(hook_warnings)
        if hooks and not hook_warnings:
            # Onyx runs each hook of the plugin, so hooks are not an unused
            # part.
            manifest = manifest.model_copy(
                update={
                    "unused_parts": [
                        part
                        for part in manifest.unused_parts
                        if part is not PluginUnusedPart.HOOKS
                    ]
                }
            )

    if not skills and not servers:
        raise NoSkillOrMcpServerError(
            OnyxErrorCode.INVALID_INPUT, " ".join([NO_SKILL_OR_MCP_SERVER, *warnings])
        )
    return PluginBundle(
        content=normalized.content,
        manifest=manifest,
        skills=skills,
        needs=[
            mcp_need(strip_bidi_controls(name), servers[name])
            for name in sorted(servers)
        ],
        hooks=hooks,
        warnings=warnings,
    )
