"""Per-tenant sandbox mode set by ops through a feature flag, against Redis
and fake host agents: an "off" tenant gets no tools and no new VM, also in
place of a VM that stopped, while its running VM keeps serving; a
"container" tenant starts on the container backend and gets no new
Firecracker VM."""

from collections.abc import Callable, Generator
from unittest.mock import MagicMock, create_autospec
from uuid import uuid4

import pytest

from onyx.cache.factory import get_cache_backend
from onyx.configs.sandbox_configs import SandboxRuntime
from onyx.feature_flags.feature_flags_keys import SANDBOX_TENANT_MODE_FLAG
from onyx.feature_flags.interface import NoOpFeatureFlagProvider
from onyx.microvm import availability
from onyx.server.features.sandbox import fair_use, harness_selection, tenant_mode
from onyx.server.features.sandbox.firecracker.harness_sandbox import (
    FirecrackerHarnessSandbox,
)
from onyx.server.features.sandbox.harness_base import (
    HarnessSandbox,
    HarnessSandboxError,
)
from onyx.server.features.sandbox.harness_selection import SelectingHarnessSandbox
from onyx.server.features.sandbox.models import (
    HarnessSandboxRef,
    SandboxTier,
    TenantSandboxPlan,
)
from onyx.server.features.sandbox.tenant_mode import (
    SandboxTurnedOffError,
    TenantSandboxMode,
    tenant_sandbox_mode,
)
from tests.external_dependency_unit.microvm.conftest import (
    TENANT_ID,
    AddNode,
    NewSandboxId,
)
from tests.external_dependency_unit.microvm.fake_agent import InsecureClientFactory

SetVariant = Callable[[str | bool | None], None]
_PAYING = TenantSandboxPlan(tier=SandboxTier.PAYING)


class _FlagProvider(NoOpFeatureFlagProvider):
    def __init__(self) -> None:
        self.variant: str | bool | None = None
        self.reads = 0

    def feature_variant_for_tenant(
        self, flag_key: str, tenant_id: str
    ) -> str | bool | None:
        assert flag_key == SANDBOX_TENANT_MODE_FLAG
        assert tenant_id == TENANT_ID
        self.reads += 1
        return self.variant


@pytest.fixture
def flags(monkeypatch: pytest.MonkeyPatch) -> Generator[_FlagProvider, None, None]:
    provider = _FlagProvider()
    monkeypatch.setattr(
        tenant_mode, "get_default_feature_flag_provider", lambda: provider
    )
    tenant_mode._cache.clear()
    yield provider
    tenant_mode._cache.clear()


@pytest.fixture
def set_variant(flags: _FlagProvider) -> SetVariant:
    def set_(variant: str | bool | None) -> None:
        flags.variant = variant
        tenant_mode._cache.clear()

    return set_


@pytest.fixture
def firecracker_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(availability, "SANDBOX_RUNTIME", SandboxRuntime.FIRECRACKER)
    monkeypatch.setattr(availability, "STATIC_OFF_REASON", None)
    monkeypatch.setattr(availability, "CONTAINER_HARNESS_ENABLED", False)


def test_mode_follows_the_variant_and_is_cached(
    flags: _FlagProvider, set_variant: SetVariant
) -> None:
    assert tenant_sandbox_mode(TENANT_ID) is TenantSandboxMode.ON
    for variant in (False, "unknown"):
        set_variant(variant)
        assert tenant_sandbox_mode(TENANT_ID) is TenantSandboxMode.ON
    set_variant("off")
    assert tenant_sandbox_mode(TENANT_ID) is TenantSandboxMode.OFF
    reads = flags.reads
    flags.variant = "container"
    assert tenant_sandbox_mode(TENANT_ID) is TenantSandboxMode.OFF
    assert flags.reads == reads


@pytest.mark.usefixtures("firecracker_runtime")
def test_tools_follow_the_tenant_mode(
    set_variant: SetVariant, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert availability.sandbox_tools_available()
    assert availability.browser_tools_available(resumed=False)

    set_variant("off")
    assert not availability.sandbox_tools_available()
    # A resumed run keeps its saved tools; the start check refuses a new VM.
    assert availability.sandbox_tools_configured()

    set_variant("container")
    assert not availability.sandbox_tools_available()
    monkeypatch.setattr(availability, "CONTAINER_HARNESS_ENABLED", True)
    assert availability.sandbox_tools_available()
    # Containers have no browser.
    assert not availability.browser_tools_available(resumed=False)


def test_firecracker_refuses_a_new_vm_for_an_off_tenant_but_keeps_running_ones(
    set_variant: SetVariant,
    add_node: AddNode,
    client_factory: InsecureClientFactory,
    new_sandbox_id: NewSandboxId,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The switch works also where the fair-use limits are off.
    monkeypatch.setattr(fair_use, "SANDBOX_FAIR_USE_LIMITS_ENABLED", False)
    node = add_node(f"fcm-{uuid4().hex[:6]}")
    sandbox = FirecrackerHarnessSandbox(template="tpl-1", client_factory=client_factory)
    running = HarnessSandboxRef(
        tenant_id=TENANT_ID, sandbox_id=new_sandbox_id(), session_id=uuid4()
    )
    new = HarnessSandboxRef(
        tenant_id=TENANT_ID, sandbox_id=new_sandbox_id(), session_id=uuid4()
    )
    sandbox.ensure_running(running)
    assert str(running.sandbox_id) in node.agent.vms

    set_variant("off")
    with pytest.raises(SandboxTurnedOffError) as refused:
        sandbox.ensure_running(new)
    # The sandbox tools turn it into a tool error.
    assert isinstance(refused.value, HarnessSandboxError)
    assert str(new.sandbox_id) not in node.agent.vms
    sandbox.ensure_running(running)

    set_variant(None)
    sandbox.ensure_running(new)
    assert str(new.sandbox_id) in node.agent.vms


@pytest.mark.parametrize("variant", ["off", "container"])
def test_no_new_vm_replaces_a_stopped_one_on_a_live_node(
    variant: str,
    set_variant: SetVariant,
    add_node: AddNode,
    client_factory: InsecureClientFactory,
    new_sandbox_id: NewSandboxId,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The placement still names a live node, but its VM is gone."""
    monkeypatch.setattr(fair_use, "SANDBOX_FAIR_USE_LIMITS_ENABLED", True)
    monkeypatch.setattr(fair_use, "tenant_sandbox_plan", lambda _: _PAYING)
    node = add_node(f"fcr-{uuid4().hex[:6]}")
    sandbox = FirecrackerHarnessSandbox(template="tpl-1", client_factory=client_factory)
    ref = HarnessSandboxRef(
        tenant_id=TENANT_ID, sandbox_id=new_sandbox_id(), session_id=uuid4()
    )
    tenant_cache = get_cache_backend(tenant_id=TENANT_ID)
    try:
        sandbox.ensure_running(ref)
        with node.agent.lock:
            del node.agent.vms[str(ref.sandbox_id)]

        set_variant(variant)
        with pytest.raises(SandboxTurnedOffError):
            sandbox.ensure_running(ref)
        assert str(ref.sandbox_id) not in node.agent.vms
    finally:
        tenant_cache.delete(fair_use._TENANT_SET_KEY)


def test_a_container_tenant_gets_no_new_firecracker_vm(
    set_variant: SetVariant,
    add_node: AddNode,
    client_factory: InsecureClientFactory,
    new_sandbox_id: NewSandboxId,
) -> None:
    """Firecracker alone (no selection), as file previews and resumed runs
    use it."""
    node = add_node(f"fcc-{uuid4().hex[:6]}")
    sandbox = FirecrackerHarnessSandbox(template="tpl-1", client_factory=client_factory)
    ref = HarnessSandboxRef(
        tenant_id=TENANT_ID, sandbox_id=new_sandbox_id(), session_id=uuid4()
    )
    set_variant("container")
    with pytest.raises(SandboxTurnedOffError):
        sandbox.ensure_running(ref)
    assert str(ref.sandbox_id) not in node.agent.vms


def _fake() -> MagicMock:
    return create_autospec(HarnessSandbox, instance=True)


def test_a_container_tenant_starts_on_the_container_backend(
    set_variant: SetVariant, new_sandbox_id: NewSandboxId
) -> None:
    firecracker = _fake()
    container = _fake()
    selector = SelectingHarnessSandbox(
        firecracker=firecracker,
        container=container,
        firecracker_available=lambda: True,
    )
    tenant_cache = get_cache_backend(tenant_id=TENANT_ID)
    on_ref = HarnessSandboxRef(
        tenant_id=TENANT_ID, sandbox_id=new_sandbox_id(), session_id=uuid4()
    )
    container_ref = HarnessSandboxRef(
        tenant_id=TENANT_ID, sandbox_id=new_sandbox_id(), session_id=uuid4()
    )
    try:
        assert selector.backend_for(on_ref) is firecracker
        set_variant("container")
        assert selector.backend_for(container_ref) is container
        # A Firecracker choice from before the switch stays: a start that
        # passed the mode check may still own it. Placement refuses a new VM.
        assert selector.backend_for(on_ref) is firecracker
    finally:
        for ref in (on_ref, container_ref):
            tenant_cache.delete_prefix(
                harness_selection._CHOICE_PREFIX + str(ref.sandbox_id)
            )
