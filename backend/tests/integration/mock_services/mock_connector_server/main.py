import asyncio
from typing import Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

# We would like to import these, but it makes building this so much harder/slower
# from onyx.connectors.mock_connector.connector import SingleConnectorYield
# from onyx.connectors.models import ConnectorCheckpoint

app = FastAPI()


class ConnectorBehavior(BaseModel):
    connector_yields: list[dict] = Field(
        default_factory=list
    )  # really list[SingleConnectorYield]
    called_with_checkpoints: list[dict] = Field(
        default_factory=list
    )  # really list[ConnectorCheckpoint]


current_behavior: ConnectorBehavior = ConnectorBehavior()


@app.post("/set-behavior")
async def set_behavior(behavior: list[dict]) -> None:
    """Set the behavior for the next connector run"""
    global current_behavior
    current_behavior = ConnectorBehavior(connector_yields=behavior)


@app.get("/get-documents")
async def get_documents() -> list[dict]:
    """Get the next batch of documents and update the checkpoint"""
    global current_behavior

    if not current_behavior.connector_yields:
        raise HTTPException(
            status_code=400, detail="No documents or failures configured"
        )

    connector_yields = current_behavior.connector_yields
    _count_content_fetches(_ADMIN, connector_yields)

    # Clear the current behavior after returning it
    current_behavior = ConnectorBehavior()

    return connector_yields


@app.post("/add-checkpoint")
async def add_checkpoint(checkpoint: dict) -> None:
    """Add a checkpoint to the list of checkpoints. Called by the MockConnector."""
    global current_behavior
    current_behavior.called_with_checkpoints.append(checkpoint)


@app.get("/get-checkpoints")
async def get_checkpoints() -> list[dict]:
    """Get the list of checkpoints. Used by the test to verify the
    proper checkpoint ordering."""
    global current_behavior
    return current_behavior.called_with_checkpoints


@app.post("/reset")
async def reset() -> None:
    """Reset the connector behavior to default"""
    global current_behavior
    current_behavior = ConnectorBehavior()


# Personal index: state keyed by the user's access token, so two users can
# index and check at the same time. The MockConnector sends the token that
# its token source read from the user's integration connection.

AccessKind = Literal["document", "node"]
AccessValue = Literal["GRANTED", "REVOKED", "UNKNOWN"]


class PersonalIndexDocuments(BaseModel):
    token: str
    connector_yields: list[dict]  # really list[SingleConnectorYield]


class PersonalIndexTokenRequest(BaseModel):
    token: str


class PersonalIndexAccessBehavior(BaseModel):
    token: str
    results: dict[str, AccessValue] = Field(default_factory=dict)
    # The answer for an id that ``results`` does not name.
    default: AccessValue = "GRANTED"
    delay_s: float = 0.0
    auth_error: bool = False
    kind: AccessKind = "document"


class PersonalIndexCheckRequest(BaseModel):
    token: str
    ids: list[str]
    kind: AccessKind = "document"


class PersonalIndexListing(BaseModel):
    token: str
    ids: list[str] = Field(default_factory=list)
    # The listing waits until /personal-index/release for the token.
    hold: bool = False
    # The listing answers 500.
    fail: bool = False


class PersonalIndexState(BaseModel):
    model_config = {"arbitrary_types_allowed": True}

    documents: dict[str, list[dict]] = Field(default_factory=dict)
    listings: dict[str, PersonalIndexListing] = Field(default_factory=dict)
    releases: dict[str, asyncio.Event] = Field(default_factory=dict)
    listing_calls: dict[str, int] = Field(default_factory=dict)
    # Documents read with content, by token ("" for the admin path), then
    # by document ID.
    content_fetches: dict[str, dict[str, int]] = Field(default_factory=dict)
    access: dict[tuple[str, AccessKind], PersonalIndexAccessBehavior] = Field(
        default_factory=dict
    )
    calls: dict[tuple[str, AccessKind], list[list[str]]] = Field(default_factory=dict)


personal_index_state = PersonalIndexState()
_ADMIN = ""
# A held listing gives up after this, so a test that forgets to release it
# cannot hold a worker forever.
_MAX_HOLD_S = 600


def _count_content_fetches(token: str, connector_yields: list[dict]) -> None:
    fetches = personal_index_state.content_fetches.setdefault(token, {})
    for connector_yield in connector_yields:
        for document in connector_yield.get("documents", []):
            fetches[document["id"]] = fetches.get(document["id"], 0) + 1


@app.post("/personal-index/set-documents")
async def personal_index_set_documents(request: PersonalIndexDocuments) -> None:
    """Every run of the token's connector reads these yields. Not cleared on
    read."""
    personal_index_state.documents[request.token] = request.connector_yields


@app.post("/personal-index/get-documents")
async def personal_index_get_documents(
    request: PersonalIndexTokenRequest,
) -> list[dict]:
    """Called by the MockConnector that runs with this token."""
    behavior = personal_index_state.access.get((request.token, "document"))
    if behavior is not None and behavior.auth_error:
        raise HTTPException(status_code=401, detail="Token refused")
    if request.token not in personal_index_state.documents:
        raise HTTPException(
            status_code=400, detail="No documents configured for this token"
        )
    connector_yields = personal_index_state.documents[request.token]
    _count_content_fetches(request.token, connector_yields)
    return connector_yields


@app.post("/personal-index/set-listing")
async def personal_index_set_listing(listing: PersonalIndexListing) -> None:
    """The slim listing of the token's connector. Not cleared on read."""
    personal_index_state.listings[listing.token] = listing
    personal_index_state.releases[listing.token] = asyncio.Event()


@app.post("/personal-index/release")
async def personal_index_release(request: PersonalIndexTokenRequest) -> None:
    """Lets a held listing of the token answer."""
    listing = personal_index_state.listings.get(request.token)
    if listing is not None:
        listing.hold = False
    event = personal_index_state.releases.get(request.token)
    if event is not None:
        event.set()


@app.post("/personal-index/list")
async def personal_index_list(
    request: PersonalIndexTokenRequest,
) -> dict[str, list[str]]:
    """Called by the MockConnector's slim listing with this token."""
    calls = personal_index_state.listing_calls
    calls[request.token] = calls.get(request.token, 0) + 1
    behavior = personal_index_state.access.get((request.token, "document"))
    if behavior is not None and behavior.auth_error:
        raise HTTPException(status_code=401, detail="Token refused")
    listing = personal_index_state.listings.get(request.token)
    if listing is None:
        raise HTTPException(status_code=400, detail="No listing for this token")
    if listing.hold:
        event = personal_index_state.releases[request.token]
        try:
            await asyncio.wait_for(event.wait(), _MAX_HOLD_S)
        except TimeoutError:
            raise HTTPException(status_code=503, detail="Listing held too long")
    if listing.fail:
        raise HTTPException(status_code=500, detail="Listing failed")
    return {"ids": listing.ids}


@app.get("/personal-index/listing-calls")
async def personal_index_listing_calls(token: str) -> int:
    return personal_index_state.listing_calls.get(token, 0)


@app.get("/personal-index/content-fetches")
async def personal_index_content_fetches(token: str = _ADMIN) -> dict[str, int]:
    """How many times each document was read with content, with the token
    (empty: the admin path)."""
    return personal_index_state.content_fetches.get(token, {})


@app.post("/personal-index/set-access")
async def personal_index_set_access(behavior: PersonalIndexAccessBehavior) -> None:
    personal_index_state.access[(behavior.token, behavior.kind)] = behavior


@app.post("/personal-index/check-access")
async def personal_index_check_access(
    request: PersonalIndexCheckRequest,
) -> dict[str, dict[str, AccessValue]]:
    """The re-check. Records the batch, waits ``delay_s``, then answers 401
    when ``auth_error`` is set."""
    key = (request.token, request.kind)
    personal_index_state.calls.setdefault(key, []).append(request.ids)
    behavior = personal_index_state.access.get(
        key, PersonalIndexAccessBehavior(token=request.token, kind=request.kind)
    )
    if behavior.delay_s > 0:
        await asyncio.sleep(behavior.delay_s)  # test-flakes: allow a slow source
    if behavior.auth_error:
        raise HTTPException(status_code=401, detail="Token refused")
    return {
        "results": {
            item_id: behavior.results.get(item_id, behavior.default)
            for item_id in request.ids
        }
    }


@app.get("/personal-index/calls")
async def personal_index_calls(
    token: str, kind: AccessKind = "document"
) -> list[list[str]]:
    """The id batches that check-access received for the token."""
    return personal_index_state.calls.get((token, kind), [])


@app.post("/personal-index/reset")
async def personal_index_reset() -> None:
    global personal_index_state
    # A held listing answers with its IDs, so no worker waits on old state.
    for event in personal_index_state.releases.values():
        event.set()
    personal_index_state = PersonalIndexState()


@app.get("/health")
async def health_check() -> dict[str, str]:
    """Health check endpoint"""
    return {"status": "healthy"}
