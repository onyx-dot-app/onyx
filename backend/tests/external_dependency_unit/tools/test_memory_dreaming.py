"""Dreaming against real memory files and chats, with a scripted model."""

import json
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

from onyx.db.chat_search import users_with_recent_chats
from onyx.db.enums import IncognitoRecordMode
from onyx.db.memory import (
    MAX_MEMORY_INDEX_CHARS,
    list_memory_files,
    list_memory_line_sources,
    write_memory_file,
)
from onyx.db.models import User
from onyx.db.user_preferences import upsert_user_preferences__no_commit
from onyx.llm.utils import check_number_of_tokens
from onyx.secondary_llm_flows.memory_dreaming import dream_user_memory
from onyx.tools.models import MemoryRequest
from onyx.tools.tool_implementations.memory.memory_tool import change_memory
from shared_configs.contextvars import get_current_user_id
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.tools.conftest import create_chat, memory_content

MEMORY = "- Prefers short answers\n- Going to Singapore in July 2026"


def _llm(commands: Sequence[Mapping[str, object]]) -> MagicMock:
    llm = MagicMock()
    llm.config.max_input_tokens = 200_000
    llm.invoke.return_value.text = json.dumps({"commands": commands})
    llm.invoke.return_value.usage = None
    return llm


def test_dream_adds_and_updates(user: User, db_session: Session) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    create_chat(
        db_session, user.id, "I'm vegetarian, so keep that in mind. Dinner ideas?"
    )
    llm = _llm(
        [
            {
                "command": "append",
                "path": "MEMORY.md",
                "content": "- Vegetarian",
            },
            {
                "command": "str_replace",
                "path": "MEMORY.md",
                "old_str": "- Going to Singapore in July 2026",
                "new_str": "- Went to Singapore in July 2026",
            },
            {
                "command": "str_replace",
                "path": "MEMORY.md",
                "old_str": "- Prefers short answers",
                "new_str": "",
            },
            {"command": "append", "path": "MEMORY.md", "content": "- a\n- b"},
            {
                "command": "str_replace",
                "path": "MEMORY.md",
                "old_str": "- Not in the file",
                "new_str": "- x",
            },
            {
                "command": "append",
                "path": "MEMORY.md",
                "content": "- Likes tea】【。assistant final",
            },
            {"command": "append", "path": "../escape.md", "content": "- x"},
        ]
    )
    result = dream_user_memory(user.id, llm)
    # An empty replacement removes an entry; an append may add several.
    assert len(result.applied) == 4
    assert len(result.skipped) == 3
    assert (
        memory_content(user.id, "MEMORY.md", db_session)
        == "- Went to Singapore in July 2026\n- Vegetarian\n- a\n- b"
    )
    assert [f.path for f in list_memory_files(user.id, db_session)] == ["MEMORY.md"]
    prompt = llm.invoke.call_args.args[0].messages[1].content
    assert "I'm vegetarian" in prompt and "Going to Singapore" in prompt


def test_a_dream_removes_exact_duplicate_entries(
    user: User, db_session: Session
) -> None:
    write_memory_file(
        user.id,
        "MEMORY.md",
        "- Likes tea\n- Uses bun\n- Likes tea\n- Likes tea",
        None,
        db_session,
    )
    create_chat(db_session, user.id, "Thanks!")
    dream_user_memory(user.id, _llm([]))
    assert memory_content(user.id, "MEMORY.md", db_session) == "- Likes tea\n- Uses bun"


def test_a_dream_add_of_an_existing_entry_leaves_one_copy(
    user: User, db_session: Session
) -> None:
    """A repeated line would make later edits of it fail ("appears 2 times")."""
    write_memory_file(
        user.id, "MEMORY.md", "- Has started learning the cello", None, db_session
    )
    create_chat(db_session, user.id, "Cello lesson went great today!")
    dream_user_memory(
        user.id,
        _llm(
            [
                {
                    "command": "append",
                    "path": "MEMORY.md",
                    "content": "- Has started learning the cello",
                }
            ]
        ),
    )
    assert (
        memory_content(user.id, "MEMORY.md", db_session)
        == "- Has started learning the cello"
    )


def test_a_merge_fits_a_file_near_its_limit(user: User, db_session: Session) -> None:
    filler = "- " + "x" * (MAX_MEMORY_INDEX_CHARS - 52)
    first, second = ("- Uses bun", "- Prefers bun over npm")
    write_memory_file(
        user.id, "MEMORY.md", f"{filler}\n{first}\n{second}", None, db_session
    )
    create_chat(db_session, user.id, "Thanks!")
    merged = "- Uses bun, not npm, for every project here"
    assert len(f"{filler}\n{merged}\n{second}") > MAX_MEMORY_INDEX_CHARS
    result = dream_user_memory(
        user.id,
        _llm(
            [
                {
                    "command": "str_replace",
                    "path": "MEMORY.md",
                    "old_str": second,
                    "new_str": "",
                },
                {
                    "command": "str_replace",
                    "path": "MEMORY.md",
                    "old_str": first,
                    "new_str": merged,
                },
            ]
        ),
    )
    assert result.skipped == []
    assert memory_content(user.id, "MEMORY.md", db_session) == f"{filler}\n{merged}"


def test_dream_merges_duplicates_and_removes_stale_entries(
    user: User, db_session: Session
) -> None:
    write_memory_file(
        user.id,
        "MEMORY.md",
        "# Memory\n- Uses bun\n- Prefers bun over npm\n- Dev server on port 3001 today\n- Prefers short answers\n## Index\n- [[pets]]: pets",
        None,
        db_session,
    )
    create_chat(db_session, user.id, "Thanks!")
    result = dream_user_memory(
        user.id,
        _llm(
            [
                {
                    "command": "str_replace",
                    "path": "MEMORY.md",
                    "old_str": "- Prefers bun over npm",
                    "new_str": "",
                },
                {
                    "command": "str_replace",
                    "path": "MEMORY.md",
                    "old_str": "- Uses bun",
                    "new_str": "- Uses bun, not npm",
                },
                {
                    "command": "str_replace",
                    "path": "MEMORY.md",
                    "old_str": "- Dev server on port 3001 today",
                    "new_str": "",
                },
                {
                    "command": "str_replace",
                    "path": "MEMORY.md",
                    "old_str": "## Index",
                    "new_str": "",
                },
            ]
        ),
    )
    # A heading is not an entry, so its removal is skipped.
    assert len(result.applied) == 3
    assert len(result.skipped) == 1
    assert (
        memory_content(user.id, "MEMORY.md", db_session)
        == "# Memory\n- Uses bun, not npm\n- Prefers short answers\n## Index\n- [[pets]]: pets"
    )


def test_no_recent_chat_means_no_model_call(user: User, db_session: Session) -> None:
    create_chat(db_session, user.id, "Hello")
    llm = _llm([])
    later = datetime.now(timezone.utc) + timedelta(days=3)
    assert dream_user_memory(user.id, llm, now=later).applied == []
    llm.invoke.assert_not_called()


def test_invalid_plan_changes_nothing(user: User, db_session: Session) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    create_chat(db_session, user.id, "I moved to Berlin.")
    llm = _llm([])
    llm.invoke.return_value.text = "I could not decide."
    llm.invoke.return_value.usage = None
    result = dream_user_memory(user.id, llm)
    assert result.applied == [] and result.skipped == ["no valid plan"]
    assert memory_content(user.id, "MEMORY.md", db_session) == MEMORY


def test_who_dreams(make_test_user: MakeTestUser, db_session: Session) -> None:
    since = datetime.now(timezone.utc) - timedelta(minutes=5)
    chatted = make_test_user("dream_chatted")
    create_chat(db_session, chatted.id, "Hi")
    tool_off = make_test_user("dream_tool_off")
    upsert_user_preferences__no_commit(
        db_session, tool_off.id, enable_memory_tool=False
    )
    db_session.commit()
    create_chat(db_session, tool_off.id, "Hi")
    incognito = make_test_user("dream_incognito")
    create_chat(
        db_session, incognito.id, "Hi", incognito=IncognitoRecordMode.USAGE_ONLY
    )
    quiet = make_test_user("dream_quiet")

    dreamers = set(users_with_recent_chats(since, db_session))
    assert chatted.id in dreamers
    assert {tool_off.id, incognito.id, quiet.id}.isdisjoint(dreamers)
    later = datetime.now(timezone.utc) + timedelta(minutes=5)
    assert chatted.id not in users_with_recent_chats(later, db_session)


def test_dream_usage_counts_against_the_user(user: User, db_session: Session) -> None:
    create_chat(db_session, user.id, "I live in Berlin.")
    seen: list[str | None] = []
    llm = _llm([])

    def invoke(*_args: object, **_kwargs: object) -> MagicMock:
        seen.append(get_current_user_id())
        return llm.invoke.return_value

    llm.invoke.side_effect = invoke
    dream_user_memory(user.id, llm)
    assert seen == [str(user.id)]
    assert get_current_user_id() is None


def test_dream_reads_large_memory_within_its_cap(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    for i in range(5):
        write_memory_file(user.id, f"topics/t{i}.md", "- x " * 3_000, None, db_session)
    create_chat(db_session, user.id, "I live in Berlin.")
    llm = _llm([])
    dream_user_memory(user.id, llm)
    prompt = llm.invoke.call_args.args[0].messages[1].content
    assert "Going to Singapore" in prompt
    # Five files of 12,000 characters: three fit in the 40,000 the dream reads.
    assert prompt.count("## topics/t") == 3
    assert prompt.count("\n- topics/t") == 2
    assert "Other topic files (not shown" in prompt
    assert len(prompt) < 45_000


def test_a_dream_can_start_and_index_a_topic_file(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    create_chat(db_session, user.id, "My betta is named Rex.")
    dream_user_memory(
        user.id,
        _llm(
            [
                {
                    "command": "str_replace",
                    "path": "MEMORY.md",
                    "old_str": "- Prefers short answers",
                    "new_str": "",
                },
                {
                    "command": "append",
                    "path": "pets.md",
                    "content": "- Betta named Rex",
                },
                {
                    "command": "append",
                    "path": "MEMORY.md",
                    "content": "- [[pets]]: pets",
                },
            ]
        ),
    )
    assert memory_content(user.id, "pets.md", db_session) == "- Betta named Rex"
    assert (
        memory_content(user.id, "MEMORY.md", db_session)
        == "- Going to Singapore in July 2026\n- [[pets]]: pets"
    )


def test_a_dream_skips_a_file_a_chat_changed_after_the_dream_read_it(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    create_chat(db_session, user.id, "Hi")
    later = MEMORY + "\n- Has a cat"
    llm = _llm(
        [
            {
                "command": "str_replace",
                "path": "MEMORY.md",
                "old_str": "- Prefers short answers",
                "new_str": "",
            }
        ]
    )
    original_invoke = llm.invoke.return_value

    def chat_writes_while_the_dream_thinks(
        *_args: object, **_kwargs: object
    ) -> MagicMock:
        write_memory_file(user.id, "MEMORY.md", later, None, db_session)
        return original_invoke

    llm.invoke.side_effect = chat_writes_while_the_dream_thinks
    result = dream_user_memory(user.id, llm)
    assert result.applied == []
    assert result.skipped == [
        "str_replace MEMORY.md: the file changed after the dream read it"
    ]
    assert memory_content(user.id, "MEMORY.md", db_session) == later


def test_a_small_model_gets_the_newest_chats_that_fit(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    for i in range(40):
        create_chat(db_session, user.id, f"Chat {i}: " + "words " * 300)
    llm = _llm([])
    llm.config.max_input_tokens = 12_000
    dream_user_memory(user.id, llm)
    system, prompt = (m.content for m in llm.invoke.call_args.args[0].messages)
    assert check_number_of_tokens(system + prompt) < 12_000 - 4_000
    assert "Chat 0:" not in prompt
    assert "Chat 39:" in prompt and "Going to Singapore" in prompt


def test_a_merge_keeps_every_entrys_chats_and_marks_the_dream(
    user: User, db_session: Session
) -> None:
    bun = create_chat(db_session, user.id, "I use bun.", title="Tools")
    tea = create_chat(db_session, user.id, "I like tea.", title="Drinks")
    for chat, line in (
        (bun, "- Uses bun"),
        (tea, "- Likes tea"),
        (bun, "- Prefers bun over npm"),
    ):
        change_memory(
            MemoryRequest(command="append", path="MEMORY.md", content=line),
            user.id,
            chat,
            can_read=True,
            may_remove=True,
        )
    create_chat(db_session, user.id, "Thanks!")
    # One command merges entries that are not next to each other.
    result = dream_user_memory(
        user.id,
        _llm(
            [
                {
                    "command": "str_replace",
                    "path": "MEMORY.md",
                    "old_str": "- Uses bun\n- Prefers bun over npm",
                    "new_str": "- Uses bun, not npm",
                }
            ]
        ),
    )
    assert len(result.applied) == 1
    assert (
        memory_content(user.id, "MEMORY.md", db_session)
        == "- Uses bun, not npm\n- Likes tea"
    )
    db_session.expire_all()
    entries = {
        e.line: e for e in list_memory_line_sources(user.id, db_session)["MEMORY.md"]
    }
    merged = entries["- Uses bun, not npm"]
    assert [c.title for c in merged.chats] == ["Tools"]
    assert merged.dream


def test_a_line_a_dream_adds_links_to_the_chats_it_names(
    user: User, db_session: Session
) -> None:
    create_chat(db_session, user.id, "Any good pizza places?", title="Pizza")
    create_chat(db_session, user.id, "My sister Priya is vegetarian.", title="Family")
    llm = _llm(
        [
            {
                "command": "append",
                "path": "MEMORY.md",
                "content": "- Has a sister named Priya who is vegetarian",
                "chats": [2, 9],
            }
        ]
    )
    dream_user_memory(user.id, llm)
    prompt = llm.invoke.call_args.args[0].messages[1].content
    assert '## Chat 2: "Family"' in prompt
    db_session.expire_all()
    [entry] = list_memory_line_sources(user.id, db_session)["MEMORY.md"]
    # The chat it names, not the other chat it read; an unknown number is
    # ignored.
    assert [c.title for c in entry.chats] == ["Family"]
    assert entry.dream


def test_a_merge_that_fails_changes_nothing(user: User, db_session: Session) -> None:
    text = "- Uses bun\n- Likes tea\n- Prefers bun over npm"
    write_memory_file(user.id, "MEMORY.md", text, None, db_session)
    create_chat(db_session, user.id, "Hi")
    result = dream_user_memory(
        user.id,
        _llm(
            [
                {
                    "command": "str_replace",
                    "path": "MEMORY.md",
                    "old_str": "- Uses bun\n- Prefers bun over npm",
                    # Over the index's size limit.
                    "new_str": "- " + "x" * MAX_MEMORY_INDEX_CHARS,
                }
            ]
        ),
    )
    assert result.skipped
    assert memory_content(user.id, "MEMORY.md", db_session) == text


@pytest.mark.parametrize(
    "text, expected",
    [
        ("- Uses bun\n- Uses bun for tests", "- Uses bun daily\n- Uses bun for tests"),
        # Last in the file, after the longer entry.
        (
            "## Tools\n- Uses bun for tests\n- Uses bun",
            "## Tools\n- Uses bun for tests\n- Uses bun daily",
        ),
    ],
)
def test_an_entry_that_is_part_of_a_longer_one_updates(
    user: User, db_session: Session, text: str, expected: str
) -> None:
    write_memory_file(user.id, "MEMORY.md", text, None, db_session)
    create_chat(db_session, user.id, "Hi")
    result = dream_user_memory(
        user.id,
        _llm(
            [
                {
                    "command": "str_replace",
                    "path": "MEMORY.md",
                    "old_str": "- Uses bun",
                    "new_str": "- Uses bun daily",
                }
            ]
        ),
    )
    assert len(result.applied) == 1
    assert memory_content(user.id, "MEMORY.md", db_session) == expected


def test_a_dream_reads_when_each_entry_was_saved(
    user: User, db_session: Session
) -> None:
    chat = create_chat(db_session, user.id, "I use bun.")
    change_memory(
        MemoryRequest(command="append", path="MEMORY.md", content="- Uses bun"),
        user.id,
        chat,
        can_read=True,
        may_remove=True,
    )
    today = f"{datetime.now(timezone.utc):%Y-%m-%d}"
    # The model copies the date note from its input; the stored line has none.
    llm = _llm(
        [
            {
                "command": "str_replace",
                "path": "MEMORY.md",
                "old_str": f"- Uses bun ⟨added {today}⟩",
                "new_str": f"- Uses bun, not npm ⟨added {today}⟩",
            }
        ]
    )
    result = dream_user_memory(user.id, llm)
    prompt = llm.invoke.call_args.args[0].messages[1].content
    assert f"- Uses bun ⟨added {today}⟩" in prompt
    assert len(result.applied) == 1
    assert memory_content(user.id, "MEMORY.md", db_session) == "- Uses bun, not npm"


def test_a_dream_adds_at_most_three_entries_to_the_index(
    user: User, db_session: Session
) -> None:
    create_chat(db_session, user.id, "Lots of news today.")
    adds = [
        {"command": "append", "path": "MEMORY.md", "content": "- Fact 0\n- Fact 1"},
        {"command": "append", "path": "MEMORY.md", "content": "- Fact 2"},
        # Over the limit by entries, though it is the third command.
        {"command": "append", "path": "MEMORY.md", "content": "- Fact 3"},
    ]
    topic = {"command": "append", "path": "pets.md", "content": "- Has a cat"}
    result = dream_user_memory(user.id, _llm([*adds, topic]))
    assert len(result.applied) == 3
    assert (
        memory_content(user.id, "MEMORY.md", db_session)
        == "- Fact 0\n- Fact 1\n- Fact 2"
    )
    assert memory_content(user.id, "pets.md", db_session) == "- Has a cat"


def test_a_replacement_that_grows_the_index_counts_toward_its_limit(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "MEMORY.md", "- Old fact", None, db_session)
    create_chat(db_session, user.id, "Lots of news today.")
    result = dream_user_memory(
        user.id,
        _llm(
            [
                {
                    "command": "str_replace",
                    "path": "MEMORY.md",
                    "old_str": "- Old fact",
                    "new_str": "- New 1\n- New 2\n- New 3\n- New 4\n- New 5",
                }
            ]
        ),
    )
    assert result.applied == []
    assert memory_content(user.id, "MEMORY.md", db_session) == "- Old fact"


def test_the_same_entry_under_two_headings_is_kept(
    user: User, db_session: Session
) -> None:
    text = "## Project A\n- Uses Python\n- Uses Python\n## Project B\n- Uses Python"
    write_memory_file(user.id, "MEMORY.md", text, None, db_session)
    create_chat(db_session, user.id, "Hi")
    dream_user_memory(user.id, _llm([]))
    assert (
        memory_content(user.id, "MEMORY.md", db_session)
        == "## Project A\n- Uses Python\n## Project B\n- Uses Python"
    )


def test_a_model_with_no_room_for_the_chats_is_not_called(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    create_chat(db_session, user.id, "I'm vegetarian.")
    llm = _llm(
        [
            {
                "command": "str_replace",
                "path": "MEMORY.md",
                "old_str": "- Prefers short answers",
                "new_str": "",
            }
        ]
    )
    llm.config.max_input_tokens = 4_500
    result = dream_user_memory(user.id, llm)
    llm.invoke.assert_not_called()
    assert result.skipped
    assert memory_content(user.id, "MEMORY.md", db_session) == MEMORY


def test_the_same_entry_in_two_labelled_lists_is_kept(
    user: User, db_session: Session
) -> None:
    text = "## Projects\nProject A:\n- Uses Python\nProject B:\n- Uses Python\n"
    write_memory_file(user.id, "MEMORY.md", text, None, db_session)
    create_chat(db_session, user.id, "Hi")
    dream_user_memory(user.id, _llm([]))
    assert memory_content(user.id, "MEMORY.md", db_session) == text


def test_a_change_to_an_entry_in_two_lists_is_skipped(
    user: User, db_session: Session
) -> None:
    text = "## Projects\nProject A:\n- Uses Python\nProject B:\n- Uses Python\n"
    write_memory_file(user.id, "MEMORY.md", text, None, db_session)
    create_chat(db_session, user.id, "Project B moved to Rust.")
    result = dream_user_memory(
        user.id,
        _llm(
            [
                {
                    "command": "str_replace",
                    "path": "MEMORY.md",
                    "old_str": "- Uses Python",
                    "new_str": "- Uses Rust",
                }
            ]
        ),
    )
    assert result.applied == []
    assert "more than once" in result.skipped[0]
    assert memory_content(user.id, "MEMORY.md", db_session) == text
