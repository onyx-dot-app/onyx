"""Loads the query embedding model after the start, so the first search does not
wait for it.

A new server does not know which model the deployment uses, and a deployment with
a cloud embedding provider uses none. In a rolling update the old server still
answers at MODEL_SERVER_HOST, so the new one asks it.
"""

import asyncio
import importlib

import requests

from model_server.encoders import get_embedding_model_off_loop, remember_query_model
from onyx.utils.logger import setup_logger
from shared_configs.configs import MODEL_SERVER_HOST, MODEL_SERVER_PORT
from shared_configs.model_server_models import QueryModel

logger = setup_logger()

# The server is ready after this time also when the model has not loaded, so a
# slow download cannot stop a rollout.
WARM_UP_TIMEOUT_SECONDS = 120
_PEER_TIMEOUT_SECONDS = (2, 5)


def _get_query_model_of_running_server() -> QueryModel | None:
    scheme = "" if MODEL_SERVER_HOST.startswith("http") else "http://"
    url = f"{scheme}{MODEL_SERVER_HOST}:{MODEL_SERVER_PORT}/encoder/query-model"
    try:
        response = requests.get(url, timeout=_PEER_TIMEOUT_SECONDS)
        response.raise_for_status()
        payload = response.json()
        return QueryModel.model_validate(payload) if payload else None
    except (requests.RequestException, ValueError) as e:
        # The usual case for the first server of a deployment.
        logger.info("No running model server to take the query model from: %s", e)
        return None


async def warm_up_query_model() -> None:
    try:
        async with asyncio.timeout(WARM_UP_TIMEOUT_SECONDS):
            query_model = await asyncio.to_thread(_get_query_model_of_running_server)
            if query_model is None:
                return
            logger.notice(
                "Loading %s, the query model of the running model server",
                query_model.model_name,
            )
            # The first embedding request imports it, which takes seconds.
            await asyncio.to_thread(importlib.import_module, "litellm.exceptions")
            await get_embedding_model_off_loop(
                query_model.model_name, query_model.max_context_length
            )
            # The next new server can ask this one before its first query.
            remember_query_model(query_model)
    except Exception as e:
        logger.warning(
            "Could not load the query model at startup. The first search loads it: %r",
            e,
        )
