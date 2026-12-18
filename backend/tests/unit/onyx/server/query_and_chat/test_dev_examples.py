from itertools import product
from runpy import run_path
from typing import get_args

import pytest

from onyx.configs import app_configs
from onyx.db.seeding import chat_history_seeding
from onyx.db.seeding.chat_history_seeding import chat_examples
from onyx.server.query_and_chat.dev_examples import example_packets
from onyx.server.query_and_chat.streaming_models import (
    PacketObj,
    ToolApprovalOutcome,
    ToolApprovalResolved,
    ToolQuestionResolved,
)
from shared_configs import configs


def test_gallery_covers_saved_packets_and_decisions() -> None:
    examples = chat_examples()
    assert len({example.name for example in examples}) == len(examples)
    packets = [
        packet
        for example in examples
        for turn in example.turns()
        for packet in example_packets(turn, turn.answer)
    ]
    types = {packet.model_dump(mode="json")["obj"]["type"] for packet in packets}
    # The transport emits these events. Saved failures use ChatMessage.error.
    live = {"error", "user_message", "chat_heartbeat", "replay_end"}
    assert (
        types
        == {cls.model_fields["type"].default for cls in get_args(PacketObj)} - live
    )
    approvals = [p.obj for p in packets if isinstance(p.obj, ToolApprovalResolved)]
    assert {a.outcome for a in approvals} == set(get_args(ToolApprovalOutcome))
    assert {bool(a.auto_approved) for a in approvals if a.outcome == "approved"} == {
        False,
        True,
    }
    assert {
        (p.obj.outcome, p.obj.answered_via)
        for p in packets
        if isinstance(p.obj, ToolQuestionResolved)
    } == {
        ("answered", "card"),
        ("answered", "message"),
        ("declined", None),
        ("cancelled", None),
    }


def test_gallery_crosses_response_shapes_with_terminal_states() -> None:
    states = {
        (
            "compare"
            if t.compare
            else "retry"
            if t.alternative is not None
            else "single",
            "error" if t.error else t.stop or "complete",
            bool(t.answer),
        )
        for example in chat_examples()
        for t in example.turns()
    }
    assert (
        set(
            product(
                ("single", "retry", "compare"),
                ("error", "user_cancelled"),
                (False, True),
            )
        )
        <= states
    )
    assert (
        set(product(("single", "retry", "compare"), ("complete",), (True,))) <= states
    )


@pytest.mark.parametrize("variable", ["PGHOSTADDR", "PGSERVICE"])
def test_gallery_rejects_libpq_destination_overrides(
    monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    monkeypatch.setattr(app_configs, "DEV_MODE", True)
    monkeypatch.setattr(app_configs, "POSTGRES_HOST", "localhost")
    monkeypatch.setattr(configs, "MULTI_TENANT", False)
    monkeypatch.delenv("PGHOSTADDR", raising=False)
    monkeypatch.delenv("PGSERVICE", raising=False)
    assert run_path(chat_history_seeding.__file__)["LOCAL_SEEDING"]
    monkeypatch.setenv(variable, "192.0.2.1" if variable == "PGHOSTADDR" else "other")
    assert not run_path(chat_history_seeding.__file__)["LOCAL_SEEDING"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("POSTGRES_DB", "postgres?host=127.0.0.1&port=25432"),
        ("POSTGRES_DB", "postgres?service=other"),
        ("POSTGRES_PORT", "5432/postgres?port=25432"),
        ("POSTGRES_USER", "other@remote:5432/other"),
    ],
)
def test_gallery_rejects_url_destination_overrides(
    monkeypatch: pytest.MonkeyPatch, field: str, value: str
) -> None:
    monkeypatch.setattr(app_configs, "DEV_MODE", True)
    monkeypatch.setattr(app_configs, "POSTGRES_HOST", "localhost")
    monkeypatch.setattr(configs, "MULTI_TENANT", False)
    monkeypatch.delenv("PGHOSTADDR", raising=False)
    monkeypatch.delenv("PGSERVICE", raising=False)
    monkeypatch.setattr(app_configs, field, value)
    assert not run_path(chat_history_seeding.__file__)["LOCAL_SEEDING"]


def test_every_recorded_demo_action_has_a_reachable_result() -> None:
    from onyx.db.seeding.models import DemoAction, DemoTransition, SeedPreset, SeedScope
    from onyx.db.seeding.simulation import examples, simulate

    seen: set[str] = set()
    actions: set[str] = set()
    for preset in get_args(SeedPreset):
        rows = [
            item for scope in get_args(SeedScope) for item in examples(scope, preset)
        ]
        assert len({r.id for r in rows}) == len(rows)
        if preset == "empty":
            assert not rows
        if preset == "restricted":
            assert all(not row.actions for row in rows)
        while rows:
            row = rows.pop()
            if row.state in seen:
                continue
            seen.add(row.state)
            for action in row.actions:
                actions.add(action)
                result = simulate([row], DemoTransition(id=row.id, action=action))
                assert result[0].state != row.state
                rows.extend(result)
    assert actions == set(get_args(DemoAction))
