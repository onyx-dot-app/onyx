import json
import zipfile
from collections.abc import Iterable, Mapping, Set
from typing import Final

from pydantic import JsonValue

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
from onyx.skills.plugin_commands import (
    COMMAND_SKILLS_DIR,
    COMMANDS_DIR,
    command_skill_files,
    command_skill_folder,
    with_command_skills,
)
from onyx.skills.plugin_hooks import read_plugin_hooks
from onyx.utils.url import mcp_server_url_problem, normalize_mcp_server_url

MCP_JSON_PATH: Final = ".mcp.json"
_JSON_MAX_BYTES: Final = 1024 * 1024
NO_SKILL_OR_MCP_SERVER: Final = (
    "This plugin has no skill, command, hook or MCP server that Onyx uses. "
    f"Onyx uses skills in {SKILLS_DIR}/<name>/{SKILL_MD_NAME} or in the folders "
    f"that 'skills' in plugin.json names, commands in {COMMANDS_DIR}/, command "
    f"hooks, and MCP servers in {MCP_JSON_PATH} or plugin.json."
)
_SKILLS_FIELD_SHAPE: Final = "Onyx skips a 'skills' value that is not a folder path."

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
    """The bundle has no skill, command, supported hook or MCP server. The
    detail starts with ``NO_SKILL_OR_MCP_SERVER`` and goes on with the
    warnings."""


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


def _commands_and_hooks(
    bundle_zip: zipfile.ZipFile,
    file_paths: list[str],
    raw_manifest: dict[str, JsonValue],
    manifest_path: str,
    plugin_name: str,
) -> tuple[dict[str, bytes], list[PluginHook], list[str]]:
    """The generated command skill files, the hook entries, and a warning for
    each command or hook part that Onyx skips."""
    commands, warnings = command_skill_files(
        {
            path: bundle_zip.read(path)
            for path in file_paths
            if path.startswith(f"{COMMANDS_DIR}/") and path.endswith(".md")
        },
        plugin_name,
    )

    def read_hook_json(path: str) -> JsonValue:
        try:
            return _read_json(bundle_zip, path)
        except OnyxError as exc:
            raise ValueError(exc.detail) from exc

    hooks, hook_warnings = read_plugin_hooks(
        raw_manifest, set(file_paths), read_hook_json, manifest_path
    )
    return commands, hooks, [*warnings, *hook_warnings]


def read_plugin_bundle(zip_bytes: bytes, *, stored: bool = False) -> PluginBundle:
    """Read a plugin bundle. A ``stored`` bundle was saved before, so it can
    have a root file that new uploads cannot have."""
    normalized = normalize_custom_bundle(
        zip_bytes, layout=PLUGIN_BUNDLE_LAYOUT, allow_reserved_root_file=stored
    )
    warnings: list[str] = []
    with open_bundle_zip(normalized.content) as bundle_zip:
        all_paths = sorted(
            info.filename for info in bundle_zip.infolist() if not info.is_dir()
        )
        # Generated command skills are rebuilt below, so a stored bundle reads
        # the same as its upload.
        file_paths = [
            path for path in all_paths if not path.startswith(f"{COMMAND_SKILLS_DIR}/")
        ]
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

        commands, hooks, part_warnings = _commands_and_hooks(
            bundle_zip,
            file_paths,
            raw_manifest,
            manifest_path,
            manifest.name,
        )
        warnings.extend(part_warnings)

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

    content = normalized.content
    if commands or len(all_paths) != len(file_paths):
        content, command_skills = _with_command_skills(content, commands, stored)
        skills.extend(command_skills)
    names: dict[str, str] = {}
    for skill in skills:
        other = names.setdefault(skill.content.name, skill.content.path)
        if other != skill.content.path:
            raise _invalid(
                f"{other} and {skill.content.path} both hold the skill "
                f"'{skill.content.name}'."
            )
    if not skills and not servers and not any(hook.supported for hook in hooks):
        raise NoSkillOrMcpServerError(
            OnyxErrorCode.INVALID_INPUT, " ".join([NO_SKILL_OR_MCP_SERVER, *warnings])
        )
    return PluginBundle(
        content=content,
        manifest=_without_used_parts(manifest, bool(commands), hooks),
        skills=skills,
        hooks=hooks,
        needs=[
            mcp_need(strip_bidi_controls(name), servers[name])
            for name in sorted(servers)
        ],
        warnings=warnings,
    )


def _with_command_skills(
    content: bytes, commands: Mapping[str, bytes], stored: bool
) -> tuple[bytes, list[PluginBundleSkill]]:
    """The bundle with the generated command skills, and those skills."""
    # The generated files must keep the bundle within the upload limits, or
    # the stored bundle cannot be read again.
    content = normalize_custom_bundle(
        with_command_skills(content, commands),
        layout=PLUGIN_BUNDLE_LAYOUT,
        allow_reserved_root_file=stored,
    ).content
    with open_bundle_zip(content) as bundle_zip:
        skills = [
            _skill(bundle_zip, command_skill_folder(path.split("/")[1]))
            for path in sorted(commands)
        ]
    return content, skills


def _without_used_parts(
    manifest: PluginManifest, has_commands: bool, hooks: list[PluginHook]
) -> PluginManifest:
    """The manifest without commands and hooks in its unused parts when Onyx
    uses them."""
    used_parts = {
        *([PluginUnusedPart.COMMANDS] if has_commands else []),
        *([PluginUnusedPart.HOOKS] if any(hook.supported for hook in hooks) else []),
    }
    if not used_parts:
        return manifest
    return manifest.model_copy(
        update={
            "unused_parts": [
                part for part in manifest.unused_parts if part not in used_parts
            ]
        }
    )
