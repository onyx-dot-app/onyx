"""An idle stop that freezes for longer than its lease meets a user who
works in the VM. Run N freezes the stop just before its N-th cache call."""

import time
from unittest.mock import patch
from uuid import uuid4

from onyx.cache.interface import CacheBackend
from onyx.microvm import placement
from onyx.microvm.lifecycle import NoCheckpointSupport, evict_idle_sandbox_vm
from onyx.microvm.registry import get_sandbox_placement
from onyx.server.features.sandbox import daemon_harness
from onyx.server.features.sandbox.firecracker import harness_state, session_saves
from onyx.server.features.sandbox.firecracker.harness_sandbox import (
    FirecrackerHarnessSandbox,
)
from onyx.server.features.sandbox.models import HarnessSandboxRef
from tests.external_dependency_unit.frozen_holder import SteppedCache, Steps
from tests.external_dependency_unit.microvm.conftest import (
    TENANT_ID,
    AddNode,
    NewSandboxId,
)
from tests.external_dependency_unit.microvm.fake_agent import InsecureClientFactory
from tests.external_dependency_unit.microvm.test_firecracker_session_saves import (
    FakeArchiveStore,
)

_MAX_STEPS = 200


def test_a_frozen_idle_stop_does_not_harm_the_running_vm(
    shared_cache: CacheBackend,
    tenant_cache: CacheBackend,
    client_factory: InsecureClientFactory,
    add_node: AddNode,
    new_sandbox_id: NewSandboxId,
) -> None:
    node = add_node(f"fcf-{uuid4().hex[:6]}")
    store = FakeArchiveStore(node)
    sandbox = FirecrackerHarnessSandbox(
        template="tpl-1",
        client_factory=client_factory,
        archive_store=store,
        turn_end_save_interval_seconds=0,
    )
    for freeze_at in range(1, _MAX_STEPS):
        ref = HarnessSandboxRef(
            tenant_id=TENANT_ID, sandbox_id=new_sandbox_id(), session_id=uuid4()
        )
        sandbox.write_file(ref, "src/work.txt", b"old work")
        tenant_cache.delete(harness_state.WANTED_PREFIX + str(ref.sandbox_id))
        steps = Steps()
        steps.freeze_at = freeze_at
        store.on_presign = steps
        frozen: list[int] = []

        def take_over(ref: HarnessSandboxRef = ref, frozen: list[int] = frozen) -> None:
            tenant_cache.delete(placement._PLACEMENT_LOCK_PREFIX + str(ref.sandbox_id))
            sandbox.write_file(ref, "src/work.txt", b"new work")
            placed = get_sandbox_placement(tenant_cache, ref.sandbox_id)
            assert placed is not None
            frozen.append(placed.attempt)

        steps.on_freeze = take_over
        stepped = SteppedCache(tenant_cache, steps)
        with (
            patch.object(session_saves, "get_cache_backend", return_value=stepped),
            patch.object(daemon_harness, "get_cache_backend", return_value=stepped),
        ):
            steps.active = True
            evict_idle_sandbox_vm(
                shared_cache,
                stepped,  # ty: ignore[invalid-argument-type]
                client_factory,
                sandbox.session_checkpointer() or NoCheckpointSupport(),
                sandbox,
                tenant_id=TENANT_ID,
                sandbox_id=ref.sandbox_id,
                last_active=0,
                now=int(time.time()),
            )
            steps.active = False
        if not frozen:
            assert freeze_at > 10
            return
        found = get_sandbox_placement(tenant_cache, ref.sandbox_id)
        assert found is not None and found.attempt == frozen[0], freeze_at
        content = sandbox.read_file(ref, "src/work.txt", max_bytes=100)
        assert content == b"new work", freeze_at
        sandbox.purge_sandbox(tenant_id=TENANT_ID, sandbox_id=ref.sandbox_id)
    raise AssertionError("the stop did not end")


def test_the_lock_of_a_killed_stop_ends_with_its_lease(
    tenant_cache: CacheBackend, new_sandbox_id: NewSandboxId
) -> None:
    sandbox_id = new_sandbox_id()
    with placement.sandbox_placement_lock(
        tenant_cache, sandbox_id, blocking=False
    ) as lock:
        assert lock is not None
        lock.extend(session_saves.SESSION_SAVE_MAX_SECONDS + 60)
        key = placement._PLACEMENT_LOCK_PREFIX + str(sandbox_id)
        assert tenant_cache.ttl(key) <= 90
