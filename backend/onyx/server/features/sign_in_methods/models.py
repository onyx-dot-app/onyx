from datetime import datetime

from pydantic import BaseModel

from onyx.db.enums import SignInMethodKind
from onyx.db.models import UserSignInMethod


class SignInMethodSnapshot(BaseModel):
    id: int
    kind: SignInMethodKind
    # The provider's name and display name, for an SSO method. The display
    # name is None when the provider is gone.
    provider_name: str | None
    provider_display_name: str | None
    created_at: datetime
    last_used_at: datetime
    # False for an emailed link and a JWT: the workspace setting gives them to
    # every user, so only that setting takes them away.
    removable: bool

    @classmethod
    def from_model(
        cls, method: UserSignInMethod, provider_display_names: dict[str, str]
    ) -> "SignInMethodSnapshot":
        return cls(
            id=method.id,
            kind=method.kind,
            provider_name=method.provider_name,
            provider_display_name=provider_display_names.get(method.provider_name)
            if method.provider_name is not None
            else None,
            created_at=method.created_at,
            last_used_at=method.last_used_at,
            removable=method.kind.is_held_by_the_user(),
        )
