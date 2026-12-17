"""Private integrations for a running local provider server."""

import hashlib
import json
from typing import cast
from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy import Table, Text, func, select
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.orm import Session

from onyx.auth.permissions import has_global_permission
from onyx.db.enums import IntegrationAuthMode, Permission
from onyx.db.integration import (
    delete_integration__no_commit,
    list_mcp_servers,
    lock_integration,
    mark_actions_unavailable__no_commit,
    write_openapi_document__no_commit,
)
from onyx.db.integration_access import integrations_given_to_others
from onyx.db.models import (
    ApiApp,
    Integration,
    IntegrationActionPolicy,
    KVStore,
    MCPServer,
    Persona__Integration,
    ScheduledTask__Integration,
    User,
    UserIntegrationPreference,
)
from onyx.db.seeding.chat_history_seeding import LOCAL_SEEDING
from onyx.db.seeding.local_providers import (
    GRAPHQL_SCHEMA,
    PROVIDERS,
    openapi_spec,
    provider_url,
)
from onyx.db.seeding.models import LocalRegistration
from onyx.integrations.service import (
    create_integration__no_commit,
    is_off,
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
from onyx.tools.tool_implementations.api_app.openapi_parsing import (
    parse_openapi_document,
)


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


def _cleanup_key(user_id: UUID) -> str:
    return f"dev/local-integrations/{user_id}"


def has_local_registrations(db: Session, user_id: UUID) -> bool:
    return db.get(KVStore, _cleanup_key(user_id)) is not None


def _fingerprint(db: Session, integration: Integration) -> str:
    """Keep only a digest of the original configuration and dependent rows."""
    key = integration.id
    rows = []
    for model, predicate in (
        (Integration, Integration.id == key),
        (ApiApp, ApiApp.id == integration.api_app_id),
        (MCPServer, MCPServer.integration_id == key),
        (UserIntegrationPreference, UserIntegrationPreference.integration_id == key),
        (IntegrationActionPolicy, IntegrationActionPolicy.integration_id == key),
        (ScheduledTask__Integration, ScheduledTask__Integration.integration_id == key),
        (Persona__Integration, Persona__Integration.integration_id == key),
    ):
        # An agent or task link added since registration also changes the digest.
        table = cast(Table, model.__table__)
        # A refresh can update timestamps without changing any provider settings.
        configuration = func.to_jsonb(table.table_valued()).op("-")(
            array(["updated_at", "last_refreshed_at"])
        )
        statement = select(configuration.cast(Text)).where(predicate).with_for_update()
        rows.append(sorted(db.scalars(statement)))
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def register_local_integrations(db: Session, user: User, port: int) -> list[int]:
    """Discover all providers and save them together, in provider order."""
    if not can_register_local_integrations():
        raise ValueError(
            "Local providers need a development database that allows loopback."
        )
    if not has_global_permission(user, Permission.CREATE_INTEGRATIONS):
        raise PermissionError("This account cannot create private integrations.")
    registrations: dict[str, LocalRegistration] = {}
    base_url = f"http://127.0.0.1:{port}"
    try:
        for index, provider in enumerate(PROVIDERS):
            request = IntegrationCreate(
                name=provider.name,
                description=provider.description,
                state=IntegrationAvailability.OFF,
                auth_mode=IntegrationAuthMode.NONE,
                config=_config(base_url, index),
            )
            integration = create_integration__no_commit(
                user, request, db, personal=True
            )
            db.flush()
            registrations[str(integration.id)] = LocalRegistration(
                url=provider_url(base_url, index).removesuffix("/openapi.json"),
                fingerprint=_fingerprint(db, integration),
            )
        # A conflicting launch must never overwrite a prior cleanup record.
        db.add(
            KVStore(
                key=_cleanup_key(user.id),
                value={
                    key: entry.model_dump(mode="json")
                    for key, entry in registrations.items()
                },
            )
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return [int(key) for key in registrations]


def _retire_endpoint(db: Session, integration: Integration, url: str) -> None:
    """Keep edits and links, but never send data to a later owner of this port."""
    retired = f"https://retired-{integration.id}.invalid"
    if integration.api_app_id is not None:
        app = db.get_one(ApiApp, integration.api_app_id)
        if app.base_url != url:
            return
        if app.openapi_document is not None:
            spec = parse_openapi_document(app.openapi_document)
            spec["servers"] = [{"url": retired}]
            write_openapi_document__no_commit(integration, json.dumps(spec), spec, db)
        else:
            app.base_url = retired
        mark_actions_unavailable__no_commit(integration.id, db)
    else:
        for server in list_mcp_servers(integration.id, db):
            if server.server_url == url:
                server.server_url = retired
                server.enabled = False
                mark_actions_unavailable__no_commit(
                    integration.id, db, mcp_server_id=server.id
                )


def remove_local_integrations(db: Session, user_id: UUID) -> int:
    """Retire this owner's cleanup record atomically with its unchanged registrations."""
    if not LOCAL_SEEDING:
        raise ValueError("Local providers need a development database.")
    removed = 0
    try:
        record = db.get(KVStore, _cleanup_key(user_id), with_for_update=True)
        if record is None:
            return 0
        registrations = TypeAdapter(dict[int, LocalRegistration]).validate_python(
            record.value
        )
        for integration_id, original in registrations.items():
            integration = lock_integration(integration_id, db)
            if integration is None:
                continue
            # Cleanup belongs to the listener, even after the creator loses
            # creation rights. Only delete unchanged, still-private rows.
            if (
                integration.owner_user_id == user_id
                and integration.auth_mode == IntegrationAuthMode.NONE
                and is_off(integration)
                and not integrations_given_to_others([integration_id], user_id, db)
                and _fingerprint(db, integration) == original.fingerprint
            ):
                delete_integration__no_commit(integration, db)
                removed += 1
            else:
                _retire_endpoint(db, integration, original.url)
        db.delete(record)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return removed
