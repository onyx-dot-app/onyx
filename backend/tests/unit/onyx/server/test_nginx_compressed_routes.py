"""The routes that the shipped nginx configs compress hold no secret (BREACH)."""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from onyx.main import get_application

DEPLOYMENT = Path(__file__).resolve().parents[5] / "deployment"
CONFIGS = [
    *sorted((DEPLOYMENT / "data/nginx").glob("app.conf.template*")),
    DEPLOYMENT / "helm/charts/onyx/templates/nginx-conf.yaml",
]
SECRET_NAME = re.compile(
    r"token|secret|api_?key|password|csrf|credential|license|cookie|headers",
    re.IGNORECASE,
)
NOT_A_SECRET = {
    "custom_headers",  # Null in agent lists: ToolSnapshot with_headers=False.
    "max_tokens",
    "password_configured",
    "reasoning_tokens",
    "token_count",
}


@pytest.fixture(scope="module")
def openapi() -> dict[str, Any]:
    return get_application().openapi()


def _field_names(schema: Any, models: dict[str, Any], seen: set[str]) -> Iterator[str]:
    if isinstance(schema, list):
        for item in schema:
            yield from _field_names(item, models, seen)
    elif isinstance(schema, dict):
        name = str(schema.get("$ref", "")).rpartition("/")[2]
        if name and name not in seen:
            seen.add(name)
            yield from _field_names(models[name], models, seen)
        yield from schema.get("properties", {})
        for value in schema.values():
            yield from _field_names(value, models, seen)


@pytest.mark.parametrize("config", CONFIGS, ids=lambda path: path.name)
def test_compressed_routes_hold_no_secret(
    config: Path, openapi: dict[str, Any]
) -> None:
    match = re.search(r"location ~ \^/api/\((.+)\)\$ \{\s+gzip on;", config.read_text())
    assert match
    routes = match[1].split("|")

    for route in routes:
        path = "/" + route.replace("[^/]+", "{session_id}")
        for operation in openapi["paths"][path].values():
            fields = set(
                _field_names(
                    operation["responses"]["200"],
                    openapi["components"]["schemas"],
                    set(),
                )
            )
            assert fields
            secrets = {name for name in fields if SECRET_NAME.search(name)}
            assert secrets <= NOT_A_SECRET, path
