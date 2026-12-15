from sqlalchemy.orm import Session

from onyx.db.persona import get_default_assistant
from onyx.prompts.chat_prompts import DEFAULT_SYSTEM_PROMPT
from onyx.server.features.default_assistant.api import update_default_assistant
from onyx.server.features.default_assistant.models import DefaultAssistantUpdateRequest


def test_patch_stores_only_explicit_prompt_overrides(db_session: Session) -> None:
    persona = get_default_assistant(db_session)
    assert persona is not None
    original = persona.system_prompt
    try:
        for request, expected in [
            (
                DefaultAssistantUpdateRequest(system_prompt="Keep it short."),
                "Keep it short.",
            ),
            (DefaultAssistantUpdateRequest(), "Keep it short."),
            (DefaultAssistantUpdateRequest(system_prompt=DEFAULT_SYSTEM_PROMPT), None),
            (DefaultAssistantUpdateRequest(system_prompt=""), ""),
            (DefaultAssistantUpdateRequest(system_prompt=None), None),
        ]:
            config = update_default_assistant(request, db_session=db_session)
            assert config.default_system_prompt == DEFAULT_SYSTEM_PROMPT
            assert config.system_prompt == expected
            db_session.refresh(persona)
            assert persona.system_prompt == expected
    finally:
        persona.system_prompt = original
        db_session.commit()
