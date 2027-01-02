"""The Microsoft limiter's rate against the mock server, on simulated time.

With no admin value, the learned rate settles under the server's RU limit,
with few 429 answers after the first minutes. With a value, the connector
stays under its value.

The limiter, the client and the server's RU limit share a simulated clock, so
the test covers many minutes and does not wait for real time.
Each thread makes Graph calls through the connector's own client, so each
call takes its cost from the limiter and a 429 goes through the client's
retry and the pacer.
"""

import random
from collections.abc import Callable, Iterator
from typing import Any
from uuid import uuid4

import pytest
import requests

from onyx.configs.constants import DocumentSource
from onyx.connectors.microsoft_utils import graph_client
from onyx.connectors.microsoft_utils.request_pacer import (
    RU_COSTS,
    MicrosoftCall,
)
from onyx.connectors.models import ConnectorStopSignal
from onyx.connectors.sharepoint.connector import SharepointConnector
from onyx.connectors.source_api_limiter import (
    build_source_api_limiter,
)
from onyx.redis.redis_pool import get_redis_client
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR
from tests.external_dependency_unit import virtual_time
from tests.external_dependency_unit.connectors.sharepoint.conftest import (
    MockSharepoint,
)
from tests.external_dependency_unit.virtual_time import VirtualClock
from tests.integration.mock_services.mock_sharepoint_server.mock_sharepoint.api import (
    SIMULATED_TIME_HEADER,
)

_MINUTE = 60.0
_THREADS = 16
# One read of an item's permissions.
_CALL_RU = RU_COSTS[MicrosoftCall.PERMISSION]
_RUN_SECONDS = 10 * _MINUTE
# The last part of the run, when the rate must have settled.
_SETTLED_SECONDS = 5 * _MINUTE
# The mean simulated time of one Graph call.
_RESPONSE_SECONDS = 0.3


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Iterator[VirtualClock]:
    """The simulated clock of the limiter, the Graph client and the server.
    The limiter is in a tenant of its own."""
    tenant = f"tenant_test_{uuid4().hex[:12]}"
    token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant)
    clock = VirtualClock()
    virtual_time.install(monkeypatch, clock)
    monkeypatch.setattr(graph_client, "time", clock.time_module())
    send_get = requests.get
    jitter = random.Random(0)

    def get_at_simulated_time(
        url: str, *, headers: dict[str, str], **kwargs: Any
    ) -> requests.Response:
        headers = {**headers, SIMULATED_TIME_HEADER: str(clock.monotonic())}
        response = send_get(url, headers=headers, **kwargs)
        # So that calls are in flight together, as they are on a network.
        clock.sleep(_RESPONSE_SECONDS * jitter.uniform(0.5, 1.5))
        return response

    monkeypatch.setattr(graph_client.requests, "get", get_at_simulated_time)
    yield clock
    CURRENT_TENANT_ID_CONTEXTVAR.reset(token)
    client = get_redis_client(tenant_id=tenant)
    for key in client.scan_iter("*"):
        client.delete(key)


def _limited_connector(
    mock: MockSharepoint,
    should_stop: Callable[[], bool],
    connector_specific_config: dict[str, Any] | None = None,
) -> SharepointConnector:
    connector = mock.build_connector()
    limiter = build_source_api_limiter(
        DocumentSource.SHAREPOINT,
        credential_id=int(uuid4().int % 1_000_000_000),
        should_stop=should_stop,
        load_credential_json=mock.credentials,
        cc_pair_id=int(uuid4().int % 1_000_000_000),
        connector_specific_config=connector_specific_config,
    )
    assert limiter is not None
    connector.set_source_api_limiter(limiter)
    return connector


def _run(
    mock: MockSharepoint,
    clock: VirtualClock,
    connector_specific_config: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Runs the threads, and returns the server stats at the start and at
    the end of the settled part of the run."""
    end_at = clock.monotonic() + _RUN_SECONDS

    def should_stop() -> bool:
        return clock.monotonic() >= end_at

    connector = _limited_connector(mock, should_stop, connector_specific_config)
    ops = connector.ops
    file_id = min(mock.supported_file_ids())
    drive_id = mock.describe_file(file_id)["file"]["drive_id"]
    url = f"{ops._base()}/drives/{drive_id}/items/{file_id}/permissions"
    get_json: Callable[[str], dict[str, Any]] = ops._graph_api().get_json
    stats: list[dict[str, Any]] = []

    def caller() -> None:
        while not should_stop():
            try:
                get_json(url)
            except ConnectorStopSignal:
                return

    def sample() -> None:
        clock.sleep(_RUN_SECONDS - _SETTLED_SECONDS)
        stats.append(mock.stats())
        clock.sleep(_SETTLED_SECONDS)
        stats.append(mock.stats())

    clock.run([caller] * _THREADS + [sample])
    settled_start, settled_end = stats
    return settled_start, settled_end


def _accepted_ru(stats: dict[str, Any]) -> int:
    """RU of the calls that the server accepted. A throttled call costs its
    RU too."""
    return int(sum(stats["ru_by_app"].values())) - _CALL_RU * int(stats["throttled"])


def test_the_learned_rate_settles_under_the_server_limit(
    own_mock_sharepoint: MockSharepoint,
    clock: VirtualClock,
) -> None:
    mock = own_mock_sharepoint
    # The limiter starts at 0.2 of 6,250 RU, which is over this limit. A cut can
    # go down to 0.1 of it, which is under the limit.
    limit_per_minute = 900
    mock.patch_config(
        {
            "quota": {
                "window_seconds": _MINUTE,
                "ru_per_minute": limit_per_minute,
                "retry_after_seconds": 20,
                "permission_ru": _CALL_RU,
            },
            "latency": {"enabled": False},
        }
    )
    mock.reset_stats()

    start, end = _run(mock, clock)

    requests = end["requests"] - start["requests"]
    throttled = end["throttled"] - start["throttled"]
    accepted_ru = _accepted_ru(end) - _accepted_ru(start)
    summary = (requests, throttled, accepted_ru)
    # Few 429 answers once the rate has settled. The learned rate probes
    # above the limit now and then; a run measured about 4 %.
    assert requests > 0, summary
    assert throttled / requests < 0.1, summary
    # The rate stays under the limit, and does not starve.
    settled_minutes = _SETTLED_SECONDS / _MINUTE
    assert accepted_ru <= limit_per_minute * settled_minutes * 1.05, summary
    assert accepted_ru >= limit_per_minute * settled_minutes * 0.4, summary


def test_a_connector_with_a_value_stays_under_it(
    own_mock_sharepoint: MockSharepoint,
    clock: VirtualClock,
) -> None:
    mock = own_mock_sharepoint
    value = 200
    mock.patch_config(
        {
            "quota": {
                "window_seconds": _MINUTE,
                "ru_per_minute": 100_000,
                "permission_ru": _CALL_RU,
            },
            "latency": {"enabled": False},
        }
    )
    mock.reset_stats()

    start, end = _run(mock, clock, connector_specific_config={"ru_per_minute": value})

    throttled = end["throttled"] - start["throttled"]
    accepted_ru = _accepted_ru(end) - _accepted_ru(start)
    settled_minutes = _SETTLED_SECONDS / _MINUTE
    summary = (throttled, accepted_ru, value * settled_minutes)
    assert throttled == 0, summary
    assert accepted_ru <= value * settled_minutes * 1.05, summary
    assert accepted_ru >= value * settled_minutes * 0.7, summary
