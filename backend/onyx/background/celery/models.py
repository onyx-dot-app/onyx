from typing import Any

from pydantic import BaseModel


class QueuePeek(BaseModel):
    waiting_count: int
    # The oldest message of each priority list that has one.
    oldest_messages: list[dict[str, Any]]
    # The oldest messages, in the order that a worker reads them.
    messages: list[dict[str, Any]]
