from pydantic import BaseModel


class ToldSignups(BaseModel):
    """One run of the next-day emails to refused sign-ups."""

    sent: int = 0
    failed: int = 0
    last_error: str | None = None
