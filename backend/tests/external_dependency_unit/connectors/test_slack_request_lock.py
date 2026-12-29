"""The Redis lock around each Slack request, against a Slack server on loopback."""

import json
import threading
import time
from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import pytest
from slack_sdk import WebClient

from onyx.connectors.slack import source_operations as slack_ops
from onyx.redis.redis_pool import get_redis_client
from onyx.redis.tenant_redis_client import TenantRedisClient
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE

Respond = Callable[[int], tuple[int, dict[str, str]]]


class FakeSlack:
    """`respond` gets the number of the request and may block."""

    def __init__(self) -> None:
        self.respond: Respond = lambda _number: (200, {})
        self.arrivals: list[float] = []
        self._lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                with fake._lock:
                    fake.arrivals.append(time.monotonic())
                    number = len(fake.arrivals)
                status, headers = fake.respond(number)
                body = json.dumps({"ok": status == 200}).encode()
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/api/"


@pytest.fixture
def slack(monkeypatch: pytest.MonkeyPatch) -> Generator[FakeSlack, None, None]:
    fake = FakeSlack()
    monkeypatch.setattr(slack_ops, "SLACK_API_URL", fake.url)
    thread = threading.Thread(target=fake.server.serve_forever)
    thread.start()
    yield fake
    fake.server.shutdown()
    thread.join()
    fake.server.server_close()


@pytest.fixture
def redis() -> TenantRedisClient:
    return get_redis_client(tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE)


@pytest.fixture
def prefix(redis: TenantRedisClient) -> Generator[str, None, None]:
    value = slack_ops.make_credential_prefix(f"test-{uuid4()}")
    yield value
    redis.delete(slack_ops.make_delay_lock(value), slack_ops.make_delay_key(value))


def _client(prefix: str, redis: TenantRedisClient) -> WebClient:
    return slack_ops.make_slack_web_client(
        prefix, "xoxb-fake", slack_ops._MAX_RETRIES, redis
    )


def test_a_killed_request_blocks_the_credential_for_minutes(
    slack: FakeSlack, redis: TenantRedisClient, prefix: str
) -> None:
    """The lock that a request holds is what a kill leaves behind."""
    in_request, release = threading.Event(), threading.Event()

    def respond(_number: int) -> tuple[int, dict[str, str]]:
        in_request.set()
        release.wait(30)
        return 200, {}

    slack.respond = respond
    client = _client(prefix, redis)
    with ThreadPoolExecutor(1) as pool:
        call = pool.submit(client.conversations_list)
        try:
            assert in_request.wait(30)
            left_ms = redis.pttl(slack_ops.make_delay_lock(prefix))
        finally:
            release.set()
        call.result()

    all_attempts_time_out_s = (slack_ops._MAX_RETRIES + 1) * client.timeout
    assert all_attempts_time_out_s * 1000 < left_ms <= 10 * 60 * 1000
    assert not redis.exists(slack_ops.make_delay_lock(prefix))


def test_a_request_that_loses_the_lock_still_succeeds(
    slack: FakeSlack, redis: TenantRedisClient, prefix: str
) -> None:
    second_arrived = threading.Event()

    def respond(number: int) -> tuple[int, dict[str, str]]:
        if number == 1:
            # The lock expires while the first request runs.
            redis.delete(slack_ops.make_delay_lock(prefix))
            assert second_arrived.wait(30)
        else:
            second_arrived.set()
        return 200, {}

    slack.respond = respond
    with ThreadPoolExecutor(2) as pool:
        calls = [
            pool.submit(_client(prefix, redis).conversations_list) for _ in range(2)
        ]
        assert all(call.result()["ok"] for call in calls)
    assert not redis.exists(slack_ops.make_delay_lock(prefix))


def test_the_rate_limit_holds_without_the_lock(
    slack: FakeSlack, redis: TenantRedisClient, prefix: str
) -> None:
    """The delay key, not the lock, makes the other clients wait."""
    limited_at: list[float] = []

    def respond(number: int) -> tuple[int, dict[str, str]]:
        if number == 1:
            limited_at.append(time.monotonic())
            return 429, {"Retry-After": "2"}
        return 200, {}

    slack.respond = respond
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(_client(prefix, redis).conversations_list)
        while not redis.exists(slack_ops.make_delay_key(prefix)):
            assert not first.done()
        # The lock expires while the first client waits.
        redis.delete(slack_ops.make_delay_lock(prefix))
        second = pool.submit(_client(prefix, redis).conversations_list)
        assert first.result()["ok"]
        assert second.result()["ok"]

    assert len(slack.arrivals) == 3
    # A small margin for the millisecond clock of Redis.
    assert min(slack.arrivals[1:]) - limited_at[0] >= 1.9
