from datetime import datetime
from typing import Generic, TypeVar

from pydantic import BaseModel, Field

_ItemT = TypeVar("_ItemT")


class HubSpotObjectSpec(BaseModel):
    type_id: str
    document_noun: str
    modified_date_property: str
    read_scope: str


class HubSpotPage(BaseModel, Generic[_ItemT]):
    items: list[_ItemT]
    next_after: str | None = None
    total: int | None = None


class HubSpotAssociationIds(BaseModel):
    ids: list[str]
    # True when HubSpot paged the inline list, so it is incomplete.
    has_more: bool


class HubSpotRecord(BaseModel):
    id: str
    properties: dict[str, str | None] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime
    archived: bool = False
    associations: dict[str, HubSpotAssociationIds] | None = None


class HubSpotUser(BaseModel):
    id: int
    email: str | None = None


class HubSpotDocumentParts(BaseModel):
    """The per-type half of a document. The rest is shared by every type."""

    title: str
    text: str
    metadata: dict[str, str]


# Api* models validate HubSpot's raw answers: the SDK's to_dict() shapes and
# the REST bodies of the APIs the SDK has no client for. The listed fields are
# required, so a body of the wrong shape fails the call instead of reading as
# an empty answer that would hide records.
class ApiPagingNext(BaseModel):
    after: str | None = None


class ApiPaging(BaseModel):
    next: ApiPagingNext | None = None


class ApiAssociatedId(BaseModel):
    id: str


class ApiAssociationCollection(BaseModel):
    results: list[ApiAssociatedId]
    paging: ApiPaging | None = None


class ApiRecord(BaseModel):
    id: str
    properties: dict[str, str | None] | None = None
    created_at: datetime
    updated_at: datetime
    archived: bool | None = None
    associations: dict[str, ApiAssociationCollection] | None = None


class ApiRecordPage(BaseModel):
    results: list[ApiRecord]
    paging: ApiPaging | None = None
    # Sent by the Search API only.
    total: int | None = None


class ApiAssociation(BaseModel):
    to_object_id: int


class ApiAssociationBatchResult(BaseModel):
    from_: ApiAssociatedId = Field(alias="_from")
    to: list[ApiAssociation]
    paging: ApiPaging | None = None


class ApiBatchError(BaseModel):
    category: str | None = None
    sub_category: str | None = None
    message: str | None = None


class ApiAssociationBatch(BaseModel):
    results: list[ApiAssociationBatchResult]
    errors: list[ApiBatchError] = Field(default_factory=list)


class ApiPortalInfo(BaseModel):
    portal_id: int = Field(alias="portalId")


class ApiUsersResponse(BaseModel):
    results: list[HubSpotUser]
    paging: ApiPaging | None = None


class ApiActionPermittedUsers(BaseModel):
    permitted_users: list[int] = Field(default_factory=list, alias="permittedUsers")


class ApiPermittedUsersResponse(BaseModel):
    resources: dict[str, dict[str, ApiActionPermittedUsers]]
