from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from onyx.db.enums import CCPairRole
from onyx.db.models import DocumentSet as DocumentSetDBModel
from onyx.db.models import FederatedConnector__DocumentSet
from onyx.server.documents.models import (
    CCPairSummary,
    ConnectorCredentialPairDescriptor,
    ConnectorSnapshot,
    CredentialSnapshot,
)
from onyx.server.federated.models import FederatedConnectorSummary


class FederatedConnectorConfig(BaseModel):
    """Configuration for adding a federated connector to a document set"""

    federated_connector_id: int
    entities: dict[str, Any]


class FederatedConnectorDescriptor(BaseModel):
    """Descriptor for a federated connector in a document set"""

    id: int
    name: str
    source: str
    entities: dict[str, Any]

    @classmethod
    def from_federated_connector_mapping(
        cls, fc_mapping: "FederatedConnector__DocumentSet"
    ) -> "FederatedConnectorDescriptor":
        """Create a descriptor from a federated connector mapping"""
        return cls(
            id=fc_mapping.federated_connector_id,
            name=(
                f"{fc_mapping.federated_connector.source.replace('_', ' ').title()}"
                if fc_mapping.federated_connector
                else "Unknown"
            ),
            source=(
                fc_mapping.federated_connector.source
                if fc_mapping.federated_connector
                else "unknown"
            ),
            entities=fc_mapping.entities,
        )


class DocumentSetCreationRequest(BaseModel):
    name: str
    description: str
    cc_pair_ids: list[int]
    # Personal index templates. Each user pair of a template joins the set,
    # also the pairs of users who connect later.
    template_connector_ids: list[int] = Field(default_factory=list)
    is_public: bool
    users: list[UUID] = Field(default_factory=list)
    groups: list[int] = Field(default_factory=list)
    federated_connectors: list[FederatedConnectorConfig] = Field(default_factory=list)


class DocumentSetUpdateRequest(BaseModel):
    id: int
    name: str
    description: str
    cc_pair_ids: list[int]
    # See DocumentSetCreationRequest.template_connector_ids. None keeps the
    # set's current templates.
    template_connector_ids: list[int] | None = None
    is_public: bool
    users: list[UUID]
    groups: list[int]
    federated_connectors: list[FederatedConnectorConfig] = Field(default_factory=list)


class CheckDocSetPublicRequest(BaseModel):
    """Note that this does not mean that the Document Set itself is to be viewable by everyone
    Rather, this refers to the CC-Pairs in the Document Set, and if every CC-Pair is public
    """

    document_set_ids: list[int]


class CheckDocSetPublicResponse(BaseModel):
    is_public: bool


class DocumentSet(BaseModel):
    id: int
    name: str
    description: str | None
    cc_pair_descriptors: list[ConnectorCredentialPairDescriptor]
    is_up_to_date: bool
    is_public: bool
    users: list[UUID]
    groups: list[int]
    federated_connectors: list[FederatedConnectorDescriptor] = Field(
        default_factory=list
    )

    @classmethod
    def from_model(
        cls,
        document_set_model: DocumentSetDBModel,
        *,
        mask_credential_prefix: bool,
    ) -> "DocumentSet":
        return cls(
            id=document_set_model.id,
            name=document_set_model.name,
            description=document_set_model.description,
            cc_pair_descriptors=[
                ConnectorCredentialPairDescriptor(
                    id=cc_pair.id,
                    name=cc_pair.name,
                    connector=ConnectorSnapshot.from_connector_db_model(
                        cc_pair.connector,
                        credential_ids=[cc_pair.credential_id],
                    ),
                    credential=CredentialSnapshot.from_credential_db_model(
                        cc_pair.credential,
                        mask_credential_prefix=mask_credential_prefix,
                    ),
                    access_type=cc_pair.access_type,
                )
                for cc_pair in document_set_model.connector_credential_pairs
                # A user pair's name holds its user's email.
                if cc_pair.role != CCPairRole.USER
            ],
            is_up_to_date=document_set_model.is_up_to_date,
            is_public=document_set_model.is_public,
            users=[user.id for user in document_set_model.users],
            groups=[group.id for group in document_set_model.groups],
            federated_connectors=[
                FederatedConnectorDescriptor.from_federated_connector_mapping(
                    fc_mapping
                )
                for fc_mapping in document_set_model.federated_connectors
            ],
        )


class DocumentSetSummary(BaseModel):
    """Simplified document set model with minimal data for list views"""

    id: int
    name: str
    description: str | None
    cc_pair_summaries: list[CCPairSummary]
    is_up_to_date: bool
    is_public: bool
    users: list[UUID]
    groups: list[int]
    # per-action affordance map for the requesting user (mirrors the write-side gate).
    # Defaults empty (fail-closed); the list endpoint stamps the real map.
    permissions: dict[str, bool] = Field(default_factory=dict)
    federated_connector_summaries: list[FederatedConnectorSummary] = Field(
        default_factory=list
    )
    # A personal index pair is in the set. Its user pairs are left out of
    # cc_pair_summaries for most callers, so this is the sign that the set
    # holds private content (e.g. for the Slack bot privacy alert).
    has_personal_index_content: bool = False

    @classmethod
    def from_model(
        cls,
        document_set: DocumentSetDBModel,
        *,
        permissions: dict[str, bool] | None = None,
        include_user_pairs: bool = False,
    ) -> "DocumentSetSummary":
        """Create a summary from a DocumentSet database model. ``permissions`` defaults to
        an empty (fail-closed) map — the document-set list endpoint stamps the real one;
        summaries embedded in other snapshots (e.g. a persona's attached sets) carry no
        affordances since there is no per-user edit surface there.

        A personal index user pair's name holds its user's email, so only
        callers that pass ``include_user_pairs`` (document set admins) list
        them."""
        return cls(
            permissions=permissions or {},
            id=document_set.id,
            name=document_set.name,
            description=document_set.description,
            cc_pair_summaries=[
                CCPairSummary(
                    id=cc_pair.id,
                    name=cc_pair.name,
                    source=cc_pair.connector.source,
                    access_type=cc_pair.access_type,
                )
                for cc_pair in document_set.connector_credential_pairs
                if include_user_pairs or cc_pair.role != CCPairRole.USER
            ],
            is_up_to_date=document_set.is_up_to_date,
            is_public=document_set.is_public,
            users=[user.id for user in document_set.users],
            groups=[group.id for group in document_set.groups],
            has_personal_index_content=any(
                cc_pair.role != CCPairRole.STANDARD
                for cc_pair in document_set.connector_credential_pairs
            ),
            federated_connector_summaries=[
                FederatedConnectorSummary(
                    id=fc_mapping.federated_connector_id,
                    name=f"{fc_mapping.federated_connector.source.replace('_', ' ').title()}",
                    source=fc_mapping.federated_connector.source,
                    entities=fc_mapping.entities,
                )
                for fc_mapping in document_set.federated_connectors
                if fc_mapping.federated_connector is not None
            ],
        )
