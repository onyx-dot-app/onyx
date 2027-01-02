"""A turn without a sandbox tells the model who can fix it: an admin when the
workspace cannot use sandboxes, else the user, in a regular chat."""

import pytest
from sqlalchemy.orm import Session

from onyx.chat import process_message
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.chat import create_chat_session
from onyx.db.enums import IncognitoRecordMode
from onyx.llm.model_response import Delta
from onyx.prompts.sandbox_tools import (
    FILES_NEED_ADMIN_SECTION,
    FILES_NEED_REGULAR_CHAT_SECTION,
)
from tests.external_dependency_unit.code_mode_helpers import ChatLLM, send
from tests.external_dependency_unit.conftest import MakeTestUser


@pytest.mark.parametrize(
    ("available", "incognito", "section"),
    [
        (False, False, FILES_NEED_ADMIN_SECTION),
        (False, True, FILES_NEED_ADMIN_SECTION),
        (True, True, FILES_NEED_REGULAR_CHAT_SECTION),
    ],
    ids=["regular-chat-no-sandboxes", "incognito-no-sandboxes", "incognito"],
)
def test_the_prompt_names_who_can_fix_a_missing_sandbox(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    make_test_user: MakeTestUser,
    available: bool,
    incognito: bool,
    section: str,
) -> None:
    monkeypatch.setattr(process_message, "sandbox_tools_available", lambda: available)
    user = make_test_user("files_section")
    chat_session_id = create_chat_session(
        db_session,
        "files section",
        user.id,
        persona_id=DEFAULT_PERSONA_ID,
        incognito_record_mode=IncognitoRecordMode.USAGE_ONLY if incognito else None,
    ).id
    llm = ChatLLM([Delta(content="Ready.")])

    send(chat_session_id, user, llm, "Put this into a PDF.")

    [request] = llm.requests
    system = str(request["prompt"][0].content)
    assert section in system
    assert system.count("# Files") == 1
