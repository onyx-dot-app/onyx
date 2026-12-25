import logging
import os
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import psycopg2
import psycopg2.extensions
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from kombu import Queue
from psycopg2 import sql
from sqlalchemy.orm import Session
from tenacity import (
    RetryError,
    Retrying,
    retry_if_result,
    stop_before_delay,
    wait_fixed,
)

from onyx.background.celery.apps.client import celery_app
from onyx.configs.app_configs import (
    CACHE_BACKEND,
    DISABLE_VECTOR_DB,
    POSTGRES_HOST,
    POSTGRES_PASSWORD,
    POSTGRES_PORT,
    POSTGRES_USER,
)
from onyx.configs.constants import CELERY_WORKER_QUEUES, CacheBackendType
from onyx.db.engine.shard_registry import ALEMBIC_TARGET_URL_ATTRIBUTE
from onyx.db.engine.sql_engine import (
    build_connection_string,
    get_session_with_current_tenant,
)
from onyx.db.swap_index import check_and_perform_index_swap
from onyx.file_store.file_store import get_default_file_store
from onyx.redis.redis_pool import get_raw_redis_client
from onyx.setup import setup_postgres
from onyx.utils.logger import setup_logger
from tests.integration.common_utils.document_index import (
    mark_cc_pair_ids_backfill_complete,
)
from tests.integration.common_utils.timeout import run_with_timeout_multiproc

logger = setup_logger()

_BACKEND_DIR = Path(__file__).resolve().parents[3]

_CELERY_CONTROL_TIMEOUT_S = 10.0
_CELERY_DRAIN_TIMEOUT_S = 120.0


def celery_worker_name(app_name: str) -> str:
    """The node name of the worker that this test process starts for a Celery
    app. The process ID keeps the control commands of a reset away from the
    workers of another test process on the same broker."""
    return f"{app_name}@pytest-{os.getpid()}"


@contextmanager
def background_work_stopped() -> Iterator[None]:
    """Runs the block while no Celery task of this test process runs, and
    deletes every task queued before the block ends. A task from before a reset
    must not write into the reset database or file store."""
    if DISABLE_VECTOR_DB:
        yield
        return

    consumers = {
        celery_worker_name(app_name): queues
        for app_name, queues in CELERY_WORKER_QUEUES.items()
    }
    control = celery_app.control

    def tasks_of_every_worker[Task](
        replies: dict[str, list[Task]] | None,
    ) -> list[Task]:
        if replies is None or len(replies) < len(consumers):
            raise RuntimeError(
                f"Not every Celery worker replied: {sorted(replies or {})}"
            )
        return [task for tasks in replies.values() for task in tasks]

    try:
        for worker, queues in consumers.items():
            for queue in queues:
                if not control.cancel_consumer(
                    queue,
                    destination=[worker],
                    reply=True,
                    timeout=_CELERY_CONTROL_TIMEOUT_S,
                ):
                    raise RuntimeError(f"Worker {worker} did not stop taking {queue}")

        inspector = control.inspect(
            destination=list(consumers), timeout=_CELERY_CONTROL_TIMEOUT_S
        )
        # A countdown task waits in the worker until its time. Revoke it, so it
        # does not run after the block. The other held tasks are already given
        # to the thread pool, which runs them, so wait for them.
        scheduled = [
            entry["request"]["id"]
            for entry in tasks_of_every_worker(inspector.scheduled())
        ]
        if scheduled and len(
            control.revoke(
                scheduled,
                destination=list(consumers),
                reply=True,
                timeout=_CELERY_CONTROL_TIMEOUT_S,
            )
            or []
        ) < len(consumers):
            raise RuntimeError("Not every Celery worker confirmed the revoke")

        try:
            Retrying(
                retry=retry_if_result(bool),
                stop=stop_before_delay(_CELERY_DRAIN_TIMEOUT_S),
                wait=wait_fixed(0.2),
            )(
                # Reserved first: a task that starts between the two reads
                # leaves the reserved reply and is then in the active reply.
                lambda: (
                    tasks_of_every_worker(inspector.reserved())
                    + tasks_of_every_worker(inspector.active())
                )
            )
        except RetryError as error:
            running = error.last_attempt.result()
            raise TimeoutError(
                f"Celery tasks still run after {_CELERY_DRAIN_TIMEOUT_S}s: "
                f"{sorted(task['name'] for task in running)}"
            ) from error

        yield
    finally:
        try:
            with celery_app.connection_for_write() as connection:
                for queues in consumers.values():
                    for queue in queues:
                        Queue(queue, channel=connection.default_channel).purge()
        finally:
            unconfirmed: list[str] = []
            for worker, queues in consumers.items():
                for queue in queues:
                    try:
                        confirmed = control.add_consumer(
                            queue,
                            destination=[worker],
                            reply=True,
                            timeout=_CELERY_CONTROL_TIMEOUT_S,
                        )
                    except Exception as error:
                        unconfirmed.append(f"{worker} {queue}: {error!r}")
                        continue
                    if not confirmed:
                        unconfirmed.append(f"{worker} {queue}")
            if unconfirmed:
                message = f"Workers did not take these queues again: {unconfirmed}"
                # An error of the block or of the purge stays the error raised.
                if sys.exc_info()[1] is not None:
                    logger.error(message)
                else:
                    raise RuntimeError(message)


def alembic_config(config_name: str = "alembic") -> Config:
    cfg = Config(str(_BACKEND_DIR / "alembic.ini"), ini_section=config_name)
    script_location = cfg.get_main_option("script_location") or "alembic"
    cfg.set_main_option("script_location", str(_BACKEND_DIR / script_location))
    return cfg


def _run_migrations(
    database_url: str,
    config_name: str,
    revision: str = "head",
    schema: str = "public",
) -> None:
    alembic_logger = logging.getLogger("alembic")
    level = alembic_logger.level
    alembic_logger.setLevel(logging.CRITICAL)
    try:
        alembic_cfg = alembic_config(config_name)
        alembic_cfg.set_section_option("logger_alembic", "level", "WARN")
        alembic_cfg.attributes["configure_logger"] = False

        alembic_cfg.cmd_opts = SimpleNamespace()  # ty: ignore[invalid-assignment]
        alembic_cfg.cmd_opts.x = [f"schema={schema}"]  # ty: ignore[invalid-assignment]

        # env.py ignores sqlalchemy.url and reads this attribute instead.
        alembic_cfg.attributes[ALEMBIC_TARGET_URL_ATTRIBUTE] = database_url

        command.upgrade(alembic_cfg, revision)
    finally:
        alembic_logger.setLevel(level)


def _clear_postgres_schema(
    database: str = "postgres",
    schema: str = "public",
) -> None:
    """Drop and recreate a Postgres schema, removing all objects in it."""
    conn = psycopg2.connect(
        dbname=database,
        user=POSTGRES_USER,
        password=POSTGRES_PASSWORD,
        host=POSTGRES_HOST,
        port=POSTGRES_PORT,
        application_name="clear_postgres_schema",
    )
    conn.autocommit = True  # Need autocommit for dropping schema
    cur = conn.cursor()

    # Close any existing connections to the schema before dropping
    cur.execute(f"""
        SELECT pg_terminate_backend(pg_stat_activity.pid)
        FROM pg_stat_activity
        WHERE pg_stat_activity.datname = '{database}'
        AND pg_stat_activity.state = 'idle in transaction'
        AND pid <> pg_backend_pid();
    """)

    # Drop and recreate the public schema - this removes ALL objects
    cur.execute(f"DROP SCHEMA {schema} CASCADE;")
    cur.execute(f"CREATE SCHEMA {schema};")

    cur.execute(f"GRANT ALL ON SCHEMA {schema} TO postgres;")
    cur.execute(f"GRANT ALL ON SCHEMA {schema} TO public;")

    cur.close()
    conn.close()


def upgrade_postgres(
    database: str = "postgres", config_name: str = "alembic", revision: str = "head"
) -> None:
    """Upgrade Postgres database to latest version."""
    conn_str = build_connection_string(
        db=database,
        user=POSTGRES_USER,
        password=POSTGRES_PASSWORD,
        host=POSTGRES_HOST,
        port=POSTGRES_PORT,
        app_name="upgrade_postgres",
    )
    _run_migrations(
        conn_str,
        config_name,
        revision=revision,
    )


def drop_multitenant_postgres(
    database: str = "postgres",
) -> None:
    """Reset the Postgres database."""
    # this seems to hang due to locking issues, so run with a timeout with a few retries
    NUM_TRIES = 10
    TIMEOUT = 40
    success = False
    for _ in range(NUM_TRIES):
        logger.info(
            "drop_multitenant_postgres_task starting... (%s/%s)", _ + 1, NUM_TRIES
        )
        try:
            run_with_timeout_multiproc(
                drop_multitenant_postgres_task,
                TIMEOUT,
                kwargs={
                    "dbname": database,
                },
            )
            success = True
            break
        except TimeoutError:
            logger.warning(
                "drop_multitenant_postgres_task timed out, retrying... (%s/%s)",
                _ + 1,
                NUM_TRIES,
            )
        except RuntimeError:
            logger.warning(
                "drop_multitenant_postgres_task exceptioned, retrying... (%s/%s)",
                _ + 1,
                NUM_TRIES,
            )

    if not success:
        raise RuntimeError("drop_multitenant_postgres_task failed after 10 timeouts.")


def drop_multitenant_postgres_task(dbname: str) -> None:
    conn = psycopg2.connect(
        dbname=dbname,
        user=POSTGRES_USER,
        password=POSTGRES_PASSWORD,
        host=POSTGRES_HOST,
        port=POSTGRES_PORT,
        connect_timeout=10,
        application_name="drop_multitenant_postgres_task",
    )

    conn.autocommit = True
    cur = conn.cursor()

    logger.info("Selecting tenant schemas.")
    cur.execute("""
        SELECT schema_name
        FROM information_schema.schemata
        WHERE schema_name LIKE 'tenant_%'
        """)
    tenant_schemas = cur.fetchall()

    # Drop all tenant schemas
    logger.info("Dropping all tenant schemas.")
    for schema in tenant_schemas:
        # Close any existing connections to the schema before dropping
        cur.execute("""
            SELECT pg_terminate_backend(pg_stat_activity.pid)
            FROM pg_stat_activity
            WHERE pg_stat_activity.datname = 'postgres'
            AND pg_stat_activity.state = 'idle in transaction'
            AND pid <> pg_backend_pid();
        """)

        schema_name = schema[0]
        cur.execute(f'DROP SCHEMA "{schema_name}" CASCADE')

    # Drop tables in the public schema
    logger.info("Selecting public schema tables.")
    cur.execute("""
        SELECT tablename FROM pg_tables
        WHERE schemaname = 'public'
        """)
    public_tables = cur.fetchall()

    logger.info("Dropping public schema tables.")
    for table in public_tables:
        table_name = table[0]
        cur.execute(f'DROP TABLE IF EXISTS public."{table_name}" CASCADE')

    cur.close()
    conn.close()


def _target_database() -> str:
    database = os.environ.get("POSTGRES_DB", "").strip()
    if not database:
        raise RuntimeError(
            "Postgres reset requires POSTGRES_DB to be set. Refusing to "
            "operate without an explicit target database to avoid wiping "
            "shared infrastructure."
        )
    return database


def _admin_connection() -> psycopg2.extensions.connection:
    # Postgres cannot drop the database a session is connected to.
    conn = psycopg2.connect(
        dbname="template1",
        user=POSTGRES_USER,
        password=POSTGRES_PASSWORD,
        host=POSTGRES_HOST,
        port=POSTGRES_PORT,
        application_name="reset_postgres",
    )
    conn.autocommit = True
    return conn


def _ensure_reset_template(database: str) -> str:
    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    # Postgres caps names at 63 bytes. Databases that share this prefix can
    # share a template: every template holds the same migrated schema.
    short_name = database.encode()[:30].decode(errors="ignore")
    prefix = f"{short_name}_reset_"
    template = f"{prefix}{head}"
    own_names = re.compile(re.escape(prefix) + r"[0-9a-f]{12}(_building)?")

    conn = _admin_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT datname FROM pg_database")
        existing = [row[0] for row in cur.fetchall()]
        if template in existing:
            return template

        for name in existing:
            if own_names.fullmatch(name):
                cur.execute(
                    sql.SQL("DROP DATABASE {} WITH (FORCE)").format(
                        sql.Identifier(name)
                    )
                )

        building = f"{template}_building"
        cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(building)))
        upgrade_postgres(database=building)
        cur.execute(
            sql.SQL("ALTER DATABASE {} RENAME TO {}").format(
                sql.Identifier(building), sql.Identifier(template)
            )
        )
        return template
    finally:
        conn.close()


def restore_postgres_from_template() -> None:
    """Replace POSTGRES_DB with a copy of a database migrated to head."""
    # FORCE kills open app connections; the engines reconnect through pre-ping.
    database = _target_database()
    template = _ensure_reset_template(database)

    conn = _admin_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                sql.Identifier(database)
            )
        )
        cur.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                sql.Identifier(database), sql.Identifier(template)
            )
        )
    finally:
        conn.close()


def reset_postgres() -> None:
    restore_postgres_from_template()
    logger.info("Setting up Postgres...")
    with get_session_with_current_tenant() as db_session:
        setup_postgres(db_session)
        _seed_dev_license_if_set(db_session)
        # Promote the FUTURE search-settings row (danswer_chunk_<model>) to
        # PRESENT so secondary_search_settings is None and the api_server
        # doesn't have to perform the swap mid-request.
        check_and_perform_index_swap(db_session)


def _reset_postgres_schema_private() -> None:
    database = _target_database()
    config_name = "schema_private"
    # this seems to hang due to locking issues, so run with a timeout with a few retries
    NUM_TRIES = 10
    TIMEOUT = 40
    success = False
    for _ in range(NUM_TRIES):
        logger.info("Clearing Postgres schema... (%s/%s)", _ + 1, NUM_TRIES)
        try:
            run_with_timeout_multiproc(
                _clear_postgres_schema,
                TIMEOUT,
                kwargs={
                    "database": database,
                },
            )
            success = True
            break
        except TimeoutError:
            logger.warning(
                "Postgres schema clear timed out, retrying... (%s/%s)", _ + 1, NUM_TRIES
            )
        except RuntimeError:
            logger.warning(
                "Postgres schema clear exceptioned, retrying... (%s/%s)",
                _ + 1,
                NUM_TRIES,
            )

    if not success:
        raise RuntimeError("Postgres schema clear failed after 10 timeouts.")

    logger.info("Upgrading Postgres...")
    upgrade_postgres(database=database, config_name=config_name, revision="head")


_PEM_BEGIN = "-----BEGIN ONYX LICENSE-----"
_PEM_END = "-----END ONYX LICENSE-----"


def _seed_dev_license_if_set(db_session: Session) -> None:
    """Seed the ONYX_DEV_LICENSE blob into the License table.

    Called after every Postgres reset so EE-gated routes don't return 402
    after the License row is wiped by alembic downgrade. No-ops when the
    env var is unset.
    """
    blob = os.environ.get("ONYX_DEV_LICENSE", "").strip()
    if not blob:
        return

    if blob.startswith(_PEM_BEGIN) and blob.endswith(_PEM_END):
        blob = "\n".join(blob.split("\n")[1:-1]).strip()

    from ee.onyx.db.license import upsert_license
    from ee.onyx.utils.license import publish_license_cache, verify_license_signature

    verify_license_signature(blob)
    upsert_license(db_session, blob)
    # The API server may have cached that this database holds no license.
    publish_license_cache(db_session)
    logger.info("Dev license seeded after Postgres reset")


def reset_postgres_multitenant() -> None:
    """Reset the Postgres database for all tenants in a multitenant setup."""

    drop_multitenant_postgres()
    _reset_postgres_schema_private()


def reset_cache() -> None:
    """Empty the cache of the test stack after its database reset. Cache keys
    hold database IDs, such as a response's Stop request, and database IDs
    start again after the reset, so an old key would apply to a new row. The
    database is the source of each cached value, so nothing in the cache must
    stay. A PostgreSQL cache is in the database and resets with it."""
    if CACHE_BACKEND == CacheBackendType.REDIS:
        get_raw_redis_client().flushdb()


def reset_file_store() -> None:
    """Reset the FileStore."""
    filestore = get_default_file_store()
    for file_record in filestore.list_files_by_prefix(""):
        # The file of a running upload can go after the listing.
        filestore.delete_file(file_record.file_id, error_on_missing=False)


def reset_all() -> None:
    """Reset state that persists across tests.

    OpenSearch is intentionally NOT reset between tests — tests are expected to
    use unique document IDs (e.g. uuid-based) so they don't collide on shared
    index state, and CI runners are ephemeral so accumulated docs don't leak
    across runs.
    """
    if os.environ.get("SKIP_RESET", "").lower() == "true":
        logger.info("Skipping reset.")
        return

    # Refuse an unset target before the reset changes the broker.
    _target_database()
    with background_work_stopped():
        logger.info("Resetting Postgres...")
        reset_postgres()
        logger.info("Resetting the cache...")
        reset_cache()
        logger.info("Resetting FileStore...")
        reset_file_store()
        # Postgres has no cc-pairs now, so the beat task would find nothing to
        # backfill. Marking it complete here makes search enforce cc-pair
        # access from the first test, not from the next beat run. Lite has no
        # document index to backfill and no Redis for the backfill lock.
        if not DISABLE_VECTOR_DB:
            mark_cc_pair_ids_backfill_complete()


def reset_all_multitenant() -> None:
    """Reset Postgres for all tenants.

    OpenSearch is intentionally NOT reset; see reset_all() for rationale.
    Honors SKIP_RESET env var to allow callers (e.g., CI) to disable
    heavy resets entirely for faster end-to-end runs.
    """
    if os.environ.get("SKIP_RESET", "").lower() == "true":
        logger.info("SKIPPING multitenant reset due to SKIP_RESET=true")
        return

    with background_work_stopped():
        logger.info("Resetting Postgres for all tenants...")
        reset_postgres_multitenant()
        logger.info("Resetting the cache...")
        reset_cache()
    logger.info("Finished resetting all.")
