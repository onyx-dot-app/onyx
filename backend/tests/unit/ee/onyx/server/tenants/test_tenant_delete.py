"""The tenant delete drops the schema only after every chunk is gone and only
one drop at a time; its task runs once per tenant and always frees the queue."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from ee.onyx.background.celery.tasks.tenant_delete.tasks import (
    execute_tenant_data_delete,
)
from ee.onyx.configs.app_configs import GATED_TENANTS_KEY
from ee.onyx.server.tenants.deleting_tenants import (
    DELETING_TENANTS_KEY,
    get_deleting_tenants,
    mark_tenant_deleting,
)
from ee.onyx.server.tenants.tenant_delete import (
    check_delete_allowed,
    delete_tenant_data,
    try_mark_delete_queued,
)
from onyx.configs.constants import ONYX_CLOUD_TENANT_ID, OnyxRedisLocks
from onyx.server.features.sandbox.fair_use import remove_tenant_from_non_paying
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

    def get_cache_backend(*, tenant_id: str, replica: bool = False) -> FakeCache:
        _ = replica
        return namespaces.setdefault(tenant_id, FakeCache())

    with (
        patch(f"{_MODULE}.get_cache_backend", side_effect=get_cache_backend),
        patch(f"{_TASK_MODULE}.get_cache_backend", side_effect=get_cache_backend),
        patch(
            "ee.onyx.server.tenants.deleting_tenants.get_cache_backend",
            side_effect=get_cache_backend,
        ),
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
        patch(f"{_MODULE}.get_shards_holding_schema", return_value=["default"]),
        patch(f"{_MODULE}.check_delete_allowed", return_value=None) as allowed,
        patch(f"{_MODULE}.get_shared_cache_backend", return_value=FakeCache()),
        patch(f"{_MODULE}.remove_tenant_from_non_paying") as non_paying,
    ):
        file_store.return_value.delete_tenant_objects.return_value = 0
        count.return_value.schema_shards = ["default"]
        yield {
            "chunks": chunks,
            "file_store": file_store,
            "drop": drop,
            "catalog": catalog,
            "count": count,
            "allowed": allowed,
            "non_paying": non_paying,
        }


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


def test_a_refused_delete_touches_nothing_and_frees_the_tenant(
    cache: FakeCache, stores: dict[str, MagicMock]
) -> None:
    mark_tenant_deleting(_TENANT_ID)
    stores["allowed"].return_value = "tenant is not gated"

    delete_tenant_data(_TENANT_ID)

    stores["chunks"].assert_not_called()
    stores["file_store"].return_value.delete_tenant_objects.assert_not_called()
    stores["non_paying"].assert_not_called()
    stores["drop"].assert_not_called()
    assert not cache.set_contains(DELETING_TENANTS_KEY, _TENANT_ID)


def test_keeps_the_schema_when_the_trial_is_extended_during_the_run(
    stores: dict[str, MagicMock],
) -> None:
    stores["allowed"].side_effect = [None, "tenant is not gated"]

    delete_tenant_data(_TENANT_ID)

    stores["chunks"].assert_called_once()
    stores["drop"].assert_not_called()
    stores["catalog"].assert_not_called()
    # Scheduled work resumes for the restored tenant.
    assert _TENANT_ID not in get_deleting_tenants()


def test_marks_the_tenant_deleting_until_its_schema_is_gone(
    cache: FakeCache, stores: dict[str, MagicMock]
) -> None:
    def chunks_after_the_mark(*_: object) -> int:
        assert cache.set_contains(DELETING_TENANTS_KEY, _TENANT_ID)
        return 0

    stores["chunks"].side_effect = chunks_after_the_mark
    delete_tenant_data(_TENANT_ID)
    # The schema is still there (count says so): the tenant stays marked.
    assert cache.set_contains(DELETING_TENANTS_KEY, _TENANT_ID)
    stores["non_paying"].assert_called_once()

    stores["count"].return_value.schema_shards = []
    delete_tenant_data(_TENANT_ID)

    assert not cache.set_contains(DELETING_TENANTS_KEY, _TENANT_ID)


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


@pytest.mark.parametrize(
    ("playground", "gated", "shards", "running", "reason"),
    [
        (False, True, [], False, "not a playground deployment"),
        (True, False, ["default"], False, "tenant is not gated"),
        (True, True, ["default"], True, "an index attempt is still running"),
        (True, True, ["default"], False, None),
        # Without a schema there is no attempt to read.
        (True, True, [], True, None),
    ],
)
def test_allows_only_a_gated_playground_tenant_without_a_running_attempt(
    cache: FakeCache,
    playground: bool,
    gated: bool,
    shards: list[str],
    running: bool,
    reason: str | None,
) -> None:
    if gated:
        cache.set_add(GATED_TENANTS_KEY, _TENANT_ID)
    with (
        patch(f"{_MODULE}.IS_PLAYGROUND", playground),
        patch(f"{_MODULE}.get_session_for_schema_on_shard"),
        patch(f"{_MODULE}.has_running_index_attempt", return_value=running),
        patch(f"{_MODULE}.get_cache_backend", return_value=cache) as get_cache,
    ):
        assert check_delete_allowed(_TENANT_ID, shards) == reason

    # The gate is read from the primary, never a replica.
    for call in get_cache.call_args_list:
        assert not call.kwargs.get("replica", False)


def test_removes_only_the_tenants_sandboxes_from_the_non_paying_set() -> None:
    shared = FakeCache()
    other = "tenant_1b1c2d3e-4f50-6172-8394-a5b6c7d8e9f0"
    sandboxes = {tenant: uuid4() for tenant in (_TENANT_ID, other)}
    for tenant, sandbox_id in sandboxes.items():
        shared.set_add("sandbox_fair_use:non_paying", f"{tenant}/{sandbox_id}")

    assert remove_tenant_from_non_paying(shared, _TENANT_ID) == 1

    assert shared.set_members("sandbox_fair_use:non_paying", limit=10) == [
        f"{other}/{sandboxes[other]}".encode()
    ]


def test_a_mark_drops_members_whose_key_expired(cache: FakeCache) -> None:
    stale = "tenant_1b1c2d3e-4f50-6172-8394-a5b6c7d8e9f0"
    mark_tenant_deleting(stale)
    cache.delete(f"tenant_delete:deleting:{stale}")
    assert stale not in get_deleting_tenants()

    mark_tenant_deleting(_TENANT_ID)

    assert not cache.set_contains(DELETING_TENANTS_KEY, stale)
    assert get_deleting_tenants() == {_TENANT_ID}
