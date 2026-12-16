"""Unit tests for the Directory connector.

Covers configuration validation, the allowed-roots guard, recursive
checkpointed walking, filtering, slim-document generation for pruning and
re-resolution of failed documents.
"""

import os
import time
import unicodedata
from collections.abc import Generator
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from onyx.connectors.directory.connector import (
    CurrentDirectory,
    DirectoryCheckpoint,
    DirectoryConnector,
)
from onyx.connectors.exceptions import ConnectorValidationError
from onyx.connectors.models import ConnectorFailure, Document, DocumentFailure
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface

_ALLOWED_ROOTS_ENV = "DIRECTORY_CONNECTOR_ALLOWED_ROOTS"


@pytest.fixture(autouse=True)
def _no_unstructured_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep file processing offline: the KV store would hit the real DB."""
    import onyx.file_processing.extract_file_text as extract_file_text

    monkeypatch.setattr(extract_file_text, "get_unstructured_api_key", lambda: None)


def _drain(
    generator: Generator[Any, Any, DirectoryCheckpoint],
) -> tuple[list[Any], DirectoryCheckpoint]:
    """Collect everything a checkpointed connector yields plus its checkpoint."""
    results: list[Any] = []
    try:
        while True:
            results.append(next(generator))
    except StopIteration as stop:
        return results, stop.value


def _run_to_completion(
    connector: DirectoryConnector,
    start: float,
    end: float,
    checkpoint: DirectoryCheckpoint | None = None,
) -> list[Any]:
    """Drive the checkpoint loop until ``has_more`` is false."""
    checkpoint = checkpoint or connector.build_dummy_checkpoint()
    results: list[Any] = []
    while checkpoint.has_more:
        batch, checkpoint = _drain(
            connector.load_from_checkpoint(start, end, checkpoint)
        )
        results.extend(batch)
    return results


@pytest.fixture
def source_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "docs"
    root.mkdir()
    monkeypatch.setenv(_ALLOWED_ROOTS_ENV, str(tmp_path))
    return root


def _make_connector(root: Path, **kwargs: Any) -> DirectoryConnector:
    kwargs.setdefault("source_id", "docs")
    return DirectoryConnector(str(root), **kwargs)


def _documents(results: list[Any]) -> list[Document]:
    return [result for result in results if isinstance(result, Document)]


def test_invalid_source_id_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConnectorValidationError):
        _make_connector(tmp_path, source_id="Not A Valid Id!")


def test_root_outside_allowed_roots_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(_ALLOWED_ROOTS_ENV, raising=False)
    connector = _make_connector(tmp_path)
    with pytest.raises(ConnectorValidationError):
        connector.validate_connector_settings()


def test_unavailable_root_rejected(source_root: Path) -> None:
    connector = DirectoryConnector(
        str(source_root / "does-not-exist"), source_id="docs"
    )
    with pytest.raises(ConnectorValidationError):
        connector.validate_connector_settings()


def test_recursive_walk_indexes_all_files(source_root: Path) -> None:
    (source_root / "a.txt").write_text("alpha")
    nested = source_root / "sub" / "deeper"
    nested.mkdir(parents=True)
    (nested / "b.md").write_text("# beta")

    connector = _make_connector(source_root, batch_size=10)
    results = _run_to_completion(connector, start=0, end=time.time() + 10)

    documents = _documents(results)
    relative_paths = {document.metadata["relative_path"] for document in documents}
    assert relative_paths == {"a.txt", "sub/deeper/b.md"}
    for document in documents:
        assert document.id.startswith("directory:docs:")
        assert document.semantic_identifier in {"a.txt", "sub/deeper/b.md"}


def test_checkpointing_yields_every_file_exactly_once(source_root: Path) -> None:
    for index in range(5):
        (source_root / f"file-{index}.txt").write_text(f"content {index}")

    connector = _make_connector(source_root, batch_size=1)
    results = _run_to_completion(connector, start=0, end=time.time() + 10)

    document_ids = [result.id for result in _documents(results)]
    assert len(document_ids) == 5
    assert len(set(document_ids)) == 5


def test_hidden_and_extension_filtering(source_root: Path) -> None:
    (source_root / "keep.txt").write_text("kept")
    (source_root / "skip.xyz").write_text("unsupported extension")
    (source_root / ".hidden.txt").write_text("hidden file")
    hidden_dir = source_root / ".secret"
    hidden_dir.mkdir()
    (hidden_dir / "nested.txt").write_text("hidden directory")

    connector = _make_connector(source_root, batch_size=10)
    results = _run_to_completion(connector, start=0, end=time.time() + 10)

    documents = _documents(results)
    assert [document.metadata["relative_path"] for document in documents] == [
        "keep.txt"
    ]


def test_include_and_exclude_patterns(source_root: Path) -> None:
    (source_root / "report-2024.txt").write_text("included")
    (source_root / "report-2024-draft.txt").write_text("excluded")
    (source_root / "other.txt").write_text("not matched by include")

    connector = _make_connector(
        source_root,
        batch_size=10,
        include_patterns=[r"report-"],
        exclude_patterns=[r"-draft"],
    )
    results = _run_to_completion(connector, start=0, end=time.time() + 10)

    documents = _documents(results)
    assert [document.metadata["relative_path"] for document in documents] == [
        "report-2024.txt"
    ]


def test_non_recursive_mode_ignores_subdirectories(source_root: Path) -> None:
    (source_root / "top.txt").write_text("top level")
    (source_root / "sub").mkdir()
    (source_root / "sub" / "nested.txt").write_text("nested")

    connector = _make_connector(source_root, batch_size=10, recursive=False)
    results = _run_to_completion(connector, start=0, end=time.time() + 10)

    documents = _documents(results)
    assert [document.metadata["relative_path"] for document in documents] == ["top.txt"]


def test_empty_file_yields_failure(source_root: Path) -> None:
    (source_root / "empty.txt").write_text("")

    connector = _make_connector(source_root, batch_size=10)
    results = _run_to_completion(connector, start=0, end=time.time() + 10)

    failures = [result for result in results if isinstance(result, ConnectorFailure)]
    assert len(failures) == 1
    assert "empty" in failures[0].failure_message


def test_oversized_file_yields_failure(source_root: Path) -> None:
    (source_root / "big.txt").write_bytes(b"x" * 1024)

    connector = _make_connector(source_root, batch_size=10, max_file_size_mb=1)
    connector.max_file_size_bytes = 512
    results = _run_to_completion(connector, start=0, end=time.time() + 10)

    failures = [result for result in results if isinstance(result, ConnectorFailure)]
    assert len(failures) == 1
    assert "max_file_size_mb" in failures[0].failure_message


def test_time_window_skips_unchanged_files(source_root: Path) -> None:
    path = source_root / "old.txt"
    path.write_text("content")
    # ctime cannot be backdated, so the file's change timestamp is "now";
    # a poll window that ended in the past must therefore exclude it.
    connector = _make_connector(source_root, batch_size=10)
    results = _run_to_completion(
        connector, start=time.time() - 120, end=time.time() - 60
    )
    assert _documents(results) == []

    # The same file is picked up by a window that covers the present.
    results = _run_to_completion(
        connector, start=time.time() - 120, end=time.time() + 10
    )
    assert len(_documents(results)) == 1


def test_document_ids_are_stable_across_instances(source_root: Path) -> None:
    (source_root / "doc.txt").write_text("stable")

    first = _make_connector(source_root)
    second = _make_connector(source_root)

    first_checkpoint = first.build_dummy_checkpoint()
    first_batch, _ = _drain(
        first.load_from_checkpoint(0, time.time() + 10, first_checkpoint)
    )
    second_checkpoint = second.build_dummy_checkpoint()
    second_batch, _ = _drain(
        second.load_from_checkpoint(0, time.time() + 10, second_checkpoint)
    )

    assert isinstance(first_batch[0], Document)
    assert isinstance(second_batch[0], Document)
    assert first_batch[0].id == second_batch[0].id


def test_slim_docs_cover_all_files(source_root: Path) -> None:
    for index in range(3):
        (source_root / f"f{index}.txt").write_text(f"{index}")

    connector = _make_connector(source_root, batch_size=2)
    slim_batches = list(
        connector.retrieve_all_slim_docs(start=None, end=None, callback=None)
    )

    slim_ids = [slim.id for batch in slim_batches for slim in batch]
    assert len(slim_ids) == 3
    assert len(set(slim_ids)) == 3
    assert len(slim_batches) == 2  # batch_size=2 -> batches of 2 and 1


def test_slim_preflight_enforces_minimum_prune_files(source_root: Path) -> None:
    (source_root / "only.txt").write_text("one file")

    connector = _make_connector(source_root, minimum_prune_files=5)
    with pytest.raises(ConnectorValidationError):
        list(connector.retrieve_all_slim_docs(start=None, end=None, callback=None))


def test_reindex_resolves_failures_via_document_link(source_root: Path) -> None:
    (source_root / "retry.txt").write_text("retry me")

    connector = _make_connector(source_root)
    document_id = connector._document_id("retry.txt")
    failure = ConnectorFailure(
        failed_document=DocumentFailure(
            document_id=document_id,
            document_link=connector._directory_uri("retry.txt"),
        ),
        failure_message="synthetic failure",
    )

    results = list(connector.reindex([failure]))
    documents = _documents(results)
    assert len(documents) == 1
    assert documents[0].metadata["relative_path"] == "retry.txt"


def test_reindex_passes_through_unresolvable_failures(source_root: Path) -> None:
    connector = _make_connector(source_root)
    failure = ConnectorFailure(
        failed_document=DocumentFailure(
            document_id="directory:docs:unknown",
            document_link=None,
        ),
        failure_message="synthetic failure",
    )
    results = list(connector.reindex([failure]))
    assert results == [failure]


def test_checkpoint_json_roundtrip(source_root: Path) -> None:
    connector = _make_connector(source_root)
    checkpoint = DirectoryCheckpoint(
        pending_directories=["sub"],
        current_directory=CurrentDirectory(
            relative_directory="sub", file_names=["a.txt"], offset=1
        ),
        has_more=True,
    )
    restored = connector.validate_checkpoint_json(checkpoint.model_dump_json())
    assert restored == checkpoint


def test_zero_max_file_size_is_unlimited(source_root: Path) -> None:
    """max_file_size_mb=0 disables the per-file size check entirely."""
    (source_root / "big.txt").write_bytes(b"x" * 2048)

    connector = _make_connector(source_root, batch_size=10, max_file_size_mb=0)
    connector.validate_connector_settings()
    results = _run_to_completion(connector, start=0, end=time.time() + 10)

    assert [r for r in results if isinstance(r, ConnectorFailure)] == []
    assert [r for r in results if isinstance(r, DocumentFailure)] == []
    assert len(_documents(results)) == 1


def test_zero_max_file_size_ignores_small_limits(source_root: Path) -> None:
    """A file far above a *set* limit fails; the same file passes with 0."""
    (source_root / "big.txt").write_bytes(b"x" * 4096)

    limited = _make_connector(source_root, batch_size=10, max_file_size_mb=1)
    limited.max_file_size_bytes = 1024
    results = _run_to_completion(limited, start=0, end=time.time() + 10)
    assert len([r for r in results if isinstance(r, ConnectorFailure)]) == 1

    unlimited = _make_connector(source_root, batch_size=10, max_file_size_mb=0)
    results = _run_to_completion(unlimited, start=0, end=time.time() + 10)
    assert len(_documents(results)) == 1
    assert not [
        r for r in results if isinstance(r, (ConnectorFailure, DocumentFailure))
    ]


def test_negative_max_file_size_rejected(source_root: Path) -> None:
    with pytest.raises(ConnectorValidationError):
        _make_connector(source_root, max_file_size_mb=-1)


def test_zero_max_directories_is_unlimited(source_root: Path) -> None:
    """max_directories_per_batch=0 removes the per-batch directory scan limit."""
    for index in range(3):
        directory = source_root / f"sub-{index}"
        directory.mkdir()
        (directory / "note.txt").write_text(f"content {index}")

    connector = _make_connector(source_root, batch_size=10, max_directories_per_batch=0)
    connector.validate_connector_settings()
    results = _run_to_completion(connector, start=0, end=time.time() + 10)

    assert len(_documents(results)) == 3
    assert [r for r in results if isinstance(r, ConnectorFailure)] == []


def test_negative_max_directories_rejected(source_root: Path) -> None:
    with pytest.raises(ConnectorValidationError):
        _make_connector(source_root, max_directories_per_batch=-1)


def test_connector_without_source_id_uses_derived_identity(source_root: Path) -> None:
    """The UI form does not send source_id; the connector must still work and
    derive a stable identity from the resolved root."""
    (source_root / "doc.txt").write_text("content")

    connector = DirectoryConnector(str(source_root))
    connector.validate_connector_settings()
    results = _run_to_completion(connector, start=0, end=time.time() + 10)
    documents = _documents(results)
    assert len(documents) == 1
    assert documents[0].id.startswith("directory:dir-")

    second = DirectoryConnector(str(source_root))
    second_results = _run_to_completion(second, start=0, end=time.time() + 10)
    second_documents = _documents(second_results)
    assert len(second_documents) == 1
    assert second_documents[0].id == documents[0].id


def test_explicit_source_id_still_wins_over_derivation(source_root: Path) -> None:
    (source_root / "doc.txt").write_text("content")

    connector = _make_connector(source_root, source_id="geodata")
    results = _run_to_completion(connector, start=0, end=time.time() + 10)
    documents = _documents(results)
    assert len(documents) == 1
    assert documents[0].id.startswith("directory:geodata:")


def test_connector_config_accepts_missing_source_id() -> None:
    """DirectoryConnectorConfig must validate UI-created configs (no source_id)."""
    from onyx.connectors.directory.config import DirectoryConnectorConfig

    config = DirectoryConnectorConfig.model_validate(
        {"root_directory": "/data/documents"}
    )
    assert config.source_id is None


def test_posix_backslash_filename_is_indexed(source_root: Path) -> None:
    """A literal backslash is a valid POSIX filename and must not silently
    drop the file (old code rewrote it to a path separator)."""
    name = "back\\slash.txt"
    (source_root / name).write_text("content")

    connector = _make_connector(source_root, batch_size=10)
    results = _run_to_completion(connector, start=0, end=time.time() + 10)

    documents = _documents(results)
    assert len(documents) == 1
    # The file must be indexed; its identity is the canonicalized form, the
    # filesystem access uses the raw name (see _absolute_path).
    assert documents[0].metadata["relative_path"] == "back/slash.txt"


def test_nfd_filename_is_indexed(source_root: Path) -> None:
    """NFD-stored names (e.g. macOS-created files on an NFS share) must not
    be silently dropped by NFC normalization before filesystem access."""
    name = unicodedata.normalize("NFD", "café.txt")
    (source_root / name).write_text("accented")

    connector = _make_connector(source_root, batch_size=10)
    results = _run_to_completion(connector, start=0, end=time.time() + 10)

    documents = _documents(results)
    assert len(documents) == 1
    assert documents[0].metadata["relative_path"] == unicodedata.normalize(
        "NFC", "café.txt"
    )


def test_reindex_resolves_raw_path_from_uri(source_root: Path) -> None:
    """Failures record the raw path in the URI so reindex resolves the name
    the filesystem stores (NFD case)."""
    name = unicodedata.normalize("NFD", "café.txt")
    (source_root / name).write_text("accented")

    connector = _make_connector(source_root)
    document_id = connector._document_id(name)
    failure = ConnectorFailure(
        failed_document=DocumentFailure(
            document_id=document_id,
            document_link=connector._directory_uri(name),
        ),
        failure_message="synthetic failure",
    )

    results = list(connector.reindex([failure]))
    documents = _documents(results)
    assert len(documents) == 1


def test_document_ids_distinguish_raw_names(source_root: Path) -> None:
    """A root file ``a\\b.txt`` and a nested ``a/b.txt`` normalize to the
    same NFC/slash form; their document ids must still differ because the
    raw names are distinct byte strings (otherwise the second file
    suppresses the first in the indexing pipeline)."""
    (source_root / "a\\b.txt").write_text("root file")
    (source_root / "a").mkdir()
    (source_root / "a" / "b.txt").write_text("nested file")

    connector = _make_connector(source_root, batch_size=10)
    results = _run_to_completion(connector, start=0, end=time.time() + 10)

    documents = _documents(results)
    assert len(documents) == 2
    assert len({document.id for document in documents}) == 2


def test_produced_failure_keeps_raw_path_for_reindex(source_root: Path) -> None:
    """A failure produced through load_from_checkpoint for an NFD-named file
    must carry the raw name in its URI: reindex has to resolve the name the
    filesystem stores, otherwise the retry is silently lost."""
    name = unicodedata.normalize("NFD", "caf\u00e9.txt")
    (source_root / name).write_text("")

    connector = _make_connector(source_root, batch_size=10)
    results = _run_to_completion(connector, start=0, end=time.time() + 10)
    failures = [result for result in results if isinstance(result, ConnectorFailure)]
    assert len(failures) == 1
    assert connector._relative_path_from_failure(failures[0]) == name

    retried = list(connector.reindex(failures))
    # The file is still empty, so the retry fails again -- but it must be
    # resolved and re-raised, not silently dropped.
    assert len(retried) == 1
    assert isinstance(retried[0], ConnectorFailure)
    assert (
        retried[0].failed_document.document_id
        == failures[0].failed_document.document_id
    )


def test_intermediate_symlink_swap_yields_failure_not_document(
    source_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for the CodeRabbit TOCTOU finding (CWE-367).

    O_NOFOLLOW in no_follow_opener only protects the final path component:
    if an intermediate directory is swapped for a symlink pointing outside
    the root in the gap between _absolute_path() validation and open(),
    the kernel follows it and a file outside the root would be indexed.

    The swap is staged inside a patched os.path.realpath -- right where
    _absolute_path() resolves the path -- which makes the race
    deterministic instead of timing-dependent. The file must surface as a
    ConnectorFailure (like any other read failure), never as a Document.
    """
    sub = source_root / "sub"
    sub.mkdir()
    (sub / "file.txt").write_text("harmless")
    outside = source_root.parent / "outside"
    outside.mkdir()
    # Same name, different content: after the swap the validated path
    # root/sub/file.txt resolves through the symlink to this outside file.
    (outside / "file.txt").write_text("secret from outside the root")

    connector = _make_connector(source_root)
    real_realpath = os.path.realpath
    validated = real_realpath(sub / "file.txt")

    def realpath_with_swap(path: str, *args: Any, **kwargs: Any) -> str:
        resolved = real_realpath(path, *args, **kwargs)
        if resolved == validated:
            # Attacker wins the race: replace the validated intermediate
            # directory with a symlink to outside the root.
            os.rename(sub, source_root / "sub.bak")
            os.symlink(str(outside), str(sub))
        return resolved

    monkeypatch.setattr(os.path, "realpath", realpath_with_swap, raising=True)

    result = connector._process_path(
        "sub/file.txt", start=None, end=None, apply_time_window=False
    )

    assert isinstance(result, ConnectorFailure), (
        f"expected ConnectorFailure, got {type(result).__name__}: {result!r}"
    )


def test_same_size_edit_with_restored_mtime_advances_doc_updated_at(
    source_root: Path,
) -> None:
    """Regression for the CodeRabbit Runde 4 finding (Major).

    A same-size edit whose mtime is restored (rsync -a, tar) is admitted by
    its ctime, but doc_updated_at has to come from that same change timestamp:
    with only the restored mtime the stored timestamp equals the new one and
    the content-hash gate (which skips TabularSections) keeps the old content.
    """
    path = source_root / "report.txt"
    path.write_text("alpha,1")
    restored_mtime = time.time() - 3600
    os.utime(path, (restored_mtime, restored_mtime))

    connector = _make_connector(source_root, batch_size=10)
    first = _documents(_run_to_completion(connector, start=0, end=time.time() + 10))
    assert len(first) == 1
    first_updated_at = first[0].doc_updated_at

    time.sleep(0.01)
    path.write_text("alpha,2")  # same byte size
    os.utime(path, (restored_mtime, restored_mtime))  # restore the mtime
    edited_ctime = path.stat().st_ctime

    second = _documents(
        _run_to_completion(connector, start=restored_mtime, end=time.time() + 10)
    )
    assert len(second) == 1
    assert second[0].doc_updated_at == datetime.fromtimestamp(
        max(restored_mtime, edited_ctime), tz=timezone.utc
    )
    assert second[0].doc_updated_at > first_updated_at


class _FixedHeartbeat(IndexingHeartbeatInterface):
    """A pruning-style heartbeat: the stop flag is read, progress recorded."""

    def __init__(self, stop: bool = False) -> None:
        self.stop = stop
        self.progress_calls: list[tuple[str, int]] = []

    def should_stop(self) -> bool:
        return self.stop

    def progress(self, tag: str, amount: int) -> None:
        self.progress_calls.append((tag, amount))


def test_slim_preflight_stop_signal_raises_instead_of_empty_listing(
    source_root: Path,
) -> None:
    """A stopped preflight must raise, not yield no documents: an empty
    listing would read as every document deleted."""
    (source_root / "only.txt").write_text("one file")

    connector = _make_connector(source_root, batch_size=10)
    heartbeat = _FixedHeartbeat(stop=True)
    with pytest.raises(RuntimeError, match="stop signal"):
        list(connector.retrieve_all_slim_docs(callback=heartbeat))


def test_slim_preflight_emits_heartbeat_batches_while_walking(
    source_root: Path,
) -> None:
    """The pruning caller passes no callback to retrieve_all_slim_docs: the
    heartbeat has to come out as an empty batch so the caller keeps checking
    its stop signal and renewing its lock during the walk (CodeRabbit
    Runde 4, Minor)."""
    directories = 64 + 5  # past the first heartbeat interval
    for index in range(directories):
        subdirectory = source_root / f"d{index:03d}"
        subdirectory.mkdir()
        (subdirectory / "file.txt").write_text("x")

    connector = _make_connector(source_root, batch_size=100)
    batches = list(connector.retrieve_all_slim_docs())

    assert batches[0] == []  # heartbeat before the listing
    slim_ids = [slim.id for batch in batches for slim in batch]
    assert len(slim_ids) == directories


def test_slim_listing_honours_caller_stop_between_heartbeat_batches(
    source_root: Path,
) -> None:
    """Mirrors extract_ids_from_runnable_connector, which passes no callback
    to the connector and only sees the batches it yields: a stop that fires
    while the walk runs must end the listing before any document id is read."""
    directories = 64 + 5
    for index in range(directories):
        subdirectory = source_root / f"d{index:03d}"
        subdirectory.mkdir()
        (subdirectory / "file.txt").write_text("x")

    connector = _make_connector(source_root, batch_size=100)
    caller_heartbeat = _FixedHeartbeat()
    delivered: list[list[Any]] = []
    with pytest.raises(RuntimeError, match="Stop signal"):
        for batch in connector.retrieve_all_slim_docs():
            if caller_heartbeat.should_stop():
                raise RuntimeError("extract_ids: Stop signal detected")
            delivered.append(batch)
            caller_heartbeat.progress("extract_ids", len(batch))
            caller_heartbeat.stop = True

    assert delivered == [[]]  # the heartbeat batch, no document ids


def test_source_link_for_leading_backslash_uses_native_path(
    source_root: Path,
) -> None:
    """CodeRabbit Runde 6 (Minor): ``link_base_url`` serves the native
    directory tree, so the link is built from the native relative path with
    each segment percent-encoded. A POSIX file ``\\notes.txt`` must keep its
    literal backslash (``%5Cnotes.txt``) instead of collapsing into a leading
    empty path segment (``.../docs//notes.txt``)."""
    name = "\\notes.txt"
    (source_root / name).write_text("content")

    connector = _make_connector(
        source_root, batch_size=10, link_base_url="https://files.example/docs"
    )
    results = _run_to_completion(connector, start=0, end=time.time() + 10)
    documents = _documents(results)
    assert len(documents) == 1
    section_links = [section.link for section in documents[0].sections]
    assert section_links == ["https://files.example/docs/%5Cnotes.txt"]
    # Display-normalized metadata and the raw-path identity stay unchanged.
    assert documents[0].metadata["relative_path"] == "/notes.txt"
    assert documents[0].id == connector._document_id(name)


def test_source_link_encodes_native_relative_path(source_root: Path) -> None:
    """Counter-check: ordinary and nested native paths keep their URL form;
    a literal backslash inside a name is encoded, never turned into a
    separator."""
    (source_root / "notes.txt").write_text("root")
    nested = source_root / "sub"
    nested.mkdir()
    (nested / "b.txt").write_text("nested")
    (source_root / "a\\b.txt").write_text("literal backslash")

    connector = _make_connector(
        source_root, batch_size=10, link_base_url="https://files.example/docs"
    )
    results = _run_to_completion(connector, start=0, end=time.time() + 10)
    documents = _documents(results)
    links = {
        document.metadata["relative_path"]: document.sections[0].link
        for document in documents
    }
    assert links == {
        "notes.txt": "https://files.example/docs/notes.txt",
        "sub/b.txt": "https://files.example/docs/sub/b.txt",
        "a/b.txt": "https://files.example/docs/a%5Cb.txt",
    }
    assert connector._source_link("a\\b.txt") == "https://files.example/docs/a%5Cb.txt"


def test_leading_backslash_filename_is_indexed_and_listed(source_root: Path) -> None:
    """CodeRabbit Runde 5 (Minor): a POSIX file named ``\\notes.txt`` is
    display-normalized to ``/notes.txt``. Validating that display form as a
    native path raised ConnectorValidationError inside _scan_directory and
    aborted checkpointed indexing and slim enumeration."""
    name = "\\notes.txt"
    (source_root / name).write_text("content")

    connector = _make_connector(source_root, batch_size=10)
    results = _run_to_completion(connector, start=0, end=time.time() + 10)
    documents = _documents(results)
    assert len(documents) == 1
    assert documents[0].metadata["relative_path"] == "/notes.txt"

    slim_batches = list(connector.retrieve_all_slim_docs(start=None, end=None))
    slim_ids = [slim.id for batch in slim_batches for slim in batch]
    assert slim_ids == [documents[0].id]


def _slow_single_directory_heartbeat_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, int]:
    """Makes one directory scan look slow: every candidate check advances a
    fake monotonic clock past the preflight heartbeat interval, so the
    heartbeat has to fire inside the directory scan."""
    import onyx.connectors.directory.connector as connector_module

    clock = {"now": 1000.0}
    monkeypatch.setattr(
        connector_module,
        "time",
        SimpleNamespace(monotonic=lambda: clock["now"]),
    )
    seen = {"entries": 0}
    original_is_candidate = DirectoryConnector._is_candidate_file

    def slow_is_candidate(self: DirectoryConnector, relative_path: str) -> bool:
        seen["entries"] += 1
        clock["now"] += 6.0
        return original_is_candidate(self, relative_path)

    monkeypatch.setattr(DirectoryConnector, "_is_candidate_file", slow_is_candidate)
    return seen


def test_slim_preflight_heartbeats_during_a_single_slow_directory(
    source_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CodeRabbit Runde 5 reply (thread 4916052043): the heartbeat must also
    fire while one large or slow directory is still being scanned, not only
    between directories."""
    total_files = 5
    for index in range(total_files):
        (source_root / f"file-{index}.txt").write_text(str(index))

    seen = _slow_single_directory_heartbeat_probe(monkeypatch)
    connector = _make_connector(source_root, batch_size=100)

    batches = connector.retrieve_all_slim_docs()
    first_batch = next(batches)
    assert first_batch == []  # heartbeat emitted from inside the scan
    assert seen["entries"] < total_files

    slim_ids = [slim.id for batch in [first_batch, *list(batches)] for slim in batch]
    assert len(slim_ids) == total_files
    assert len(set(slim_ids)) == total_files


def test_slim_preflight_progress_callback_fires_during_a_single_slow_directory(
    source_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    total_files = 5
    for index in range(total_files):
        (source_root / f"file-{index}.txt").write_text(str(index))

    seen = _slow_single_directory_heartbeat_probe(monkeypatch)

    class _RecordingHeartbeat(_FixedHeartbeat):
        def __init__(self) -> None:
            super().__init__()
            self.entries_at_progress: list[tuple[str, int]] = []

        def progress(self, tag: str, amount: int) -> None:
            super().progress(tag, amount)
            self.entries_at_progress.append((tag, seen["entries"]))

    heartbeat = _RecordingHeartbeat()
    connector = _make_connector(source_root, batch_size=100)
    slim_ids = [
        slim.id
        for batch in connector.retrieve_all_slim_docs(callback=heartbeat)
        for slim in batch
    ]
    assert len(set(slim_ids)) == total_files

    preflight_progress = [
        entries
        for tag, entries in heartbeat.entries_at_progress
        if tag == "directory_slim_preflight"
    ]
    assert preflight_progress
    assert min(preflight_progress) < total_files
