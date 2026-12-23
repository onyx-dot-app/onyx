"""Every paginated Library route refuses a page whose SQL OFFSET is past a
bigint with 422, not a database error."""

from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from onyx.server.features.library import api as library_api
from onyx.server.features.library.models import LIBRARY_MAX_PAGE

_PAGINATED_PATHS = [
    "/library/folders/00000000-0000-0000-0000-000000000001/children",
    "/library/recent",
    "/library/search?q=a",
]


def _stub() -> MagicMock:
    return MagicMock()


@pytest.fixture(scope="module")
def client() -> TestClient:
    application = FastAPI()
    application.include_router(library_api.router)
    # Each route's own dependencies (auth, session) answer a stub, so only
    # the query parameters are checked.
    for route in application.routes:
        if isinstance(route, APIRoute):
            for dependency in route.dependant.dependencies:
                if dependency.call is not None:
                    application.dependency_overrides[dependency.call] = _stub
    return TestClient(application, raise_server_exceptions=False)


def test_every_paginated_route_is_listed() -> None:
    paginated = {
        route.path
        for route in library_api.router.routes
        if isinstance(route, APIRoute)
        and any(param.name == "page" for param in route.dependant.query_params)
    }
    assert len(paginated) == len(_PAGINATED_PATHS)


@pytest.mark.parametrize("path", _PAGINATED_PATHS)
def test_a_page_past_the_bound_is_refused(client: TestClient, path: str) -> None:
    separator = "&" if "?" in path else "?"
    for page in (10**19, LIBRARY_MAX_PAGE + 1):
        response = client.get(f"{path}{separator}page={page}")

        assert response.status_code == 422, (page, response.text)
        assert response.json()["detail"][0]["loc"] == ["query", "page"]


@pytest.mark.parametrize("path", _PAGINATED_PATHS)
def test_the_last_page_passes_validation(client: TestClient, path: str) -> None:
    separator = "&" if "?" in path else "?"
    response = client.get(f"{path}{separator}page={LIBRARY_MAX_PAGE}")

    assert response.status_code != 422, response.text
