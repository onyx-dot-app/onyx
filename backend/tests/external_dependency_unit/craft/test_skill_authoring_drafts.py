"""Chat saves of skills (onyx/skills/authoring.py): one draft for each skill,
whichever folder names it, the save locks taken before any write, and no
stored bundle left behind by a failed save."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation
from onyx.db.engine.sql_engine import get_session_with_tenant
from onyx.db.enums import Permission
from onyx.db.file_record import get_filerecord_by_file_id_optional
from onyx.db.models import Plugin, PluginVersion, User, User__UserGroup
from onyx.db.users import delete_user_from_db__no_commit
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import get_default_file_store
from onyx.llm.model_capabilities import ToolFamily
from onyx.skills import authoring
from onyx.skills.authoring import (
    SkillAuthoringError,
    SkillDrafts,
    find_editable_skill,
    list_editable_skills,
    read_skill_text,
)
from onyx.skills.ingest import IngestedBundle, delete_bundle_blob
from onyx.tools.models import ToolCallException, ToolContext
from onyx.tools.tool_implementations.skills.authoring_tools import (
    SkillApplyPatchTool,
)
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.craft.db_helpers import (
    make_chat_custom_skill,
    make_user,
)
from tests.external_dependency_unit.permission_grants import (
    delete_grant_group,
    grant_through_group,
)


@pytest.fixture(scope="module")
def created_user_ids() -> Iterator[list[UUID]]:
    """Users the module made. They go after the last test, once the skill
    table restore has removed their skills."""
    ids: list[UUID] = []
    yield ids
    with get_session_with_tenant(
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
    ) as session:
        for user_id in ids:
            user = session.get(User, user_id)
            if user is not None:
                delete_user_from_db__no_commit(user, session)
        session.commit()


@pytest.fixture
def author(db_session: Session, created_user_ids: list[UUID]) -> User:
    user = make_user(db_session, standard_account=True)
    created_user_ids.append(user.id)
    return user


@pytest.fixture
def blob_ids(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """The bundle blobs that the test stores, in the order it stores them.
    They are deleted after the test."""
    ids: list[str] = []
    ingest = authoring.ingest_skill_bundle

    def recording_ingest(*args: Any, **kwargs: Any) -> IngestedBundle:
        ingested = ingest(*args, **kwargs)
        ids.append(ingested.bundle_file_id)
        return ingested

    monkeypatch.setattr(authoring, "ingest_skill_bundle", recording_ingest)
    yield ids
    file_store = get_default_file_store()
    for file_id in ids:
        delete_bundle_blob(file_store, file_id)


def _skill_md(name: str, body: str) -> str:
    return f"---\nname: {name}\ndescription: Skill {name}\n---\n\n{body}\n"


def _skill(
    db_session: Session,
    author: User,
    blob_ids: list[str],
    name: str | None = None,
    body: str = "First body.",
) -> Plugin:
    name = name or f"draft-{uuid4().hex[:8]}"
    _, plugin, bundle_file_id = make_chat_custom_skill(
        db_session, author, {"SKILL.md": _skill_md(name, body)}
    )
    blob_ids.append(bundle_file_id)
    return plugin


def _version_count(plugin: Plugin, db_session: Session) -> int:
    return db_session.scalars(
        select(func.count())
        .select_from(PluginVersion)
        .where(PluginVersion.plugin_id == plugin.id)
    ).one()


def _unlocked(skill_ids: set[UUID]) -> set[UUID]:
    """The skills whose plugin rows another transaction can lock now."""
    with get_session_with_tenant(
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
    ) as other:
        return set(
            other.scalars(
                select(Plugin.id)
                .where(Plugin.id.in_(skill_ids))
                .with_for_update(skip_locked=True)
            ).all()
        )


def test_a_name_folder_and_an_id_folder_change_one_skill_in_one_version(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    author: User,
    blob_ids: list[str],
) -> None:
    plugin = _skill(db_session, author, blob_ids)
    drafts = SkillDrafts(author, db_session)
    by_name = drafts.draft(plugin.name, create=False)
    by_id = drafts.draft(str(plugin.id), create=False)
    by_name.write_text("SKILL.md", _skill_md(plugin.name, "New body."))
    by_id.write_text("references/guide.md", "A guide.\n")

    [saved] = drafts.save()

    db_session.refresh(plugin)
    assert saved.version_id == plugin.current_version_id
    assert _version_count(plugin, db_session) == 2
    assert "New body." in read_skill_text(plugin, "SKILL.md", db_session)
    assert read_skill_text(plugin, "references/guide.md", db_session) == "A guide.\n"


def test_a_save_locks_every_changed_skill_before_it_writes_one(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    author: User,
    blob_ids: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    skills = [_skill(db_session, author, blob_ids) for _ in range(2)]
    drafts = SkillDrafts(author, db_session)
    # The folders come in the reverse of the id order.
    for plugin in sorted(skills, key=lambda plugin: plugin.id, reverse=True):
        drafts.draft(plugin.name, create=False).write_text("notes.md", "Notes.\n")
    unlocked_at_first_write: list[set[UUID]] = []
    replace = authoring.replace_skill_bundle

    def observing_replace(**kwargs: Any) -> PluginVersion | None:
        if not unlocked_at_first_write:
            unlocked_at_first_write.append(_unlocked({plugin.id for plugin in skills}))
        return replace(**kwargs)

    monkeypatch.setattr(authoring, "replace_skill_bundle", observing_replace)

    assert len(drafts.save()) == 2
    assert unlocked_at_first_write == [set()]


def test_a_failed_save_deletes_every_bundle_that_it_stored(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    author: User,
    blob_ids: list[str],
) -> None:
    unchanged = _skill(db_session, author, blob_ids)
    stale = _skill(db_session, author, blob_ids)
    drafts = SkillDrafts(author, db_session)
    unchanged_draft = drafts.draft(unchanged.name, create=False)
    unchanged_draft.write_text("SKILL.md", unchanged_draft.read_text("SKILL.md") or "")
    drafts.draft(stale.name, create=False).write_text("notes.md", "Mine.\n")
    # Another save changes the second skill after the drafts read it.
    with get_session_with_tenant(
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
    ) as other:
        other_author = other.get(User, author.id)
        assert other_author is not None
        other_drafts = SkillDrafts(other_author, other)
        other_drafts.draft(stale.name, create=False).write_text("notes.md", "Theirs.\n")
        other_drafts.save()
    stored_before = len(blob_ids)

    with pytest.raises(OnyxError) as raised:
        drafts.save()

    assert raised.value.error_code == OnyxErrorCode.PLUGIN_VERSION_STALE
    stored = blob_ids[stored_before:]
    assert len(stored) == 2
    for file_id in stored:
        assert get_filerecord_by_file_id_optional(file_id, db_session) is None
    db_session.refresh(unchanged)
    assert _version_count(unchanged, db_session) == 1


def test_an_id_folder_names_the_skill_with_that_id_before_a_skill_named_so(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    author: User,
    blob_ids: list[str],
) -> None:
    target = _skill(db_session, author, blob_ids)
    named_like_id = _skill(db_session, author, blob_ids, name=str(target.id))

    found = find_editable_skill(str(target.id), author, db_session)

    assert found is not None and found.id == target.id
    folders = {
        skill.id: skill.folder
        for skill in list_editable_skills(author, db_session).skills
    }
    assert folders == {target.id: target.name, named_like_id.id: str(named_like_id.id)}
    found = find_editable_skill(str(named_like_id.id), author, db_session)
    assert found is not None and found.id == named_like_id.id


def test_one_call_holds_one_skill_of_any_size_but_limits_several(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    author: User,
    blob_ids: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = (_skill(db_session, author, blob_ids) for _ in range(2))
    monkeypatch.setattr(authoring, "STAGED_BUNDLES_MAX_BYTES", 1)
    drafts = SkillDrafts(author, db_session)

    drafts.draft(first.name, create=False)

    with pytest.raises(SkillAuthoringError, match="too large to change in one call"):
        drafts.draft(second.name, create=False)


def test_a_patch_hunk_that_matches_two_places_changes_nothing(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    author: User,
    blob_ids: list[str],
) -> None:
    plugin = _skill(
        db_session,
        author,
        blob_ids,
        body="## Daily\n- Be brief.\n\n## Format\n- Be brief.",
    )
    tool = SkillApplyPatchTool(author.id, ToolFamily.OPENAI)

    def patch(hunk: str) -> None:
        tool._run(
            ToolInvocation(
                call_id="call",
                arguments={
                    "input": f"*** Begin Patch\n*** Update File: "
                    f"{plugin.name}/SKILL.md\n{hunk}\n*** End Patch"
                },
                cancellation=MagicMock(),
                update=MagicMock(),
            ),
            ToolContext(),
        )

    with pytest.raises(ToolCallException, match="more than one place"):
        patch("@@\n-- Be brief.\n+- Be short.")
    assert _version_count(plugin, db_session) == 1

    patch("@@ ## Format\n-- Be brief.\n+- Be short.")

    db_session.refresh(plugin)
    assert _version_count(plugin, db_session) == 2
    assert read_skill_text(plugin, "SKILL.md", db_session).endswith(
        "## Daily\n- Be brief.\n\n## Format\n- Be short.\n"
    )


def test_a_chat_save_of_a_new_skill_needs_create_plugins(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    enable_ee: None,  # noqa: ARG001 -- CE gives each user create:plugins
    author: User,
) -> None:
    # Only basic access: the author leaves the default groups for a group that
    # grants nothing else.
    db_session.execute(
        delete(User__UserGroup).where(User__UserGroup.user_id == author.id)
    )
    group = grant_through_group(db_session, author, [Permission.BASIC_ACCESS])
    db_session.commit()
    name = f"draft-{uuid4().hex[:8]}"
    added = "".join(f"+{line}\n" for line in _skill_md(name, "Body.").splitlines())
    patch = f"*** Begin Patch\n*** Add File: {name}/SKILL.md\n{added}*** End Patch"
    try:
        with pytest.raises(ToolCallException, match="permission to add plugins"):
            SkillApplyPatchTool(author.id, ToolFamily.OPENAI)._run(
                ToolInvocation(
                    call_id="call",
                    arguments={"input": patch},
                    cancellation=MagicMock(),
                    update=MagicMock(),
                ),
                ToolContext(),
            )
    finally:
        db_session.rollback()
        delete_grant_group(db_session, group.id)
        db_session.commit()
