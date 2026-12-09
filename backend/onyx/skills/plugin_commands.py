"""Turn a plugin's commands into skills.

A Claude Code command is a markdown prompt in ``commands/<name>.md``, with
optional frontmatter (``description``, ``argument-hint``). Onyx loads each one
as the skill ``command-<name>``, so a skill and a command of one name get
different names: the bundle gets a generated
``onyx-commands/command-<name>/SKILL.md``, and the skill loads like any other.
A name that another command already has, or that is longer than a skill name
can be, is cut to fit and gets a suffix of hex characters from the command's
path, longer when that name is also taken. A skill that has the name of a
command skill, such as ``command-review``, makes the bundle invalid.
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
from onyx.skills.models import SKILL_NAME_MAX_LENGTH
from onyx.skills.naming import name_error, suffixed_names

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


def _command_skill_md(
    name: str, skill_name: str, raw: bytes, plugin_name: str
) -> tuple[str | None, str | None]:
    """The generated SKILL.md of a command, or a warning when Onyx skips it."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None, f"Onyx skips the command '{name}'. It is not UTF-8 text."
    if _PLUGIN_ROOT_VARIABLE in text:
        return None, (
            f"Onyx skips the command '{name}'. It uses the plugin's files through "
            f"{_PLUGIN_ROOT_VARIABLE}, and Onyx does not give commands those files."
        )
    frontmatter: dict[object, object] = {}
    body = text
    argument_hint: str | None = None
    if text.startswith("---"):
        try:
            frontmatter, body, argument_hint = _frontmatter(text)
        except OnyxError as exc:
            return None, f"Onyx skips the command '{name}'. {exc.detail}"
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
    try:
        skill_md = build_skill_md(
            name=skill_name,
            description=description,
            instructions_markdown=instructions,
        )
        check_skill_md_size(skill_md.encode("utf-8"))
    except OnyxError as exc:
        return None, f"Onyx skips the command '{name}'. {exc.detail}"
    return skill_md, None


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


def command_skill_files(
    files: Mapping[str, bytes], plugin_name: str
) -> tuple[dict[str, bytes], list[str]]:
    """The generated SKILL.md files for the commands in ``files``, by bundle
    path, and a warning for each command Onyx skips. Each skill folder has
    the name of its skill."""
    generated: dict[str, bytes] = {}
    warnings: list[str] = []
    skill_names: set[str] = set()
    for path in sorted(files):
        if not path.startswith(f"{COMMANDS_DIR}/") or not path.endswith(".md"):
            continue
        name = path.rsplit("/", 1)[-1].removesuffix(".md")
        if (error := name_error(name, f"command name '{name}'")) is not None:
            warnings.append(f"Onyx skips {path}. {error}")
            continue
        skill_name = f"{_COMMAND_SKILL_PREFIX}{name}"
        if skill_name in skill_names or len(skill_name) > SKILL_NAME_MAX_LENGTH:
            skill_name = next(
                candidate
                for candidate in suffixed_names(skill_name, path)
                if candidate not in skill_names
            )
        skill_md, warning = _command_skill_md(
            name, skill_name, files[path], plugin_name
        )
        if warning is not None:
            warnings.append(warning)
            continue
        skill_names.add(skill_name)
        generated[f"{command_skill_folder(skill_name)}/{SKILL_MD_NAME}"] = (
            skill_md or ""
        ).encode("utf-8")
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
