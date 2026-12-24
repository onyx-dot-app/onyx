from datetime import datetime

from pydantic import BaseModel

from onyx.db.enums import SignInMethodKind
from onyx.db.models import SSOProvider, UserSignInMethod


class SignInMethodSnapshot(BaseModel):
    id: int
    kind: SignInMethodKind
    # For an SSO method. A login from environment credentials has no provider
    # row: then only provider_name is set, to its oauth name.
    provider_id: int | None
    provider_name: str | None
    provider_display_name: str | None
    created_at: datetime
    last_used_at: datetime
    # False for an emailed link and a JWT: the workspace setting gives them to
    # every user, so only that setting takes them away.
    removable: bool

    @classmethod
    def from_model(
        cls, method: UserSignInMethod, providers_by_id: dict[int, SSOProvider]
    ) -> "SignInMethodSnapshot":
        provider = (
            providers_by_id.get(method.sso_provider_id)
            if method.sso_provider_id is not None
            else None
        )
        return cls(
            id=method.id,
            kind=method.kind,
            provider_id=method.sso_provider_id,
            provider_name=provider.name if provider else method.legacy_oauth_name,
            provider_display_name=provider.display_name if provider else None,
            created_at=method.created_at,
            last_used_at=method.last_used_at,
            removable=method.kind.is_held_by_the_user(),
        )
