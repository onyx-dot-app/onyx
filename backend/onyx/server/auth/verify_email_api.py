"""Email verification for password accounts.

Replaces the FastAPI Users verify router, whose ``/verify`` accepts the emailed
token alone. See ``UserManager.verify`` for why the password is needed too.
"""

from fastapi import APIRouter, Body, Depends, Request
from fastapi_users import exceptions
from fastapi_users.router.common import ErrorCode
from pydantic import BaseModel, EmailStr

from onyx.auth.schemas import UserRead
from onyx.auth.users import UserManager, get_user_manager
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError

router = APIRouter()


class VerifyEmailRequest(BaseModel):
    token: str
    password: str


@router.post(
    "/request-verify-token",
    status_code=202,
    name="verify:request-token",
)
async def request_verify_token(
    request: Request,
    email: EmailStr = Body(..., embed=True),
    user_manager: UserManager = Depends(get_user_manager),
) -> None:
    try:
        user = await user_manager.get_by_email(email)
        await user_manager.request_verify(user, request)
    except (
        exceptions.UserNotExists,
        exceptions.UserInactive,
        exceptions.UserAlreadyVerified,
    ):
        # The same answer for every address, so it reveals no accounts.
        return


@router.post("/verify", name="verify:verify")
async def verify_email(
    request: Request,
    body: VerifyEmailRequest,
    user_manager: UserManager = Depends(get_user_manager),
) -> UserRead:
    try:
        user = await user_manager.verify(body.token, body.password, request)
    except (exceptions.InvalidVerifyToken, exceptions.UserNotExists):
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, ErrorCode.VERIFY_USER_BAD_TOKEN)
    except exceptions.UserAlreadyVerified:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, ErrorCode.VERIFY_USER_ALREADY_VERIFIED
        )
    return UserRead.model_validate(user)
