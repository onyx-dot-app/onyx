"""Property and bound tests for following symbolic links in a repository
download: a copy holds what a real checkout copied with ``cp -RL`` holds, or
names a link on the kept paths that Onyx cannot follow, and the bundle limits
bound the work."""

import bisect
import json
import os
import tempfile
import tracemalloc
from collections.abc import Callable

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import JsonValue

from onyx.error_handling.exceptions import OnyxError
from onyx.skills import ingest_from_github
from onyx.skills.bundle import (
    ZIP_DIRECTORY_MAX_BYTES,
    ZIP_FILE_RECORD_BYTES,
    is_dropped_bundle_path,
)
from onyx.skills.ingest_from_github import RepositoryArchive, copy_repository_paths
from onyx.skills.marketplace.models import BlockedPlugin, ReadyPlugin
from onyx.skills.marketplace.reader import build_entry_bundle

# The repository folder of a checkout is "repo", which no target names, so a
# target that leaves the repository never comes back into it.
_NAMES = ("a", "b", "c", "d", "e", "__pycache__")
_PATHS = st.lists(st.sampled_from(_NAMES), min_size=1, max_size=5).map("/".join)
_TARGETS = st.one_of(
    st.lists(st.sampled_from(("..", ".", *_NAMES)), min_size=1, max_size=5).map(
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
            max_size=16,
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


def _checkout_copy(
    repository: RepositoryArchive, root: str, paths: list[str]
) -> dict[str, bytes] | None:
    """What ``cp -RL`` copies from a checkout of the repository, or None when
    a link on the way cannot be followed: it is dangling or part of a cycle,
    leads outside the checkout or to a folder that the copy is in. An
    unreadable path is a file that refuses the copy."""
    with tempfile.TemporaryDirectory() as temporary:
        checkout = os.path.join(os.path.realpath(temporary), "repo")
        os.mkdir(checkout)
        for path, content in [
            *repository.files.items(),
            *((path, b"") for path in repository.unreadable),
        ]:
            os.makedirs(os.path.dirname(os.path.join(checkout, path)), exist_ok=True)
            with open(os.path.join(checkout, path), "wb") as file:
                file.write(content)
        for path, target in repository.links.items():
            os.makedirs(os.path.dirname(os.path.join(checkout, path)), exist_ok=True)
            os.symlink(target, os.path.join(checkout, path))

        def resolved(path: str) -> str | None:
            try:
                real = os.path.realpath(path, strict=True)
            except OSError:
                return None
            relative = os.path.relpath(real, checkout)
            if relative.split(os.sep)[0] == ".." or relative in repository.unreadable:
                return None
            return real

        copies: dict[str, bytes] = {}

        def walk(real: str, copy_path: str, stack: tuple[str, ...]) -> bool:
            if os.path.isfile(real):
                if copy_path:
                    with open(real, "rb") as file:
                        copies[copy_path] = file.read()
                return True
            stack = (*stack, real)
            for name in sorted(os.listdir(real)):
                path = os.path.join(real, name)
                child_copy_path = f"{copy_path}/{name}" if copy_path else name
                is_link = os.path.islink(path)
                if (is_link or not os.path.isdir(path)) and is_dropped_bundle_path(
                    child_copy_path
                ):
                    continue
                child = resolved(path)
                if child is None or (is_link and child in stack):
                    return False
                if not walk(child, child_copy_path, stack):
                    return False
            return True

        for path in paths:
            current = checkout
            real: str | None = checkout
            for part in [part for part in (root, path) if part]:
                for name in part.split("/"):
                    current = os.path.join(current, name)
                    if os.path.islink(current) or os.path.lexists(current):
                        real = resolved(current)
                        if real is None:
                            return None
                    else:
                        # A path that is not in the repository has no files.
                        real = None
                        break
                if real is None:
                    break
            if real is not None and not walk(real, path, ()):
                return None
        return copies


@settings(max_examples=1000, deadline=None)
@given(
    repository=_repositories(),
    root=st.sampled_from(("", "", "a", "b", "a/b")),
    paths=st.lists(
        st.sampled_from(("", "", "a", "b", "c", "a/b", "d/e")),
        min_size=1,
        max_size=3,
    ),
)
def test_a_copy_holds_what_a_checkout_copies_or_names_a_refused_link(
    repository: RepositoryArchive, root: str, paths: list[str]
) -> None:
    expected = _checkout_copy(repository, root, paths)
    try:
        copied = copy_repository_paths(repository, root, paths)
    except ValueError:
        assert expected is None
    else:
        assert copied == expected


def test_dot_dot_after_a_link_goes_to_the_parent_of_its_target() -> None:
    repository = RepositoryArchive(
        files={"r/s/f": b"", "r/x": b"r/x", "x": b"x"},
        links={"q": "r/s", "p/l": "../q/../x"},
    )
    assert copy_repository_paths(repository, "p", [""]) == {"l": b"r/x"}


def test_a_cycle_through_two_folders_names_the_link_that_closes_it() -> None:
    repository = RepositoryArchive(
        files={"a/x/f": b""}, links={"a/x/l": "../../b", "b/m": "../a"}
    )
    with pytest.raises(ValueError) as error:
        copy_repository_paths(repository, "a", [""])
    assert str(error.value) == (
        "The symbolic link at 'b/m' points to the folder 'a', which holds the "
        "link in the copy, so the links form a cycle."
    )


def test_a_broken_link_at_a_dropped_path_is_skipped() -> None:
    repository = RepositoryArchive(
        files={"plugin/kept.md": b"kept"},
        links={
            "plugin/__pycache__/cached.pyc": "missing",
            "plugin/page.md.template": "/etc/passwd",
            "plugin/.DS_Store": "../../outside",
        },
    )
    assert copy_repository_paths(repository, "plugin", [""]) == {"kept.md": b"kept"}


def test_a_chain_of_links_resolves_up_to_the_hop_limit() -> None:
    def chain(length: int) -> RepositoryArchive:
        links = {f"l{index}": f"l{index + 1}" for index in range(length)}
        return RepositoryArchive(files={f"l{length}": b"end"}, links=links)

    assert copy_repository_paths(chain(40), "", ["l0"]) == {"l0": b"end"}
    with pytest.raises(
        ValueError, match="'l40' comes after 40 other links in one path"
    ):
        copy_repository_paths(chain(41), "", ["l0"])


def test_cached_links_count_toward_the_hop_limit() -> None:
    # Each link points to the one before it, so a copy of the root follows
    # the shorter chains first and reuses them.
    def chain(length: int) -> RepositoryArchive:
        links = {f"l{index}": f"l{index - 1}" for index in range(1, length)}
        return RepositoryArchive(files={"f": b"end"}, links={"l0": "f", **links})

    assert copy_repository_paths(chain(40), "", [""])["l39"] == b"end"
    with pytest.raises(ValueError, match="'l0' comes after 40 other links in one path"):
        copy_repository_paths(chain(41), "", [""])


@pytest.mark.parametrize(("second", "allowed"), [(20, True), (21, False)])
def test_links_in_a_row_on_one_path_count_toward_the_hop_limit(
    second: int, allowed: bool
) -> None:
    # "a0" follows 20 links to the folder "B", then "c0" follows ``second``
    # links to "B/f": one lookup of "a0/c0" follows the sum, as in a checkout.
    links = {f"a{index}": f"a{index + 1}" for index in range(19)} | {"a19": "B"}
    links |= {f"B/c{index}": f"c{index + 1}" for index in range(second - 1)}
    links[f"B/c{second - 1}"] = "f"
    repository = RepositoryArchive(files={"B/f": b"end"}, links=links)
    if allowed:
        assert copy_repository_paths(repository, "", ["a0/c0"]) == {"a0/c0": b"end"}
    else:
        with pytest.raises(
            ValueError, match="'B/c20' comes after 40 other links in one path"
        ):
            copy_repository_paths(repository, "", ["a0/c0"])


def test_a_link_to_an_empty_path_is_refused() -> None:
    repository = RepositoryArchive(
        files={"dir/file": b"content"}, links={"dir/alias": ""}
    )
    with pytest.raises(
        ValueError, match="The symbolic link at 'dir/alias' points to an empty path."
    ):
        copy_repository_paths(repository, "", ["dir/alias/file"])


def test_pending_folder_links_share_their_ancestry() -> None:
    # 100 folder links 600 folders deep: a list of the folders above each
    # link would hold about 40 MB.
    folder = "/".join(["a"] * 600)
    links = {f"{folder}/l{index}": "t" for index in range(100)}
    repository = RepositoryArchive(files={f"{folder}/t/f.md": b"x"}, links=links)
    tracemalloc.start()
    try:
        copied = copy_repository_paths(repository, "", [""])
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert len(copied) == 101
    assert peak < 4 * 1024 * 1024


def test_a_link_to_a_path_past_the_path_limit_is_refused() -> None:
    repository = RepositoryArchive(
        files={"plugin/f": b""}, links={"plugin/l": "./" * 2100 + "f"}
    )
    with pytest.raises(
        ValueError, match="'plugin/l' points to a path longer than 4,096 bytes"
    ):
        copy_repository_paths(repository, "plugin", [""])


def test_a_path_inside_another_kept_path_counts_once() -> None:
    # Three 20 MiB files are 60 MiB, under the 100 MiB bundle limit.
    content = b"x" * (20 * 1024 * 1024)
    repository = RepositoryArchive(
        files={f"plugin/skills/foo/{index}.bin": content for index in range(3)}
    )
    copied = copy_repository_paths(
        repository, "plugin", ["skills/foo", "skills", "skills/foo/0.bin"]
    )
    assert sorted(copied) == [f"skills/foo/{index}.bin" for index in range(3)]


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


@pytest.fixture
def lookups(monkeypatch: pytest.MonkeyPatch) -> Callable[[], int]:
    """How many sorted-path lookups the copy made: one per name resolved and
    two per folder copied."""
    count = 0
    bisect_left = bisect.bisect_left

    def counted(paths: list[str], path: str) -> int:
        nonlocal count
        count += 1
        return bisect_left(paths, path)

    monkeypatch.setattr(bisect, "bisect_left", counted)
    return lambda: count


def _bounded(
    repository: RepositoryArchive, limit: str, lookups: Callable[[], int]
) -> None:
    tracemalloc.start()
    try:
        with pytest.raises(OnyxError) as error:
            copy_repository_paths(repository, "plugin", [""])
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert error.value.extra is not None and error.value.extra["limit"] == limit
    assert peak < 64 * 1024 * 1024
    # Each followed link, and each copied file, is a file list record.
    records = ZIP_DIRECTORY_MAX_BYTES // ZIP_FILE_RECORD_BYTES
    assert lookups() <= 2 * records + 8 * len(repository.links)


def test_links_to_one_large_file_stop_at_the_bundle_size(
    lookups: Callable[[], int],
) -> None:
    links = {f"plugin/copy{index}": "../big.bin" for index in range(1000)}
    _bounded(
        RepositoryArchive(files={"big.bin": b"x" * (10 * 1024 * 1024)}, links=links),
        "total_bytes",
        lookups,
    )


def test_folder_links_that_double_each_level_stop_at_the_file_list_size(
    lookups: Callable[[], int],
) -> None:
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
        lookups,
    )


def test_many_links_into_a_long_chain_of_folder_links_stop_at_the_file_list_size(
    lookups: Callable[[], int],
) -> None:
    # Each followed folder link is a record, so 300 links into a chain of
    # 2,000 folders stop at the file list limit, not after 600,000 hops.
    depth = 2000
    links = {f"T{index}/a": f"../T{index + 1}" for index in range(depth)}
    links |= {f"plugin/l{index}": "../T0" for index in range(300)}
    _bounded(
        RepositoryArchive(files={f"T{depth}/end": b"x"}, links=links),
        "zip_metadata_bytes",
        lookups,
    )


def test_folder_links_that_repeat_dropped_files_stop_at_the_entry_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 2**12 copies of a folder of 3,000 dropped files through 24 links.
    checks = 0
    is_dropped = ingest_from_github.is_dropped_bundle_path

    def counted(path: str) -> bool:
        nonlocal checks
        checks += 1
        return is_dropped(path)

    monkeypatch.setattr(ingest_from_github, "is_dropped_bundle_path", counted)
    depth = 12
    links = {
        f"level{index}/{side}": f"../level{index + 1}"
        for index in range(depth)
        for side in ("a", "b")
    }
    files = {f"level{depth}/page{index}.md.template": b"" for index in range(3000)}
    repository = RepositoryArchive(
        files={**files, f"level{depth}/kept.md": b""},
        links={"plugin/start": "../level0", **links},
    )
    with pytest.raises(ValueError, match="leaves out more than 10,000 times"):
        copy_repository_paths(repository, "plugin", [""])
    records = ZIP_DIRECTORY_MAX_BYTES // ZIP_FILE_RECORD_BYTES
    assert checks <= 10_000 + records + 1


def test_listed_folders_that_link_to_a_large_folder_stop_at_the_entry_limit(
    lookups: Callable[[], int],
) -> None:
    # Each of 400 listed links lists the root of 800 names: 320,000 names.
    links = {f"l{index}": "." for index in range(400)}
    files = {f"f{index}/notes.md": b"" for index in range(400)}
    result = build_entry_bundle(
        RepositoryArchive(files=files, links=links),
        "",
        {"name": "kit", "source": "./", "skills": [f"./{link}" for link in links]},
        "kit",
        listed_skills_only=True,
    )
    assert lookups() <= 3 * ingest_from_github._ARCHIVE_MAX_MEMBERS
    assert isinstance(result, BlockedPlugin)
    assert "more than 10,000 entries" in result.reason


def test_a_folder_listed_in_both_skills_fields_is_scanned_once(
    lookups: Callable[[], int],
) -> None:
    folders = [f"skills/s{index}" for index in range(3)]
    files = {
        f"{folder}/SKILL.md": f"---\nname: s{index}\ndescription: d\n---\n".encode()
        for index, folder in enumerate(folders)
    }
    entry: dict[str, JsonValue] = {
        "name": "kit",
        "source": "./",
        "skills": [f"./{folder}" for folder in folders],
    }

    def build(manifest_skills: list[str]) -> int:
        manifest = json.dumps({"name": "kit", "skills": manifest_skills}).encode()
        start = lookups()
        result = build_entry_bundle(
            RepositoryArchive(files={**files, ".claude-plugin/plugin.json": manifest}),
            "",
            entry,
            "kit",
            listed_skills_only=True,
        )
        assert isinstance(result, ReadyPlugin), result
        assert result.skill_paths == folders
        return lookups() - start

    assert build([f"{folder}/" for folder in folders]) == build([])
