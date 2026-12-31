from uuid import UUID, uuid4

from sqlalchemy import update
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.chat import save_chat_artifact
from onyx.db.hosted_page import restore_page_version
from onyx.db.models import ChatArtifact, ChatSession, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactAtPath,
    KeptTitle,
    PublishedFile,
)
from tests.external_dependency_unit.db.test_hosted_page_shares import (
    _chat,
    _code,
    _page,
)
from tests.external_dependency_unit.db.test_hosted_page_shares import (
    hosted_pages_on as hosted_pages_on,  # noqa: PLC0414
)
from tests.external_dependency_unit.db.test_hosted_page_shares import (
    owner as owner,  # noqa: PLC0414
)
from tests.external_dependency_unit.db.test_hosted_page_shares import (
    stranger as stranger,  # noqa: PLC0414
)


def _publish(
    chat_id: UUID, title: str | None | KeptTitle, name: str = "report.html"
) -> PublishedFile:
    return save_chat_artifact(
        b"<h1>Report, again</h1>",
        name=name,
        mime_type="text/html",
        target=ArtifactAtPath(chat_session_id=chat_id, path=f"/w/{name}"),
        title=title,
        thumbnail=None,
        preview_pdf=None,
    )


def test_a_publish_without_a_title_keeps_the_title_of_a_hosted_page(
    db_session: Session, owner: User
) -> None:
    page = _page(db_session, owner)

    published = _publish(_chat(db_session, page).id, KeptTitle.OF_HOSTED_PAGE)

    assert (published.artifact_id, published.version, published.title) == (
        page,
        2,
        "Report",
    )


def test_a_publish_without_a_title_gives_no_title_to_a_file_that_is_no_page(
    db_session: Session, owner: User
) -> None:
    chat = ChatSession(id=uuid4(), user_id=owner.id, persona_id=DEFAULT_PERSONA_ID)
    db_session.add(chat)
    db_session.commit()

    first = _publish(chat.id, KeptTitle.OF_HOSTED_PAGE)
    assert (first.version, first.title) == (1, None)
    assert _publish(chat.id, "Draft").title == "Draft"
    third = _publish(chat.id, KeptTitle.OF_HOSTED_PAGE)
    assert (third.artifact_id, third.version, third.title) == (
        first.artifact_id,
        3,
        None,
    )


def test_a_restore_after_the_page_has_a_new_owner_saves_nothing(
    db_session: Session, owner: User, stranger: User
) -> None:
    page = _page(db_session, owner)
    _publish(_chat(db_session, page).id, "Report")
    db_session.execute(
        update(ChatArtifact).where(ChatArtifact.id == page).values(user_id=stranger.id)
    )
    db_session.commit()

    assert (
        _code(lambda: restore_page_version(page, owner.id, 1, expected_version=2))
        is OnyxErrorCode.INSUFFICIENT_PERMISSIONS
    )
    assert _publish(_chat(db_session, page).id, "Report").version == 3
