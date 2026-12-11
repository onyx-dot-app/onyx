import hashlib

import pytest
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, text

from tests.integration.common_utils.reset import alembic_config, upgrade_postgres


@pytest.mark.parametrize("restored", [True, False], ids=["restored", "customized"])
def test_only_restored_default_chat_prompt_inherits_updates(
    alembic_engine: Engine, restored: bool
) -> None:
    database = alembic_engine.url.database
    assert database is not None
    upgrade_postgres(database=database, revision="7ed1733e53b3")

    revision = ScriptDirectory.from_config(alembic_config()).get_revision(
        "091ae50c8c04"
    )
    assert revision is not None
    previous: str = revision.module.PREVIOUS_DEFAULT
    # Fingerprint of DEFAULT_SYSTEM_PROMPT before this upgrade. A typo in the
    # migration literal must fail the test without embedding the text twice.
    assert hashlib.sha256(previous.encode()).hexdigest() == (
        "9dd396e87f09b77ba47d6c8d05e6aff758dce531415a3a02bce2c50e5d3af7b6"
    )
    custom = previous + "Keep answers short."
    with alembic_engine.begin() as conn:
        conn.execute(
            text("UPDATE persona SET system_prompt = :prompt WHERE id = 0"),
            {"prompt": previous if restored else custom},
        )
        other_id = conn.execute(
            text(
                "INSERT INTO persona (name, description, deleted, is_listed, "
                "is_public, builtin_persona, system_prompt) "
                "VALUES ('Other assistant', '', false, false, false, false, :prompt) "
                "RETURNING id"
            ),
            {"prompt": previous},
        ).scalar_one()

    upgrade_postgres(database=database, revision="head")

    with alembic_engine.connect() as conn:
        prompts = dict(
            conn.execute(
                text("SELECT id, system_prompt FROM persona WHERE id IN (0, :other)"),
                {"other": other_id},
            )
            .tuples()
            .all()
        )
    assert prompts == {0: None if restored else custom, other_id: previous}
