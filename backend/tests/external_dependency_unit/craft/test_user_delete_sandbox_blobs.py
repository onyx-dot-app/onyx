"""Deleting a user removes the Craft blobs that earlier releases stored under
the user's sandbox prefix, and purges the user's harness sandbox."""

from __future__ import annotations

import io
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.configs.constants import FileOrigin
from onyx.db import users as users_module
from onyx.db.enums import SandboxStatus
from onyx.db.models import User
from onyx.db.users import delete_user_from_db
from onyx.file_store.file_store import FileStore, get_default_file_store
from onyx.server.features.build.sandbox.snapshot_manager import (
    SNAPSHOT_FILE_TYPE,
    delete_sandbox_blobs_best_effort,
    sandbox_blob_prefix,
)
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.craft.db_helpers import make_sandbox, make_user


def _seed_user_blobs(
    db_session: Session, file_store: FileStore, user: User
) -> tuple[str, list[str]]:
    """A sandbox with a session snapshot and opencode history under its
    prefix, as Craft stored them. Returns the prefix and the blob ids."""
    sandbox = make_sandbox(db_session, user, status=SandboxStatus.SLEEPING)
    db_session.commit()
    prefix = sandbox_blob_prefix(get_current_tenant_id(), str(sandbox.id))
    paths = [f"{prefix}{uuid4()}.tar.gz", f"{prefix}opencode-history.tar.gz"]
    for path in paths:
        file_store.save_file(
            content=io.BytesIO(b"blob-bytes"),
            display_name=path,
            file_origin=FileOrigin.SANDBOX_SNAPSHOT,
            file_type=SNAPSHOT_FILE_TYPE,
            file_id=path,
        )
    return prefix, paths


def _has_blob(file_store: FileStore, path: str) -> bool:
    return file_store.has_file(path, FileOrigin.SANDBOX_SNAPSHOT, SNAPSHOT_FILE_TYPE)


def test_delete_user_removes_sandbox_blobs(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> None:
    file_store = get_default_file_store()
    file_store.initialize()
    users: list[User] = []
    seeded_prefixes: list[str] = []
    try:
        deleted_user = make_user(db_session, standard_account=True)
        users.append(deleted_user)
        other_user = make_user(db_session, standard_account=True)
        users.append(other_user)
        db_session.commit()
        deleted_prefix, deleted_paths = _seed_user_blobs(
            db_session, file_store, deleted_user
        )
        other_prefix, other_paths = _seed_user_blobs(db_session, file_store, other_user)
        seeded_prefixes += [deleted_prefix, other_prefix]
        assert all(_has_blob(file_store, p) for p in deleted_paths + other_paths)

        delete_user_from_db(deleted_user, db_session)
        users.remove(deleted_user)

        assert not any(_has_blob(file_store, p) for p in deleted_paths)
        assert all(_has_blob(file_store, p) for p in other_paths)
    finally:
        db_session.rollback()
        for user in users:
            delete_user_from_db(user, db_session)
        delete_sandbox_blobs_best_effort(seeded_prefixes)


def test_delete_user_purges_the_harness_sandbox(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    purged: list[list[UUID]] = []
    monkeypatch.setattr(
        users_module, "purge_harness_sandboxes_in_background", purged.append
    )
    user = make_user(db_session, standard_account=True)
    try:
        sandbox = make_sandbox(db_session, user, status=SandboxStatus.SLEEPING)
        db_session.commit()
        sandbox_id = sandbox.id

        delete_user_from_db(user, db_session)

        assert purged == [[sandbox_id]]
    finally:
        db_session.rollback()
        if db_session.get(User, user.id) is not None:
            delete_user_from_db(user, db_session)
