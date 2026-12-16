"""Turn a plugin's commands into skills.

A Claude Code command is a markdown prompt in ``commands/<name>.md``, with
optional frontmatter (``description``, ``argument-hint``). Onyx loads each one
as the skill ``command-<name>``, so a skill and a command of one name get
different names: the bundle gets a generated
``onyx-commands/command-<name>/SKILL.md``, and the skill loads like any other.
A name that another command already has, or that is longer than a skill name
can be, is cut to fit and gets a suffix of hex characters from the command's
path (``skills/naming.py:unique_names``), so a command whose name is free
keeps it. A skill that has the name of a command skill, such as
``command-review``, makes the bundle invalid.
"""

import io
import json
import re
import zipfile
from collections.abc import Mapping
from typing import Final

from onyx.error_handling.exceptions import OnyxError
from onyx.skills.bundle import SKILL_MD_NAME, build_skill_md, check_skill_md_size
from onyx.skills.metadata import parse_skill_md_frontmatter
from onyx.skills.naming import name_error, unique_names

COMMANDS_DIR: Final = "commands"
# The bundle folder of the generated command skills.
COMMAND_SKILLS_DIR: Final = "onyx-commands"
_COMMAND_SKILL_PREFIX: Final = "command-"
_ARGUMENTS_PLACEHOLDER: Final = "$ARGUMENTS"
_PLUGIN_ROOT_VARIABLE: Final = "CLAUDE_PLUGIN_ROOT"
# Authors often write `argument-hint: [pr-number] [priority]` without quotes,
# which is not valid YAML or parses as a list. Onyx keeps the text as written.
_ARGUMENT_HINT_LINE: Final = re.compile(
    r"^argument-hint:[ \t]*(.*?)[ \t]*$", re.MULTILINE
)
_ZIP_DATE_TIME: Final = (1980, 1, 1, 0, 0, 0)


def command_skill_folder(folder: str) -> str:
    """The bundle folder of a generated command skill. Onyx writes the
    ``COMMAND_SKILLS_DIR`` folder on every read, so files that an upload puts
    there are replaced."""
    return f"{COMMAND_SKILLS_DIR}/{folder}"


def _command_skill_parts(
    name: str, text: str, plugin_name: str
) -> tuple[str, str] | str:
    """The description and instructions of a command, or the warning when
    Onyx skips it."""
    frontmatter: dict[object, object] = {}
    body = text
    argument_hint: str | None = None
    if text.startswith("---"):
        try:
            frontmatter, body, argument_hint = _frontmatter(text)
        except OnyxError as exc:
            return f"Onyx skips the command '{name}'. {exc.detail}"
    description = frontmatter.get("description")
    if not isinstance(description, str) or not description.strip():
        description = f"The /{name} command of the {plugin_name} plugin."
    if argument_hint:
        description = f"{description.strip()} Arguments: {argument_hint}"
    instructions = body.strip()
    if _ARGUMENTS_PLACEHOLDER in instructions:
        instructions = (
            f"In these instructions, `{_ARGUMENTS_PLACEHOLDER}` is the text that "
            f"the user gave with the request.\n\n{instructions}"
        )
    return description, instructions


def _frontmatter(text: str) -> tuple[dict[object, object], str, str | None]:
    """A command's frontmatter, body and argument hint. When the YAML gives no
    text hint, the hint is the text of its line, so an unquoted `[arg]`
    neither fails the parse nor becomes a list."""
    try:
        parsed = parse_skill_md_frontmatter(text.encode("utf-8"))
    except OnyxError:
        parsed = None
    if parsed is not None:
        frontmatter, body = parsed
        parsed_hint = frontmatter.get("argument-hint")
        if parsed_hint is None:
            return frontmatter, body, None
        if isinstance(parsed_hint, str):
            return frontmatter, body, parsed_hint.strip() or None
    header = text.split("\n---", 1)[0]
    match = _ARGUMENT_HINT_LINE.search(header)
    hint = match.group(1).strip() if match else None
    if match and hint:
        if len(hint) >= 2 and hint[0] == hint[-1] and hint[0] in "\"'":
            hint = hint[1:-1].strip()
        text = (
            text[: match.start()]
            + f"argument-hint: {json.dumps(hint)}"
            + text[match.end() :]
        )
    frontmatter, body = parse_skill_md_frontmatter(text.encode("utf-8"))
    return frontmatter, body, hint or None


def _plugin_root_warning(names: list[str]) -> str:
    """The one warning of a plugin for the commands that Onyx skips because
    they use the plugin's files."""
    if len(names) == 1:
        return (
            f"Onyx skips the command '{names[0]}'. It uses the plugin's files "
            f"through {_PLUGIN_ROOT_VARIABLE}, and Onyx does not give commands "
            "those files."
        )
    return (
        f"Onyx skips {len(names)} commands that use the plugin's files through "
        f"{_PLUGIN_ROOT_VARIABLE}, because Onyx does not give commands those "
        f"files: {', '.join(sorted(names))}."
    )


def command_skill_files(
    files: Mapping[str, bytes], plugin_name: str
) -> tuple[dict[str, bytes], list[str]]:
    """The generated SKILL.md files for the commands in ``files``, by bundle
    path, and the warnings for the commands Onyx skips: one for all the
    commands that use the plugin's files, and one for each other command.
    Each skill folder has the name of its skill."""
    commands: list[tuple[str, str, str, str]] = []
    warnings: list[str] = []
    plugin_root_commands: list[str] = []
    for path in sorted(files):
        if not path.startswith(f"{COMMANDS_DIR}/") or not path.endswith(".md"):
            continue
        name = path.rsplit("/", 1)[-1].removesuffix(".md")
        if (error := name_error(name, f"command name '{name}'")) is not None:
            warnings.append(f"Onyx skips {path}. {error}")
            continue
        try:
            text = files[path].decode("utf-8")
        except UnicodeDecodeError:
            warnings.append(f"Onyx skips the command '{name}'. It is not UTF-8 text.")
            continue
        if _PLUGIN_ROOT_VARIABLE in text:
            plugin_root_commands.append(name)
            continue
        parts = _command_skill_parts(name, text, plugin_name)
        if isinstance(parts, str):
            warnings.append(parts)
            continue
        commands.append((path, name, *parts))
    if plugin_root_commands:
        warnings.append(_plugin_root_warning(plugin_root_commands))
    skill_names = unique_names(
        [(f"{_COMMAND_SKILL_PREFIX}{name}", path) for path, name, _, _ in commands]
    )
    generated: dict[str, bytes] = {}
    for (_, name, description, instructions), skill_name in zip(
        commands, skill_names, strict=True
    ):
        try:
            skill_md = build_skill_md(
                name=skill_name,
                description=description,
                instructions_markdown=instructions,
            ).encode("utf-8")
            check_skill_md_size(skill_md)
        except OnyxError as exc:
            warnings.append(f"Onyx skips the command '{name}'. {exc.detail}")
            continue
        generated[f"{command_skill_folder(skill_name)}/{SKILL_MD_NAME}"] = skill_md
    return generated, warnings


def with_command_skills(zip_bytes: bytes, generated: Mapping[str, bytes]) -> bytes:
    """The bundle with the files under ``COMMAND_SKILLS_DIR`` replaced by
    ``generated``. Other entries are copied as they are, so the result is the
    same for the same input."""
    output = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(zip_bytes)) as source,
        zipfile.ZipFile(output, mode="w", compression=zipfile.ZIP_DEFLATED) as target,
    ):
        for info in source.infolist():
            if info.filename.startswith(f"{COMMAND_SKILLS_DIR}/"):
                continue
            target.writestr(info, source.read(info))
        for path in sorted(generated):
            info = zipfile.ZipInfo(path, date_time=_ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            target.writestr(info, generated[path])
    return output.getvalue()
