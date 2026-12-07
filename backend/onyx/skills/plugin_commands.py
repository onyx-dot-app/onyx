"""Turn a plugin's commands into skills.

A Claude Code command is a markdown prompt in ``commands/<name>.md``, with
optional frontmatter (``description``, ``argument-hint``). Onyx loads each one
as a skill named after the file: the bundle gets a generated
``onyx-commands/<name>/SKILL.md``, so the skill loads like any other.
"""

import io
import zipfile
from collections.abc import Collection, Mapping
from typing import Final

from onyx.error_handling.exceptions import OnyxError
from onyx.skills.bundle import SKILL_MD_NAME, build_skill_md, check_skill_md_size
from onyx.skills.metadata import parse_skill_md_frontmatter
from onyx.skills.naming import name_error

COMMANDS_DIR: Final = "commands"
# The bundle folder of the generated skills. Onyx writes it on every read, so
# files that an upload puts there are replaced.
COMMAND_SKILLS_DIR: Final = "onyx-commands"
_ARGUMENTS_PLACEHOLDER: Final = "$ARGUMENTS"
_ZIP_DATE_TIME: Final = (1980, 1, 1, 0, 0, 0)


def command_skill_folder(name: str) -> str:
    return f"{COMMAND_SKILLS_DIR}/{name}"


def _command_skill_md(
    name: str, raw: bytes, plugin_name: str
) -> tuple[str | None, str | None]:
    """The generated SKILL.md of a command, or a warning when Onyx skips it."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None, f"Onyx skips the command '{name}'. It is not UTF-8 text."
    frontmatter: dict[object, object] = {}
    body = text
    if text.startswith("---"):
        try:
            frontmatter, body = parse_skill_md_frontmatter(raw)
        except OnyxError as exc:
            return None, f"Onyx skips the command '{name}'. {exc.detail}"
    description = frontmatter.get("description")
    if not isinstance(description, str) or not description.strip():
        description = f"The /{name} command of the {plugin_name} plugin."
    argument_hint = frontmatter.get("argument-hint")
    if isinstance(argument_hint, str) and argument_hint.strip():
        description = f"{description.strip()} Arguments: {argument_hint.strip()}"
    instructions = body.strip()
    if _ARGUMENTS_PLACEHOLDER in instructions:
        instructions = (
            f"In these instructions, `{_ARGUMENTS_PLACEHOLDER}` is the text that "
            f"the user gave with the request.\n\n{instructions}"
        )
    try:
        skill_md = build_skill_md(
            name=name, description=description, instructions_markdown=instructions
        )
        check_skill_md_size(skill_md.encode("utf-8"))
    except OnyxError as exc:
        return None, f"Onyx skips the command '{name}'. {exc.detail}"
    return skill_md, None


def command_skill_files(
    files: Mapping[str, bytes], skill_names: Collection[str], plugin_name: str
) -> tuple[dict[str, bytes], list[str]]:
    """The generated SKILL.md files for the commands in ``files``, by bundle
    path, and a warning for each command Onyx skips. A command whose name a
    skill of the plugin already uses is skipped: the skill wins."""
    generated: dict[str, bytes] = {}
    warnings: list[str] = []
    seen: dict[str, str] = {}
    for path in sorted(files):
        if not path.startswith(f"{COMMANDS_DIR}/") or not path.endswith(".md"):
            continue
        name = path.rsplit("/", 1)[-1].removesuffix(".md")
        if (error := name_error(name, f"command name '{name}'")) is not None:
            warnings.append(f"Onyx skips {path}. {error}")
            continue
        if name in skill_names:
            warnings.append(
                f"Onyx skips the command '{name}'. A skill of the plugin has that name."
            )
            continue
        if name in seen:
            warnings.append(
                f"Onyx skips {path}. {seen[name]} already holds the command '{name}'."
            )
            continue
        skill_md, warning = _command_skill_md(name, files[path], plugin_name)
        if warning is not None:
            warnings.append(warning)
            continue
        seen[name] = path
        generated[f"{command_skill_folder(name)}/{SKILL_MD_NAME}"] = (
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
