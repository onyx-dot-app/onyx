"""Speech-to-text and text-to-speech each read the model that holds their own
role."""

from collections.abc import Callable, Generator
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.db.enums import LLMProviderPurpose, ModelRole
from onyx.db.llm import (
    clear_role__no_commit,
    set_role_model__no_commit,
    upsert_llm_provider,
)
from onyx.db.models import User
from onyx.db.voice import (
    VoiceModelSelection,
    fetch_default_stt_provider,
    fetch_default_tts_provider,
)
from onyx.server.manage.llm.models import (
    LLMProviderUpsertRequest,
    ModelConfigurationUpsertRequest,
)
from tests.external_dependency_unit.conftest import MakeTestUser

_STT_MODEL = "whisper-1"
_TTS_MODEL = "tts-1"
_Fetch = Callable[[Session, User], VoiceModelSelection | None]


@pytest.fixture
def user(make_test_user: MakeTestUser) -> User:
    return make_test_user("voice-defaults")


@pytest.fixture
def provider_id(
    db_session: Session,
    user: User,  # noqa: ARG001
) -> Generator[int, None, None]:
    """A provider whose models hold both voice roles. Teardown rolls it back."""
    with patch.object(db_session, "commit", side_effect=db_session.flush):
        provider = upsert_llm_provider(
            LLMProviderUpsertRequest(
                name=f"voice-defaults-{uuid4().hex}",
                provider="openai",
                purpose=LLMProviderPurpose.VOICE,
                model_configurations=[
                    ModelConfigurationUpsertRequest(name=_STT_MODEL, is_enabled=True),
                    ModelConfigurationUpsertRequest(name=_TTS_MODEL, is_enabled=True),
                ],
            ),
            db_session,
        )
        set_role_model__no_commit(db_session, ModelRole.STT, provider.id, _STT_MODEL)
        set_role_model__no_commit(db_session, ModelRole.TTS, provider.id, _TTS_MODEL)
        yield provider.id
        db_session.rollback()


@pytest.mark.parametrize(
    "fetch, model_name",
    [
        (fetch_default_stt_provider, _STT_MODEL),
        (fetch_default_tts_provider, _TTS_MODEL),
    ],
)
def test_each_default_is_the_model_that_holds_its_role(
    db_session: Session, user: User, provider_id: int, fetch: _Fetch, model_name: str
) -> None:
    selection = fetch(db_session, user)

    assert selection is not None
    assert selection.model_name == model_name
    assert selection.provider.id == provider_id
    assert selection.provider_type == "openai"


@pytest.mark.parametrize(
    "empty_role, empty_fetch, held_fetch",
    [
        (ModelRole.STT, fetch_default_stt_provider, fetch_default_tts_provider),
        (ModelRole.TTS, fetch_default_tts_provider, fetch_default_stt_provider),
    ],
)
@pytest.mark.usefixtures("provider_id")
def test_an_empty_role_has_no_default(
    db_session: Session,
    user: User,
    empty_role: ModelRole,
    empty_fetch: _Fetch,
    held_fetch: _Fetch,
) -> None:
    clear_role__no_commit(db_session, empty_role)

    assert empty_fetch(db_session, user) is None
    assert held_fetch(db_session, user) is not None
