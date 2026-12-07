from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, create_autospec, patch

import pytest

from onyx.access.models import ExternalAccess
from onyx.connectors.connector_runner import CheckpointOutputWrapper
from onyx.connectors.exceptions import ConnectorValidationError, CredentialInvalidError
from onyx.connectors.models import (
    ConnectorFailure,
    Document,
    DocumentFailure,
    HierarchyNode,
    SlimDocument,
)
from onyx.connectors.smb import connector as smb_connector
from onyx.connectors.smb.access import SmbAccessWalker
from onyx.connectors.smb.connector import PATH_METADATA_KEY, SmbConnector
from onyx.connectors.smb.models import (
    FILE_ATTRIBUTE_DIRECTORY,
    FILE_ATTRIBUTE_OFFLINE,
    FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS,
    FILE_ATTRIBUTE_REPARSE_POINT,
    SmbCheckpoint,
    SmbEntry,
    SmbFile,
)
from onyx.connectors.smb.source_operations import (
    SmbAccessDeniedError,
    SmbNotFoundError,
    SmbRequestError,
    SmbSourceOperations,
)

OLD = datetime(2025, 1, 1, tzinfo=timezone.utc)
UPDATED = datetime(2026, 3, 1, tzinfo=timezone.utc)
WINDOW_START = datetime(2026, 2, 1, tzinfo=timezone.utc).timestamp()
WINDOW_END = datetime(2026, 4, 1, tzinfo=timezone.utc).timestamp()
ROOT_ID = "smb://files.example.com/Plans"

Tree = dict[str, list[SmbEntry] | Exception]


def _file(
    name: str,
    *,
    written: datetime = UPDATED,
    changed: datetime | None = None,
    created: datetime | None = None,
    size: int = 10,
    attributes: int = 0,
) -> SmbEntry:
    return SmbEntry(
        name=name,
        attributes=attributes,
        creation_time=created or written,
        last_write_time=written,
        change_time=changed or written,
        size=size,
    )


def _folder(
    name: str,
    *,
    written: datetime = OLD,
    changed: datetime | None = None,
    attributes: int = 0,
) -> SmbEntry:
    return SmbEntry(
        name=name,
        attributes=FILE_ATTRIBUTE_DIRECTORY | attributes,
        creation_time=OLD,
        last_write_time=written,
        change_time=changed or written,
        size=0,
    )


@pytest.fixture(autouse=True)
def _no_unstructured_key() -> Generator[None, None, None]:
    with patch(
        "onyx.file_processing.extract_file_text.get_unstructured_api_key",
        return_value=None,
    ):
        yield


def _connector(
    tree: Tree,
    *,
    path_prefix: str = "",
    excluded_paths: list[str] | None = None,
    index_offline_files: bool = False,
    root_written: datetime = OLD,
) -> tuple[SmbConnector, MagicMock]:
    """A connector whose gateway serves ``tree`` by folder path and returns
    each file's path as its text."""
    connector = SmbConnector(
        host="Files.Example.com",
        share="Plans",
        path_prefix=path_prefix,
        excluded_paths=excluded_paths,
        index_offline_files=index_offline_files,
    )
    ops = create_autospec(SmbSourceOperations, instance=True)

    def list_folder(*, path: str) -> list[SmbEntry]:
        listing = tree[path]
        if isinstance(listing, Exception):
            raise listing
        return listing

    ops.list_folder.side_effect = list_folder
    ops.stat.side_effect = lambda *, path: _folder(  # noqa: ARG005
        path.rsplit("/", 1)[-1], written=root_written
    )
    ops.read_file.side_effect = lambda *, path, max_bytes: SmbFile(  # noqa: ARG005
        size=len(path), content=path.encode()
    )
    connector._ops = ops
    return connector, ops


def _step(
    connector: SmbConnector, checkpoint: SmbCheckpoint
) -> tuple[list[Document | HierarchyNode | ConnectorFailure], SmbCheckpoint]:
    items: list[Document | HierarchyNode | ConnectorFailure] = []
    next_checkpoint: SmbCheckpoint | None = None
    for document, node, failure, returned in CheckpointOutputWrapper[SmbCheckpoint]()(
        connector.load_from_checkpoint(WINDOW_START, WINDOW_END, checkpoint)
    ):
        items.extend(item for item in (document, node, failure) if item is not None)
        next_checkpoint = returned or next_checkpoint
    assert next_checkpoint is not None
    # Every step survives the JSON round trip the checkpoint store makes.
    return items, connector.validate_checkpoint_json(next_checkpoint.model_dump_json())


def _run(connector: SmbConnector) -> list[Document | HierarchyNode | ConnectorFailure]:
    items: list[Document | HierarchyNode | ConnectorFailure] = []
    checkpoint = connector.build_dummy_checkpoint()
    for _ in range(100):
        step_items, checkpoint = _step(connector, checkpoint)
        items.extend(step_items)
        if not checkpoint.has_more:
            return items
    raise AssertionError("The walk did not finish.")


def _document_ids(items: list[Document | HierarchyNode | ConnectorFailure]) -> set[str]:
    return {item.id for item in items if isinstance(item, Document)}


def _node_ids(items: list[Document | HierarchyNode | ConnectorFailure]) -> list[str]:
    return [item.raw_node_id for item in items if isinstance(item, HierarchyNode)]


def test_walk_indexes_every_folder_with_ids_scoped_by_host_and_share() -> None:
    connector, _ = _connector(
        {
            "": [_folder("Projects"), _file("readme.txt")],
            "Projects": [_folder("Alpha"), _file("b.txt")],
            "Projects/Alpha": [_file("plan.txt")],
        }
    )

    items = _run(connector)

    assert _document_ids(items) == {
        f"{ROOT_ID}/readme.txt",
        f"{ROOT_ID}/Projects/b.txt",
        f"{ROOT_ID}/Projects/Alpha/plan.txt",
    }
    assert _node_ids(items) == [
        ROOT_ID,
        f"{ROOT_ID}/Projects",
        f"{ROOT_ID}/Projects/Alpha",
    ]
    plan = next(
        item
        for item in items
        if isinstance(item, Document) and item.id.endswith("plan.txt")
    )
    assert plan.parent_hierarchy_raw_node_id == f"{ROOT_ID}/Projects/Alpha"
    assert plan.metadata[PATH_METADATA_KEY] == (
        "\\\\Files.Example.com\\Plans\\Projects\\Alpha\\plan.txt"
    )
    # A browser blocks file links, so the document has none.
    assert all(section.link is None for section in plan.sections)


def test_a_step_stops_at_the_file_limit_and_resumes_after_the_last_name() -> None:
    connector, ops = _connector(
        {
            "": [_file("c.txt"), _folder("sub"), _file("a.txt"), _file("b.txt")],
            "sub": [_file("d.txt")],
        }
    )

    with patch.object(smb_connector, "FILES_PER_STEP", 2):
        first, checkpoint = _step(connector, connector.build_dummy_checkpoint())
        assert _document_ids(first) == {f"{ROOT_ID}/a.txt", f"{ROOT_ID}/b.txt"}
        assert checkpoint.has_more and checkpoint.last_name == "b.txt"
        assert checkpoint.current is not None and checkpoint.current.path == ""

        second, checkpoint = _step(connector, checkpoint)
        # "sub" sorts after "c.txt": the resumed step still queues it.
        assert _document_ids(second) == {f"{ROOT_ID}/c.txt"}
        assert _node_ids(second) == [f"{ROOT_ID}/sub"]
        assert [folder.path for folder in checkpoint.pending] == ["sub"]

        third, checkpoint = _step(connector, checkpoint)

    assert _document_ids(third) == {f"{ROOT_ID}/sub/d.txt"}
    assert not checkpoint.has_more
    assert ops.read_file.call_count == 4


@pytest.mark.parametrize(
    "entry, indexed",
    [
        (_file("new.txt"), True),
        (_file("old.txt", written=OLD), False),
        # Copied onto the share: the last write time stays old.
        (_file("copied.txt", written=OLD, created=UPDATED), True),
        # Renamed, moved in, or given a new ACL.
        (_file("renamed.txt", written=OLD, changed=UPDATED), True),
        (_file("future.txt", written=UPDATED + timedelta(days=365)), False),
    ],
)
def test_the_newest_of_three_timestamps_decides_the_window(
    entry: SmbEntry, indexed: bool
) -> None:
    connector, _ = _connector({"": [entry]})

    assert bool(_document_ids(_run(connector))) is indexed


def test_a_large_folder_takes_larger_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each step lists the folder again, so the number of listings stays
    bounded."""
    monkeypatch.setattr(smb_connector, "FILES_PER_STEP", 2)
    monkeypatch.setattr(smb_connector, "MAX_LISTINGS_PER_FOLDER", 2)
    connector, ops = _connector(
        {"": [_file(f"f{index:02}.txt") for index in range(12)]}
    )

    assert len(_document_ids(_run(connector))) == 12
    # One more listing finds nothing left after a step that ended on the last file.
    assert ops.list_folder.call_count <= 3


def test_a_renamed_folder_indexes_its_unchanged_files() -> None:
    """A rename gives every file below a new document id and no new
    timestamp."""
    old_file = _file("plan.txt", written=OLD)
    connector, _ = _connector(
        {
            "": [
                _folder("Renamed", changed=UPDATED),
                _folder("Untouched"),
            ],
            "Renamed": [_folder("Deep"), old_file],
            "Renamed/Deep": [old_file],
            "Untouched": [old_file],
        }
    )

    assert _document_ids(_run(connector)) == {
        f"{ROOT_ID}/Renamed/plan.txt",
        f"{ROOT_ID}/Renamed/Deep/plan.txt",
    }


def test_a_path_prefix_folder_renamed_into_place_indexes_its_old_files() -> None:
    old_file = _file("plan.txt", written=OLD)
    connector, ops = _connector({"Docs": [old_file]}, path_prefix="Docs")
    renamed = _folder("Docs", changed=UPDATED)
    ops.stat.side_effect = lambda *, path: (
        renamed if path == "Docs" else _folder("", written=UPDATED)
    )

    assert _document_ids(_run(connector)) == {f"{ROOT_ID}/Docs/plan.txt"}


def test_a_path_prefix_below_an_unreadable_parent_still_indexes() -> None:
    connector, ops = _connector(
        {"Docs": [_file("plan.txt", written=OLD)]}, path_prefix="Docs"
    )
    moved = _folder("Docs", changed=UPDATED)

    def stat(*, path: str) -> SmbEntry:
        if path == "":
            raise SmbAccessDeniedError("denied")
        return moved

    ops.stat.side_effect = stat

    assert _document_ids(_run(connector)) == {f"{ROOT_ID}/Docs/plan.txt"}


def test_a_folder_renamed_and_then_written_to_still_indexes_its_files() -> None:
    """A new entry in the folder sets its change time and last write time to
    one instant, which hides the rename. The parent's last write time shows
    that one of its entries was renamed."""
    old_file = _file("plan.txt", written=OLD)
    tree: Tree = {
        "": [_folder("Busy", written=UPDATED)],
        "Busy": [old_file],
    }

    renamed, _ = _connector(tree, root_written=UPDATED)
    only_written_to, _ = _connector(tree, root_written=OLD)

    assert _document_ids(_run(renamed)) == {f"{ROOT_ID}/Busy/plan.txt"}
    assert _document_ids(_run(only_written_to)) == set()


def test_walk_skips_what_it_must_not_follow_or_read() -> None:
    connector, ops = _connector(
        {
            "": [
                _folder("Junction", attributes=FILE_ATTRIBUTE_REPARSE_POINT),
                _file("link.txt", attributes=FILE_ATTRIBUTE_REPARSE_POINT),
                _file("tiered.txt", attributes=FILE_ATTRIBUTE_OFFLINE),
                _file("cloud.txt", attributes=FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS),
                _file("~$report.docx"),
                _file("Thumbs.db"),
                _file("desktop.ini"),
                _file("drawing.dwg"),
                _file("huge.txt", size=10**12),
                _folder("Private"),
                _folder("Archive"),
                _file("kept.txt"),
            ],
            "Private": SmbAccessDeniedError("denied"),
            "Archive": [_file("old.txt")],
        },
        excluded_paths=["archive"],
    )

    items = _run(connector)

    assert _document_ids(items) == {f"{ROOT_ID}/kept.txt"}
    assert _node_ids(items) == [ROOT_ID, f"{ROOT_ID}/Private"]
    assert [call.kwargs["path"] for call in ops.list_folder.call_args_list] == [
        "",
        "Private",
    ]


def test_offline_files_are_read_when_the_option_is_on() -> None:
    connector, _ = _connector(
        {"": [_file("tiered.txt", attributes=FILE_ATTRIBUTE_OFFLINE)]},
        index_offline_files=True,
    )

    assert _document_ids(_run(connector)) == {f"{ROOT_ID}/tiered.txt"}


def test_path_prefix_yields_its_folders_and_must_be_readable() -> None:
    connector, _ = _connector(
        {"Projects/Alpha": [_file("plan.txt")]}, path_prefix="\\Projects\\Alpha\\"
    )
    denied, _ = _connector(
        {"Projects": SmbAccessDeniedError("denied")}, path_prefix="Projects"
    )

    items = _run(connector)

    assert _node_ids(items) == [
        ROOT_ID,
        f"{ROOT_ID}/Projects",
        f"{ROOT_ID}/Projects/Alpha",
    ]
    assert _document_ids(items) == {f"{ROOT_ID}/Projects/Alpha/plan.txt"}
    with pytest.raises(SmbAccessDeniedError):
        _run(denied)


def test_one_failed_file_is_a_failure_and_a_bad_credential_stops_the_run() -> None:
    connector, ops = _connector({"": [_file("a.txt"), _file("b.txt")]})
    ops.read_file.side_effect = [
        SmbRequestError("sharing violation", status_code=None),
        SmbFile(size=1, content=b"b"),
    ]

    items = _run(connector)

    failures = [item for item in items if isinstance(item, ConnectorFailure)]
    assert len(failures) == 1
    assert failures[0].failed_document is not None
    assert failures[0].failed_document.document_id == f"{ROOT_ID}/a.txt"
    assert _document_ids(items) == {f"{ROOT_ID}/b.txt"}

    ops.read_file.side_effect = CredentialInvalidError("password expired")
    with pytest.raises(CredentialInvalidError):
        _run(connector)


def _slim(connector: SmbConnector, callback: MagicMock | None = None) -> list[str]:
    return [
        item.id if isinstance(item, SlimDocument) else item.raw_node_id
        for batch in connector.retrieve_all_slim_docs(callback=callback)
        for item in batch
    ]


def test_slim_walk_lists_the_files_indexing_admits_without_the_window() -> None:
    connector, _ = _connector(
        {
            "": [
                _folder("Projects"),
                _folder("Private"),
                _file("old.txt", written=OLD),
                _file("drawing.dwg"),
                _file("~$lock.docx"),
            ],
            "Projects": [_file("plan.txt")],
            "Private": SmbAccessDeniedError("denied"),
        }
    )

    assert set(_slim(connector)) == {
        ROOT_ID,
        f"{ROOT_ID}/Projects",
        f"{ROOT_ID}/Private",
        f"{ROOT_ID}/old.txt",
        f"{ROOT_ID}/Projects/plan.txt",
    }


@pytest.mark.parametrize(
    "error",
    [SmbNotFoundError("gone"), SmbRequestError("server error", status_code=None)],
)
def test_slim_walk_raises_on_a_listing_error_so_pruning_deletes_nothing(
    error: Exception,
) -> None:
    connector, _ = _connector({"": [_folder("Projects")], "Projects": error})

    with pytest.raises(type(error)):
        _slim(connector)


def test_slim_walk_raises_on_the_stop_signal() -> None:
    connector, _ = _connector({"": [_file("a.txt")]})
    callback = MagicMock()
    callback.should_stop.return_value = True

    with pytest.raises(RuntimeError, match="stop signal"):
        _slim(connector, callback)


def test_prune_listing_leaves_out_recently_changed_files_it_may_not_read() -> None:
    recent = datetime.now(timezone.utc) - timedelta(days=1)
    connector, ops = _connector(
        {
            "": [
                # Content untouched; the access list changed yesterday.
                _file("revoked.txt", written=OLD, changed=recent),
                _file("deleted.txt", changed=recent),
                _file("readable.txt", changed=recent),
                _file("old.txt", written=OLD),
            ]
        }
    )

    def check_readable(*, path: str) -> None:
        if path == "revoked.txt":
            raise SmbAccessDeniedError("denied")
        if path == "deleted.txt":
            raise SmbNotFoundError("gone")

    ops.check_readable.side_effect = check_readable

    assert set(_slim(connector)) == {
        ROOT_ID,
        f"{ROOT_ID}/readable.txt",
        f"{ROOT_ID}/old.txt",
    }
    # Only the recently changed files are opened.
    assert {call.kwargs["path"] for call in ops.check_readable.call_args_list} == {
        "revoked.txt",
        "deleted.txt",
        "readable.txt",
    }


def test_prune_listing_raises_when_a_read_check_fails_otherwise() -> None:
    recent = datetime.now(timezone.utc) - timedelta(days=1)
    connector, ops = _connector({"": [_file("a.txt", changed=recent)]})
    ops.check_readable.side_effect = SmbRequestError("server error", status_code=None)

    with pytest.raises(SmbRequestError):
        _slim(connector)


def test_reindex_reads_a_failed_file_again_and_rejects_other_shares() -> None:
    connector, ops = _connector({}, path_prefix="Projects")
    ops.stat.side_effect = lambda *, path: _file(path.rsplit("/", 1)[-1])

    def failure(document_id: str) -> ConnectorFailure:
        return ConnectorFailure(
            failed_document=DocumentFailure(document_id=document_id),
            failure_message="failed",
        )

    items = list(
        connector.reindex(
            [
                failure(f"{ROOT_ID}/Projects/Alpha/plan.txt"),
                failure(f"{ROOT_ID}/Other/plan.txt"),
                failure("smb://files.example.com/Other/Projects/plan.txt"),
            ]
        )
    )

    assert [item.id for item in items if isinstance(item, Document)] == [
        f"{ROOT_ID}/Projects/Alpha/plan.txt"
    ]
    assert len([item for item in items if isinstance(item, ConnectorFailure)]) == 2
    assert [item.raw_node_id for item in items if isinstance(item, HierarchyNode)] == [
        ROOT_ID,
        f"{ROOT_ID}/Projects",
        f"{ROOT_ID}/Projects/Alpha",
    ]


def test_reindex_skips_an_unreadable_file_and_reports_a_failed_one() -> None:
    connector, ops = _connector({})

    def stat(*, path: str) -> SmbEntry:
        if path == "denied.txt":
            raise SmbAccessDeniedError("denied")
        if path == "broken.txt":
            raise SmbRequestError("broken", status_code=None)
        return _file(path)

    ops.stat.side_effect = stat
    failures = [
        ConnectorFailure(
            failed_document=DocumentFailure(document_id=f"{ROOT_ID}/{name}"),
            failure_message="failed",
        )
        for name in ("denied.txt", "broken.txt", "plan.txt")
    ]

    items = list(connector.reindex(failures))

    assert [item.id for item in items if isinstance(item, Document)] == [
        f"{ROOT_ID}/plan.txt"
    ]
    assert [
        item.failed_document.document_id
        for item in items
        if isinstance(item, ConnectorFailure) and item.failed_document
    ] == [f"{ROOT_ID}/broken.txt"]


class _RecordingWalker(SmbAccessWalker):
    def __init__(self) -> None:
        self.batches: list[list[str]] = []

    def paths_access(self, paths: list[str]) -> dict[str, ExternalAccess]:
        self.batches.append(paths)
        return {
            path: ExternalAccess(
                external_user_emails={f"{path or 'root'}@example.com"},
                external_user_group_ids=set(),
                is_public=False,
            )
            for path in paths
        }


def test_perm_sync_walk_gives_every_file_and_folder_its_access() -> None:
    connector, _ = _connector(
        {
            "": [_folder("Projects")],
            "Projects": [_folder("Alpha"), _file("old.txt", written=OLD)],
            "Projects/Alpha": [_file("plan.txt")],
        },
        path_prefix="Projects",
    )
    walker = _RecordingWalker()

    with patch.object(smb_connector, "build_access_walker", return_value=walker):
        items = [
            item
            for batch in connector.retrieve_all_slim_docs_perm_sync()
            for item in batch
        ]

    # The share root and the path prefix, then each folder's entries.
    assert walker.batches == [
        ["", "Projects"],
        ["Projects/Alpha", "Projects/old.txt"],
        ["Projects/Alpha/plan.txt"],
    ]
    assert len(items) == 5
    for item in items:
        assert item.external_access is not None
        assert not item.external_access.is_public
    plan = next(
        item
        for item in items
        if isinstance(item, SlimDocument) and item.id.endswith("plan.txt")
    )
    assert plan.external_access is not None
    assert plan.external_access.external_user_emails == {
        "Projects/Alpha/plan.txt@example.com"
    }


def test_perm_sync_walk_needs_enterprise_edition() -> None:
    connector, _ = _connector({"": []})

    with (
        patch.object(smb_connector, "build_access_walker", return_value=None),
        pytest.raises(RuntimeError, match="Enterprise Edition"),
    ):
        list(connector.retrieve_all_slim_docs_perm_sync())


def test_a_folder_loop_stops_at_the_depth_limit() -> None:
    """A link that the server follows shows as a plain folder inside itself."""

    connector, ops = _connector({})
    ops.list_folder.side_effect = lambda *, path: [_folder("again")]  # noqa: ARG005

    with patch.object(smb_connector, "MAX_FOLDER_DEPTH", 3):
        indexed = _node_ids(_run(connector))
        listed = _slim(connector)

    assert indexed == [
        ROOT_ID,
        f"{ROOT_ID}/again",
        f"{ROOT_ID}/again/again",
        f"{ROOT_ID}/again/again/again",
    ]
    assert sorted(listed) == sorted(indexed)


def test_a_file_the_service_account_may_not_read_is_out_of_scope() -> None:
    connector, ops = _connector({"": [_file("a.txt"), _file("b.txt")]})
    ops.read_file.side_effect = [
        SmbAccessDeniedError("denied"),
        SmbFile(size=1, content=b"b"),
    ]

    items = _run(connector)

    assert not [item for item in items if isinstance(item, ConnectorFailure)]
    assert _document_ids(items) == {f"{ROOT_ID}/b.txt"}


@pytest.mark.parametrize(
    "attributes, crosses", [(0, False), (FILE_ATTRIBUTE_REPARSE_POINT, True)]
)
def test_a_path_prefix_through_a_link_is_reported(
    attributes: int, crosses: bool
) -> None:
    """The files below a link can come from another share."""
    connector, ops = _connector(
        {"": [_folder("Dept", attributes=attributes)], "Dept": []},
        path_prefix="Dept/Plans",
    )

    assert smb_connector.path_prefix_crosses_link(ops, "Dept/Plans") is crosses


def test_a_parent_too_large_to_list_is_checked_on_its_own() -> None:
    connector, ops = _connector(
        {"": ConnectorValidationError("holds more than 250000 entries")},
        path_prefix="Projects",
    )
    ops.stat.side_effect = lambda *, path: _folder(  # noqa: ARG005
        "Projects", attributes=FILE_ATTRIBUTE_REPARSE_POINT
    )

    assert smb_connector.path_prefix_crosses_link(ops, "Projects") is True


def test_a_folder_that_cannot_be_checked_counts_as_a_link() -> None:
    """The sync then gives the files no access instead of stopping."""
    connector, ops = _connector(
        {"": SmbAccessDeniedError("denied")}, path_prefix="Dept/Plans"
    )
    ops.stat.side_effect = SmbAccessDeniedError("denied")

    assert smb_connector.path_prefix_crosses_link(ops, "Dept/Plans") is True
