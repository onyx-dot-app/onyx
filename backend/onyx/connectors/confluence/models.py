from pydantic import BaseModel


class ConfluenceUser(BaseModel):
    user_id: str
    username: str | None
    display_name: str
    email: str | None
    type: str
