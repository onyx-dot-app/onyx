from pydantic import BaseModel


class APIKeyArgs(BaseModel):
    name: str | None = None
    group_ids: list[int] = []
    # The agent and chat history settings. On an update, None keeps the
    # key's current value, so a client that does not know them (an older
    # Terraform provider) cannot remove a restriction.
    restrict_personas: bool | None = None
    allowed_persona_ids: list[int] | None = None
    can_read_chat_history: bool | None = None
