"""Long open chat streams for the worker / threadpool sweep.

Each turn streams a deliberately slow mock response. An open stream must hold
no anyio threadpool thread while it waits, so many concurrent ThreadHogUsers
must not saturate the pool, the failure mode that starves sync routes and
/health/ready. Pair with HealthProbeUser and sweep api.workers /
api.threadpoolSize / CPU to find the concurrency a given config survives.

Default model ``mock-ttft1000-itl200-len600`` ≈ 1s + 600 × 0.2s ≈ 121s of
open stream per turn. Override with ONYX_HOG_MODEL (mock knobs ride in the
model name; see mock_llm/app.py).
"""

from __future__ import annotations

import os

from locust import constant
from onyx_client.chat_user import OnyxChatUser
from onyx_client.env import env_float


class ThreadHogUser(OnyxChatUser):
    abstract = False
    weight = 1

    scenario_prefix: str = "hog"
    mock_model: str | None = os.environ.get(
        "ONYX_HOG_MODEL", "mock-ttft1000-itl200-len600"
    )

    # Each turn keeps its stream open for ~2 min; minimal think time keeps the
    # number of open streams equal to the number of users.
    wait_time = constant(env_float("ONYX_HOG_WAIT_SECONDS", 1.0))
    stream_read_timeout: float = env_float("ONYX_HOG_STREAM_READ_TIMEOUT", 600.0)
