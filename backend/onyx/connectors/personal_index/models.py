"""Request and result models of the personal index re-check."""

import threading
from collections.abc import Iterable
from concurrent.futures import Future
from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict


class AccessResult(str, Enum):
    GRANTED = "GRANTED"
    # The source says no, or the item is gone.
    REVOKED = "REVOKED"
    # Timeout, rate limit, server error, or not in the answer.
    UNKNOWN = "UNKNOWN"


class DocumentAccessCheck(BaseModel):
    """One document to check. A field that a connector needs comes with that
    connector's re-check; it is optional, so other connectors keep working."""

    model_config = ConfigDict(frozen=True)

    document_id: str


class IntegrationAccessToken(BaseModel):
    access_token: str
    expires_at: datetime | None


class RecheckAnswers:
    """The re-check answers of one search request, shared by its parallel
    queries. Each document gets one answer per request, also while a query
    still waits for it, so the kept chunks and the notices of every query
    come from the same answer and the source is asked once. A None answer
    is a credential error. Keyed by the re-check cache key. Thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._answers: dict[str, Future[AccessResult | None]] = {}

    def claim(
        self, keys: Iterable[str]
    ) -> tuple[list[str], dict[str, Future[AccessResult | None]]]:
        """Returns (the keys this caller must answer with ``settle``, the
        answers of the keys that another query of the request answers)."""
        owned: list[str] = []
        others: dict[str, Future[AccessResult | None]] = {}
        with self._lock:
            for key in keys:
                known = self._answers.get(key)
                if known is None:
                    self._answers[key] = Future()
                    owned.append(key)
                else:
                    others[key] = known
        return owned, others

    def settle(
        self, keys: Iterable[str], answers: dict[str, AccessResult | None]
    ) -> None:
        """Answers each claimed key: its value in ``answers``, UNKNOWN when it
        has none. Call it for the claimed keys also when the check failed,
        or the other queries wait for ever."""
        for key in keys:
            future = self._answers[key]
            if not future.done():
                future.set_result(answers.get(key, AccessResult.UNKNOWN))
