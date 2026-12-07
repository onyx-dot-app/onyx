from typing import Annotated, Any

from pydantic import BaseModel, Field, ValidationError

from onyx.connectors.connector_config import CredentialBinding
from onyx.connectors.field_policy import FieldClass, FieldPolicy

DEFAULT_AUTHORITY_HOST = "https://login.microsoftonline.com"
DEFAULT_GRAPH_API_HOST = "https://graph.microsoft.com"
DEFAULT_SHAREPOINT_DOMAIN_SUFFIX = "sharepoint.com"

_NATIONAL_CLOUD = FieldPolicy(FieldClass.IDENTITY)


class MicrosoftCloudBinding(CredentialBinding):
    """The national cloud the app registration lives in."""

    authority_host: Annotated[str, _NATIONAL_CLOUD] = DEFAULT_AUTHORITY_HOST
    graph_api_host: Annotated[str, _NATIONAL_CLOUD] = DEFAULT_GRAPH_API_HOST


RU_PER_DAY_FACTOR = 960


class MicrosoftRateBudget(BaseModel):
    """The share of the app registration's rate limit that one connector can
    use. Microsoft limits the resource units (RU) of an app in a tenant by
    license tier. The setting is on the connector and not on the credential,
    because a credential change makes Onyx run the connector again."""

    ru_per_minute: Annotated[
        int | None, FieldPolicy(FieldClass.COSMETIC), Field(ge=1, le=1_000_000)
    ] = None


def configured_ru_per_minute(connector_specific_config: dict[str, Any]) -> int | None:
    """The connector's RU per minute, or None when it has none or the stored
    value is not valid. The write path validates the value with the same
    model and stores it as sent, such as the string "600"."""
    try:
        return MicrosoftRateBudget.model_validate(
            connector_specific_config
        ).ru_per_minute
    except ValidationError:
        return None
