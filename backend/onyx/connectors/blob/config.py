from typing import Annotated, Any
from urllib.parse import urlparse

from pydantic import field_serializer, field_validator

from onyx.configs.app_configs import INDEX_BATCH_SIZE
from onyx.configs.constants import BlobType
from onyx.connectors.connector_config import (
    ConnectorConfig,
    CredentialBinding,
    field_format_error,
    site_url_key,
)
from onyx.connectors.field_policy import FieldClass, FieldPolicy, ScopeOpaque

_IDENTITY = FieldPolicy(FieldClass.IDENTITY)
ENDPOINT_URL_FORMAT_ERROR = (
    "Enter the endpoint as a URL such as https://s3.example.com, with no user "
    "name, query or fragment."
)


def normalize_endpoint_url(endpoint_url: str | None) -> str | None:
    """A trailing slash would double the slash in object links. The web form
    sends "" for an empty input."""
    if endpoint_url is None:
        return None
    return endpoint_url.strip().rstrip("/") or None


class BlobStorageCredentialBinding(CredentialBinding):
    bucket_type: Annotated[BlobType, _IDENTITY]
    european_residency: Annotated[bool, _IDENTITY] = False
    region_name: Annotated[str | None, _IDENTITY] = None
    endpoint_url: Annotated[str | None, _IDENTITY] = None
    # Read only with an endpoint URL. Changes the object links, not the document ids.
    virtual_hosted_style: Annotated[bool, FieldPolicy(FieldClass.BEHAVIOR)] = False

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
            # Reading the port raises when it is not a number in range.
            port_is_usable = parsed.port != 0
        except ValueError as e:
            raise field_format_error(ENDPOINT_URL_FORMAT_ERROR) from e
        if (
            not port_is_usable
            or parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or "?" in value
            or "#" in value
        ):
            raise field_format_error(ENDPOINT_URL_FORMAT_ERROR)
        # A respelled host is the same store, so it must not read as a change.
        return site_url_key(value)

    @field_serializer("virtual_hosted_style")
    def _style_counts_only_with_an_endpoint(self, value: bool) -> bool:
        """The form keeps the value of the switch when the endpoint is cleared.
        Dumped as off, a leftover value is no config change and no mismatch
        with the other connectors of a shared credential."""
        return value and self.endpoint_url is not None


class BlobStorageConnectorConfig(BlobStorageCredentialBinding, ConnectorConfig):
    bucket_name: Annotated[str, _IDENTITY]
    prefix: Annotated[str, FieldPolicy(FieldClass.SCOPE, scope=ScopeOpaque())] = ""
    batch_size: Annotated[int, FieldPolicy(FieldClass.COSMETIC)] = INDEX_BATCH_SIZE
