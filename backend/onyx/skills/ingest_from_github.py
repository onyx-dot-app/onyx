"""Read GitHub repository downloads."""

import bisect
import io
import posixpath
import tarfile
import zlib
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from functools import cached_property
from typing import Final, NamedTuple

from pydantic import BaseModel, ConfigDict

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.skills.bundle import (
    DEFAULT_PER_FILE_MAX_BYTES,
    DEFAULT_TOTAL_MAX_BYTES,
    SKILL_MD_NAME,
    ZIP_DIRECTORY_MAX_BYTES,
    ZIP_FILE_RECORD_BYTES,
    bundle_file_list_too_large_error,
    bundle_total_too_large_error,
    is_dropped_bundle_path,
)

GITHUB_ARCHIVE_MAX_BYTES: Final[int] = 25 * 1024 * 1024
# Counts files and links, not folders.
_ARCHIVE_MAX_FILES: Final[int] = 10_000
# Counts folders too. Deep paths can make many folders for few files, and
# each one costs a parse.
_ARCHIVE_MAX_ENTRIES: Final[int] = 50_000
# Each file is read up to the bundle file limit plus one byte, so a plugin
# with a larger file is refused by the bundle limits, not by this read. The
# limit counts each file's full size, since the stream decompresses all of
# it, and each entry's path and link target, since both are held.
_ARCHIVE_UNPACKED_MAX_BYTES: Final[int] = 256 * 1024 * 1024
_LINK_MAX_HOPS: Final[int] = 40
# The longest path in a copy, as POSIX PATH_MAX.
_PATH_MAX_BYTES: Final[int] = 4096


class RepositoryArchive(BaseModel):
    model_config = ConfigDict(frozen=True)

    files: dict[str, bytes]
    links: dict[str, str] = {}
    # Files and links whose name or link target is not UTF-8, by path with
    # each such byte as a \\xNN escape and each backslash doubled, with the
    # reason.
    unreadable: dict[str, str] = {}

    @cached_property
    def sorted_paths(self) -> list[str]:
        return sorted([*self.files, *self.links, *self.unreadable])


def read_repository_archive(archive_bytes: bytes) -> RepositoryArchive:
    """The files, symbolic links and unreadable paths of a GitHub tar.gz
    download by repository path, without the folder GitHub wraps the
    repository in."""
    files: dict[str, bytes] = {}
    links: dict[str, str] = {}
    # Each path whose name is not UTF-8 maps to None, and each link whose
    # target is not, to the target.
    unreadable: dict[str, str | None] = {}
    unpacked_size = 0
    try:
        # typeshed does not yet expose Python 3.13's stream parameter.
        with tarfile.open(  # ty: ignore[no-matching-overload]
            fileobj=io.BytesIO(archive_bytes),
            mode="r:gz",
            stream=True,
        ) as archive:
            file_count = 0
            for entry_count, member in enumerate(archive, start=1):
                if entry_count > _ARCHIVE_MAX_ENTRIES:
                    raise OnyxError(
                        OnyxErrorCode.PAYLOAD_TOO_LARGE,
                        f"Repository archive contains more than {_ARCHIVE_MAX_ENTRIES:,} files and folders. Use a smaller repository.",
                    )
                # tarfile decodes each byte that is not UTF-8 as a surrogate.
                # The escaped text names it in paths and reasons instead. A
                # literal backslash is doubled, so no two texts escape alike.
                raw_name = member.name.encode(errors="surrogateescape")
                raw_target = member.linkname.encode(errors="surrogateescape")
                name, target = (
                    raw.replace(b"\\", b"\\\\").decode(errors="backslashreplace")
                    for raw in (raw_name, raw_target)
                )
                unpacked_size += len(raw_name) + len(raw_target)
                if member.isfile():
                    unpacked_size += member.size
                if unpacked_size > _ARCHIVE_UNPACKED_MAX_BYTES:
                    raise OnyxError(
                        OnyxErrorCode.PAYLOAD_TOO_LARGE,
                        f"Repository exceeds the {_ARCHIVE_UNPACKED_MAX_BYTES // (1024 * 1024)} MiB uncompressed limit.",
                    )
                member_path = member.name.rstrip("/") if member.isdir() else member.name
                path_parts = member_path.split("/")
                if (
                    not member_path
                    or member_path.startswith("/")
                    or "\\" in member_path
                    or any(part in {"", ".", ".."} for part in path_parts)
                ):
                    raise OnyxError(
                        OnyxErrorCode.INVALID_INPUT,
                        f"Repository contains unsupported path '{name}'.",
                    )
                if member.isdir():
                    continue
                file_count += 1
                if file_count > _ARCHIVE_MAX_FILES:
                    raise OnyxError(
                        OnyxErrorCode.PAYLOAD_TOO_LARGE,
                        f"Repository archive contains more than {_ARCHIVE_MAX_FILES:,} files. Use a smaller repository.",
                    )
                if not member.isfile() and not member.issym():
                    raise OnyxError(
                        OnyxErrorCode.INVALID_INPUT,
                        f"Repository contains an unsupported file at '{name}'.",
                    )
                if name in files or name in links or name in unreadable:
                    raise OnyxError(
                        OnyxErrorCode.INVALID_INPUT,
                        f"Repository contains duplicate path '{name}'.",
                    )
                if name != member.name:
                    unreadable[name] = None
                elif member.issym() and target != member.linkname.replace("\\", "\\\\"):
                    unreadable[name] = target
                elif member.issym():
                    links[name] = member.linkname
                else:
                    extracted = archive.extractfile(member)
                    if extracted is None:
                        raise OnyxError(
                            OnyxErrorCode.BAD_GATEWAY,
                            f"Could not read repository file '{name}'. Try again.",
                        )
                    files[name] = extracted.read(DEFAULT_PER_FILE_MAX_BYTES + 1)
    except (tarfile.TarError, zlib.error, EOFError, OSError) as exc:
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            "GitHub returned an unreadable repository download. Try again.",
        ) from exc

    root_directories = {
        path.split("/", maxsplit=1)[0] for path in [*files, *links, *unreadable]
    }
    if len(root_directories) != 1:
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            "GitHub returned an unexpected repository download. Try again.",
        )
    return RepositoryArchive(
        files={
            path.split("/", maxsplit=1)[1]: content
            for path, content in files.items()
            if "/" in path
        },
        links={
            path.split("/", maxsplit=1)[1]: target
            for path, target in links.items()
            if "/" in path
        },
        unreadable={
            path: (
                f"The name of '{path}' is not UTF-8 text. Rename it."
                if target is None
                else f"The symbolic link at '{path}' points to '{target}', "
                "which is not UTF-8 text. Replace it with a regular file."
            )
            for archive_path, target in unreadable.items()
            if "/" in archive_path
            for path in [archive_path.split("/", maxsplit=1)[1]]
        },
    )


def _path_resolver(
    repository: RepositoryArchive,
) -> tuple[
    Callable[[str, str], tuple[str, int] | None], Callable[[str], tuple[str, int]]
]:
    """``real_path``, which resolves a path in a real folder, and ``follow``,
    which resolves the target of one link. Each returns the links that the
    resolution followed. Both raise ValueError with the reason of the first
    link that cannot be followed: one that points to an empty or absolute
    path, outside the repository, to nothing, to a path longer than
    ``_PATH_MAX_BYTES``, or that is part of a cycle or comes after
    ``_LINK_MAX_HOPS`` other links in one resolution. Resolved links are
    cached."""
    files, links, unreadable = (
        repository.files,
        repository.links,
        repository.unreadable,
    )
    sorted_paths = repository.sorted_paths
    # The real path, with no link on it, of each link followed so far, and
    # how many links, the link included, resolving it followed.
    followed: dict[str, tuple[str, int]] = {}
    # The links being followed, outermost first.
    chain: list[str] = []

    def real_path(
        path: str, base: str = "", link: str = "", budget: int = _LINK_MAX_HOPS
    ) -> tuple[str, int] | None:
        """The real path of ``path`` in the real folder ``base``, resolved
        one name at a time as the system does, and how many links it
        followed, at most ``budget``; or None when a name on it is missing or
        a file has more names after it. ``link`` is the link whose target
        ``path`` is."""
        real = base
        hops = 0
        for part in path.split("/"):
            if real in files:
                return None
            if part in {"", "."}:
                continue
            if part == "..":
                if not real:
                    raise ValueError(
                        f"The symbolic link at '{link}' points outside the "
                        "repository. Replace it with a regular file."
                    )
                real = posixpath.dirname(real)
                continue
            candidate = f"{real}/{part}" if real else part
            if candidate in unreadable:
                raise ValueError(unreadable[candidate])
            if candidate in links:
                real, link_hops = follow(candidate, budget - hops)
                hops += link_hops
            elif candidate in files or (
                (index := bisect.bisect_left(sorted_paths, f"{candidate}/"))
                < len(sorted_paths)
                and sorted_paths[index].startswith(f"{candidate}/")
            ):
                real = candidate
            else:
                return None
        return real, hops

    def follow(link: str, budget: int = _LINK_MAX_HOPS) -> tuple[str, int]:
        """The real path of the target of ``link`` and how many links,
        ``link`` included, resolving it followed, at most ``budget``."""
        # A cached link that would pass the budget resolves again, so the
        # error names the link past the limit.
        if link in followed and followed[link][1] <= budget:
            return followed[link]
        if link in chain:
            raise ValueError(
                f"The symbolic link at '{link}' is part of a cycle of links."
            )
        if budget == 0:
            raise ValueError(
                f"The symbolic link at '{link}' comes after {_LINK_MAX_HOPS} "
                "other links in one path. Replace it with a regular file."
            )
        target = links[link]
        if not target:
            raise ValueError(
                f"The symbolic link at '{link}' points to an empty path. "
                "Replace it with a regular file."
            )
        if len(target.encode()) > _PATH_MAX_BYTES:
            raise ValueError(
                f"The symbolic link at '{link}' points to a path longer than "
                f"{_PATH_MAX_BYTES:,} bytes. Replace it with a regular file."
            )
        if target.startswith("/"):
            raise ValueError(
                f"The symbolic link at '{link}' points to an absolute path. "
                "Point it inside the repository or replace it with a regular file."
            )
        chain.append(link)
        try:
            resolved = real_path(target, posixpath.dirname(link), link, budget - 1)
        finally:
            chain.pop()
        if resolved is None:
            raise ValueError(
                f"The symbolic link at '{link}' points to '{target}', "
                "which is not in the repository."
            )
        followed[link] = (resolved[0], resolved[1] + 1)
        return followed[link]

    return real_path, follow


class _LinkFrame(NamedTuple):
    """A folder link that a copy followed: the real folder being copied
    when the copy met ``link``, and the frame of that copy. The folders that
    hold the copy of the link's target are each folder of the frame chain
    from ``folder`` down to the link's folder, so pending copies share their
    ancestry instead of each holding a list of it."""

    folder: str
    link: str
    parent: "_LinkFrame | None"


def _descendants(repository: RepositoryArchive, folder: str) -> list[str]:
    sorted_paths = repository.sorted_paths
    if not folder:
        return sorted_paths
    # "0" follows "/", so these are the paths under the folder.
    return sorted_paths[
        bisect.bisect_left(sorted_paths, f"{folder}/") : bisect.bisect_left(
            sorted_paths, f"{folder}0"
        )
    ]


def copy_repository_paths(
    repository: RepositoryArchive,
    root: str,
    paths: Iterable[str],
    excluded: Collection[str] = (),
) -> dict[str, bytes]:
    """The files at ``paths`` in the folder ``root``, by path in ``root``,
    with each symbolic link on the way followed as ``cp -RL`` does: a link to
    a file is a copy of the file, and a link to a folder a copy of the folder.
    A link resolves as in a checkout, so ".." after a link goes to the parent
    of its target. A path that is not in the repository has no files. A path
    inside another of ``paths`` adds nothing; two links to one file are two
    copies. Each file and link at a path that a bundle drops, or at or under
    a path in ``excluded``, is skipped.

    Raises ValueError with the reason of the first link that cannot be
    followed, as ``_path_resolver`` names it, or that points back to a folder
    that the copy is in. Also raises it when links make the copy skip more
    dropped entries than the repository has. Raises OnyxError when the copies
    pass the bundle limits. Each followed folder link counts toward the file
    list limit like a folder record, so the limits bound the work."""
    files, links, unreadable = (
        repository.files,
        repository.links,
        repository.unreadable,
    )
    real_path, follow = _path_resolver(repository)
    excluded_folders = tuple(f"{path}/" for path in excluded)

    copies: dict[str, bytes] = {}
    content_bytes = 0
    file_list_bytes = 0
    # Without links, no copy visits a repository entry twice, so more dropped
    # entries than the repository holds means links repeat them.
    dropped_entries = 0
    pending: list[tuple[str, str, _LinkFrame | None]] = []
    # Sorted by name, a path comes right after the paths it is inside.
    kept: list[str] = []
    for path in sorted(set(paths), key=lambda path: path.split("/")):
        if kept and (not kept[-1] or path.startswith(f"{kept[-1]}/")):
            continue
        kept.append(path)
        resolved = real_path("/".join(part for part in (root, path) if part), "")
        if resolved is not None:
            pending.append((resolved[0], path, None))
    while pending:
        real, copy_path, frame = pending.pop()
        entries: Iterator[tuple[str, str]]
        if real in files:
            entries = iter([(real, copy_path)] if copy_path else [])
        else:
            prefix = f"{real}/" if real else ""
            entries = (
                (
                    path,
                    "/".join(
                        part for part in (copy_path, path.removeprefix(prefix)) if part
                    ),
                )
                for path in _descendants(repository, real)
            )
        for path, entry_copy_path in entries:
            if entry_copy_path in excluded or entry_copy_path.startswith(
                excluded_folders
            ):
                continue
            if is_dropped_bundle_path(entry_copy_path):
                dropped_entries += 1
                if dropped_entries > _ARCHIVE_MAX_FILES:
                    raise ValueError(
                        "The symbolic links copy the files that a bundle leaves "
                        f"out more than {_ARCHIVE_MAX_FILES:,} times. Remove "
                        "links that copy the same folder again."
                    )
                continue
            path_bytes = len(entry_copy_path.encode())
            if path_bytes > _PATH_MAX_BYTES:
                raise ValueError(
                    f"The path '{entry_copy_path[:200]}...' is longer than "
                    f"{_PATH_MAX_BYTES:,} bytes."
                )
            if path in unreadable:
                raise ValueError(unreadable[path])
            if path in links:
                target, _ = follow(path)
                if target not in files:
                    link_frame = _LinkFrame(real, path, frame)
                    # The first frame with a folder that holds the copy: the
                    # target is its folder or inside it, and holds its link.
                    ancestor: _LinkFrame | None = link_frame
                    while ancestor is not None and not (
                        (
                            not ancestor.folder
                            or target == ancestor.folder
                            or target.startswith(f"{ancestor.folder}/")
                        )
                        and (not target or ancestor.link.startswith(f"{target}/"))
                    ):
                        ancestor = ancestor.parent
                    if ancestor is not None:
                        raise ValueError(
                            f"The symbolic link at '{path}' points to the folder "
                            f"'{target or '.'}', which holds the link in the "
                            "copy, so the links form a cycle."
                        )
                    file_list_bytes += ZIP_FILE_RECORD_BYTES + path_bytes + 1
                    if file_list_bytes > ZIP_DIRECTORY_MAX_BYTES:
                        raise bundle_file_list_too_large_error(ZIP_DIRECTORY_MAX_BYTES)
                    pending.append((target, entry_copy_path, link_frame))
                    continue
                path = target
            content = files[path]
            content_bytes += len(content)
            file_list_bytes += ZIP_FILE_RECORD_BYTES + path_bytes
            if content_bytes > DEFAULT_TOTAL_MAX_BYTES:
                raise bundle_total_too_large_error(DEFAULT_TOTAL_MAX_BYTES)
            if file_list_bytes > ZIP_DIRECTORY_MAX_BYTES:
                raise bundle_file_list_too_large_error(ZIP_DIRECTORY_MAX_BYTES)
            copies[entry_copy_path] = content
    return copies


def _regular_file(
    repository: RepositoryArchive,
    real_path: Callable[[str, str], tuple[str, int] | None],
    path: str,
    base: str = "",
) -> str | None:
    """The real path of the regular file that ``path`` in the real folder
    ``base`` resolves to, or None when it is missing or a folder. Raises
    ValueError for a link on it that cannot be followed."""
    resolved = real_path(path, base)
    return resolved[0] if resolved and resolved[0] in repository.files else None


def first_repository_file(
    repository: RepositoryArchive, root: str, candidates: Sequence[str]
) -> tuple[str, bytes] | None:
    """The first of ``candidates`` in the folder ``root`` that resolves to a
    regular file, with its content. A candidate that does not, such as one
    that is missing, a folder, or a link that cannot be followed, is
    skipped."""
    real_path, _ = _path_resolver(repository)
    for candidate in candidates:
        try:
            real = _regular_file(
                repository,
                real_path,
                "/".join(part for part in (root, candidate) if part),
            )
        except ValueError:
            continue
        if real is not None:
            return candidate, repository.files[real]
    return None


def repository_file_paths(
    repository: RepositoryArchive, root: str, paths: Iterable[str]
) -> list[str]:
    """The ``paths`` in the folder ``root`` that resolve to regular files. A
    path that is missing or a folder is left out. Raises ValueError for a
    link on a path that cannot be followed."""
    real_path, _ = _path_resolver(repository)
    return [
        path
        for path in paths
        if _regular_file(
            repository, real_path, "/".join(part for part in (root, path) if part)
        )
        is not None
    ]


def is_repository_folder(repository: RepositoryArchive, path: str) -> bool:
    """Whether ``path`` resolves to a folder, following symbolic links.
    Raises ValueError for a link on it that cannot be followed."""
    real_path, _ = _path_resolver(repository)
    resolved = real_path(path, "")
    return resolved is not None and resolved[0] not in repository.files


def listed_skill_paths(
    repository: RepositoryArchive, root: str, folders: Iterable[str]
) -> list[str]:
    """The paths in the folder ``root`` that a bundle keeps for listed skill
    folders: each folder that holds SKILL.md, or else each folder directly in
    it that holds SKILL.md, and SKILL.md at ``root``. A SKILL.md that
    resolves to a folder holds no skill; one behind a link that cannot be
    followed does, so the copy reports the link. Other files are not read,
    and a folder link in a listed folder that cannot be followed holds no
    skill. Raises ValueError for a link on a listed folder that cannot be
    followed, and when the listed folders and the names in them pass
    ``_ARCHIVE_MAX_FILES``, so links to large folders cannot grow the
    work."""
    files = repository.files
    sorted_paths = repository.sorted_paths
    real_path, _ = _path_resolver(repository)

    def holds_skill(real: str) -> bool:
        # A SKILL.md link that cannot be followed keeps the folder, so the
        # copy blocks the entry with the link's reason.
        try:
            return _regular_file(repository, real_path, SKILL_MD_NAME, real) is not None
        except ValueError:
            return True

    kept: list[str] = []
    scanned = 0
    for folder in dict.fromkeys(folders):
        scanned += 1
        if scanned > _ARCHIVE_MAX_FILES:
            raise _listed_too_large_error()
        resolved = real_path("/".join(part for part in (root, folder) if part), "")
        if resolved is None or resolved[0] in files:
            continue
        real = resolved[0]
        if holds_skill(real):
            kept.append(folder or SKILL_MD_NAME)
            if folder:
                continue
        # Each name directly in the folder, one lookup each: a name's own
        # path, or the paths under it, which "0" (after "/") skips.
        prefix = f"{real}/" if real else ""
        index = bisect.bisect_left(sorted_paths, prefix)
        while index < len(sorted_paths) and sorted_paths[index].startswith(prefix):
            name = sorted_paths[index][len(prefix) :].split("/", maxsplit=1)[0]
            child = f"{prefix}{name}"
            index = (
                index + 1
                if sorted_paths[index] == child
                else bisect.bisect_left(sorted_paths, f"{child}0")
            )
            scanned += 1
            if scanned > _ARCHIVE_MAX_FILES:
                raise _listed_too_large_error()
            try:
                resolved_child = real_path(name, real)
            except ValueError:
                continue
            if (
                resolved_child is not None
                and resolved_child[0] not in files
                and holds_skill(resolved_child[0])
            ):
                kept.append("/".join(part for part in (folder, name) if part))
    return kept


def _listed_too_large_error() -> ValueError:
    return ValueError(
        f"The listed skill folders hold more than {_ARCHIVE_MAX_FILES:,} "
        "entries. List fewer folders, or remove links that list the same "
        "folder again."
    )
