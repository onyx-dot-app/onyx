"""The routes that the shipped nginx configs compress hold no secret (BREACH).

The guard reads the field names that the response models declare. It does not see
the keys inside a `dict` field, or the values.
"""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from onyx.db.enums import PersonaSharePermission
from onyx.db.models import Persona, Tool
from onyx.main import get_application
from onyx.server.features.persona.models import (
    MinimalPersonaSnapshot,
    PersonaSnapshot,
)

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
    "custom_headers",  # Null in agent lists, see the last test.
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


@pytest.mark.parametrize("snapshot", [MinimalPersonaSnapshot, PersonaSnapshot])
def test_agent_lists_send_no_tool_headers(
    snapshot: type[MinimalPersonaSnapshot] | type[PersonaSnapshot],
) -> None:
    tool = Tool(
        id=1,
        name="tool",
        display_name="Tool",
        custom_headers=[{"key": "Authorization", "value": "Bearer a-long-secret"}],
        passthrough_auth=False,
        enabled=True,
    )
    persona = Persona(
        id=1,
        name="agent",
        description="",
        is_public=True,
        is_listed=True,
        is_featured=False,
        builtin_persona=False,
        replace_base_system_prompt=False,
        datetime_aware=True,
        public_permission=PersonaSharePermission.VIEWER,
        tools=[tool],
    )

    sent = snapshot.from_model(persona).model_dump(mode="json")

    assert [sent_tool["custom_headers"] for sent_tool in sent["tools"]] == [None]
