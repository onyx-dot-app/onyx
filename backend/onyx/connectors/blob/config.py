from typing import Annotated, Any
from urllib.parse import urlparse

from pydantic import field_validator

from onyx.configs.app_configs import INDEX_BATCH_SIZE
from onyx.configs.constants import BlobType
from onyx.connectors.connector_config import (
    ConnectorConfig,
    CredentialBinding,
    field_format_error,
)
from onyx.connectors.field_policy import FieldClass, FieldPolicy, ScopeOpaque

_IDENTITY = FieldPolicy(FieldClass.IDENTITY)


def normalize_endpoint_url(endpoint_url: str | None) -> str | None:
    """A trailing slash is dropped so one endpoint has one spelling in
    document ids and links. The web form sends "" for an empty input."""
    if endpoint_url is None:
        return None
    return endpoint_url.strip().rstrip("/") or None


class BlobStorageCredentialBinding(CredentialBinding):
    bucket_type: Annotated[BlobType, _IDENTITY]
    european_residency: Annotated[bool, _IDENTITY] = False
    region_name: Annotated[str | None, _IDENTITY] = None
    # The S3 API of an S3-compatible store, e.g. an on-premises array.
    endpoint_url: Annotated[str | None, _IDENTITY] = None

    @field_validator("endpoint_url", mode="before")
    @classmethod
    def _normalize_endpoint_url(cls, value: Any) -> Any:
        return normalize_endpoint_url(value) if isinstance(value, str) else value

    @field_validator("endpoint_url")
    @classmethod
    def _valid_endpoint_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            parsed = urlparse(value)
            valid = (
                parsed.scheme in ("http", "https")
                and bool(parsed.hostname)
                and parsed.username is None
                and parsed.password is None
                and not parsed.query
                and not parsed.fragment
            )
        except ValueError:
            valid = False
        if not valid:
            raise field_format_error(
                "Enter the endpoint as a URL that starts with http:// or https://, "
                "such as https://s3.example.com."
            )
        return value


class BlobStorageConnectorConfig(BlobStorageCredentialBinding, ConnectorConfig):
    bucket_name: Annotated[str, _IDENTITY]
    prefix: Annotated[str, FieldPolicy(FieldClass.SCOPE, scope=ScopeOpaque())] = ""
    batch_size: Annotated[int, FieldPolicy(FieldClass.COSMETIC)] = INDEX_BATCH_SIZE
