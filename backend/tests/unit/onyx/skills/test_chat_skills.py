import datetime
from collections.abc import Callable, Iterator
from functools import partial
from unittest.mock import MagicMock, Mock, patch
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue

from onyx.agents.tools import ToolInvocation
from onyx.chat import execution
from onyx.chat.mention_models import (
    IntegrationMention,
    LibraryFileMention,
    RecordedIntegrationMention,
    RecordedSkillMention,
    SkillMention,
)
from onyx.chat.models import mention_messages
from onyx.configs.constants import ANONYMOUS_USER_UUID
from onyx.db.enums import IntegrationKind
from onyx.db.models import User
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolResult
from onyx.prompts.skill_prompts import SKILLS_OMITTED_LINE
from onyx.server.query_and_chat.models import SendMessageRequest
from onyx.skills.built_in import PLUGIN_MANAGEMENT_SKILL_ID
from onyx.skills.chat import (
    MAX_CATALOG_DESCRIPTION_CHARS,
    MAX_SKILL_PROMPT_BYTES,
    _RecordedUses,
    accept_picks,
    load_chat_skill_files,
    record_plugin_uses,
    refuse_library_picks,
    render_skills_catalog,
)
from onyx.skills.models import ChatSkill
from onyx.skills.naming import skill_folder
from onyx.tools.constants import SEARCH_PLUGINS_TOOL_NAME, SKILLS_READ_TOOL_NAME
from onyx.tools.models import ToolCallException, ToolContext
from onyx.tools.tool_implementations.skills.skill_tools import (
    SKILL_READ_SHAPES,
    SkillsListTool,
    SkillsReadTool,
    skills_catalog,
)

_SKILL_TOOLS = "onyx.tools.tool_implementations.skills.skill_tools"

_catalog = partial(
    render_skills_catalog, read_tool_name=SKILLS_READ_TOOL_NAME, called_name=str
)


def _skill(
    name: str, description: str = "Does a task.", short_description: str | None = None
) -> ChatSkill:
    return ChatSkill(
        name=name,
        folder=skill_folder(name),
        description=description,
        short_description=short_description,
        version_id=uuid4(),
    )


def _catalog_lines(catalog: str) -> list[str]:
    section = catalog.split("### Available skills\n", 1)[1]
    return section.split("\n### How to use skills", 1)[0].splitlines()


def test_catalog_lists_every_skill_within_budget() -> None:
    catalog = _catalog(
        [
            _skill("pdf-report", "Build a PDF\nreport."),
            _skill("triage", ""),
            _skill("notes", "Write long release notes.", short_description="Notes."),
        ],
        200_000,
    )

    assert catalog is not None
    assert _catalog_lines(catalog) == [
        "- pdf-report: Build a PDF report.",
        "- triage",
        "- notes: Notes.",
    ]


def test_catalog_is_empty_without_skills() -> None:
    assert _catalog([], 200_000) is None


def test_catalog_caps_one_description() -> None:
    catalog = _catalog([_skill("long", "x" * 5000)], 1_000_000)

    assert catalog is not None
    (line,) = _catalog_lines(catalog)
    assert line.endswith("...")
    assert len(line) == len("- long: ") + MAX_CATALOG_DESCRIPTION_CHARS


def _line_tokens(line: str) -> int:
    return -(-(len(line.encode()) + 1) // 4)


def test_catalog_gives_description_characters_to_each_skill_in_turn() -> None:
    skills = [_skill(f"skill-{index}", "y" * 400) for index in range(10)]
    skills.append(_skill("short", "Fits."))
    catalog = _catalog(skills, 20_000)

    assert catalog is not None
    lines = _catalog_lines(catalog)
    assert len(lines) == len(skills)
    assert sum(map(_line_tokens, lines)) <= 400
    assert lines[-1] == "- short: Fits."
    cut = [len(line.split(": ", 1)[1]) for line in lines[:-1]]
    assert max(cut) - min(cut) <= 4
    assert 0 < min(cut) < 400
    assert not any(line.endswith(".") for line in lines[:-1])


def test_catalog_budget_counts_utf8_bytes() -> None:
    skills = [_skill(f"skill-{index}", "é" * 300) for index in range(10)]

    catalog = _catalog(skills, 20_000)

    assert catalog is not None
    lines = _catalog_lines(catalog)
    assert sum(map(_line_tokens, lines)) <= 400
    assert all(
        line.endswith("é") and len(line) < len("- skill-0: ") + 300 for line in lines
    )


def test_catalog_cut_below_the_cap_keeps_no_part_of_its_ellipsis() -> None:
    catalog = _catalog([_skill("long", "x" * 5000)], 12_900)

    assert catalog is not None
    assert _catalog_lines(catalog) == ["- long: " + "x" * 1023]


def test_catalog_omits_skills_when_names_do_not_fit() -> None:
    skills = [_skill(f"skill-number-{index}") for index in range(100)]
    # 200 tokens; each name line costs 5.
    catalog = _catalog(skills, 10_000)

    assert catalog is not None
    lines = _catalog_lines(catalog)
    omitted = len(skills) - (len(lines) - 1)
    assert lines[-1] == SKILLS_OMITTED_LINE.format(count=omitted, skills="skills")
    assert sum(map(_line_tokens, lines)) <= 200
    assert lines[:-1] == [f"- {skill.name}" for skill in skills[: len(lines) - 1]]
    # The omitted line is charged: one more name would not fit with it.
    assert sum(map(_line_tokens, lines)) + 5 > 200


def test_catalog_lists_a_later_skill_that_fits_when_names_do_not() -> None:
    # 60 tokens: the second name does not fit after the first, the later
    # short names do.
    skills = [_skill("a" * 100), _skill("b" * 200), _skill("c"), _skill("d")]
    catalog = _catalog(skills, 3_000)

    assert catalog is not None
    assert _catalog_lines(catalog) == [
        f"- {'a' * 100}",
        "- c",
        "- d",
        SKILLS_OMITTED_LINE.format(count=1, skills="skill"),
    ]


def test_catalog_is_left_out_when_the_omitted_line_does_not_fit() -> None:
    assert _catalog([_skill("pdf-report")], 50) is None


def test_skills_list_shows_the_full_description_capped() -> None:
    skills = [
        _skill("notes", "Write release notes.", short_description="Notes."),
        _skill("long", "z" * 2000),
    ]

    with (
        patch(
            "onyx.tools.tool_implementations.skills.skill_tools.get_session_with_current_tenant"
        ),
        patch(
            "onyx.tools.tool_implementations.skills.skill_tools.list_chat_skills",
            return_value=skills,
        ),
    ):
        result = SkillsListTool(
            User(id=uuid4()),
            SKILL_READ_SHAPES[ToolFamily.OPENAI],
            with_sandbox=False,
        )._run(
            ToolInvocation(
                call_id="list",
                arguments={},
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
            ),
            ToolContext(),
        )

    notes, long = result.content.splitlines()
    assert notes == "- notes: Write release notes."
    assert long == "- long: " + "z" * (MAX_CATALOG_DESCRIPTION_CHARS - 3) + "..."


def test_skills_list_without_skills_says_the_user_has_none() -> None:
    with (
        patch(
            "onyx.tools.tool_implementations.skills.skill_tools.get_session_with_current_tenant"
        ),
        patch(
            "onyx.tools.tool_implementations.skills.skill_tools.list_chat_skills",
            return_value=[],
        ),
    ):
        result = SkillsListTool(
            User(id=uuid4()), SKILL_READ_SHAPES[ToolFamily.OPENAI], with_sandbox=False
        )._run(
            ToolInvocation(
                call_id="list",
                arguments={},
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
            ),
            ToolContext(),
        )
    assert result.content == "The user has no skills yet."


def test_the_catalog_lists_the_skills_that_the_turn_loaded() -> None:
    """The catalog reads no skills of its own: a chat without skills makes
    no query, and one with skills lists the turn's."""
    tool = SkillsListTool(
        User(id=uuid4()), SKILL_READ_SHAPES[ToolFamily.OPENAI], with_sandbox=False
    )
    with (
        patch(
            "onyx.tools.tool_implementations.skills.skill_tools.get_session_with_current_tenant",
            side_effect=AssertionError("The catalog read the database"),
        ),
        patch(
            "onyx.tools.tool_implementations.skills.skill_tools.list_chat_skills",
            side_effect=AssertionError("The catalog listed the skills again"),
        ),
    ):
        assert skills_catalog([tool], [], 200_000) is None
    with (
        patch(
            "onyx.tools.tool_implementations.skills.skill_tools.get_session_with_current_tenant"
        ),
        patch(
            "onyx.tools.tool_implementations.skills.skill_tools.list_chat_skills",
            side_effect=AssertionError("The catalog listed the skills again"),
        ),
        patch(
            "onyx.tools.tool_implementations.skills.skill_tools.unavailable_need_names",
            return_value=[],
        ),
    ):
        plugin_management = _skill("plugin-management").model_copy(
            update={"built_in_skill_id": PLUGIN_MANAGEMENT_SKILL_ID}
        )
        skills = [_skill("notes"), plugin_management]
        catalog = skills_catalog([tool], skills, 200_000)
        search_plugins = MagicMock()
        search_plugins.name = SEARCH_PLUGINS_TOOL_NAME
        family_catalog = skills_catalog([tool, search_plugins], skills, 200_000)
    # A built-in that requires a tool lists only for an agent with that tool.
    assert catalog is not None and family_catalog is not None
    assert [entry.name for entry in catalog.skills] == ["notes"]
    assert [entry.name for entry in family_catalog.skills] == [
        "notes",
        "plugin-management",
    ]


@pytest.mark.parametrize("anonymous", [False, True])
@pytest.mark.parametrize("code_mode", [True, False])
def test_every_signed_in_code_mode_chat_has_the_skill_tools(
    code_mode: bool, anonymous: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In code mode the skill tools are IMMEDIATE functions of every chat of
    a signed-in user, so a first skill does not change the run tool's
    description. An anonymous user never has skills."""
    user = User(id=UUID(ANONYMOUS_USER_UUID) if anonymous else uuid4())
    setup = MagicMock()
    setup.search_only = False
    setup.responses[0].llm.config.tool_family = ToolFamily.OPENAI
    setup.chat_skills = []
    setup.skill_authoring = False
    setup.sandbox_tools = False
    setup.search_past_chats = False
    setup.session_files = []
    setup.browser_target = None
    monkeypatch.setattr(execution, "CODE_MODE_ENABLED", code_mode)
    with (
        patch.object(execution, "construct_tools", return_value=[]),
        patch.object(execution, "SearchToolConfig"),
        patch.object(execution, "CustomToolConfig"),
        patch.object(execution, "FileReaderToolConfig"),
        patch.object(execution, "_plugin_hook_attacher", return_value=None),
    ):
        tools, _, _ = execution.construct_chat_tools(
            setup, user, 0, CancellationSignal(), False
        )

    shape = SKILL_READ_SHAPES[ToolFamily.OPENAI]
    offered = {tool.name for tool in tools}
    assert ({SkillsListTool.name, shape.name} & offered) == (
        {SkillsListTool.name, shape.name} if code_mode and not anonymous else set()
    )


@pytest.mark.parametrize(
    ("family", "connector_tools", "listed"),
    [
        (ToolFamily.OPENAI, True, True),
        (ToolFamily.CLAUDE, True, False),
        (ToolFamily.OPENAI, False, False),
    ],
)
def test_a_run_lists_plugin_management_only_with_the_plugin_search(
    family: ToolFamily, connector_tools: bool, listed: bool
) -> None:
    """The turn's skills hold plugin-management; a model run's catalog and
    skill tools give it only when the run has search_plugins, the OpenAI
    connector function."""
    plugin_management = _skill("plugin-management").model_copy(
        update={"built_in_skill_id": PLUGIN_MANAGEMENT_SKILL_ID}
    )
    skills = [_skill("notes"), plugin_management]
    setup = MagicMock()
    setup.search_only = False
    setup.responses[0].llm.config.tool_family = family
    setup.chat_skills = skills
    setup.connector_tools = connector_tools
    setup.skill_authoring = False
    setup.sandbox_tools = False
    setup.search_past_chats = False
    setup.session_files = []
    setup.browser_target = None
    skill_store = "onyx.tools.tool_implementations.skills.skill_tools"
    with (
        patch.object(execution, "construct_tools", return_value=[]),
        patch.object(execution, "SearchToolConfig"),
        patch.object(execution, "CustomToolConfig"),
        patch.object(execution, "FileReaderToolConfig"),
        patch.object(execution, "_plugin_hook_attacher", return_value=None),
        patch(f"{skill_store}.get_session_with_current_tenant"),
        patch(f"{skill_store}.list_chat_skills", return_value=skills),
        patch(f"{skill_store}.unavailable_need_names", return_value=[]),
    ):
        tools, _, _ = execution.construct_chat_tools(
            setup, User(id=uuid4()), 0, CancellationSignal(), False
        )
        [list_tool] = [tool for tool in tools if isinstance(tool, SkillsListTool)]
        listing = list_tool._run(
            ToolInvocation(
                call_id="list",
                arguments={},
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
            ),
            ToolContext(),
        ).content
        catalog = skills_catalog(tools, skills, 200_000)

    assert catalog is not None
    assert [entry.name for entry in catalog.skills] == [
        "notes",
        *(["plugin-management"] if listed else []),
    ]
    assert ("plugin-management" in str(listing)) == listed
    assert "notes" in str(listing)


def test_chat_skill_descriptions_are_one_line() -> None:
    skill = ChatSkill(
        name="notes",
        folder="notes",
        description="Write\n  release   notes.",
        short_description=" \n ",
        version_id=uuid4(),
    )

    # A blank short description is none, so the description is used.
    assert (skill.description, skill.short_description) == (
        "Write release notes.",
        None,
    )


def test_picked_skills_are_recorded_with_their_skill_messages_from_one_read() -> None:
    triage = _skill("triage")
    report = _skill("report")
    unreadable = _skill("unreadable")
    # The whole SKILL.md is cut; the byte limit falls inside a two-byte
    # character, which is left out.
    kept = "---\nname: report\n---\n" + "é" * (MAX_SKILL_PROMPT_BYTES // 2 - 11)
    assert len(kept.encode()) == MAX_SKILL_PROMPT_BYTES - 1
    read = Mock(
        return_value={
            (triage.version_id, ""): "Sort.",
            (report.version_id, ""): kept + "é" * 10,
        }
    )

    # One token per character keeps the test off the real tokenizer download.
    tokenizer = Mock()
    tokenizer.encode.side_effect = list
    with (
        patch("onyx.skills.chat.read_chat_skills_md", read),
        patch("onyx.skills.chat.get_tokenizer", return_value=tokenizer),
    ):
        accepted = accept_picks(
            [
                [
                    SkillMention(name="report"),
                    SkillMention(name="triage"),
                    SkillMention(name="report"),
                    SkillMention(name="unreadable"),
                    SkillMention(name="missing"),
                ],
                [SkillMention(name="triage")],
            ],
            [triage, report, unreadable],
            {},
            uuid4(),
            Mock(),
            tenant_id="public",
            with_sandbox=False,
        )

    read.assert_called_once()
    assert read.call_args.args[0] == {
        triage,
        report,
        unreadable,
    }
    # A repeat counts once; a skill the user cannot use or read is left out.
    assert [
        [
            (mention.name, mention.version_id)
            for mention in message.mentions
            if isinstance(mention, RecordedSkillMention)
        ]
        for message in accepted
    ] == [
        [("report", report.version_id), ("triage", triage.version_id)],
        [("triage", triage.version_id)],
    ]
    report_message, triage_message = accepted[0].skill_messages
    assert report_message.version_id == report.version_id
    assert report_message.content.startswith(
        f"<skill>\n<name>report</name>\n{kept}\n\n[SKILL.md continues"
    )
    assert (
        f'Read the rest of skill "report" from start_char={len(kept)}.'
        in report_message.content
    )
    assert triage_message.content == "<skill>\n<name>triage</name>\nSort.\n</skill>"
    assert [message.token_count for message in accepted[0].skill_messages] == [
        len(report_message.content),
        len(triage_message.content),
    ]


def test_two_picks_from_one_plugin_version_give_two_skill_messages() -> None:
    version_id = uuid4()
    review = ChatSkill(
        name="kit:review",
        folder="kit--review",
        description="Review.",
        version_id=version_id,
        path="skills/review",
    )
    lint = ChatSkill(
        name="kit:lint",
        folder="kit--lint",
        description="Lint.",
        version_id=version_id,
        path="skills/lint",
    )
    read = Mock(
        return_value={
            (version_id, "skills/review"): "Review it.",
            (version_id, "skills/lint"): "Lint it.",
        }
    )
    tokenizer = Mock()
    tokenizer.encode.side_effect = list
    with (
        patch("onyx.skills.chat.read_chat_skills_md", read),
        patch("onyx.skills.chat.get_tokenizer", return_value=tokenizer),
    ):
        [accepted] = accept_picks(
            [[SkillMention(name="kit:review"), SkillMention(name="kit:lint")]],
            [review, lint],
            {},
            uuid4(),
            Mock(),
            tenant_id="public",
            with_sandbox=False,
        )

    assert [
        (mention.name, mention.path)
        for mention in accepted.mentions
        if isinstance(mention, RecordedSkillMention)
    ] == [
        ("kit:review", "skills/review"),
        ("kit:lint", "skills/lint"),
    ]
    history = mention_messages("chat:1", accepted.mentions, accepted.skill_messages)
    assert [(message.id, message.text) for message in history] == [
        (
            f"chat:1:skill:{version_id}:skills/review",
            "<skill>\n<name>kit:review</name>\nReview it.\n</skill>",
        ),
        (
            f"chat:1:skill:{version_id}:skills/lint",
            "<skill>\n<name>kit:lint</name>\nLint it.\n</skill>",
        ),
    ]


def test_integration_picks_keep_their_order_and_name_their_tools() -> None:
    version_id = uuid4()
    review = ChatSkill(
        name="review",
        folder="review",
        description="Review.",
        version_id=version_id,
    )
    github = RecordedIntegrationMention(
        integration_id=7,
        name="Google Workspace",
        kind=IntegrationKind.MCP,
        server_names=["Gmail", "Drive"],
    )
    stripe = RecordedIntegrationMention(
        integration_id=8, name="Stripe", kind=IntegrationKind.API
    )
    tokenizer = Mock()
    tokenizer.encode.side_effect = list
    with (
        patch(
            "onyx.skills.chat.read_chat_skills_md",
            Mock(return_value={(version_id, ""): "Review it."}),
        ),
        patch("onyx.skills.chat.get_tokenizer", return_value=tokenizer),
    ):
        [accepted] = accept_picks(
            [
                [
                    IntegrationMention(integration_id=7),
                    SkillMention(name="review"),
                    IntegrationMention(integration_id=9),
                    IntegrationMention(integration_id=8),
                    # The same integration with a name: still one pick.
                    IntegrationMention(integration_id=7, name="GitHub"),
                ]
            ],
            [review],
            {7: github, 8: stripe},
            uuid4(),
            Mock(),
            tenant_id="public",
            with_sandbox=False,
        )

    assert [mention.type for mention in accepted.mentions] == [
        "integration",
        "skill",
        "integration",
    ]
    assert accepted.mentions[0] == github
    assert accepted.mentions[2] == stripe
    history = mention_messages("chat:1", accepted.mentions, accepted.skill_messages)
    assert [message.id for message in history] == [
        "chat:1:integration:7",
        f"chat:1:skill:{version_id}:",
        "chat:1:integration:8",
    ]
    assert "<name>Google Workspace</name>" in history[0].text
    assert (
        "Their names start with `mcp__Gmail__` or `mcp__Drive__`. In code mode, "
        "they are in the namespace `mcp__Google_Workspace`." in history[0].text
    )
    assert "Their names start with `mcp__Stripe__`.\n" in history[2].text


def test_send_request_accepts_a_recorded_mention_on_resend() -> None:
    request = SendMessageRequest.model_validate(
        {
            "message": "use @report",
            "mentions": [
                {"type": "skill", "name": "report", "version_id": str(uuid4())}
            ],
        }
    )

    assert request.mentions == [SkillMention(name="report")]


@pytest.mark.parametrize(
    ("family", "arguments", "called_name", "list_call"),
    [
        (ToolFamily.OPENAI, {"name": "nope"}, str, "skills_list"),
        (ToolFamily.CLAUDE, {"skill": "nope"}, str, "skills_list"),
        (
            ToolFamily.CLAUDE,
            {"skill": "nope"},
            lambda name: f"tools.{name}",
            "tools.skills_list",
        ),
    ],
)
def test_an_unknown_skill_names_the_list_tool_as_the_model_calls_it(
    family: ToolFamily,
    arguments: dict[str, JsonValue],
    called_name: Callable[[str], str],
    list_call: str,
) -> None:
    with (
        patch(
            "onyx.tools.tool_implementations.skills.skill_tools.get_session_with_current_tenant"
        ),
        patch(
            "onyx.tools.tool_implementations.skills.skill_tools.find_chat_skill",
            return_value=None,
        ),
        pytest.raises(ToolCallException) as error,
    ):
        SkillsReadTool(
            User(id=uuid4()), SKILL_READ_SHAPES[family], with_sandbox=False
        )._run(
            ToolInvocation(
                call_id="read",
                arguments=arguments,
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
            ),
            ToolContext(called_name=called_name),
        )
    assert error.value.llm_facing_message == (
        f"No skill is named 'nope'. Call {list_call} for the skills you can use."
    )


def test_an_accepted_pick_records_a_use_of_its_plugin_once() -> None:
    plugin_id = uuid4()
    user_id = uuid4()
    review = _skill("kit:review").model_copy(update={"plugin_id": plugin_id})
    lint = _skill("kit:lint").model_copy(update={"plugin_id": plugin_id})
    unread = _skill("other:unread").model_copy(update={"plugin_id": uuid4()})
    built_in = _skill("pptx")
    read = Mock(
        return_value={
            (skill.version_id, skill.path): "Instructions."
            for skill in (review, lint, built_in)
        }
    )
    tokenizer = Mock()
    tokenizer.encode.return_value = [1]
    with (
        patch("onyx.skills.chat.read_chat_skills_md", read),
        patch("onyx.skills.chat.get_tokenizer", return_value=tokenizer),
        patch("onyx.skills.chat.record_plugin_uses") as record,
    ):
        accept_picks(
            [
                [SkillMention(name="kit:review"), SkillMention(name="other:unread")],
                [SkillMention(name="kit:lint"), SkillMention(name="pptx")],
            ],
            [review, lint, unread, built_in],
            {},
            user_id,
            Mock(),
            tenant_id="public",
            with_sandbox=False,
        )

    # A pick that the message does not apply is no use, and a built-in has no
    # plugin row.
    record.assert_called_once_with("public", user_id, {plugin_id})


@pytest.fixture
def usage_writes() -> Iterator[Mock]:
    """A new record of the day's uses, and a usage thread that runs each
    write at once."""
    writer = Mock()
    writer.submit.side_effect = lambda write, *args: write(*args)
    with (
        patch("onyx.skills.chat._RECORDED_USES", _RecordedUses()),
        patch("onyx.skills.chat._USAGE_WRITER", writer),
    ):
        yield writer


def test_a_failed_usage_write_does_not_raise_and_is_tried_again(
    usage_writes: Mock,  # noqa: ARG001
) -> None:
    plugin_id = uuid4()
    user_id = uuid4()
    opened = Mock(side_effect=RuntimeError("The database is down."))
    with patch("onyx.skills.chat.get_session_with_tenant", opened):
        record_plugin_uses("tenant_a", user_id, [plugin_id])
        record_plugin_uses("tenant_a", user_id, [plugin_id])

    assert opened.call_count == 2
    opened.assert_called_with(tenant_id="tenant_a")


def test_a_second_use_on_the_same_day_writes_nothing(
    usage_writes: Mock,  # noqa: ARG001
) -> None:
    plugin_id = uuid4()
    user_id = uuid4()
    with (
        patch("onyx.skills.chat.get_session_with_tenant") as opened,
        patch("onyx.skills.chat.bound_plugin_usage_write") as bound,
        patch("onyx.skills.chat.record_plugin_uses__no_commit") as write,
        patch("onyx.skills.chat.prune_plugin_uses__no_commit") as prune,
    ):
        record_plugin_uses("tenant_a", user_id, [plugin_id])
        record_plugin_uses("tenant_a", user_id, [plugin_id])
        # The same user and plugin in another tenant is another use.
        record_plugin_uses("tenant_b", user_id, [plugin_id])
        other = uuid4()
        record_plugin_uses("tenant_a", user_id, [plugin_id, other])
        record_plugin_uses("tenant_a", user_id, [])

    assert [call.kwargs for call in opened.call_args_list] == [
        {"tenant_id": "tenant_a"},
        {"tenant_id": "tenant_b"},
        {"tenant_id": "tenant_a"},
    ]
    assert [call.args[0] for call in write.call_args_list] == [
        {plugin_id},
        {plugin_id},
        {other},
    ]
    # Old rows go once a day for each tenant.
    assert prune.call_count == 2
    assert bound.call_count == 3


def test_a_queued_use_is_not_queued_again_and_keeps_its_day() -> None:
    plugin_id = uuid4()
    user_id = uuid4()
    first = datetime.datetime(2026, 11, 1, 23, 59, tzinfo=datetime.timezone.utc)
    writer = Mock()
    with (
        patch("onyx.skills.chat._RECORDED_USES", _RecordedUses()),
        patch("onyx.skills.chat._USAGE_WRITER", writer),
        patch("onyx.skills.chat.get_session_with_tenant"),
        patch("onyx.skills.chat.bound_plugin_usage_write"),
        patch("onyx.skills.chat.prune_plugin_uses__no_commit"),
        patch("onyx.skills.chat.record_plugin_uses__no_commit") as write,
        patch("onyx.skills.chat.datetime.datetime") as clock,
    ):
        clock.now.return_value = first
        record_plugin_uses("tenant_a", user_id, [plugin_id])
        record_plugin_uses("tenant_a", user_id, [plugin_id])
        [queued] = writer.submit.call_args_list

        # The usage thread runs the write after midnight.
        clock.now.return_value = first + datetime.timedelta(minutes=2)
        queued.args[0](*queued.args[1:])
        record_plugin_uses("tenant_a", user_id, [plugin_id])

    assert write.call_args.kwargs == {"used_on": first.date()}
    # The write for the day before is no use of the new day.
    assert writer.submit.call_count == 2
    assert writer.submit.call_args.args[1] == first.date() + datetime.timedelta(days=1)


def test_uses_past_the_limit_of_queued_uses_are_dropped() -> None:
    user_id = uuid4()
    kept, dropped = uuid4(), uuid4()
    writer = Mock()
    with (
        patch("onyx.skills.chat._RECORDED_USES", _RecordedUses()),
        patch("onyx.skills.chat._USAGE_WRITER", writer),
        patch("onyx.skills.chat.MAX_PENDING_PLUGIN_USES", 1),
    ):
        record_plugin_uses("tenant_a", user_id, [kept])
        record_plugin_uses("tenant_a", user_id, [dropped])

    assert [call.args[4] for call in writer.submit.call_args_list] == [{kept}]


def test_a_read_skill_records_a_use_of_its_plugin() -> None:
    plugin_id = uuid4()
    user = User(id=uuid4())
    skill = _skill("kit:review").model_copy(update={"plugin_id": plugin_id})
    tool = SkillsReadTool(
        user, SKILL_READ_SHAPES[ToolFamily.OPENAI], with_sandbox=False
    )
    with (
        patch(f"{_SKILL_TOOLS}.get_session_with_current_tenant"),
        patch(f"{_SKILL_TOOLS}.find_chat_skill", return_value=skill),
        patch(
            f"{_SKILL_TOOLS}.read_chat_skills_md",
            return_value={(skill.version_id, skill.path): "Instructions."},
        ),
        patch("onyx.skills.chat.get_current_tenant_id", return_value="tenant_a"),
        patch("onyx.skills.chat.record_plugin_uses") as record,
    ):
        result = tool._run(
            ToolInvocation(
                call_id="read",
                arguments={"name": "kit:review"},
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
            ),
            ToolContext(),
        )

    assert isinstance(result, ToolResult)
    assert result.content == "Instructions."
    record.assert_called_once_with("tenant_a", user.id, [plugin_id])


def test_a_loaded_skill_records_a_use_of_its_plugin() -> None:
    plugin_id = uuid4()
    user = User(id=uuid4())
    skill = _skill("kit:review").model_copy(update={"plugin_id": plugin_id})
    files = Mock()
    with (
        patch("onyx.skills.chat.get_session_with_current_tenant"),
        patch("onyx.skills.chat.fetch_user_by_id", return_value=user),
        patch("onyx.skills.chat.find_chat_skill", return_value=skill),
        patch("onyx.skills.skill_files.build_chat_skill_files", return_value=files),
        patch("onyx.skills.chat.get_current_tenant_id", return_value="tenant_a"),
        patch("onyx.skills.chat.record_plugin_uses") as record,
    ):
        assert load_chat_skill_files(user.id, "kit:review") is files

    record.assert_called_once_with("tenant_a", user.id, [plugin_id])


def test_a_turn_without_library_tools_refuses_library_picks() -> None:
    """Its model could not read the file, and the user saw no reason."""
    refuse_library_picks([SkillMention(name="deck")])
    with pytest.raises(OnyxError, match="attached from the Library"):
        refuse_library_picks([LibraryFileMention(artifact_id=uuid4())])
