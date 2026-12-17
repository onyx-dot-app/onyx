import re
from itertools import chain

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from onyx.db.engine.shard_registry import (
    get_default_shard_name,
    get_engine_for_shard,
    get_shard_specs,
)
from onyx.db.engine.shard_routing import get_engine_for_tenant
from shared_configs.configs import (
    MULTI_TENANT,
    POSTGRES_DEFAULT_SCHEMA,
    TENANT_ID_PREFIX,
    TENANT_TEMPLATE_SCHEMA,
)

TENANT_ID_PATTERN = re.compile(
    rf"^{re.escape(TENANT_ID_PREFIX)}("
    r"[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}"  # UUID
    r"|i-[a-f0-9]+"  # AWS instance ID
    r"|dev"  # staff dev tenant
    r"|template(_[a-f0-9]{32})?"  # rollout template, and its parity scratch copies
    r")$"
)


def validate_tenant_id(tenant_id: str) -> bool:
    """Validate that tenant_id matches expected format.

    This is important for SQL injection prevention since schema names
    cannot be parameterized in SQL and must be formatted directly.
    """
    return TENANT_ID_PATTERN.fullmatch(tenant_id) is not None


def is_workspace_id(tenant_id: str) -> bool:
    """Template schemas are valid maintenance targets but never workspaces."""
    return (
        tenant_id != POSTGRES_DEFAULT_SCHEMA
        and validate_tenant_id(tenant_id)
        and not tenant_id.startswith(TENANT_TEMPLATE_SCHEMA)
    )


def get_schemas_needing_migration(
    tenant_schemas: list[str], head_rev: str, shard_name: str
) -> list[str]:
    """Return only schemas whose current alembic version is not at head.

    Uses a server-side PL/pgSQL loop to collect each schema's alembic version
    into a temp table one at a time. This avoids building a massive UNION ALL
    query (which locks the DB and times out at 17k+ schemas) and instead
    acquires locks sequentially, one schema per iteration.
    """
    if not tenant_schemas:
        return []

    # Named rather than defaulted: alembic_version lives in the schema, so this has to
    # read the database that actually holds these schemas.
    engine = get_engine_for_shard(shard_name)

    with engine.connect() as conn:
        # Populate a temp input table with exactly the schemas we care about.
        # The DO block reads from this table so it only iterates the requested
        # schemas instead of every tenant_% schema in the database.
        conn.execute(text("DROP TABLE IF EXISTS _alembic_version_snapshot"))
        conn.execute(text("DROP TABLE IF EXISTS _tenant_schemas_input"))
        conn.execute(text("CREATE TEMP TABLE _tenant_schemas_input (schema_name text)"))
        conn.execute(
            text(
                "INSERT INTO _tenant_schemas_input (schema_name) SELECT unnest(CAST(:schemas AS text[]))"
            ),
            {"schemas": tenant_schemas},
        )
        conn.execute(
            text(
                "CREATE TEMP TABLE _alembic_version_snapshot (schema_name text, version_num text)"
            )
        )

        conn.execute(
            text("""
                DO $$
                DECLARE
                    s        text;
                    schemas  text[];
                BEGIN
                    SELECT array_agg(schema_name) INTO schemas
                    FROM _tenant_schemas_input;

                    IF schemas IS NULL THEN
                        RAISE NOTICE 'No tenant schemas found.';
                        RETURN;
                    END IF;

                    FOREACH s IN ARRAY schemas LOOP
                        BEGIN
                            EXECUTE format(
                                'INSERT INTO _alembic_version_snapshot
                                 SELECT %L, version_num FROM %I.alembic_version',
                                s, s
                            );
                        EXCEPTION
                            -- undefined_table: schema exists but has no alembic_version
                            --   table yet (new tenant, not yet migrated).
                            -- invalid_schema_name: tenant is registered but its
                            --   PostgreSQL schema does not exist yet (e.g. provisioning
                            --   incomplete). Both cases mean no version is available and
                            --   the schema will be included in the migration list.
                            WHEN undefined_table THEN NULL;
                            WHEN invalid_schema_name THEN NULL;
                        END;
                    END LOOP;
                END;
                $$
                """)
        )

        rows = conn.execute(
            text("SELECT schema_name, version_num FROM _alembic_version_snapshot")
        )
        version_by_schema = {row[0]: row[1] for row in rows}

        conn.execute(text("DROP TABLE IF EXISTS _alembic_version_snapshot"))
        conn.execute(text("DROP TABLE IF EXISTS _tenant_schemas_input"))

    # Schemas missing from the snapshot have no alembic_version table yet and
    # also need migration. version_by_schema.get(s) returns None for those,
    # and None != head_rev, so they are included automatically.
    return [s for s in tenant_schemas if version_by_schema.get(s) != head_rev]


def _tenant_schemas_on(engine: Engine) -> list[str]:
    """Tenant schemas physically present in one database."""
    with engine.connect() as connection:
        result = connection.execute(
            text(
                """
                SELECT schema_name
                FROM information_schema.schemata
                WHERE schema_name NOT IN ('pg_catalog', 'information_schema', :default_schema)"""
            ),
            {"default_schema": POSTGRES_DEFAULT_SCHEMA},
        )
        return [row[0] for row in result if validate_tenant_id(row[0])]


def tenant_schema_exists(tenant_id: str) -> bool:
    """Whether the database that holds this tenant's data has its schema. A
    tenant whose data was deleted has no schema."""
    with get_engine_for_tenant(tenant_id).connect() as connection:
        return schema_exists_on_connection(connection, tenant_id)


def schema_exists_on_connection(connection: Connection, tenant_id: str) -> bool:
    result = connection.execute(
        text(
            "SELECT 1 FROM information_schema.schemata WHERE schema_name = :schema_name"
        ),
        {"schema_name": tenant_id},
    )
    return result.first() is not None


def count_tenant_schemas_on_shard(shard_name: str) -> int:
    """How many tenant schemas one shard is holding.

    Counted per shard rather than through `get_tenant_ids_by_shard` so a caller can
    isolate a failure to the shard that caused it, instead of losing every count when
    one database is unreachable.
    """
    return len(_tenant_schemas_on(get_engine_for_shard(shard_name)))


def get_tenant_ids_by_shard() -> dict[str, list[str]]:
    """Tenant schemas on each configured shard, keyed by shard name.

    Grouped by where a schema physically lives rather than by what `tenant_shard` says,
    because the callers that need the grouping — migrations — must reach the database
    actually holding the schema. A tenant mid-copy appears under both its old and its
    new shard, which is the safe way round: it gets migrated in both places.
    """
    if not MULTI_TENANT:
        return {get_default_shard_name(): [POSTGRES_DEFAULT_SCHEMA]}

    return {
        shard_name: _tenant_schemas_on(get_engine_for_shard(shard_name))
        for shard_name in sorted(get_shard_specs())
    }


def get_shards_holding_schema(tenant_id: str) -> list[str]:
    """Shards whose database has this tenant's schema, read from each database
    rather than from `tenant_shard`. Normally one; two during a shard move."""
    if not validate_tenant_id(tenant_id):
        raise ValueError(f"Invalid tenant_id format: {tenant_id}")

    shards: list[str] = []
    for shard_name in sorted(get_shard_specs()):
        with get_engine_for_shard(shard_name).connect() as connection:
            found = connection.execute(
                text("SELECT 1 FROM pg_namespace WHERE nspname = :schema_name"),
                {"schema_name": tenant_id},
            ).first()
        if found is not None:
            shards.append(shard_name)
    return shards


def drop_schema_on_every_shard(tenant_id: str) -> list[str]:
    """Drop the tenant's schema from every shard whose database has it, and
    return those shards. The id is validated first, since a schema name cannot
    be a SQL parameter."""
    shards = get_shards_holding_schema(tenant_id)
    for shard_name in shards:
        with get_engine_for_shard(shard_name).connect() as connection:
            with connection.begin():
                # A session that holds a lock on a tenant table would otherwise
                # keep the drop waiting with no end.
                connection.execute(text("SET LOCAL lock_timeout = '30s'"))
                connection.execute(text("SET LOCAL statement_timeout = '2min'"))
                connection.execute(text(f'DROP SCHEMA IF EXISTS "{tenant_id}" CASCADE'))
    return shards


def get_all_tenant_ids() -> list[str]:
    """Every tenant, across every shard.

    Returning [POSTGRES_DEFAULT_SCHEMA] means the only tenant is the 'public' or self
    hosted tenant. Enumerating a single shard would silently drop every tenant that has
    been moved off it — they would keep working, but stop being scheduled any work.
    """
    if not MULTI_TENANT:
        return [POSTGRES_DEFAULT_SCHEMA]

    return sorted(
        {
            tenant_id
            for tenant_id in chain.from_iterable(get_tenant_ids_by_shard().values())
            if not tenant_id.startswith(TENANT_TEMPLATE_SCHEMA)
        }
    )


def get_template_shards() -> list[str]:
    """Shards holding a rollout template. Every shard has its own copy under one
    name, so maintenance that must reach them, such as key rotation, goes by shard."""
    return sorted(
        shard_name
        for shard_name, tenant_ids in get_tenant_ids_by_shard().items()
        if TENANT_TEMPLATE_SCHEMA in tenant_ids
    )
