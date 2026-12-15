"""Custom skill bundle validation and helpers."""

from __future__ import annotations

import hashlib
import io
import stat
import sys
import zipfile
import zlib
from collections.abc import Callable, Collection, Iterable, Mapping
from contextlib import ExitStack
from copy import copy
from itertools import pairwise
from typing import IO, Final, Literal

from pydantic import BaseModel, ConfigDict

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_processing.zip_limits import (
    ZipDirectoryLimitError,
    open_zip_within_directory_limit,
    read_zip_member,
)
from onyx.skills.metadata import (
    parse_skill_document,
    parse_skill_md_frontmatter,
    serialize_skill_md,
    split_skill_md,
    with_skill_md_name,
)
from onyx.skills.models import (
    BundleLayout,
    CustomSkillBundleContents,
    FileChange,
    PluginFileEntry,
    SkillBundleFile,
)

_MIB: Final[int] = 1024 * 1024

DEFAULT_PER_FILE_MAX_BYTES: Final[int] = 25 * _MIB
DEFAULT_TOTAL_MAX_BYTES: Final[int] = 100 * _MIB
DEFAULT_ZIP_MAX_BYTES: Final[int] = 25 * _MIB
SKILL_MD_MAX_BYTES: Final[int] = 256 * 1024
# Saved bundles are read up to this many ZIP bytes; before the ZIP limit, uploads
# were capped at the expanded total.
STORED_ZIP_MAX_BYTES: Final[int] = DEFAULT_TOTAL_MAX_BYTES
# The ZIP file list limits also bound how many entries a bundle holds. Saved
# bundles can predate the upload limit, so they get a larger one.
ZIP_DIRECTORY_MAX_BYTES: Final[int] = 1 * _MIB
STORED_ZIP_DIRECTORY_MAX_BYTES: Final[int] = 4 * _MIB
ZIP_FILE_RECORD_BYTES: Final[int] = 46

SkillBundleLimit = Literal[
    "zip_bytes",
    "zip_metadata_bytes",
    "file_bytes",
    "total_bytes",
    "skill_md_bytes",
]

SKILL_MD_NAME: Final[str] = "SKILL.md"
TEMPLATE_SUFFIX: Final[str] = ".template"

_ZIP_UNIX_CREATE_SYSTEM: Final[int] = 3

_IGNORED_BUNDLE_FILE_NAMES: Final[frozenset[str]] = frozenset(
    {".DS_Store", "Thumbs.db"}
)
# The sandbox writes the installed version here (guestd SkillVersionFile).
RESERVED_BUNDLE_ROOT_FILE: Final[str] = ".version"


SKILL_BUNDLE_LAYOUT: Final = BundleLayout(
    markers=(SKILL_MD_NAME,),
    missing_detail="SKILL.md missing at bundle root or directly inside one "
    "top-level directory",
    outside_detail="bundle contains files outside the directory containing SKILL.md",
)
PLUGIN_MANIFEST_PATHS: Final = (
    ".claude-plugin/plugin.json",
    ".codex-plugin/plugin.json",
    "plugin.json",
)
PLUGIN_BUNDLE_LAYOUT: Final = BundleLayout(
    markers=PLUGIN_MANIFEST_PATHS,
    missing_detail="The plugin has no .claude-plugin/plugin.json, "
    ".codex-plugin/plugin.json or plugin.json at the zip root or directly "
    "inside one top-level folder.",
    outside_detail="The zip contains files outside the folder that holds plugin.json.",
)


class NormalizedSkillBundle(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    content: bytes
    source_directory: str | None


def _bundle_limit_error(
    limit: SkillBundleLimit, limit_value: int, detail: str
) -> OnyxError:
    return OnyxError(
        OnyxErrorCode.PAYLOAD_TOO_LARGE,
        detail,
        extra={"limit": limit, "limit_value": limit_value},
    )


def _zip_too_large_error(max_bytes: int) -> OnyxError:
    return _bundle_limit_error(
        "zip_bytes",
        max_bytes,
        f"Skill bundle zip exceeds the {max_bytes // (1024 * 1024)} MiB limit.",
    )


def bundle_total_too_large_error(max_bytes: int) -> OnyxError:
    return _bundle_limit_error(
        "total_bytes",
        max_bytes,
        f"bundle exceeds {max_bytes // _MIB} MiB uncompressed",
    )


def bundle_file_list_too_large_error(max_bytes: int) -> OnyxError:
    return _bundle_limit_error(
        "zip_metadata_bytes",
        max_bytes,
        f"Skill bundle file list exceeds the {max_bytes // _MIB} MiB limit.",
    )


def check_skill_md_size(raw_skill_md: bytes) -> None:
    """Refuse a SKILL.md that a new version cannot store."""
    if len(raw_skill_md) > SKILL_MD_MAX_BYTES:
        raise _bundle_limit_error(
            "skill_md_bytes",
            SKILL_MD_MAX_BYTES,
            f"SKILL.md exceeds the {SKILL_MD_MAX_BYTES // 1024} KiB limit. "
            "Split it into several files and link them from SKILL.md.",
        )
    # A Postgres text column cannot hold NUL.
    if b"\x00" in raw_skill_md:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "SKILL.md cannot contain a NUL character. Remove it and try again.",
        )


def read_bundle_file(
    bundle_file: IO[bytes],
    *,
    filename: str | None = None,
    max_bytes: int | None = None,
) -> bytes:
    """Read a bundle stream without buffering an arbitrarily large body."""
    is_raw_file = filename is not None and not filename.lower().endswith(".zip")
    if max_bytes is None:
        max_bytes = DEFAULT_PER_FILE_MAX_BYTES if is_raw_file else DEFAULT_ZIP_MAX_BYTES
    data = bundle_file.read(max_bytes + 1)
    if len(data) > max_bytes:
        if is_raw_file:
            raise _bundle_limit_error(
                "file_bytes", max_bytes, f"file '{filename}' exceeds the per-file limit"
            )
        raise _zip_too_large_error(max_bytes)
    return data


def open_bundle_zip(
    zip_bytes: bytes, max_directory_bytes: int = STORED_ZIP_DIRECTORY_MAX_BYTES
) -> zipfile.ZipFile:
    try:
        return open_zip_within_directory_limit(zip_bytes, max_directory_bytes)
    except ZipDirectoryLimitError as exc:
        raise bundle_file_list_too_large_error(max_directory_bytes) from exc


def strip_skill_md_frontmatter(content: str) -> str:
    try:
        _, instructions_markdown = split_skill_md(content.encode("utf-8"))
    except OnyxError:
        return content.strip()
    return instructions_markdown.strip()


def read_stored_bundle(zip_bytes: bytes) -> tuple[str, list[SkillBundleFile]]:
    """The whole root SKILL.md of a stored bundle, frontmatter included, and
    its other files, sorted by path."""
    try:
        zf = open_bundle_zip(zip_bytes)
    except zipfile.BadZipFile as exc:
        raise OnyxError(
            OnyxErrorCode.INTERNAL_ERROR,
            "Stored skill bundle is not a valid zip.",
        ) from exc

    with zf:
        try:
            raw_skill_md = zf.read(SKILL_MD_NAME)
        except KeyError as exc:
            raise OnyxError(
                OnyxErrorCode.INTERNAL_ERROR,
                "Stored skill bundle is missing SKILL.md.",
            ) from exc
        # A damaged member fails its CRC or decompression only when read.
        except (zipfile.BadZipFile, zlib.error) as exc:
            raise OnyxError(
                OnyxErrorCode.INTERNAL_ERROR,
                "Stored skill bundle SKILL.md is unreadable.",
            ) from exc
        files: list[SkillBundleFile] = []
        for info in zf.infolist():
            if info.is_dir():
                continue
            normalized = _validated_bundle_path(info)
            if normalized == SKILL_MD_NAME or is_ignored_bundle_path(normalized):
                continue
            files.append(SkillBundleFile(path=normalized, size=info.file_size))

    try:
        skill_md = raw_skill_md.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise OnyxError(
            OnyxErrorCode.INTERNAL_ERROR,
            "Stored skill bundle SKILL.md must be UTF-8 encoded.",
        ) from exc
    return skill_md, sorted(files, key=lambda entry: entry.path)


# Larger files are not shown as text; the ZIP download has them.
SHOWN_FILE_MAX_BYTES: Final[int] = 1 * _MIB


def read_stored_bundle_text(zip_bytes: bytes, path: str) -> str | None:
    """One file of a stored bundle as text. None when the file is binary or
    larger than ``SHOWN_FILE_MAX_BYTES``; NOT_FOUND when no file has the path."""
    with open_bundle_zip(zip_bytes) as zf:
        info = next(
            (
                info
                for info in zf.infolist()
                if not info.is_dir() and _validated_bundle_path(info) == path
            ),
            None,
        )
        if info is None or is_ignored_bundle_path(path):
            raise OnyxError(OnyxErrorCode.NOT_FOUND, f"No file '{path}' in the skill.")
        if info.file_size > SHOWN_FILE_MAX_BYTES:
            return None
        try:
            data = zf.read(info)
        except (zipfile.BadZipFile, zlib.error) as exc:
            raise OnyxError(
                OnyxErrorCode.INTERNAL_ERROR, f"Stored file '{path}' is unreadable."
            ) from exc
    return shown_file_text(data)


def shown_file_text(data: bytes) -> str | None:
    """A file's text as a skill page shows it. None when the file is binary.
    The caller checks ``SHOWN_FILE_MAX_BYTES`` before it reads the file."""
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def inspect_custom_bundle(zip_bytes: bytes) -> CustomSkillBundleContents:
    skill_md, files = read_stored_bundle(zip_bytes)
    return CustomSkillBundleContents(
        instructions_markdown=strip_skill_md_frontmatter(skill_md), files=files
    )


def custom_bundle_contents_from_stored(
    skill_md: str, file_manifest: Iterable[PluginFileEntry]
) -> CustomSkillBundleContents:
    """The same contents as ``inspect_custom_bundle``, from the SKILL.md text
    and file list a version stores in the database."""
    return CustomSkillBundleContents(
        instructions_markdown=strip_skill_md_frontmatter(skill_md),
        files=[
            file
            for file in bundle_files_from_manifest(file_manifest)
            if file.path != SKILL_MD_NAME
        ],
    )


def bundle_files_from_manifest(
    file_manifest: Iterable[PluginFileEntry],
) -> list[SkillBundleFile]:
    return [
        SkillBundleFile(path=entry.path, size=entry.size)
        for entry in sorted(file_manifest, key=lambda entry: entry.path)
        if not is_ignored_bundle_path(entry.path)
    ]


def read_custom_bundle_instructions(zip_bytes: bytes) -> str:
    return inspect_custom_bundle(zip_bytes).instructions_markdown


def build_skill_md(
    *,
    name: str,
    description: str,
    instructions_markdown: str,
) -> str:
    name = name.strip()
    description = description.strip()
    instructions_markdown = instructions_markdown.strip()
    if not name:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Skill name cannot be empty.")
    if not description:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Skill description cannot be empty.",
        )
    if not instructions_markdown:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Skill instructions cannot be empty.",
        )

    skill_md = serialize_skill_md(
        {"name": name, "description": description},
        instructions_markdown,
    )
    parse_skill_document(skill_md.encode("utf-8"))
    return skill_md


def build_single_file_bundle(filename: str, content: bytes) -> bytes:
    info = zipfile.ZipInfo(filename=filename)
    _validated_bundle_path(info)
    info.compress_type = zipfile.ZIP_DEFLATED
    output = io.BytesIO()
    with zipfile.ZipFile(output, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(info, content)
    return output.getvalue()


def rewrite_custom_bundle_skill_md(
    zip_bytes: bytes,
    *,
    canonical_name: str,
    description: str,
    instructions_markdown: str,
) -> bytes:
    """Return a new custom bundle with root SKILL.md replaced.

    Existing supporting files and optional frontmatter metadata are copied
    through unchanged. The resulting archive is structurally normalized before
    it is returned to callers for storage.
    """
    base_skill_md = build_skill_md(
        name=canonical_name,
        description=description,
        instructions_markdown=instructions_markdown,
    ).encode("utf-8")
    if len(base_skill_md) > DEFAULT_PER_FILE_MAX_BYTES:
        raise _bundle_limit_error(
            "file_bytes",
            DEFAULT_PER_FILE_MAX_BYTES,
            f"file '{SKILL_MD_NAME}' exceeds "
            f"{DEFAULT_PER_FILE_MAX_BYTES // (1024 * 1024)} MiB",
        )

    def new_skill_md_for(original_skill_md: bytes) -> bytes:
        frontmatter, _ = parse_skill_md_frontmatter(original_skill_md)
        frontmatter["name"] = canonical_name
        frontmatter["description"] = description
        return serialize_skill_md(frontmatter, instructions_markdown).encode("utf-8")

    return _replace_bundle_skill_md(zip_bytes, new_skill_md_for)


def rename_bundle_skill_md(zip_bytes: bytes, canonical_name: str) -> bytes:
    """Return the bundle with only the root SKILL.md frontmatter ``name``
    changed. The rest of SKILL.md is kept as uploaded."""
    return _replace_bundle_skill_md(
        zip_bytes,
        lambda original: with_skill_md_name(
            original.decode("utf-8"), canonical_name
        ).encode("utf-8"),
    )


def _replace_bundle_skill_md(
    zip_bytes: bytes,
    new_skill_md_for: Callable[[bytes], bytes],
) -> bytes:
    """Return the bundle with root SKILL.md replaced by
    ``new_skill_md_for(original)``. Other entries are copied unchanged."""
    try:
        source_zip = open_bundle_zip(zip_bytes)
    except zipfile.BadZipFile as exc:
        raise OnyxError(
            OnyxErrorCode.INTERNAL_ERROR,
            "Stored skill bundle is not a valid zip.",
        ) from exc

    output = io.BytesIO()
    saw_skill_md = False
    with (
        source_zip,
        zipfile.ZipFile(
            output, mode="w", compression=zipfile.ZIP_DEFLATED
        ) as target_zip,
    ):
        for info in source_zip.infolist():
            try:
                normalized = _validated_bundle_path(info)
            except OnyxError as exc:
                raise OnyxError(
                    OnyxErrorCode.INTERNAL_ERROR,
                    "Stored skill bundle contains an unsafe path or symlink.",
                ) from exc

            if normalized == SKILL_MD_NAME:
                if saw_skill_md:
                    continue
                try:
                    original_skill_md = source_zip.read(info)
                except Exception as exc:
                    raise OnyxError(
                        OnyxErrorCode.INTERNAL_ERROR,
                        "Failed to read stored skill bundle entry.",
                    ) from exc
                new_skill_md = new_skill_md_for(original_skill_md)
                if len(new_skill_md) > DEFAULT_PER_FILE_MAX_BYTES:
                    raise _bundle_limit_error(
                        "file_bytes",
                        DEFAULT_PER_FILE_MAX_BYTES,
                        f"file '{SKILL_MD_NAME}' exceeds "
                        f"{DEFAULT_PER_FILE_MAX_BYTES // (1024 * 1024)} MiB",
                    )
                fresh_info = zipfile.ZipInfo(filename=SKILL_MD_NAME)
                fresh_info.compress_type = zipfile.ZIP_DEFLATED
                target_zip.writestr(fresh_info, new_skill_md)
                saw_skill_md = True
                continue

            if info.is_dir():
                target_zip.writestr(info, b"")
            else:
                try:
                    target_zip.writestr(info, source_zip.read(info))
                except Exception as exc:
                    raise OnyxError(
                        OnyxErrorCode.INTERNAL_ERROR,
                        "Failed to read stored skill bundle entry.",
                    ) from exc

    if not saw_skill_md:
        raise OnyxError(
            OnyxErrorCode.INTERNAL_ERROR,
            "Stored skill bundle is missing SKILL.md.",
        )

    rewritten = output.getvalue()
    return normalize_stored_bundle(rewritten).content


def _validated_bundle_path(info: zipfile.ZipInfo) -> str:
    """Return the normalized bundle path, rejecting traversal and symlinks."""
    name = info.filename
    trimmed = name.rstrip("/")
    if not trimmed:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"bundle entry has empty path: '{name}'",
        )
    if trimmed.startswith("/") or "\\" in trimmed:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"bundle entry escapes root: '{name}'",
        )
    parts = trimmed.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"bundle entry escapes root: '{name}'",
        )
    unix_mode = (info.external_attr >> 16) & 0xFFFF
    if info.create_system == _ZIP_UNIX_CREATE_SYSTEM and stat.S_ISLNK(unix_mode):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"bundle contains a symlink: '{trimmed}'",
        )
    return trimmed


def is_ignored_bundle_path(path: str) -> bool:
    parts = path.split("/")
    basename = parts[-1]
    return (
        parts[0] == "__MACOSX"
        or basename in _IGNORED_BUNDLE_FILE_NAMES
        or basename.startswith("._")
    )


def is_dropped_bundle_path(path: str) -> bool:
    """Whether a bundle built from a repository leaves out ``path``: an
    ignored file, a template, or a file in a Python cache."""
    return (
        is_ignored_bundle_path(path)
        or path.endswith(TEMPLATE_SUFFIX)
        or "__pycache__" in path.split("/")
    )


def _bundle_wrapper_prefix(file_paths: list[str], layout: BundleLayout) -> str | None:
    meaningful_paths = [path for path in file_paths if not is_ignored_bundle_path(path)]
    if any(path in layout.markers for path in meaningful_paths):
        return None

    wrappers = {
        wrapper
        for wrapper, _, rest in (path.partition("/") for path in meaningful_paths)
        if rest in layout.markers
    }
    if len(wrappers) != 1:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, layout.missing_detail)

    wrapper_prefix = wrappers.pop()
    unexpected_paths = [
        path for path in meaningful_paths if not path.startswith(f"{wrapper_prefix}/")
    ]
    if unexpected_paths:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, layout.outside_detail)
    return wrapper_prefix


def _copy_validated_bundle_file(
    *,
    source_zip: zipfile.ZipFile,
    source_info: zipfile.ZipInfo,
    source_path: str,
    output_path: str,
    target_zip: zipfile.ZipFile | None,
    per_file_max_bytes: int,
    total_bytes_before_file: int,
    total_max_bytes: int,
    to_lf: bool = False,
) -> int:
    """Copy one entry and return its source size. With ``to_lf``, the entry
    is read whole, so a CRLF never splits across chunks, and its CRLF and CR
    line breaks are written as LF."""
    target: IO[bytes] | None = None
    size = 0
    read_size = per_file_max_bytes + 1 if to_lf else 64 * 1024
    try:
        with source_zip.open(source_info, mode="r") as source:
            if target_zip is not None:
                target_info = copy(source_info)
                target_info.filename = output_path
                target_info.orig_filename = output_path
                target_info.compress_type = zipfile.ZIP_DEFLATED
                target = target_zip.open(target_info, mode="w")

            while True:
                chunk = source.read(read_size)
                if not chunk:
                    break
                size += len(chunk)
                if size > per_file_max_bytes:
                    raise _bundle_limit_error(
                        "file_bytes",
                        per_file_max_bytes,
                        f"file '{output_path}' exceeds "
                        f"{per_file_max_bytes // (1024 * 1024)} MiB",
                    )
                if total_bytes_before_file + size > total_max_bytes:
                    raise bundle_total_too_large_error(total_max_bytes)
                if target is not None:
                    target.write(
                        chunk.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
                        if to_lf
                        else chunk
                    )
    except OnyxError:
        raise
    except Exception as exc:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"cannot read '{source_path}': {exc}",
        ) from exc
    finally:
        if target is not None:
            active_exception = sys.exception()
            try:
                target.close()
            except Exception as exc:
                if active_exception is None:
                    raise OnyxError(
                        OnyxErrorCode.INVALID_INPUT,
                        f"cannot write normalized bundle entry '{output_path}': {exc}",
                    ) from exc
    return size


def _skill_mds_have_cr(
    source_zip: zipfile.ZipFile,
    skill_mds: list[zipfile.ZipInfo],
    per_file_max_bytes: int,
    total_max_bytes: int,
) -> bool:
    """Whether any SKILL.md entry holds a CR, bounded by actual decompressed
    bytes. Returns False when an entry exceeds a limit or cannot be read, so
    the copy pass reports its own error."""
    remaining_total = total_max_bytes
    try:
        for info in skill_mds:
            content = read_zip_member(
                source_zip,
                info,
                max_bytes=min(per_file_max_bytes, remaining_total),
            )
            if b"\r" in content:
                return True
            remaining_total -= len(content)
    except Exception:
        return False
    return False


def _reserved_root_file_error() -> OnyxError:
    return OnyxError(
        OnyxErrorCode.INVALID_INPUT,
        f"A bundle cannot have a '{RESERVED_BUNDLE_ROOT_FILE}' file at its root: "
        "Onyx writes that file when it installs the bundle.",
    )


def normalize_custom_bundle(
    zip_bytes: bytes,
    *,
    zip_max_bytes: int = DEFAULT_ZIP_MAX_BYTES,
    max_directory_bytes: int = ZIP_DIRECTORY_MAX_BYTES,
    per_file_max_bytes: int = DEFAULT_PER_FILE_MAX_BYTES,
    total_max_bytes: int = DEFAULT_TOTAL_MAX_BYTES,
    layout: BundleLayout = SKILL_BUNDLE_LAYOUT,
    skill_md_to_lf: bool = True,
    allow_reserved_root_file: bool = False,
) -> NormalizedSkillBundle:
    """Validate a custom bundle and remove one optional wrapper directory.

    Stored custom bundles always use a canonical root-level ``SKILL.md`` layout.
    A common ``zip -r skill.zip skill`` archive is accepted at ingestion and
    flattened here before metadata parsing, hashing, and storage. With
    ``skill_md_to_lf``, every ``SKILL.md`` gets LF line endings, so versions
    from uploads, the editor and the API compare line by line. Other files
    keep their bytes.

    Each limit is checked on its own and the first one that fails raises a
    413.
    """
    if len(zip_bytes) > zip_max_bytes:
        raise _zip_too_large_error(zip_max_bytes)
    try:
        source_zip = open_bundle_zip(zip_bytes, max_directory_bytes)
    except zipfile.BadZipFile:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "bundle is not a valid zip")

    with source_zip:
        normalized_infos = [
            (info, _validated_bundle_path(info)) for info in source_zip.infolist()
        ]
        file_paths = [
            normalized for info, normalized in normalized_infos if not info.is_dir()
        ]
        wrapper_prefix = _bundle_wrapper_prefix(file_paths, layout)
        skill_mds = [
            info
            for info, normalized in normalized_infos
            if not info.is_dir()
            and not is_ignored_bundle_path(normalized)
            and normalized.rsplit("/", 1)[-1] == SKILL_MD_NAME
        ]
        needs_rewrite = (
            wrapper_prefix is not None
            or any(is_ignored_bundle_path(path) for path in file_paths)
            or (
                skill_md_to_lf
                and _skill_mds_have_cr(
                    source_zip, skill_mds, per_file_max_bytes, total_max_bytes
                )
            )
        )

        wrapper_path_prefix = "" if wrapper_prefix is None else f"{wrapper_prefix}/"
        # With NUL for "/", a path sorts directly before every path under it, so
        # neighbors show each conflict without building the set of parent paths.
        entries: list[tuple[str, bool, str]] = []
        for info, normalized in normalized_infos:
            if (
                is_ignored_bundle_path(normalized)
                or normalized == wrapper_prefix
                or not normalized.startswith(wrapper_path_prefix)
            ):
                continue
            output_path = normalized.removeprefix(wrapper_path_prefix)
            entries.append((output_path.replace("/", "\0"), info.is_dir(), output_path))
        entries.sort()
        for (key, is_dir, _), (next_key, next_is_dir, next_path) in pairwise(entries):
            if key == next_key and not is_dir and not next_is_dir:
                raise OnyxError(
                    OnyxErrorCode.INVALID_INPUT,
                    f"bundle contains duplicate path '{next_path}'",
                )
            if (key == next_key and is_dir != next_is_dir) or (
                not is_dir and next_key.startswith(f"{key}\0")
            ):
                raise OnyxError(
                    OnyxErrorCode.INVALID_INPUT,
                    f"bundle contains conflicting path '{next_path}'",
                )

        output = io.BytesIO()
        target_zip = (
            zipfile.ZipFile(output, mode="w", compression=zipfile.ZIP_DEFLATED)
            if needs_rewrite
            else None
        )
        total = 0
        saw_marker = False
        try:
            for info, normalized in normalized_infos:
                if info.is_dir() or is_ignored_bundle_path(normalized):
                    continue

                output_path = normalized.removeprefix(wrapper_path_prefix)

                if (
                    output_path == RESERVED_BUNDLE_ROOT_FILE
                    and not allow_reserved_root_file
                ):
                    raise _reserved_root_file_error()
                if output_path.endswith(TEMPLATE_SUFFIX):
                    raise OnyxError(
                        OnyxErrorCode.INVALID_INPUT,
                        "custom skills cannot ship templates",
                    )

                total += _copy_validated_bundle_file(
                    source_zip=source_zip,
                    source_info=info,
                    source_path=normalized,
                    output_path=output_path,
                    target_zip=target_zip,
                    per_file_max_bytes=per_file_max_bytes,
                    total_bytes_before_file=total,
                    total_max_bytes=total_max_bytes,
                    to_lf=skill_md_to_lf
                    and output_path.rsplit("/", 1)[-1] == SKILL_MD_NAME,
                )

                if output_path in layout.markers:
                    saw_marker = True
        finally:
            if target_zip is not None:
                active_exception = sys.exception()
                try:
                    target_zip.close()
                except Exception as exc:
                    if active_exception is None:
                        raise OnyxError(
                            OnyxErrorCode.INVALID_INPUT,
                            f"cannot finish normalized bundle: {exc}",
                        ) from exc

    if not saw_marker:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, layout.missing_detail)
    content = output.getvalue() if needs_rewrite else zip_bytes
    if len(content) > zip_max_bytes:
        raise _zip_too_large_error(zip_max_bytes)
    return NormalizedSkillBundle(content=content, source_directory=wrapper_prefix)


def normalize_stored_bundle(
    zip_bytes: bytes,
    layout: BundleLayout = SKILL_BUNDLE_LAYOUT,
    *,
    skill_md_to_lf: bool = True,
) -> NormalizedSkillBundle:
    """Normalize a saved bundle, or an edit that cannot add files to one.

    Saved bundles can predate the ZIP-size limit and the reserved root
    file, so they do not apply. The per-file and expanded-total limits still
    do, and the ZIP must fit the stored-read limit so it can be loaded again.
    """
    return normalize_custom_bundle(
        zip_bytes,
        zip_max_bytes=STORED_ZIP_MAX_BYTES,
        max_directory_bytes=STORED_ZIP_DIRECTORY_MAX_BYTES,
        layout=layout,
        skill_md_to_lf=skill_md_to_lf,
        allow_reserved_root_file=True,
    )


def _check_merged_upload_paths(paths: list[str]) -> None:
    """Raise when files that an upload merges into a bundle cannot go in."""
    if len(paths) != len(set(paths)):
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "upload contains duplicate paths")
    if any(path.endswith(TEMPLATE_SUFFIX) for path in paths):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "custom skills cannot ship templates"
        )
    if RESERVED_BUNDLE_ROOT_FILE in paths:
        raise _reserved_root_file_error()


def update_custom_bundle_files(
    existing_zip_bytes: bytes | Callable[[], bytes],
    upload_bytes: bytes | None = None,
    *,
    filename: str | None = None,
    remove_path: str | None = None,
    per_file_max_bytes: int = DEFAULT_PER_FILE_MAX_BYTES,
    total_max_bytes: int = DEFAULT_TOTAL_MAX_BYTES,
) -> bytes:
    """Apply an upload or file removal to a custom skill bundle.

    A ZIP or standalone file containing ``SKILL.md`` is a full bundle
    replacement. Other uploads are merged into the existing bundle, replacing
    files at matching paths while preserving ``SKILL.md`` and unrelated files.
    A callable for ``existing_zip_bytes`` is read only when the existing bundle
    is needed, so a full replacement does not depend on it.
    """
    is_upload = upload_bytes is not None
    if is_upload == (remove_path is not None):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "provide exactly one file upload or path to remove",
        )

    output = io.BytesIO()
    with ExitStack() as archives:
        upload_zip: zipfile.ZipFile | None = None
        upload_infos: list[tuple[zipfile.ZipInfo, str]] = []
        changed_paths: set[str]
        if upload_bytes is not None:
            if not filename:
                raise OnyxError(
                    OnyxErrorCode.INVALID_INPUT, "upload is missing a filename"
                )
            if (
                filename.lower().endswith(".zip")
                and len(upload_bytes) > DEFAULT_ZIP_MAX_BYTES
            ):
                raise _zip_too_large_error(DEFAULT_ZIP_MAX_BYTES)
            upload_archive_bytes = (
                upload_bytes
                if filename.lower().endswith(".zip")
                else build_single_file_bundle(
                    SKILL_MD_NAME
                    if filename.lower() == SKILL_MD_NAME.lower()
                    else filename,
                    upload_bytes,
                )
            )
            try:
                upload_zip = archives.enter_context(
                    open_bundle_zip(upload_archive_bytes, ZIP_DIRECTORY_MAX_BYTES)
                )
            except zipfile.BadZipFile as exc:
                raise OnyxError(
                    OnyxErrorCode.INVALID_INPUT, "upload is not a valid zip"
                ) from exc

            upload_infos = [
                (info, _validated_bundle_path(info)) for info in upload_zip.infolist()
            ]
            upload_file_paths = [
                path
                for info, path in upload_infos
                if not info.is_dir() and not is_ignored_bundle_path(path)
            ]
            if any(
                path.split("/")[-1].lower() == SKILL_MD_NAME.lower()
                for path in upload_file_paths
            ):
                return normalize_custom_bundle(
                    upload_archive_bytes,
                    per_file_max_bytes=per_file_max_bytes,
                    total_max_bytes=total_max_bytes,
                ).content
            if not upload_file_paths:
                raise OnyxError(OnyxErrorCode.INVALID_INPUT, "upload contains no files")
            _check_merged_upload_paths(upload_file_paths)
            changed_paths = set(upload_file_paths)
        else:
            if remove_path is None:
                raise RuntimeError("Bug: no upload and no path to remove.")
            normalized_remove_path = _validated_bundle_path(
                zipfile.ZipInfo(remove_path)
            )
            if normalized_remove_path == SKILL_MD_NAME:
                raise OnyxError(
                    OnyxErrorCode.INVALID_INPUT, "SKILL.md cannot be removed"
                )
            changed_paths = {normalized_remove_path}

        existing_bytes = (
            existing_zip_bytes
            if isinstance(existing_zip_bytes, bytes)
            else existing_zip_bytes()
        )
        try:
            existing_zip = archives.enter_context(open_bundle_zip(existing_bytes))
        except zipfile.BadZipFile as exc:
            raise OnyxError(
                OnyxErrorCode.INTERNAL_ERROR,
                "Stored skill bundle is not a valid zip.",
            ) from exc

        existing_infos = [
            (info, _validated_bundle_path(info)) for info in existing_zip.infolist()
        ]
        if remove_path is not None and not any(
            not info.is_dir() and path in changed_paths for info, path in existing_infos
        ):
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "Skill file not found")

        total = 0
        with zipfile.ZipFile(
            output, mode="w", compression=zipfile.ZIP_DEFLATED
        ) as target_zip:
            sources = [(existing_zip, existing_infos)]
            if upload_zip is not None:
                sources.append((upload_zip, upload_infos))
            for source_zip, source_infos in sources:
                for info, path in source_infos:
                    if source_zip is existing_zip and path in changed_paths:
                        continue
                    if info.is_dir() or is_ignored_bundle_path(path):
                        continue
                    total += _copy_validated_bundle_file(
                        source_zip=source_zip,
                        source_info=info,
                        source_path=path,
                        output_path=path,
                        target_zip=target_zip,
                        per_file_max_bytes=per_file_max_bytes,
                        total_bytes_before_file=total,
                        total_max_bytes=total_max_bytes,
                    )

    if remove_path is not None:
        return normalize_stored_bundle(output.getvalue()).content
    # The upload cannot add the reserved root file; a saved one stays.
    return normalize_custom_bundle(
        output.getvalue(),
        per_file_max_bytes=per_file_max_bytes,
        total_max_bytes=total_max_bytes,
        allow_reserved_root_file=True,
    ).content


def bundle_path(path: str) -> str:
    """``path`` as a bundle path, or INVALID_INPUT for an empty path or one
    that leaves the bundle."""
    return _validated_bundle_path(zipfile.ZipInfo(path))


def write_custom_bundle_files(
    base_zip_bytes: bytes | None,
    writes: Mapping[str, bytes],
    deletes: Collection[str] = (),
) -> bytes:
    """A normalized custom bundle: the files of ``base_zip_bytes`` (none when
    it is None), with ``writes`` added or replaced and ``deletes`` removed.

    Each path is a bundle path (``bundle_path``). A replaced file keeps its
    mode. A write of a file other than SKILL.md keeps the upload limits, as an
    editor upload does; a SKILL.md rewrite or a removal keeps the stored
    limits, so a saved bundle over the ZIP limit stays editable.
    """
    for path in (*writes, *deletes):
        if bundle_path(path) != path:
            raise OnyxError(OnyxErrorCode.INVALID_INPUT, f"invalid path '{path}'")
    if SKILL_MD_NAME in deletes:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "SKILL.md cannot be removed")
    for path in writes:
        if is_dropped_bundle_path(path):
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"a skill cannot hold '{path}': templates, Python caches and "
                "system files are not kept",
            )

    output = io.BytesIO()
    with ExitStack() as archives:
        target_zip = archives.enter_context(
            zipfile.ZipFile(output, mode="w", compression=zipfile.ZIP_DEFLATED)
        )
        modes: dict[str, int] = {}
        if base_zip_bytes is not None:
            try:
                source_zip = archives.enter_context(open_bundle_zip(base_zip_bytes))
            except zipfile.BadZipFile as exc:
                raise OnyxError(
                    OnyxErrorCode.INTERNAL_ERROR,
                    "Stored skill bundle is not a valid zip.",
                ) from exc
            for info in source_zip.infolist():
                path = _validated_bundle_path(info)
                if info.is_dir() or is_ignored_bundle_path(path) or path in deletes:
                    continue
                if path in writes:
                    modes[path] = info.external_attr
                    continue
                target_info = copy(info)
                target_info.compress_type = zipfile.ZIP_DEFLATED
                target_zip.writestr(target_info, source_zip.read(info))
        for path, data in writes.items():
            info = zipfile.ZipInfo(filename=path)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = modes.get(path, info.external_attr)
            target_zip.writestr(info, data)

    if any(path != SKILL_MD_NAME for path in writes):
        return normalize_custom_bundle(output.getvalue()).content
    return normalize_stored_bundle(output.getvalue()).content


def compute_bundle_sha256(zip_bytes: bytes) -> str:
    """SHA-256 of the bundle bytes supplied by the caller.

    Ingestion normalizes wrapped bundles before calling this helper so the hash
    always describes the bytes stored in the file store. Two canonical zips
    with identical contents but different timestamps still hash differently.
    """
    return hashlib.sha256(zip_bytes).hexdigest()


def compute_bundle_manifest(zip_bytes: bytes) -> list[PluginFileEntry]:
    """Path, size and SHA-256 of each file in a normalized bundle, by path.

    Two bundles with the same manifest hold the same files, also when their
    ZIP bytes differ (timestamps, compression)."""
    entries: list[PluginFileEntry] = []
    with open_bundle_zip(zip_bytes) as bundle_zip:
        for info in bundle_zip.infolist():
            if info.is_dir():
                continue
            digest = hashlib.sha256()
            size = 0
            with bundle_zip.open(info, mode="r") as source:
                while chunk := source.read(64 * 1024):
                    digest.update(chunk)
                    size += len(chunk)
            entries.append(
                PluginFileEntry(
                    path=_validated_bundle_path(info),
                    size=size,
                    sha256=digest.hexdigest(),
                )
            )
    return sorted(entries, key=lambda entry: entry.path)


def diff_file_manifests(
    old: Iterable[PluginFileEntry], new: Iterable[PluginFileEntry]
) -> list[FileChange]:
    """The files added, removed or modified, by path."""
    before, after = (
        {e.path: e for e in entries if not is_ignored_bundle_path(e.path)}
        for entries in (old, new)
    )
    changes = [
        FileChange(path=path, status="removed", size=entry.size)
        for path, entry in before.items()
        if path not in after
    ] + [
        FileChange(
            path=path,
            status="added" if path not in before else "modified",
            size=entry.size,
        )
        for path, entry in after.items()
        if path not in before or before[path].sha256 != entry.sha256
    ]
    return sorted(changes, key=lambda change: change.path)
