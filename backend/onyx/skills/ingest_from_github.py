"""Read GitHub repository downloads."""

import bisect
import io
import posixpath
import tarfile
from collections.abc import Iterable
from functools import cached_property
from typing import Final

from pydantic import BaseModel, ConfigDict

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.skills.bundle import (
    DEFAULT_PER_FILE_MAX_BYTES,
    DEFAULT_TOTAL_MAX_BYTES,
    ZIP_DIRECTORY_MAX_BYTES,
    bundle_file_list_too_large_error,
    bundle_total_too_large_error,
)

GITHUB_ARCHIVE_MAX_BYTES: Final[int] = 25 * 1024 * 1024
_ARCHIVE_MAX_MEMBERS: Final[int] = 10_000
# Each file is read up to the bundle file limit plus one byte, so a plugin
# with a larger file is refused by the bundle limits, not by this read. The
# limit counts each file's full size, since the stream decompresses all of
# it, and each entry's path and link target, since both are held.
_ARCHIVE_UNPACKED_MAX_BYTES: Final[int] = 256 * 1024 * 1024
# The most links followed in a row to resolve one path, as in Linux
# (MAXSYMLINKS).
_LINK_MAX_HOPS: Final[int] = 40
# The longest path in a copy, as POSIX PATH_MAX.
_PATH_MAX_BYTES: Final[int] = 4096
# The fixed part of a file's record in a zip's file list, besides its path.
_ZIP_FILE_RECORD_BYTES: Final[int] = 46


class RepositoryArchive(BaseModel):
    model_config = ConfigDict(frozen=True)

    files: dict[str, bytes]
    # Symbolic links by path, with their targets.
    links: dict[str, str] = {}
    # Files and links whose name or link target is not UTF-8, by path with
    # each such byte as a backslash escape, with the reason.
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
            for member_index, member in enumerate(archive, start=1):
                if member_index > _ARCHIVE_MAX_MEMBERS:
                    raise OnyxError(
                        OnyxErrorCode.PAYLOAD_TOO_LARGE,
                        f"Repository archive contains more than {_ARCHIVE_MAX_MEMBERS:,} entries. Use a smaller repository.",
                    )
                # tarfile decodes each byte that is not UTF-8 as a surrogate.
                # The escaped text names it in paths and reasons instead.
                raw_name = member.name.encode(errors="surrogateescape")
                raw_target = member.linkname.encode(errors="surrogateescape")
                name = raw_name.decode(errors="backslashreplace")
                target = raw_target.decode(errors="backslashreplace")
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
                elif member.issym() and target != member.linkname:
                    unreadable[name] = target
                elif member.issym():
                    links[name] = target
                else:
                    extracted = archive.extractfile(member)
                    if extracted is None:
                        raise OnyxError(
                            OnyxErrorCode.BAD_GATEWAY,
                            f"Could not read repository file '{name}'. Try again.",
                        )
                    files[name] = extracted.read(DEFAULT_PER_FILE_MAX_BYTES + 1)
    except (tarfile.TarError, EOFError, OSError) as exc:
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


def copy_repository_paths(
    repository: RepositoryArchive, root: str, paths: Iterable[str]
) -> dict[str, bytes]:
    """The files at ``paths`` in the folder ``root``, by path in ``root``,
    with each symbolic link on the way followed as ``cp -RL`` does: a link to
    a file is a copy of the file, and a link to a folder a copy of the folder.
    A path that is not in the repository has no files.

    Raises ValueError with the reason of the first link that cannot be
    followed: one that points to an absolute path, outside the repository,
    to nothing, to a folder that holds it, or that is part of a cycle or
    comes after ``_LINK_MAX_HOPS`` other links. Raises OnyxError when the
    copies pass the bundle limits, so the work is bounded by them."""
    files, links, unreadable = (
        repository.files,
        repository.links,
        repository.unreadable,
    )
    sorted_paths = repository.sorted_paths
    # The real path, with no link on it, of each link followed so far.
    followed: dict[str, str] = {}
    # The links being followed, outermost first.
    chain: list[str] = []

    def descendants(folder: str) -> list[str]:
        if not folder:
            return sorted_paths
        # "0" follows "/", so these are the paths under the folder.
        return sorted_paths[
            bisect.bisect_left(sorted_paths, f"{folder}/") : bisect.bisect_left(
                sorted_paths, f"{folder}0"
            )
        ]

    def real_path(path: str) -> str:
        real = ""
        for part in path.split("/") if path else []:
            candidate = f"{real}/{part}" if real else part
            if candidate in unreadable:
                raise ValueError(unreadable[candidate])
            real = follow(candidate) if candidate in links else candidate
        return real

    def follow(link: str) -> str:
        if link in followed:
            return followed[link]
        if link in chain:
            raise ValueError(
                f"The symbolic link at '{link}' is part of a cycle of links."
            )
        if len(chain) == _LINK_MAX_HOPS:
            raise ValueError(
                f"The symbolic link at '{link}' comes after {_LINK_MAX_HOPS} "
                "other links in a row. Replace it with a regular file."
            )
        target = links[link]
        if target.startswith("/"):
            raise ValueError(
                f"The symbolic link at '{link}' points to an absolute path. "
                "Point it inside the repository or replace it with a regular file."
            )
        # ".." in a target removes the name before it, even when that name is
        # a link. This never leaves the repository.
        joined = posixpath.normpath(posixpath.join(posixpath.dirname(link), target))
        if joined == ".." or joined.startswith("../"):
            raise ValueError(
                f"The symbolic link at '{link}' points outside the repository. "
                "Replace it with a regular file."
            )
        chain.append(link)
        real = real_path("" if joined == "." else joined)
        chain.pop()
        if real and real not in files and not descendants(real):
            raise ValueError(
                f"The symbolic link at '{link}' points to '{real}', "
                "which is not in the repository."
            )
        followed[link] = real
        return real

    copies: dict[str, bytes] = {}
    content_bytes = 0
    file_list_bytes = 0
    # Each folder to copy: its real path, its path in the copy, and the
    # folders of the links followed to reach it.
    pending: list[tuple[str, str, tuple[str, ...]]] = [
        (real_path("/".join(part for part in (root, path) if part)), path, ())
        for path in paths
    ]
    while pending:
        real, copy_path, link_folders = pending.pop()
        if real in files:
            # The root itself has no path in the copy.
            entries = [(real, copy_path)] if copy_path else []
        else:
            prefix = f"{real}/" if real else ""
            entries = [
                (
                    path,
                    "/".join(
                        part for part in (copy_path, path.removeprefix(prefix)) if part
                    ),
                )
                for path in descendants(real)
            ]
        for path, entry_copy_path in entries:
            path_bytes = len(entry_copy_path.encode())
            if path_bytes > _PATH_MAX_BYTES:
                raise ValueError(
                    f"The path '{entry_copy_path[:200]}...' is longer than "
                    f"{_PATH_MAX_BYTES:,} bytes."
                )
            if path in unreadable:
                raise ValueError(unreadable[path])
            if path in links:
                target = follow(path)
                if target not in files:
                    folders = (*link_folders, posixpath.dirname(path))
                    if any(
                        not target
                        or folder == target
                        or folder.startswith(f"{target}/")
                        for folder in folders
                    ):
                        raise ValueError(
                            f"The symbolic link at '{path}' points to a folder "
                            "that holds it, so it is a cycle."
                        )
                    pending.append((target, entry_copy_path, folders))
                    continue
                path = target
            content = files[path]
            content_bytes += len(content)
            file_list_bytes += _ZIP_FILE_RECORD_BYTES + path_bytes
            if content_bytes > DEFAULT_TOTAL_MAX_BYTES:
                raise bundle_total_too_large_error(DEFAULT_TOTAL_MAX_BYTES)
            if file_list_bytes > ZIP_DIRECTORY_MAX_BYTES:
                raise bundle_file_list_too_large_error(ZIP_DIRECTORY_MAX_BYTES)
            copies[entry_copy_path] = content
    return copies
