"""What the personal index re-check asks the source about, for one document
and one user. The retrieval re-check (selection) makes these; the REVOKED
handler reads them."""

from enum import Enum

from pydantic import BaseModel, ConfigDict


class CheckKind(str, Enum):
    USER_PAIR = "USER_PAIR"  # the user's own user pair is the only grant
    CONTENT_WINDOW = "CONTENT_WINDOW"  # stack B: before the user's first listing
    SYNC_CHECK = "SYNC_CHECK"  # stack C: a synced grant checked at search time
    HIDDEN = "HIDDEN"  # only grant is the user's hidden user pair: drop, no call


class CheckTarget(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: CheckKind
    connector_id: int
    integration_id: int
    # The user pair for USER_PAIR and HIDDEN; else None.
    cc_pair_id: int | None
    credential_id: int | None
