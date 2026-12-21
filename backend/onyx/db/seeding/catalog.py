"""Local catalog examples. All writes share the caller's database transaction."""

import base64
import io
import json
import zipfile
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, TypeAdapter
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from onyx.db.enums import IntegrationAuthMethod, IntegrationAuthMode, PluginReviewStatus
from onyx.db.integration import delete_integration__no_commit, lock_integration
from onyx.db.integration_access import set_integration_preferences__no_commit
from onyx.db.models import (
    ApiApp,
    Integration,
    Integration__User,
    Integration__UserGroup,
    IntegrationAction,
    IntegrationActionPolicy,
    IntegrationConnection,
    IntegrationOAuthClient,
    KVStore,
    Persona__Integration,
    Persona__Tool,
    Plugin,
    Plugin__User,
    Plugin__UserGroup,
    PluginReviewRequest,
    PluginSkill,
    PluginUsage,
    PluginVersion,
    ScheduledTask__Integration,
    Tool,
    User,
    UserIntegrationPreference,
    UserPluginPreference,
)
from onyx.db.plugin import (
    add_plugin_version__no_commit,
    create_plugin__no_commit,
    free_plugin_name,
    get_or_create_user_uploads__no_commit,
    lock_plugin,
    set_plugin_preferences__no_commit,
)
from onyx.db.seeding import environment
from onyx.db.seeding.catalog_bundles import BUNDLE_PREFIX
from onyx.db.seeding.snapshots import snapshot_rows
from onyx.db.skill import delete_skill
from onyx.integrations.service import create_integration__no_commit
from onyx.server.features.integrations.models import (
    CredentialField,
    GraphQLConfigInput,
    IntegrationAvailability,
    IntegrationCreate,
    OpenApiConfigInput,
)
from onyx.skills.bundle import (
    build_skill_md,
    compute_bundle_manifest,
    compute_bundle_sha256,
)
from onyx.skills.models import PluginSkillContent, PluginVersionContent
from onyx.skills.plugin_bundle import read_plugin_bundle

_COLLECTIONS = ("skills", "plugins", "integrations")
_TOPICS = (
    (
        "release",
        "Release tracker",
        "Write release notes",
        "Group merged changes by audience. Include the issue ID and the first step to try each feature.",
    ),
    (
        "research",
        "Interview archive",
        "Synthesize research",
        "Group interview quotes by theme. Record participant counts and conflicting evidence.",
    ),
    (
        "incident",
        "Incident timeline",
        "Prepare a handoff",
        "List incidents in UTC order. Separate verified observations from suspected causes.",
    ),
    (
        "pipeline",
        "Sales pipeline",
        "Review renewals",
        "Sort accounts by renewal date and flag contracts without a named owner.",
    ),
    (
        "support",
        "Support queue",
        "Triage tickets",
        "Group tickets by severity and product. Identify duplicates and give a reproduction for each blocker.",
    ),
)


def _url(user_id: UUID, index: int) -> str:
    return f"https://service-{index}.{user_id.hex}.example.invalid"


def _content(
    db: Session,
    user_id: UUID,
    plugin_id: UUID,
    name: str,
    index: int,
    plugin: bool,
    version: int,
    preset: str,
) -> PluginVersionContent:
    topic, source, description, steps = _TOPICS[index % len(_TOPICS)]
    stream = io.BytesIO()
    children = [(topic + "-brief" if plugin else name, description, steps)]
    if plugin:
        children.append(
            (
                topic + "-audit",
                f"Audit the {source.lower()} brief",
                f"Check the brief against the {source.lower()}. List missing sources and outdated claims.",
            )
        )
    skills = []
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for child, title, instructions in children:
            path = f"skills/{child}" if plugin else ""
            if version > 1:
                instructions += (
                    "\n\nFinish with an owner and a due date for each action."
                )
            markdown = build_skill_md(
                name=child, description=title, instructions_markdown=instructions
            )
            archive.writestr(f"{path}/SKILL.md" if path else "SKILL.md", markdown)
            skills.append(
                PluginSkillContent(
                    path=path,
                    skill_md=markdown,
                    frontmatter={"name": child, "description": title},
                )
            )
        archive.writestr("README.md", f"# {source}\n\n{steps}\n")
        if plugin:
            servers = {topic: {"type": "http", "url": _url(user_id, index) + "/mcp"}}
            if index == 1 or preset == "degraded":
                servers["archive"] = {
                    "type": "http",
                    "url": _url(user_id, 999) + "/mcp",
                }
            archive.writestr(
                ".claude-plugin/plugin.json",
                json.dumps(
                    {
                        "name": name,
                        "description": description,
                        "version": f"1.{version}.0",
                        "mcpServers": servers,
                    }
                ),
            )
    raw = stream.getvalue()
    parsed = read_plugin_bundle(raw) if plugin else None
    content = parsed.content if parsed else raw
    files = compute_bundle_manifest(content)
    key = f"{BUNDLE_PREFIX}{plugin_id}/{version}"
    db.add(KVStore(key=key, value=base64.b64encode(content).decode()))
    return PluginVersionContent(
        bundle_file_id=key,
        bundle_sha256=compute_bundle_sha256(content),
        is_valid=True,
        file_manifest=files,
        unpacked_size_bytes=sum(file.size for file in files),
        file_count=len(files),
        skills=[item.content for item in parsed.skills] if parsed else skills,
        manifest=parsed.manifest if parsed else None,
        needs=parsed.needs if parsed else None,
    )


def _plugin(db: Session, user: User, index: int, bundled: bool, preset: str) -> Plugin:
    topic = _TOPICS[index % len(_TOPICS)][0]
    uploads = get_or_create_user_uploads__no_commit(user.id, db)
    name = free_plugin_name(uploads, f"{topic}-{'toolkit' if bundled else 'brief'}", db)
    plugin_id = uuid4()
    content = _content(db, user.id, plugin_id, name, index, bundled, 1, preset)
    plugin = create_plugin__no_commit(plugin_id, name, content, user, db)
    if index % 3 != 2:
        add_plugin_version__no_commit(
            plugin=plugin,
            content=_content(db, user.id, plugin_id, name, index, bundled, 2, preset),
            base_version_id=plugin.current_version_id,
            created_by=user,
            skip_if_unchanged=False,
            db_session=db,
        )
    if index == 2 or preset == "restricted":
        db.add(
            PluginReviewRequest(
                plugin_id=plugin.id,
                version_id=plugin.current_version_id,
                requested_by_user_id=user.id,
                status=PluginReviewStatus.DENIED,
                decided_at=func.now(),
                reason="Add sample input and remove internal account identifiers.",
            )
        )
    set_plugin_preferences__no_commit(user.id, [plugin.id], False, db)
    return plugin


def _integration(db: Session, user: User, index: int, preset: str) -> Integration:
    topic, source, description, _ = _TOPICS[index % len(_TOPICS)]
    base = _url(user.id, index)
    config = (
        GraphQLConfigInput(
            endpoint_url=base + "/graphql",
            graphql_schema="type Record { id: ID!, title: String! } type Query { records(query: String): [Record!]! }",
        )
        if index % 2 == 0
        else OpenApiConfigInput(
            openapi_document=json.dumps(
                {
                    "openapi": "3.0.3",
                    "info": {"title": source, "version": "1.0.0"},
                    "servers": [{"url": base}],
                    "paths": {
                        "/records": {
                            "get": {
                                "operationId": f"search_{topic}",
                                "description": description,
                                "responses": {
                                    "200": {"description": "Matching records"}
                                },
                            }
                        }
                    },
                }
            )
        )
    )
    integration = create_integration__no_commit(
        user,
        IntegrationCreate(
            name=f"Demo · {source}"
            + (f" {index // len(_TOPICS) + 1}" if index >= len(_TOPICS) else ""),
            description=description,
            # Installing a plugin automatically enables any no-auth integrations
            # it needs. Leave this example disconnected until an explicit sign-in.
            auth_mode=IntegrationAuthMode.INDIVIDUAL,
            auth_method=IntegrationAuthMethod.API_KEY,
            header_template={"X-Onyx-Example": "{demo_value}"},
            credential_fields=[
                CredentialField(
                    key="demo_value",
                    label="Demo value (use dummy text only)",
                    secret=True,
                )
            ],
            state=IntegrationAvailability.OFF,
            config=config,
        ),
        db,
        personal=True,
    )
    integration.extra_server_urls = [base + "/mcp"]
    integration.users_can_save_always_allow = preset != "restricted" and index % 3 != 2
    set_integration_preferences__no_commit(user.id, [integration.id], False, db)
    return integration


def _snapshot(
    db: Session, item: Plugin | Integration, *, ignore_agent: int | None = None
) -> str:
    """Retain edited or shared rows and anything adopted by an agent or task."""
    db.flush()
    if isinstance(item, Plugin):
        tables = [
            (Plugin, Plugin.id == item.id),
            (
                PluginSkill,
                PluginSkill.plugin_version_id.in_(
                    select(PluginVersion.id).where(PluginVersion.plugin_id == item.id)
                ),
            ),
        ]
        tables.extend(
            (model, model.plugin_id == item.id)
            for model in (
                PluginVersion,
                PluginUsage,
                PluginReviewRequest,
                Plugin__User,
                Plugin__UserGroup,
                UserPluginPreference,
            )
        )
    else:
        tables = [
            (Integration, Integration.id == item.id),
            (ApiApp, ApiApp.id == item.api_app_id),
            (Tool, Tool.id == item.tool_id),
            (Persona__Tool, Persona__Tool.tool_id == item.tool_id),
        ]
        tables.extend(
            (model, model.integration_id == item.id)
            for model in (
                IntegrationAction,
                IntegrationActionPolicy,
                IntegrationOAuthClient,
                IntegrationConnection,
                Integration__User,
                Integration__UserGroup,
                UserIntegrationPreference,
            )
        )
        links = Persona__Integration.integration_id == item.id
        if ignore_agent is not None:
            links = links & (Persona__Integration.persona_id != ignore_agent)
        tables.append((Persona__Integration, links))
        tables.append(
            (
                ScheduledTask__Integration,
                ScheduledTask__Integration.integration_id == item.id,
            )
        )
    return snapshot_rows(db, tables)


def _key(user: User, collection: str) -> str:
    return f"dev/catalog/{user.id}/{collection}"


class _Catalog(BaseModel):
    preset: str | None = None
    # JSONB sorts object keys. Keep the example index even after a row is deleted.
    entries: list[tuple[str, str]] = []
    unordered: bool = Field(default=False, exclude=True)


def _records(db: Session, user: User, collection: str) -> _Catalog:
    row = db.get(KVStore, _key(user, collection))
    if not row:
        return _Catalog()
    if isinstance(row.value, dict) and "entries" not in row.value:
        # Existing dev workspaces stored ID-to-digest maps.
        records = TypeAdapter(dict[str, str]).validate_python(row.value)
        return _Catalog(
            preset=records.pop("preset"), entries=list(records.items()), unordered=True
        )
    return _Catalog.model_validate(row.value)


def _live_ids(db: Session, user: User, collection: str, records: _Catalog) -> list[str]:
    keys = [key for key, _ in records.entries]
    if not keys:
        return []
    if collection == "integrations":
        ids = {
            str(key)
            for key in db.scalars(
                select(Integration.id).where(
                    Integration.id.in_([int(k) for k in keys]),
                    Integration.owner_user_id == user.id,
                )
            )
        }
    else:
        ids = {
            str(key)
            for key in db.scalars(
                select(Plugin.id).where(
                    Plugin.id.in_([UUID(k) for k in keys]),
                    Plugin.author_user_id == user.id,
                )
            )
        }
    return [key for key in keys if key in ids]


def catalog_ids(db: Session, user: User) -> dict[str, list[str]]:
    return {
        collection: _live_ids(db, user, collection, _records(db, user, collection))
        for collection in _COLLECTIONS
    }


def can_detach_demo_link(db: Session, user: User, link: Persona__Integration) -> bool:
    # The integration snapshot predates its link to the generated agent.
    digest = dict(_records(db, user, "integrations").entries).get(
        str(link.integration_id)
    )
    if not digest:
        return False
    integration = lock_integration(link.integration_id, db)
    return (
        integration is not None
        and integration.owner_user_id == user.id
        and _snapshot(db, integration, ignore_agent=link.persona_id) == digest
    )


def first_demo_integration_id(db: Session, user: User) -> int | None:
    ids = catalog_ids(db, user)["integrations"]
    return int(ids[0]) if ids else None


def clear_catalog(
    db: Session, user: User, collections: set[str]
) -> dict[str, list[str]]:
    retained: dict[str, list[str]] = {}
    if not environment.LOCAL_SEEDING:
        raise ValueError("Catalog examples require a local development database.")
    for collection in _COLLECTIONS:
        if collection not in collections:
            continue
        records = _records(db, user, collection)
        for key, digest in records.entries:
            if collection == "integrations":
                integration = lock_integration(int(key), db)
                if (
                    integration
                    and integration.owner_user_id == user.id
                    and _snapshot(db, integration) == digest
                ):
                    delete_integration__no_commit(integration, db)
            else:
                plugin = lock_plugin(UUID(key), db)
                if (
                    plugin
                    and plugin.author_user_id == user.id
                    and _snapshot(db, plugin) == digest
                ):
                    delete_skill(plugin, db)
        db.flush()
        if kept := _live_ids(db, user, collection, records):
            retained[collection] = kept
        db.execute(delete(KVStore).where(KVStore.key == _key(user, collection)))
    return retained


def _repair_slots(
    db: Session, collection: str, records: _Catalog, active: set[str], count: int
) -> dict[int, tuple[str, str]]:
    entries = records.entries
    if not records.unordered or not active:
        return dict(enumerate(entries))

    # Original maps retain deleted IDs. Integration IDs were allocated in order.
    if collection == "integrations" and len(entries) == count:
        return dict(enumerate(sorted(entries, key=lambda entry: int(entry[0]))))

    # UUIDs have no order. Only unchanged, non-repeating topics identify a slot.
    if collection != "integrations" and count == len(_TOPICS):
        topics = {topic: i for i, (topic, *_) in enumerate(_TOPICS)}
        slots = {}
        for key, digest in entries:
            if key not in active:
                continue
            plugin = db.get_one(Plugin, UUID(key))
            index = topics.get(plugin.name.partition("-")[0])
            if index is None or index in slots or _snapshot(db, plugin) != digest:
                break
            slots[index] = (key, digest)
        else:
            return slots
    raise ValueError(f"Reset {collection} to rebuild these unordered demo examples.")


def apply_catalog(db: Session, user: User, collections: set[str], preset: str) -> None:
    if not environment.LOCAL_SEEDING:
        raise ValueError("Catalog examples require a local development database.")
    for collection in _COLLECTIONS:
        if collection not in collections:
            continue
        records = _records(db, user, collection)
        if records.preset != preset:
            if records.entries:
                clear_catalog(db, user, {collection})
            records = _Catalog(preset=preset)
        active = set(_live_ids(db, user, collection, records))
        count = len(_TOPICS) * (5 if preset == "large" else 1)
        if len(active) == count:
            continue
        slots = _repair_slots(db, collection, records, active, count)
        updated = _Catalog(preset=preset)
        for index in range(count):
            if index in slots and slots[index][0] in active:
                updated.entries.append(slots[index])
                continue
            item = (
                _integration(db, user, index, preset)
                if collection == "integrations"
                else _plugin(db, user, index, collection == "plugins", preset)
            )
            updated.entries.append((str(item.id), _snapshot(db, item)))
        db.merge(
            KVStore(key=_key(user, collection), value=updated.model_dump(mode="json"))
        )
    db.flush()
