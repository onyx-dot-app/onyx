"""The deep research built-in skill needs no sandbox: every signed-in chat
lists it while the admin setting is on, and a pick applies it."""

from collections.abc import Iterator
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from onyx.chat.mention_models import (
    AcceptedPicks,
    AgentMention,
    RecordedAgentMention,
    RecordedIntegrationMention,
    SkillMention,
)
from onyx.configs.constants import ANONYMOUS_USER_UUID
from onyx.db.enums import IntegrationKind
from onyx.db.models import Base, Skill, User
from onyx.db.skill import list_chat_skills
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.skill.response_helpers import skill_preview_response
from onyx.server.settings.models import Settings
from onyx.skills.built_in import (
    BUILT_IN_SKILLS,
    PLUGIN_MANAGEMENT_SKILL_ID,
    builtin_skill_files,
    skills_for_tools,
)
from onyx.skills.bundle import SKILL_MD_NAME
from onyx.skills.chat import (
    DEEP_RESEARCH_SKILL_NAME,
    MAX_SKILL_PROMPT_BYTES,
    accept_picks,
    picks_deep_research,
    require_skill_picks,
)
from onyx.skills.content import read_builtin_skill_instructions
from onyx.skills.metadata import parse_skill_document
from onyx.tools.constants import (
    INTERNAL_SEARCH_TOOL_NAME,
    OPEN_URL_TOOL_NAME,
    SEARCH_PLUGINS_TOOL_NAME,
    SKILLS_READ_TOOL_NAME,
    SPAWN_AGENT_TOOL_NAME,
    WEB_SEARCH_TOOL_NAME,
)
from onyx.tools.tool_implementations.connectors.connector_tools import (
    SEARCH_MCP_REGISTRY_TOOL_NAME,
)

_SKILL_ID = "deep-research"
_SKILL_NAME = "onyx:deep-research:run"
_SKILL_PATH = "skills/run"
_RESEARCHER = "onyx:deep-research:researcher"
_PICK = [SkillMention(name=_SKILL_NAME)]
_DEFINITION = BUILT_IN_SKILLS[_SKILL_ID]


@pytest.fixture
def db_session(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    """A database whose skill table has no rows, for a user with no custom
    skills: a built-in comes from the registry."""
    engine = create_engine("sqlite://")
    Base.metadata.tables[Skill.__tablename__].create(engine)
    # The other built-ins check their availability in tables this database
    # does not have.
    built_ins = {name: BUILT_IN_SKILLS[name] for name in ("pptx", _SKILL_ID)}
    monkeypatch.setattr("onyx.db.skill.BUILT_IN_SKILLS", built_ins)
    selection = Mock()
    selection.loaded.return_value = []
    monkeypatch.setattr("onyx.db.skill._user_skill_selection", lambda *_args: selection)
    with Session(engine) as session:
        yield session


@pytest.fixture
def load_settings(monkeypatch: pytest.MonkeyPatch) -> Mock:
    settings = Mock(return_value=Settings())
    monkeypatch.setattr("onyx.skills.built_in.load_settings", settings)
    return settings


def _accept_pick(db_session: Session, user: User) -> AcceptedPicks:
    # One token per character keeps the test off the real tokenizer download.
    tokenizer = Mock()
    tokenizer.encode.side_effect = list
    with pytest.MonkeyPatch.context() as patches:
        patches.setattr("onyx.skills.chat.get_tokenizer", lambda *_args: tokenizer)
        return accept_picks(
            [[SkillMention(name=_SKILL_NAME)]],
            list_chat_skills(db_session, user, with_sandbox=False),
            {},
            user.id,
            db_session,
            tenant_id="public",
            with_sandbox=False,
        )[0]


def test_skill_md_parses_and_fits_a_pick() -> None:
    content = (_DEFINITION.source_dir / _SKILL_PATH / SKILL_MD_NAME).read_bytes()
    document = parse_skill_document(content, directory_name="run")

    assert [(skill.path, skill.name) for skill in _DEFINITION.skills] == [
        (_SKILL_PATH, "run")
    ]
    assert document.metadata.description
    assert len(content) < MAX_SKILL_PROMPT_BYTES
    assert not _DEFINITION.needs_sandbox
    assert list(builtin_skill_files(_DEFINITION.source_dir)) == [
        "agents/researcher.md",
        f"{_SKILL_PATH}/{SKILL_MD_NAME}",
    ]


@pytest.mark.parametrize(
    ("with_sandbox", "names"),
    [(False, [_SKILL_NAME]), (True, [_SKILL_NAME, "onyx:pptx"])],
)
def test_a_chat_lists_it_with_and_without_the_sandbox(
    db_session: Session, load_settings: Mock, with_sandbox: bool, names: list[str]
) -> None:
    """The built-ins that need the sandbox come only with it."""
    load_settings.return_value = Settings()
    listed = list_chat_skills(db_session, User(id=uuid4()), with_sandbox=with_sandbox)

    assert [skill.name for skill in listed] == names


def test_an_anonymous_chat_does_not_list_it(
    db_session: Session, load_settings: Mock
) -> None:
    load_settings.return_value = Settings()
    anonymous = User(id=UUID(ANONYMOUS_USER_UUID))

    assert list_chat_skills(db_session, anonymous, with_sandbox=False) == []


@pytest.mark.parametrize("enabled", [True, None])
def test_a_pick_injects_it_whole(
    db_session: Session, load_settings: Mock, enabled: bool | None
) -> None:
    load_settings.return_value = Settings(deep_research_enabled=enabled)
    user = User(id=uuid4())

    (skill,) = list_chat_skills(db_session, user, with_sandbox=False)
    assert (skill.name, skill.built_in_skill_id) == (_SKILL_NAME, _SKILL_ID)

    picks = _accept_pick(db_session, user)
    assert [mention.name for mention in picks.mentions] == [_SKILL_NAME]
    (message,) = picks.skill_messages
    assert read_builtin_skill_instructions(_DEFINITION, _SKILL_PATH) in message.content
    assert "SKILL.md continues" not in message.content


def test_no_chat_lists_it_when_deep_research_is_turned_off(
    db_session: Session, load_settings: Mock
) -> None:
    load_settings.return_value = Settings(deep_research_enabled=False)
    user = User(id=uuid4())

    assert list_chat_skills(db_session, user, with_sandbox=False) == []
    assert _accept_pick(db_session, user) == AcceptedPicks()


def test_no_chat_lists_it_when_the_setting_cannot_be_read(
    db_session: Session, load_settings: Mock
) -> None:
    load_settings.side_effect = RuntimeError("store is down")

    assert list_chat_skills(db_session, User(id=uuid4()), with_sandbox=False) == []


@pytest.mark.usefixtures("load_settings")
def test_a_question_keeps_its_accepted_pick(db_session: Session) -> None:
    assert DEEP_RESEARCH_SKILL_NAME == _SKILL_NAME
    user = User(id=uuid4())

    require_skill_picks(_PICK, _accept_pick(db_session, user), db_session)


@pytest.mark.parametrize(
    ("enabled", "error_code"),
    [
        (False, OnyxErrorCode.FEATURE_DISABLED),
        (None, OnyxErrorCode.BAD_REQUEST),
    ],
)
def test_a_question_with_a_dropped_pick_is_refused(
    db_session: Session,
    load_settings: Mock,
    enabled: bool | None,
    error_code: OnyxErrorCode,
) -> None:
    load_settings.return_value = Settings(deep_research_enabled=enabled)

    with pytest.raises(OnyxError) as raised:
        require_skill_picks(_PICK, AcceptedPicks(), db_session)

    assert raised.value.error_code == error_code


def test_a_question_with_another_dropped_pick_is_refused(
    db_session: Session, load_settings: Mock
) -> None:
    """An accepted agent or integration of the same name does not stand in for it."""
    accepted = AcceptedPicks(
        mentions=[
            RecordedAgentMention(persona_id=7, name="review"),
            RecordedIntegrationMention(
                integration_id=7,
                name="review",
                kind=IntegrationKind.MCP,
            ),
        ]
    )
    with pytest.raises(OnyxError) as raised:
        require_skill_picks([SkillMention(name="review")], accepted, db_session)

    assert raised.value.error_code == OnyxErrorCode.BAD_REQUEST
    assert raised.value.detail == (
        "The skill /review is not available to you. Remove it, or ask an admin "
        "for access."
    )
    load_settings.assert_not_called()
    assert not picks_deep_research(
        [AgentMention(persona_id=7, name=DEEP_RESEARCH_SKILL_NAME)]
    )


def test_the_skills_page_previews_its_instructions(db_session: Session) -> None:
    preview = skill_preview_response(_DEFINITION, User(id=uuid4()), db_session)

    assert (preview.id, preview.name) == (_DEFINITION.id, _SKILL_ID)
    assert preview.description == _DEFINITION.skills[0].description
    assert preview.instructions_markdown == read_builtin_skill_instructions(
        _DEFINITION, _SKILL_PATH
    )


def test_built_in_ids_never_change() -> None:
    """Saved chats hold these ids."""
    assert _DEFINITION.id == UUID("c545ccfa-e307-5599-ba0b-29447577d25e")
    assert BUILT_IN_SKILLS["pptx"].id == UUID("3d741a49-8871-5aba-9b04-ba53866ad91d")
    ids = [definition.id for definition in BUILT_IN_SKILLS.values()]
    assert len(set(ids)) == len(ids)


def test_it_ships_a_researcher_that_only_searches_and_reads() -> None:
    (researcher,) = _DEFINITION.agents

    assert researcher.address == _RESEARCHER
    assert researcher.tools == {
        INTERNAL_SEARCH_TOOL_NAME,
        WEB_SEARCH_TOOL_NAME,
        OPEN_URL_TOOL_NAME,
    }
    assert researcher.max_turns == 9
    # It cannot start agents or load the skill that started it.
    assert not researcher.offers({SPAWN_AGENT_TOOL_NAME})
    assert not researcher.offers({SKILLS_READ_TOOL_NAME})
    # The skill names the type the root starts.
    assert f"`{_RESEARCHER}`" in read_builtin_skill_instructions(
        _DEFINITION, _SKILL_PATH
    )


@pytest.mark.usefixtures("load_settings")
@pytest.mark.parametrize(
    ("tool_names", "kept"),
    [
        ((), False),
        ((SEARCH_MCP_REGISTRY_TOOL_NAME,), False),
        ((SEARCH_MCP_REGISTRY_TOOL_NAME, SEARCH_PLUGINS_TOOL_NAME), True),
    ],
)
def test_one_listing_gives_each_agent_the_built_ins_its_tools_can_use(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    tool_names: tuple[str, ...],
    kept: bool,
) -> None:
    """A turn lists its skills once, with each built-in; an agent keeps a
    built-in that requires a tool only when it has that tool."""
    monkeypatch.setattr(
        "onyx.db.skill.BUILT_IN_SKILLS",
        {
            name: BUILT_IN_SKILLS[name]
            for name in (_SKILL_ID, PLUGIN_MANAGEMENT_SKILL_ID)
        },
    )

    skills = list_chat_skills(db_session, User(id=uuid4()), with_sandbox=False)

    assert {skill.built_in_skill_id for skill in skills} == {
        _SKILL_ID,
        PLUGIN_MANAGEMENT_SKILL_ID,
    }
    assert [skill.name for skill in skills] == sorted(skill.name for skill in skills)
    assert {
        skill.built_in_skill_id for skill in skills_for_tools(skills, tool_names)
    } == {_SKILL_ID, *([PLUGIN_MANAGEMENT_SKILL_ID] if kept else [])}
