"""Private integrations for a running local provider server."""

import json

from sqlalchemy.orm import Session

from onyx.auth.permissions import has_global_permission
from onyx.db.enums import IntegrationAuthMode, Permission
from onyx.db.integration import (
    get_api_app_for_integration,
    list_mcp_servers,
    lock_integration,
)
from onyx.db.models import User
from onyx.db.seeding.chat_history_seeding import LOCAL_SEEDING
from onyx.db.seeding.local_providers import (
    GRAPHQL_SCHEMA,
    PROVIDERS,
    openapi_spec,
    provider_url,
)
from onyx.integrations.service import (
    create_integration__no_commit,
    delete_integration_for_user__no_commit,
    owns_private_integration,
)
from onyx.server.features.integrations.models import (
    GraphQLConfigInput,
    IntegrationAvailability,
    IntegrationConfigInput,
    IntegrationCreate,
    McpServerConfigInput,
    OpenApiConfigInput,
)
from onyx.server.security.models import SSRFProtectionLevel
from onyx.server.security.store import get_security_settings


def can_register_local_integrations() -> bool:
    return LOCAL_SEEDING and (
        get_security_settings(allow_fallback=False).ssrf_protection_level
        == SSRFProtectionLevel.DISABLED
    )


def _config(base_url: str, index: int) -> IntegrationConfigInput:
    url = provider_url(base_url, index)
    if PROVIDERS[index].shape == "graphql":
        return GraphQLConfigInput(endpoint_url=url, graphql_schema=GRAPHQL_SCHEMA)
    if PROVIDERS[index].shape == "openapi":
        return OpenApiConfigInput(
            openapi_document=json.dumps(openapi_spec(base_url, index))
        )
    return McpServerConfigInput(server_url=url)


def register_local_integrations(db: Session, user: User, port: int) -> list[int]:
    """Discover all providers and save them together, in provider order."""
    if not can_register_local_integrations():
        raise ValueError(
            "Local providers need a development database that allows loopback."
        )
    if not has_global_permission(user, Permission.CREATE_INTEGRATIONS):
        raise PermissionError("This account cannot create private integrations.")
    ids = []
    try:
        for index, provider in enumerate(PROVIDERS):
            request = IntegrationCreate(
                name=provider.name,
                description=provider.description,
                state=IntegrationAvailability.OFF,
                auth_mode=IntegrationAuthMode.NONE,
                config=_config(f"http://127.0.0.1:{port}", index),
            )
            integration = create_integration__no_commit(
                user, request, db, personal=True
            )
            ids.append(integration.id)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return ids


def remove_local_integrations(
    db: Session, user: User, port: int, ids: list[int]
) -> int:
    """Use the IDs retained by the server. Leave shared or repurposed rows alone."""
    if not LOCAL_SEEDING:
        raise ValueError("Local providers need a development database.")
    removed = 0
    base_url = f"http://127.0.0.1:{port}"
    try:
        for index, integration_id in enumerate(ids):
            integration = lock_integration(integration_id, db)
            if (
                integration is None
                or integration.owner_user_id != user.id
                or integration.auth_mode != IntegrationAuthMode.NONE
                or integration.name != PROVIDERS[index].name
                or not owns_private_integration(user, integration, db)
            ):
                continue
            if PROVIDERS[index].shape == "mcp_server":
                servers = list_mcp_servers(integration_id, db)
                if [s.server_url for s in servers] != [provider_url(base_url, index)]:
                    continue
            else:
                app = get_api_app_for_integration(integration_id, db)
                expected = provider_url(base_url, index).removesuffix("/openapi.json")
                if app is None or app.base_url != expected:
                    continue
            delete_integration_for_user__no_commit(
                user, integration_id, db, own_private=True
            )
            removed += 1
        db.commit()
    except Exception:
        db.rollback()
        raise
    return removed
