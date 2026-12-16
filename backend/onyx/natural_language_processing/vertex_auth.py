import json
import os
from typing import Literal
from urllib.parse import urlparse

import google.auth
from google.auth.credentials import Credentials
from google.oauth2 import service_account
from pydantic import BaseModel, ConfigDict, Field, JsonValue
from typing_extensions import TypedDict

from shared_configs.configs import MULTI_TENANT


class VertexEmbeddingConfigDict(TypedDict):
    auth_method: Literal["service_account_json", "workload_identity"]
    project_id: str | None
    location: str | None


class VertexEmbeddingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    auth_method: Literal["service_account_json", "workload_identity"] = (
        "service_account_json"
    )
    project_id: str | None = None
    # The client builds its hostname from the location, so it must stay a region name.
    location: str | None = Field(default=None, pattern=r"^\s*[a-z0-9-]*\s*$")


class VertexEmbeddingCredentials(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    credentials: Credentials
    project_id: str
    location: str


_GOOGLE_UNIVERSE_DOMAIN = "googleapis.com"
_GOOGLE_OAUTH_TOKEN_HOSTS = frozenset({"oauth2.googleapis.com", "accounts.google.com"})
_GOOGLE_STS_HOST = "sts.googleapis.com"
_GOOGLE_IAM_CREDENTIALS_HOST = "iamcredentials.googleapis.com"
_AWS_METADATA_HOSTS = frozenset({"169.254.169.254", "fd00:ec2::254"})
_AWS_METADATA_URL_KEYS = ("url", "region_url", "imdsv2_session_token_url")
# LiteLLM reads these from the credential JSON: a local AWS profile and an STS
# endpoint.
_REFUSED_AWS_PARAM_KEYS = ("aws_profile_name", "aws_sts_endpoint")


def _url_host(value: object, scheme: str) -> str | None:
    """The host of a plain ``scheme`` URL. None for a URL with userinfo, a
    port, a backslash or white space, because HTTP clients can read a
    different host from it than urlparse does."""
    if not isinstance(value, str) or "\\" in value:
        return None
    if any(c.isspace() or not c.isprintable() for c in value):
        return None
    try:
        parsed = urlparse(value)
        port = parsed.port
    except ValueError:
        return None
    host = parsed.hostname
    if parsed.scheme != scheme or not host or port is not None:
        return None
    if parsed.netloc.lower() not in (host, f"[{host}]"):
        return None
    return host


def validate_vertex_credentials(value: str) -> None:
    """Refuse Vertex credentials that make the server read a local file, run
    a program, or send a request to a host other than Google or the AWS
    instance metadata service. LiteLLM treats a string that names an existing
    path as a file to read."""
    try:
        credentials = json.loads(value)
    except ValueError:
        raise ValueError("vertex_credentials must be the JSON of a credential")
    if not isinstance(credentials, dict):
        raise ValueError("vertex_credentials must be a JSON object")
    if credentials.get("universe_domain", _GOOGLE_UNIVERSE_DOMAIN) != (
        _GOOGLE_UNIVERSE_DOMAIN
    ):
        raise ValueError(
            f"vertex_credentials universe_domain must be {_GOOGLE_UNIVERSE_DOMAIN}"
        )
    if credentials.get("type") != "external_account":
        token_uri = credentials.get("token_uri")
        if (
            token_uri is not None
            and _url_host(token_uri, "https") not in _GOOGLE_OAUTH_TOKEN_HOSTS
        ):
            raise ValueError(
                "vertex_credentials token_uri must use https://oauth2.googleapis.com"
            )
        return

    if _url_host(credentials.get("token_url"), "https") != _GOOGLE_STS_HOST:
        raise ValueError(
            f"vertex_credentials token_url must use https://{_GOOGLE_STS_HOST}"
        )
    impersonation_url = credentials.get("service_account_impersonation_url")
    if (
        impersonation_url is not None
        and _url_host(impersonation_url, "https") != _GOOGLE_IAM_CREDENTIALS_HOST
    ):
        raise ValueError(
            "vertex_credentials service_account_impersonation_url must use "
            f"https://{_GOOGLE_IAM_CREDENTIALS_HOST}"
        )
    refused_aws_params = [key for key in _REFUSED_AWS_PARAM_KEYS if key in credentials]
    if refused_aws_params:
        raise ValueError(
            "vertex_credentials may not set " + ", ".join(refused_aws_params)
        )
    source = credentials.get("credential_source")
    if not isinstance(source, dict):
        raise ValueError("vertex_credentials credential_source must be an object")
    if "file" in source or "executable" in source or "certificate" in source:
        raise ValueError(
            "vertex_credentials may not read a local file or run a program"
        )
    environment_id = source.get("environment_id")
    is_aws = isinstance(environment_id, str) and environment_id.startswith("aws")
    if "url" in source and not is_aws:
        raise ValueError("vertex_credentials may not fetch a credential from a URL")
    for key in _AWS_METADATA_URL_KEYS:
        if key in source and _url_host(source[key], "http") not in _AWS_METADATA_HOSTS:
            raise ValueError(
                f"vertex_credentials credential_source {key} must be the AWS "
                "instance metadata service"
            )


def validate_vertex_embedding_config(config: VertexEmbeddingConfig | None) -> None:
    if config is None or config.auth_method != "workload_identity":
        return
    if MULTI_TENANT:
        raise ValueError(
            "Workload Identity is only available for self-hosted deployments."
        )
    if not config.project_id or not config.project_id.strip():
        raise ValueError("GCP Project ID is required for Workload Identity.")


def resolve_vertex_embedding_credentials(
    api_key: str | None, config: VertexEmbeddingConfig | None
) -> VertexEmbeddingCredentials:
    validate_vertex_embedding_config(config)
    scopes = ["https://www.googleapis.com/auth/cloud-platform"]
    location = config.location.strip() if config and config.location else None
    if config and config.auth_method == "workload_identity":
        # Use the configured target project, which can differ from the pod's project.
        if config.project_id is None:
            raise ValueError("GCP Project ID is required for Workload Identity.")
        credentials, _ = google.auth.default(scopes=scopes)
        project_id = config.project_id.strip()
    else:
        if not api_key:
            raise ValueError("Service account JSON is required for Google embeddings.")
        service_account_info: dict[str, JsonValue] = json.loads(api_key)
        if not isinstance(service_account_info, dict):
            raise ValueError("Service account JSON must contain an object.")
        validate_vertex_credentials(api_key)
        json_project_id = service_account_info.get("project_id")
        if not isinstance(json_project_id, str) or not json_project_id.strip():
            raise ValueError("Service account JSON requires a non-empty project_id.")
        json_location = service_account_info.get("location")
        if json_location is not None and not isinstance(json_location, str):
            raise ValueError("Service account JSON location must be a string.")
        credentials = service_account.Credentials.from_service_account_info(
            service_account_info, scopes=scopes
        )
        project_id = json_project_id.strip()
        location = location or json_location
    return VertexEmbeddingCredentials(
        credentials=credentials,
        project_id=project_id,
        location=location or os.environ.get("GOOGLE_CLOUD_LOCATION") or "global",
    )
