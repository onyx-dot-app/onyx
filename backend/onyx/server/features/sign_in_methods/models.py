from datetime import datetime
from enum import Enum

from pydantic import BaseModel

from onyx.db.enums import SignInMethodKind, SSOProviderType
from onyx.db.models import SSOProvider, UserSignInMethod


class SignInMethodRemoveBlock(str, Enum):
    # An emailed link and a JWT: the workspace setting gives them to every
    # user, so only that setting takes them away.
    WORKSPACE_SETTING = "WORKSPACE_SETTING"
    # The user has no other way to sign in.
    LAST_WAY_IN = "LAST_WAY_IN"


class SignInMethodSnapshot(BaseModel):
    id: int
    kind: SignInMethodKind
    # For an SSO method. A login from environment credentials has no provider
    # row: then only provider_name is set, to its oauth name.
    provider_id: int | None
    provider_type: SSOProviderType | None
    provider_name: str | None
    provider_display_name: str | None
    created_at: datetime
    last_used_at: datetime
    # An admin turned the method off for the workspace: the provider is not
    # enabled, or password login is off. The user cannot sign in with it until
    # an admin turns it on.
    turned_off: bool
    # Why the method cannot be removed now. None when it can.
    remove_blocked_by: SignInMethodRemoveBlock | None

    @classmethod
    def from_model(
        cls,
        method: UserSignInMethod,
        providers_by_id: dict[int, SSOProvider],
        *,
        keeps_a_way_in: bool,
        password_login_enabled: bool,
    ) -> "SignInMethodSnapshot":
        provider = (
            providers_by_id.get(method.sso_provider_id)
            if method.sso_provider_id is not None
            else None
        )
        if method.kind == SignInMethodKind.PASSWORD:
            turned_off = not password_login_enabled
        else:
            turned_off = provider is not None and not provider.enabled
        remove_blocked_by = None
        if not method.kind.is_held_by_the_user():
            remove_blocked_by = SignInMethodRemoveBlock.WORKSPACE_SETTING
        elif not keeps_a_way_in:
            remove_blocked_by = SignInMethodRemoveBlock.LAST_WAY_IN
        return cls(
            id=method.id,
            kind=method.kind,
            provider_id=method.sso_provider_id,
            provider_type=provider.provider_type if provider else None,
            provider_name=provider.name if provider else method.legacy_oauth_name,
            provider_display_name=provider.display_name if provider else None,
            created_at=method.created_at,
            last_used_at=method.last_used_at,
            turned_off=turned_off,
            remove_blocked_by=remove_blocked_by,
        )
