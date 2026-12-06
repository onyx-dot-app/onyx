"""The tenant delete drops the schema only after every chunk is gone and only
one drop at a time; its task runs once per tenant and always frees the queue."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

import pytest

from ee.onyx.background.celery.tasks.tenant_delete.tasks import (
    execute_tenant_data_delete,
)
from ee.onyx.server.tenants.tenant_delete import (
    delete_tenant_data,
    try_mark_delete_queued,
)
from onyx.configs.constants import ONYX_CLOUD_TENANT_ID, OnyxRedisLocks
from tests.unit.fakes import FakeCache

_TENANT_ID = "tenant_0b1c2d3e-4f50-6172-8394-a5b6c7d8e9f0"
_MODULE = "ee.onyx.server.tenants.tenant_delete"
_TASK_MODULE = "ee.onyx.background.celery.tasks.tenant_delete.tasks"


@pytest.fixture
def cache() -> Generator[FakeCache, None, None]:
    """The cloud namespace, where the locks and the queued marker live. Every
    other namespace gets its own fake, so a delete of the tenant's namespace
    cannot reach them."""
    namespaces: dict[str, FakeCache] = {ONYX_CLOUD_TENANT_ID: FakeCache()}

    def get_cache_backend(*, tenant_id: str) -> FakeCache:
        return namespaces.setdefault(tenant_id, FakeCache())

    with (
        patch(f"{_MODULE}.get_cache_backend", side_effect=get_cache_backend),
        patch(f"{_TASK_MODULE}.get_cache_backend", side_effect=get_cache_backend),
    ):
        yield namespaces[ONYX_CLOUD_TENANT_ID]


@pytest.fixture
def stores(cache: FakeCache) -> Generator[dict[str, MagicMock], None, None]:  # noqa: ARG001
    with (
        patch(f"{_MODULE}.list_chunk_index_names", return_value=["danswer_chunk_x"]),
        patch(f"{_MODULE}.delete_tenant_chunks", return_value=0) as chunks,
        patch(f"{_MODULE}.get_default_file_store") as file_store,
        patch(f"{_MODULE}.drop_schema_on_every_shard") as drop,
        patch(f"{_MODULE}.get_catalog_session") as catalog,
        patch(f"{_MODULE}.count_tenant_data") as count,
    ):
        file_store.return_value.delete_tenant_objects.return_value = 0
        yield {"chunks": chunks, "drop": drop, "catalog": catalog, "count": count}


@pytest.mark.parametrize(
    ("chunks_left", "drop_lock_busy", "dropped"),
    [(0, False, True), (4, False, False), (0, True, False)],
    ids=["dropped", "chunks-left", "drop-lock-busy"],
)
def test_drops_the_schema_only_after_every_chunk_and_one_at_a_time(
    cache: FakeCache,
    stores: dict[str, MagicMock],
    chunks_left: int,
    drop_lock_busy: bool,
    dropped: bool,
) -> None:
    stores["chunks"].return_value = chunks_left
    if drop_lock_busy:
        cache.lock(OnyxRedisLocks.TENANT_SCHEMA_DROP_LOCK).acquire()

    assert try_mark_delete_queued(_TENANT_ID)

    delete_tenant_data(_TENANT_ID)

    assert stores["drop"].called is dropped
    # The queued marker is in the cloud namespace, not the one the delete empties.
    assert not try_mark_delete_queued(_TENANT_ID)
    assert stores["catalog"].called is dropped


@pytest.mark.parametrize("tenant_id", ["public", "tenant_template", "tenant_dev"])
def test_rejects_an_id_that_is_not_a_tenant_workspace(
    stores: dict[str, MagicMock], tenant_id: str
) -> None:
    with pytest.raises(ValueError, match="Not a deletable tenant id"):
        delete_tenant_data(tenant_id)

    stores["chunks"].assert_not_called()


def test_task_skips_a_tenant_another_run_holds(cache: FakeCache) -> None:
    cache.lock(f"{OnyxRedisLocks.TENANT_DELETE_LOCK_PREFIX}:{_TENANT_ID}").acquire()

    with patch(f"{_TASK_MODULE}.delete_tenant_data") as delete:
        execute_tenant_data_delete(_TENANT_ID)

    delete.assert_not_called()


def test_task_frees_the_queue_when_the_delete_fails(
    cache: FakeCache,  # noqa: ARG001
) -> None:
    assert try_mark_delete_queued(_TENANT_ID)

    with patch(
        f"{_TASK_MODULE}.delete_tenant_data", side_effect=RuntimeError("store down")
    ):
        with pytest.raises(RuntimeError):
            execute_tenant_data_delete(_TENANT_ID)

    # The marker was cleared, so the next call can queue again.
    assert try_mark_delete_queued(_TENANT_ID)
