import gzip
import io
import tarfile
import zlib

import pytest

from onyx.error_handling.exceptions import OnyxError
from onyx.skills import ingest_from_github
from onyx.skills.bundle import DEFAULT_PER_FILE_MAX_BYTES
from onyx.skills.ingest_from_github import (
    copy_repository_paths,
    read_repository_archive,
)
from tests.unit.onyx.skills.marketplace_fixtures import CLAUDE, tar_archive


def test_repository_archive_strips_the_wrapper() -> None:
    files = read_repository_archive(
        tar_archive({CLAUDE: b"{}", "a/b.txt": b"b"}, wrapper="acme-tools-123/")
    )
    assert files.files == {CLAUDE: b"{}", "a/b.txt": b"b"}


def test_repository_archive_records_links_and_refuses_too_many_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        link = tarfile.TarInfo("root/docs/link")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        archive.addfile(link)
        info = tarfile.TarInfo("root/a.txt")
        info.size = 1
        archive.addfile(info, io.BytesIO(b"a"))
    read = read_repository_archive(out.getvalue())
    assert read.files == {"a.txt": b"a"}
    assert read.links == {"docs/link": "/etc/passwd"}

    monkeypatch.setattr(ingest_from_github, "_ARCHIVE_MAX_FILES", 1)
    with pytest.raises(OnyxError, match="more than 1 files"):
        read_repository_archive(tar_archive({"a": b"a", "b": b"b"}))


def test_repository_archive_limits_files_and_all_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        for folder in ("root/", "root/a/", "root/a/b/", "root/a/b/c/"):
            info = tarfile.TarInfo(folder)
            info.type = tarfile.DIRTYPE
            archive.addfile(info)
        info = tarfile.TarInfo("root/a/b/c/one.txt")
        info.size = 1
        archive.addfile(info, io.BytesIO(b"1"))
        link = tarfile.TarInfo("root/a/link")
        link.type = tarfile.SYMTYPE
        link.linkname = "b/c/one.txt"
        archive.addfile(link)
    monkeypatch.setattr(ingest_from_github, "_ARCHIVE_MAX_FILES", 2)
    read = read_repository_archive(out.getvalue())
    assert read.files == {"a/b/c/one.txt": b"1"}
    assert read.links == {"a/link": "b/c/one.txt"}

    monkeypatch.setattr(ingest_from_github, "_ARCHIVE_MAX_FILES", 1)
    with pytest.raises(OnyxError, match="more than 1 files"):
        read_repository_archive(out.getvalue())

    monkeypatch.setattr(ingest_from_github, "_ARCHIVE_MAX_FILES", 2)
    monkeypatch.setattr(ingest_from_github, "_ARCHIVE_MAX_ENTRIES", 5)
    with pytest.raises(OnyxError, match="more than 5 files and folders"):
        read_repository_archive(out.getvalue())


def test_repository_archive_keeps_large_files_for_the_bundle_limits() -> None:
    big = b"x" * (DEFAULT_PER_FILE_MAX_BYTES + 10)
    files = read_repository_archive(tar_archive({"a/big.bin": big}))
    assert len(files.files["a/big.bin"]) == DEFAULT_PER_FILE_MAX_BYTES + 1


def test_repository_archive_total_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ingest_from_github, "_ARCHIVE_UNPACKED_MAX_BYTES", 3)
    with pytest.raises(OnyxError, match="uncompressed limit"):
        read_repository_archive(tar_archive({"a": b"ab", "b": b"cd"}))


def test_repository_archive_counts_paths_and_link_targets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive = tar_archive({}, wrapper="w/", links={"ab": "cdef"})
    monkeypatch.setattr(ingest_from_github, "_ARCHIVE_UNPACKED_MAX_BYTES", 8)
    assert read_repository_archive(archive).links == {"ab": "cdef"}
    monkeypatch.setattr(ingest_from_github, "_ARCHIVE_UNPACKED_MAX_BYTES", 7)
    with pytest.raises(OnyxError, match="uncompressed limit"):
        read_repository_archive(archive)


def test_names_and_link_targets_that_are_not_utf8_are_unreadable_as_valid_text() -> (
    None
):
    # tarfile decodes each byte that is not UTF-8 as a surrogate: 0xff as U+DCFF.
    read = read_repository_archive(
        tar_archive(
            {"plugin/\udcff.md": b"x", "plugin/ok.md": b"ok"},
            links={"plugin/link": "\udcfe.md", "plugin/\udcfd": "ok.md"},
        )
    )
    assert read.files == {"plugin/ok.md": b"ok"}
    assert read.links == {}
    assert read.unreadable == {
        "plugin/\\xff.md": "The name of 'plugin/\\xff.md' is not UTF-8 text. "
        "Rename it.",
        "plugin/\\xfd": "The name of 'plugin/\\xfd' is not UTF-8 text. Rename it.",
        "plugin/link": "The symbolic link at 'plugin/link' points to '\\xfe.md', "
        "which is not UTF-8 text. Replace it with a regular file.",
    }
    for text in [*read.unreadable, *read.unreadable.values()]:
        text.encode()
    with pytest.raises(ValueError, match="is not UTF-8 text"):
        copy_repository_paths(read, "plugin", [""])


def test_escaped_names_and_link_targets_never_collide() -> None:
    # A literal backslash is doubled, so the text "\xff" and the byte 0xff
    # escape apart.
    read = read_repository_archive(
        tar_archive(
            {"plugin/ok.md": b"ok"},
            links={
                "plugin/literal": "\\xff\udcff",
                "plugin/bytes": "\udcff\udcff",
                "plugin/text": "\\xff.md",
            },
        )
    )
    assert read.links == {"plugin/text": "\\xff.md"}
    assert read.unreadable == {
        "plugin/literal": "The symbolic link at 'plugin/literal' points to "
        "'\\\\xff\\xff', which is not UTF-8 text. Replace it with a regular file.",
        "plugin/bytes": "The symbolic link at 'plugin/bytes' points to "
        "'\\xff\\xff', which is not UTF-8 text. Replace it with a regular file.",
    }


def test_repository_archive_counts_the_full_size_of_a_cut_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Only the first bytes of a large file are kept, but the stream still
    # decompresses all of it, so all of it counts toward the limit.
    monkeypatch.setattr(ingest_from_github, "DEFAULT_PER_FILE_MAX_BYTES", 1)
    monkeypatch.setattr(ingest_from_github, "_ARCHIVE_UNPACKED_MAX_BYTES", 10)
    with pytest.raises(OnyxError, match="uncompressed limit"):
        read_repository_archive(tar_archive({"a/big.bin": b"x" * 11}))


@pytest.mark.parametrize("path", ["../escape", "a/./b", "/abs"])
def test_repository_archive_refuses_unsafe_paths(path: str) -> None:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        info = tarfile.TarInfo(path)
        info.size = 1
        archive.addfile(info, io.BytesIO(b"x"))
    with pytest.raises(OnyxError, match="unsupported path"):
        read_repository_archive(out.getvalue())


def test_repository_archive_needs_one_wrapper_folder() -> None:
    with pytest.raises(OnyxError, match="unexpected repository download"):
        read_repository_archive(tar_archive({"a": b"a", "b": b"b"}, wrapper=""))


def test_an_archive_with_corrupt_data_is_an_unreadable_download() -> None:
    raw = gzip.decompress(tar_archive({"a.bin": b"a" * 100_000}))
    compressor = zlib.compressobj(wbits=31)
    data = compressor.compress(raw[:50_000]) + compressor.flush(zlib.Z_FULL_FLUSH)
    # A deflate block of the reserved type 3.
    data += b"\x07" * 64
    with pytest.raises(OnyxError, match="unreadable repository download"):
        read_repository_archive(data)
