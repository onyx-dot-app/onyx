"""Property and bound tests for following symbolic links in a repository
download: a copy holds the kept paths with their links followed, or names a
link on them that Onyx cannot follow, and the bundle limits bound the work."""

import posixpath
import time
import tracemalloc

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from onyx.error_handling.exceptions import OnyxError
from onyx.skills.ingest_from_github import RepositoryArchive, copy_repository_paths

_NAMES = ("a", "b", "c")
_PATHS = st.lists(st.sampled_from(_NAMES), min_size=1, max_size=3).map("/".join)
_TARGETS = st.one_of(
    st.lists(st.sampled_from(("..", ".", *_NAMES)), min_size=1, max_size=4).map(
        "/".join
    ),
    st.sampled_from(("/a", "../../../../a")),
)


@st.composite
def _repositories(draw: st.DrawFn) -> RepositoryArchive:
    entries = draw(
        st.lists(
            st.tuples(
                _PATHS, st.sampled_from(("file", "file", "link", "link", "unreadable"))
            ),
            max_size=12,
        )
    )
    files: dict[str, bytes] = {}
    links: dict[str, str] = {}
    unreadable: dict[str, str] = {}
    taken: list[str] = []
    for path, kind in entries:
        # Each entry is a file or a link, so no entry holds another.
        if any(
            path == other
            or path.startswith(f"{other}/")
            or other.startswith(f"{path}/")
            for other in taken
        ):
            continue
        taken.append(path)
        if kind == "link":
            links[path] = draw(_TARGETS)
        elif kind == "unreadable":
            unreadable[path] = f"The name of '{path}' is not UTF-8 text. Rename it."
        else:
            files[path] = path.encode()
    return RepositoryArchive(files=files, links=links, unreadable=unreadable)


class _Refused(Exception):
    pass


def _reference_real_path(
    repository: RepositoryArchive, path: str, chain: tuple[str, ...]
) -> str:
    """Expands the first link on ``path``, then starts over."""
    parts = [part for part in path.split("/") if part]
    for index in range(1, len(parts) + 1):
        prefix = "/".join(parts[:index])
        if prefix in repository.unreadable:
            raise _Refused(repository.unreadable[prefix])
        if prefix in repository.links:
            target = _reference_follow(repository, prefix, chain)
            rest = "/".join([target, *parts[index:]])
            return _reference_real_path(repository, rest, chain)
    return "/".join(parts)


def _reference_follow(
    repository: RepositoryArchive, link: str, chain: tuple[str, ...]
) -> str:
    if link in chain:
        raise _Refused(f"The symbolic link at '{link}' is part of a cycle of links.")
    if len(chain) == 40:
        raise _Refused(
            f"The symbolic link at '{link}' comes after 40 other links in a row. "
            "Replace it with a regular file."
        )
    target = repository.links[link]
    if target.startswith("/"):
        raise _Refused(
            f"The symbolic link at '{link}' points to an absolute path. "
            "Point it inside the repository or replace it with a regular file."
        )
    joined = posixpath.normpath(posixpath.join(posixpath.dirname(link), target))
    if joined.split("/")[0] == "..":
        raise _Refused(
            f"The symbolic link at '{link}' points outside the repository. "
            "Replace it with a regular file."
        )
    real = _reference_real_path(
        repository, "" if joined == "." else joined, (*chain, link)
    )
    everything = [*repository.files, *repository.links, *repository.unreadable]
    if real and not any(
        path == real or path.startswith(f"{real}/") for path in everything
    ):
        raise _Refused(
            f"The symbolic link at '{link}' points to '{real}', "
            "which is not in the repository."
        )
    return real


def _reference_copy(
    repository: RepositoryArchive,
    real: str,
    copy_path: str,
    link_folders: tuple[str, ...],
    copies: dict[str, bytes],
    reasons: set[str],
) -> None:
    """Copies one folder level at a time, and goes on past refused links so
    ``reasons`` holds every one."""
    if real in repository.files:
        if copy_path:
            copies[copy_path] = repository.files[real]
        return
    prefix = f"{real}/" if real else ""
    everything = [*repository.files, *repository.links, *repository.unreadable]
    children = sorted(
        {
            path[len(prefix) :].split("/")[0]
            for path in everything
            if path.startswith(prefix)
        }
    )
    for child in children:
        child_real = f"{prefix}{child}"
        child_copy = f"{copy_path}/{child}" if copy_path else child
        if child_real in repository.unreadable:
            reasons.add(repository.unreadable[child_real])
            continue
        if child_real not in repository.links:
            _reference_copy(
                repository, child_real, child_copy, link_folders, copies, reasons
            )
            continue
        try:
            target = _reference_follow(repository, child_real, ())
        except _Refused as exc:
            reasons.add(str(exc))
            continue
        folders = (*link_folders, real)
        if target not in repository.files and any(
            not target or folder == target or folder.startswith(f"{target}/")
            for folder in folders
        ):
            reasons.add(
                f"The symbolic link at '{child_real}' points to a folder "
                "that holds it, so it is a cycle."
            )
            continue
        _reference_copy(repository, target, child_copy, folders, copies, reasons)


@settings(max_examples=1000, deadline=None)
@given(
    repository=_repositories(),
    root=st.sampled_from(("", "a", "b", "a/b")),
    paths=st.lists(
        st.sampled_from(("", "a", "b", "c", "a/b", "c/a")), min_size=1, max_size=3
    ),
)
def test_a_copy_holds_the_kept_paths_with_links_followed_or_names_a_refused_link(
    repository: RepositoryArchive, root: str, paths: list[str]
) -> None:
    copies: dict[str, bytes] = {}
    reasons: set[str] = set()
    for path in paths:
        try:
            real = _reference_real_path(
                repository, "/".join(part for part in (root, path) if part), ()
            )
        except _Refused as exc:
            reasons.add(str(exc))
            continue
        _reference_copy(repository, real, path, (), copies, reasons)

    try:
        copied = copy_repository_paths(repository, root, paths)
    except ValueError as exc:
        assert str(exc) in reasons
    else:
        assert not reasons
        assert copied == copies


def test_a_chain_of_links_resolves_up_to_the_hop_limit() -> None:
    def chain(length: int) -> RepositoryArchive:
        links = {f"l{index}": f"l{index + 1}" for index in range(length)}
        return RepositoryArchive(files={f"l{length}": b"end"}, links=links)

    assert copy_repository_paths(chain(40), "", ["l0"]) == {"l0": b"end"}
    with pytest.raises(ValueError, match="'l40' comes after 40 other links in a row"):
        copy_repository_paths(chain(41), "", ["l0"])


def test_nested_folder_links_stop_at_the_path_limit() -> None:
    # Each folder links to the next, so every copy path is one level longer.
    depth = 600
    name = "x" * 10
    repository = RepositoryArchive(
        files={f"f{depth}/end": b""},
        links={f"f{index}/{name}": f"../f{index + 1}" for index in range(depth)},
    )
    with pytest.raises(ValueError, match="is longer than 4,096 bytes"):
        copy_repository_paths(repository, "f0", [""])


def _bounded(repository: RepositoryArchive, limit: str) -> None:
    tracemalloc.start()
    started = time.monotonic()
    try:
        with pytest.raises(OnyxError) as error:
            copy_repository_paths(repository, "plugin", [""])
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert error.value.extra is not None and error.value.extra["limit"] == limit
    assert time.monotonic() - started < 10
    assert peak < 64 * 1024 * 1024


def test_links_to_one_large_file_stop_at_the_bundle_size() -> None:
    links = {f"plugin/copy{index}": "../big.bin" for index in range(1000)}
    _bounded(
        RepositoryArchive(files={"big.bin": b"x" * (10 * 1024 * 1024)}, links=links),
        "total_bytes",
    )


def test_folder_links_that_double_each_level_stop_at_the_file_list_size() -> None:
    # 2**30 empty files through 60 links.
    depth = 30
    links = {
        f"level{index}/{side}": f"../level{index + 1}"
        for index in range(depth)
        for side in ("a", "b")
    }
    _bounded(
        RepositoryArchive(
            files={f"level{depth}/empty": b""},
            links={"plugin/start": "../level0", **links},
        ),
        "zip_metadata_bytes",
    )
