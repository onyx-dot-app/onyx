from enum import Enum

from pydantic import BaseModel


class GroupRole(str, Enum):
    OWNER = "OWNER"
    MANAGER = "MANAGER"


class GroupMembers(BaseModel):
    user_emails: frozenset[str]
    has_all_account_users: bool
