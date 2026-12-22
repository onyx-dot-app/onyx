"""The reminder that lists the agents Onyx can call goes into each request of
an Onyx turn, so it stays inside a fixed token budget, whatever the number of
agents or the length of their names."""

from types import SimpleNamespace
from typing import Any, cast

from onyx.agents.compaction import count_tokens
from onyx.chat.delegation import (
    DELEGATED_AGENTS_TOKEN_BUDGET,
    MAX_DELEGATED_NAME_CHARS,
    _definition,
    delegated_agents_reminder,
)
from onyx.db.models import Persona


def _persona(persona_id: int, name: str, description: str) -> Persona:
    return cast(
        Persona,
        cast(Any, SimpleNamespace(id=persona_id, name=name, description=description)),
    )


def test_a_long_agent_name_is_capped() -> None:
    definition = _definition(_persona(1, "N" * 50_000, "Finds invoices."))

    assert len(definition.description) < MAX_DELEGATED_NAME_CHARS + 400
    assert "N" * MAX_DELEGATED_NAME_CHARS not in definition.description


def test_many_agents_fit_the_budget_and_the_reminder_counts_the_rest() -> None:
    definitions = [
        _definition(_persona(index, f"Agent {index}", "D" * 300))
        for index in range(1, 501)
    ]

    reminder = delegated_agents_reminder(definitions)

    assert reminder is not None
    assert count_tokens(reminder) <= DELEGATED_AGENTS_TOKEN_BUDGET
    assert "agent:1:" in reminder
    listed = reminder.count("\n- agent:")
    assert 0 < listed < 500
    assert f"- {500 - listed} more agents are not listed" in reminder


def test_a_short_list_names_every_agent_and_no_omission() -> None:
    definitions = [
        _definition(_persona(index, f"Agent {index}", "Finds invoices."))
        for index in range(1, 4)
    ]

    reminder = delegated_agents_reminder(definitions)

    assert reminder is not None
    assert all(f"agent:{index}:" in reminder for index in range(1, 4))
    assert "not listed" not in reminder
