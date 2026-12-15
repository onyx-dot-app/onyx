"""The chat agent creates and changes the user's skills with the skill
authoring tools: `skill_files` and the file tools of its model's family
(`skill_apply_patch`, or `skill_edit` and `skill_write`). A saved skill shows
in the user's skill list and works in a later chat; only skills that the user
may edit change."""

import json
from collections.abc import Callable
from typing import Any
from uuid import uuid4

import pytest

from onyx.configs.chat_configs import CODE_MODE_ENABLED
from onyx.db.enums import SkillSharePermission
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.override_models import LLMOverride
from onyx.server.features.skill.models import SkillResponse, SkillUserShareRequest
from onyx.server.query_and_chat.streaming_models import StreamingType
from onyx.tools.tool_implementations.code_mode.shapes import (
    CLAUDE_CODE_MODE,
    OPENAI_CODE_MODE,
    CodeModeShape,
)
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.mock_llm import (
    MockLLMScript,
    tool_call_reply,
)
from tests.integration.common_utils.managers.skill import SkillManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.test_models import (
    DATestLLMProvider,
    DATestUser,
    StreamedResponse,
)
from tests.integration.mock_services.mock_llm_server.models import (
    RecordedRequest,
    Reply,
    RequestConditions,
    ToolCall,
)

_FILE_TOOLS = {
    ToolFamily.OPENAI: ["skill_apply_patch"],
    ToolFamily.CLAUDE: ["skill_edit", "skill_write"],
}
_READ_TOOL = {ToolFamily.OPENAI: "skills_read", ToolFamily.CLAUDE: "skill"}
_READ_ARGUMENT = {ToolFamily.OPENAI: "name", ToolFamily.CLAUDE: "skill"}
_SHAPES = {ToolFamily.OPENAI: OPENAI_CODE_MODE, ToolFamily.CLAUDE: CLAUDE_CODE_MODE}


def _skill_md(name: str, description: str, instructions: str) -> str:
    return f"---\nname: {name}\ndescription: {description}\n---\n\n{instructions}\n"


def _custom(user: DATestUser, name: str) -> SkillResponse | None:
    return next(
        (
            skill
            for skill in SkillManager.list_for_user(user).customs
            if skill.name == name
        ),
        None,
    )


def _send(
    session_id: Any,
    message: str,
    user: DATestUser,
    provider: DATestLLMProvider | None,
    *,
    refused: bool = False,
) -> StreamedResponse:
    """Send a message. With `refused`, a skill file tool call of the turn is
    refused, which the stream reports as the error of its file card (or of
    the code mode program that made the call). The turn itself has no error."""
    response = ChatSessionManager.send_message(
        session_id,
        message,
        user,
        llm_override=(
            LLMOverride(model_configuration_id=provider.model_configuration_ids[0])
            if provider is not None
            else None
        ),
    )
    assert response.error is None, f"Unexpected stream error: {response.error}"
    tool_errors = [
        packet["obj"]["error"]
        for packet in response.packets
        if packet["obj"].get("error")
    ]
    if refused:
        assert tool_errors, "the refused call reports an error"
    else:
        assert not tool_errors, f"Unexpected tool errors: {tool_errors}"
    return response


def _chain(
    shape: CodeModeShape, calls: list[ToolCall], *, first: RequestConditions
) -> list[Reply]:
    """One reply per call, each after the result of the call before it, so
    each call has its own result in code mode too."""
    return [
        tool_call_reply(
            call,
            conditions=first
            if index == 0
            else RequestConditions(has_results_for=[calls[index - 1].id]),
            shape=shape,
        )
        for index, call in enumerate(calls)
    ]


def _offered(request: RecordedRequest) -> str:
    """The tool names that a request offers, and in code mode the functions
    that its run tool's description lists."""
    return json.dumps(request.body.get("tools", []))


def _patch_ends(response: StreamedResponse) -> list[dict[str, Any]]:
    return [
        packet["obj"]
        for packet in response.packets
        if packet["obj"]["type"] == StreamingType.APPLY_PATCH_END.value
    ]


def _streamed_texts(response: StreamedResponse, tool_name: str) -> list[str]:
    """The result texts that the steps of a tool's calls show."""
    return [
        packet["obj"]["data"]
        for packet in response.packets
        if packet["obj"]["type"] == StreamingType.CUSTOM_TOOL_DELTA.value
        and packet["obj"]["tool_name"] == tool_name
        and isinstance(packet["obj"].get("data"), str)
    ]


def _create_calls(
    family: ToolFamily, name: str, skill_md: str, guide: str
) -> list[ToolCall]:
    """Calls of the family's file tools that create a skill with a guide."""
    if family is ToolFamily.OPENAI:
        lines = [
            "*** Begin Patch",
            f"*** Add File: {name}/SKILL.md",
            *(f"+{line}" for line in skill_md.rstrip("\n").split("\n")),
            f"*** Add File: {name}/references/guide.md",
            f"+{guide}",
            "*** End Patch",
        ]
        return [
            ToolCall(
                id="create",
                name="skill_apply_patch",
                arguments={"input": "\n".join(lines)},
            )
        ]
    return [
        ToolCall(
            id="create",
            name="skill_write",
            arguments={"file_path": f"{name}/SKILL.md", "content": skill_md},
        ),
        ToolCall(
            id="create-guide",
            name="skill_write",
            arguments={"file_path": f"{name}/references/guide.md", "content": guide},
        ),
    ]


def _edit_call(family: ToolFamily, path: str, old: str, new: str) -> ToolCall:
    if family is ToolFamily.OPENAI:
        patch = "\n".join(
            [
                "*** Begin Patch",
                f"*** Update File: {path}",
                "@@",
                f"-{old}",
                f"+{new}",
                "*** End Patch",
            ]
        )
        return ToolCall(id="edit", name="skill_apply_patch", arguments={"input": patch})
    return ToolCall(
        id="edit",
        name="skill_edit",
        arguments={"file_path": path, "old_string": old, "new_string": new},
    )


@pytest.mark.parametrize("family", [ToolFamily.OPENAI, ToolFamily.CLAUDE])
def test_each_family_creates_and_edits_a_skill_that_later_chats_use(
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    mock_llm_of_family: Callable[[ToolFamily], DATestLLMProvider | None],
    family: ToolFamily,
) -> None:
    """The first turn creates a skill with a guide; the second lists the
    skills the user can edit, reads SKILL.md and edits it, which adds a
    version. A new chat has the skill in its catalog and reads the edited
    instructions with the skill read tool."""
    provider = mock_llm_of_family(family)
    shape = _SHAPES[family]
    nonce = uuid4().hex
    name = f"authored-{uuid4().hex[:8]}"
    description = f"Write standup updates {uuid4().hex[:6]}."
    old_rule = f"Keep each update to three bullets {uuid4().hex[:6]}."
    new_rule = f"Keep each update to five bullets {uuid4().hex[:6]}."
    skill_md = _skill_md(name, description, old_rule)
    guide = f"An example standup {uuid4().hex}."
    create_calls = _create_calls(family, name, skill_md, guide)
    edit = _edit_call(family, f"{name}/SKILL.md", old_rule, new_rule)
    reads = [
        ToolCall(id="list", name="skill_files", arguments={"path": ""}),
        ToolCall(id="read", name="skill_files", arguments={"path": name}),
        ToolCall(
            id="read-md", name="skill_files", arguments={"path": f"{name}/SKILL.md"}
        ),
        edit,
    ]
    mock_llm.conversation(
        nonce,
        *_chain(shape, create_calls, first=RequestConditions()),
        Reply(
            text="Created the skill.",
            conditions=RequestConditions(has_results_for=[create_calls[-1].id]),
        ),
        *_chain(
            shape,
            reads,
            first=RequestConditions(prompt_contains=["Make it five bullets."]),
        ),
        Reply(
            text="Updated the skill.",
            conditions=RequestConditions(has_results_for=["edit"]),
        ),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    use_nonce = uuid4().hex
    read = ToolCall(
        id="use", name=_READ_TOOL[family], arguments={_READ_ARGUMENT[family]: name}
    )
    mock_llm.conversation(
        use_nonce,
        tool_call_reply(
            read,
            conditions=RequestConditions(prompt_contains=[f"- {name}: {description}"]),
            shape=shape,
        ),
        Reply(
            text="Here is your standup.",
            conditions=RequestConditions(has_results_for=["use"]),
        ),
        conditions=RequestConditions(prompt_contains=[use_nonce]),
    )
    session = ChatSessionManager.create(user_performing_action=admin_user)
    use_session = ChatSessionManager.create(user_performing_action=admin_user)
    skill: SkillResponse | None = None
    try:
        created = _send(
            session.id, f"Make me a standup skill. {nonce}", admin_user, provider
        )
        assert created.full_message == "Created the skill."
        skill = _custom(admin_user, name)
        assert skill is not None, "the new skill is in the user's skill list"
        edited = _send(
            session.id, f"Make it five bullets. {nonce}", admin_user, provider
        )
        assert edited.full_message == "Updated the skill."
        answered = _send(
            use_session.id, f"Write my standup. {use_nonce}", admin_user, provider
        )
        assert answered.full_message == "Here is your standup."
        preview = SkillManager.preview(skill.id, admin_user)
        versions = SkillManager.list_versions(skill.id, admin_user)
    finally:
        assert ChatSessionManager.delete(session, admin_user)
        assert ChatSessionManager.delete(use_session, admin_user)
        if skill is not None:
            SkillManager.delete_custom(skill, admin_user)

    # The skill shows in the user's list, on, with the edited instructions,
    # its guide, and a version for each save.
    assert skill.description == description
    assert skill.enabled
    assert new_rule in preview.instructions_markdown
    assert old_rule not in preview.instructions_markdown
    assert [file.path for file in preview.files] == ["references/guide.md"]
    assert len(versions) == 1 + len(create_calls)

    requests = mock_llm.requests_in(nonce)
    # Every request offers `skill_files` and the family's file tools, as
    # tools or as functions of the code mode program.
    for tool in ["skill_files", *_FILE_TOOLS[family]]:
        assert (f"async def {tool}(" if CODE_MODE_ENABLED else f'"{tool}"') in (
            _offered(requests[0])
        )
    last = requests[-1]
    created_result = last.tool_result("create") or ""
    assert f"Created skill {name}" in created_result
    assert f"/app/customize/skills/{skill.id}" in created_result
    assert f"- {name}/ (yours): {description}" in (last.tool_result("list") or "")
    files = last.tool_result("read") or ""
    assert f"- {name}/SKILL.md" in files
    assert f"- {name}/references/guide.md" in files
    assert old_rule in (last.tool_result("read-md") or "")
    edit_result = last.tool_result("edit") or ""
    assert f"Saved a new version of skill {name}" in edit_result
    used = mock_llm.requests_in(use_nonce)[1].tool_result("use") or ""
    assert new_rule in used

    # Each read step shows what the call listed or read.
    listed, files_listed, read_md = _streamed_texts(edited, "skill_files")
    assert f"- {name}/ (yours): {description}" in listed
    assert f"- {name}/references/guide.md" in files_listed
    assert old_rule in read_md
    [used_text] = _streamed_texts(answered, _READ_TOOL[family])
    assert new_rule in used_text

    # The chat shows each change as a file card that names the skill.
    [created_end, *_] = _patch_ends(created)
    assert created_end["error"] is None
    assert created_end["skills"] == [
        {"id": str(skill.id), "name": name, "created": True, "changed": True}
    ]
    assert f"{name}/SKILL.md" in {file["path"] for file in created_end["files"]}
    [edited_end] = _patch_ends(edited)
    assert edited_end["files"] == [
        {"path": f"{name}/SKILL.md", "change": "update", "move_path": None}
    ]
    assert edited_end["skills"] == [
        {"id": str(skill.id), "name": name, "created": False, "changed": True}
    ]


def test_only_skills_the_user_may_edit_change(
    admin_user: DATestUser, mock_llm: MockLLMScript
) -> None:
    """An editor of a shared skill lists and changes it; a viewer and a user
    it is not shared with cannot, and their changes save nothing."""
    instructions = f"Group the notes by area {uuid4().hex[:6]}."
    shared = SkillManager.create_from_editor(
        admin_user,
        name=f"shared-{uuid4().hex[:8]}",
        description="Write release notes.",
        instructions_markdown=instructions,
    )
    editor = UserManager.create(name=f"skill-editor-{uuid4().hex[:8]}")
    viewer = UserManager.create(name=f"skill-viewer-{uuid4().hex[:8]}")
    stranger = UserManager.create(name=f"skill-stranger-{uuid4().hex[:8]}")
    SkillManager.share(
        shared,
        admin_user,
        user_shares=[
            SkillUserShareRequest(
                user_id=editor.id, permission=SkillSharePermission.EDITOR
            ),
            SkillUserShareRequest(
                user_id=viewer.id, permission=SkillSharePermission.VIEWER
            ),
        ],
    )
    path = f"{shared.name}/SKILL.md"
    editor_rule = f"Group the notes by team {uuid4().hex[:6]}."
    nonces = {user.email: uuid4().hex for user in (editor, viewer, stranger)}
    for user in (editor, viewer, stranger):
        rule = editor_rule if user is editor else f"Changed by {user.email}."
        mock_llm.conversation(
            nonces[user.email],
            tool_call_reply(
                ToolCall(id="list", name="skill_files", arguments={"path": ""})
            ),
            tool_call_reply(
                _edit_call(ToolFamily.OPENAI, path, instructions, rule),
                conditions=RequestConditions(has_results_for=["list"]),
            ),
            Reply(text="Done.", conditions=RequestConditions(has_results_for=["edit"])),
            conditions=RequestConditions(prompt_contains=[nonces[user.email]]),
        )
    sessions = []
    try:
        for user in (editor, viewer, stranger):
            session = ChatSessionManager.create(user_performing_action=user)
            sessions.append((session, user))
            _send(
                session.id,
                f"Edit the skill. {nonces[user.email]}",
                user,
                None,
                refused=user is not editor,
            )
        preview = SkillManager.preview(shared.id, admin_user)
        versions = SkillManager.list_versions(shared.id, admin_user)
    finally:
        for session, user in sessions:
            assert ChatSessionManager.delete(session, user)
        SkillManager.delete_custom(shared, admin_user)

    def result(user: DATestUser, call_id: str) -> str:
        return mock_llm.requests_in(nonces[user.email])[-1].tool_result(call_id) or ""

    assert f"- {shared.name}/ (shared by {admin_user.email})" in result(editor, "list")
    assert f"Saved a new version of skill {shared.name}" in result(editor, "edit")
    for user in (viewer, stranger):
        assert "You cannot edit any skills yet." in result(user, "list")
        assert f"You cannot edit a skill in folder '{shared.name}/'" in result(
            user, "edit"
        )
    assert editor_rule in preview.instructions_markdown
    assert len(versions) == 2


def test_an_invalid_change_saves_nothing(
    admin_user: DATestUser, mock_llm: MockLLMScript
) -> None:
    """A bad folder name, a SKILL.md whose name is not its folder, a skill
    without SKILL.md, and a patch whose second file fails each save no
    skill, and the model reads why."""
    nonce = uuid4().hex
    good = f"good-{uuid4().hex[:8]}"
    other = f"other-{uuid4().hex[:8]}"
    missing = f"missing-{uuid4().hex[:8]}"
    calls = [
        ToolCall(
            id="bad-folder",
            name="skill_apply_patch",
            arguments={
                "input": "*** Begin Patch\n*** Add File: Bad_Name/SKILL.md\n"
                "+---\n+name: Bad_Name\n+description: Bad.\n+---\n*** End Patch"
            },
        ),
        ToolCall(
            id="wrong-name",
            name="skill_apply_patch",
            arguments={
                "input": f"*** Begin Patch\n*** Add File: {good}/SKILL.md\n"
                f"+---\n+name: {other}\n+description: Wrong.\n+---\n+Body.\n"
                "*** End Patch"
            },
        ),
        ToolCall(
            id="no-skill-md",
            name="skill_apply_patch",
            arguments={
                "input": f"*** Begin Patch\n*** Add File: {missing}/notes.md\n"
                "+Notes.\n*** End Patch"
            },
        ),
        ToolCall(
            id="half",
            name="skill_apply_patch",
            arguments={
                "input": f"*** Begin Patch\n*** Add File: {good}/SKILL.md\n"
                f"+---\n+name: {good}\n+description: Good.\n+---\n+Body.\n"
                f"*** Update File: {good}/missing.md\n@@\n-a\n+b\n*** End Patch"
            },
        ),
    ]
    mock_llm.conversation(
        nonce,
        *(
            tool_call_reply(
                call,
                conditions=RequestConditions(
                    has_results_for=[calls[index - 1].id] if index else []
                ),
            )
            for index, call in enumerate(calls)
        ),
        Reply(
            text="Could not save.",
            conditions=RequestConditions(has_results_for=[calls[-1].id]),
        ),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    session = ChatSessionManager.create(user_performing_action=admin_user)
    try:
        response = _send(
            session.id, f"Make skills. {nonce}", admin_user, None, refused=True
        )
        names = {skill.name for skill in SkillManager.list_for_user(admin_user).customs}
    finally:
        assert ChatSessionManager.delete(session, admin_user)

    assert response.full_message == "Could not save."
    assert not names & {"Bad_Name", good, other, missing}
    last = mock_llm.requests_in(nonce)[-1]
    assert "Bad_Name" in (last.tool_result("bad-folder") or "")
    assert f"must be the folder name '{good}'" in (last.tool_result("wrong-name") or "")
    assert f"needs {missing}/SKILL.md" in (last.tool_result("no-skill-md") or "")
    assert f"{good}/missing.md" in (last.tool_result("half") or "")
