"""Container sandboxes have no browser yet: the browser calls refuse with a
message the agent can show, and never start the sandbox."""

import asyncio
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from onyx.server.features.build.sandbox.container.harness_sandbox import (
    ContainerHarnessSandbox,
)
from onyx.server.features.build.sandbox.harness_base import HarnessSandboxError
from onyx.server.features.build.sandbox.models import HarnessSandboxRef


def test_browser_calls_refuse_without_starting_the_sandbox() -> None:
    runtime = MagicMock()
    sandbox = ContainerHarnessSandbox(runtime=runtime, archives=None)
    ref = HarnessSandboxRef(tenant_id="tenant", sandbox_id=uuid4(), session_id=uuid4())

    with pytest.raises(HarnessSandboxError, match="not available"):
        sandbox.browser_call(ref, "status", {}, timeout_seconds=5)
    with pytest.raises(HarnessSandboxError, match="not available"):
        asyncio.run(sandbox.open_browser_stream(ref))
    assert runtime.mock_calls == []
