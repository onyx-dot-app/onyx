"""Maps LLM provider custom_config keys to LiteLLM completion kwargs.

Recognized keys become explicit kwargs and never touch os.environ. Unrecognized
keys are env-only: injected into os.environ for the duration of the call when
the llm_custom_config_env_injection security setting allows it (self-hosted
only, default on) and the key is a provider credential name (see
``is_injectable_env_key``), dropped otherwise.
"""

import json
import os
import re
from typing import Any
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict

from onyx.llm.api_surfaces import SURFACE_SELECTION_CONFIG_KEYS
from onyx.llm.constants import LlmProviderNames
from onyx.llm.well_known_providers.constants import (
    AWS_ACCESS_KEY_ID_KWARG,
    AWS_ACCESS_KEY_ID_KWARG_ENV_VAR_FORMAT,
    AWS_BEARER_TOKEN_BEDROCK_KWARG_ENV_VAR_FORMAT,
    AWS_EXTERNAL_ID_KWARG,
    AWS_EXTERNAL_ID_KWARG_ENV_VAR_FORMAT,
    AWS_REGION_NAME_KWARG,
    AWS_REGION_NAME_KWARG_ENV_VAR_FORMAT,
    AWS_ROLE_NAME_KWARG,
    AWS_ROLE_NAME_KWARG_ENV_VAR_FORMAT,
    AWS_SECRET_ACCESS_KEY_KWARG,
    AWS_SECRET_ACCESS_KEY_KWARG_ENV_VAR_FORMAT,
    AWS_SESSION_TOKEN_KWARG,
    AWS_SESSION_TOKEN_KWARG_ENV_VAR_FORMAT,
    AZURE_AD_TOKEN_KWARG,
    AZURE_AD_TOKEN_KWARG_ENV_VAR_FORMAT,
    LM_STUDIO_API_KEY_CONFIG_KEY,
    VERTEX_AUTH_METHOD_KWARG,
    VERTEX_AUTH_METHOD_WORKLOAD_IDENTITY,
    VERTEX_CREDENTIALS_FILE_KWARG,
    VERTEX_CREDENTIALS_FILE_KWARG_ENV_VAR_FORMAT,
    VERTEX_LOCATION_KWARG,
    VERTEX_PROJECT_KWARG,
)

_BEDROCK_CUSTOM_CONFIG_KWARGS: dict[str, str] = {
    AWS_REGION_NAME_KWARG: AWS_REGION_NAME_KWARG,
    AWS_REGION_NAME_KWARG_ENV_VAR_FORMAT: AWS_REGION_NAME_KWARG,
    AWS_BEARER_TOKEN_BEDROCK_KWARG_ENV_VAR_FORMAT: "api_key",
    AWS_ACCESS_KEY_ID_KWARG: AWS_ACCESS_KEY_ID_KWARG,
    AWS_ACCESS_KEY_ID_KWARG_ENV_VAR_FORMAT: AWS_ACCESS_KEY_ID_KWARG,
    AWS_SECRET_ACCESS_KEY_KWARG: AWS_SECRET_ACCESS_KEY_KWARG,
    AWS_SECRET_ACCESS_KEY_KWARG_ENV_VAR_FORMAT: AWS_SECRET_ACCESS_KEY_KWARG,
    AWS_SESSION_TOKEN_KWARG: AWS_SESSION_TOKEN_KWARG,
    AWS_SESSION_TOKEN_KWARG_ENV_VAR_FORMAT: AWS_SESSION_TOKEN_KWARG,
    # Uppercase only: the modal reads and writes only these spellings.
    AWS_ROLE_NAME_KWARG_ENV_VAR_FORMAT: AWS_ROLE_NAME_KWARG,
    AWS_EXTERNAL_ID_KWARG_ENV_VAR_FORMAT: AWS_EXTERNAL_ID_KWARG,
}

# custom_config key -> litellm.completion kwarg, per provider. Both the kwarg
# spelling and the env-var spelling map to the same kwarg; when a config
# carries both, the later key in the dict wins (historical behavior).
_PROVIDER_CUSTOM_CONFIG_KWARGS: dict[str, dict[str, str]] = {
    LlmProviderNames.BEDROCK: _BEDROCK_CUSTOM_CONFIG_KWARGS,
    LlmProviderNames.BEDROCK_CONVERSE: _BEDROCK_CUSTOM_CONFIG_KWARGS,
    LlmProviderNames.LM_STUDIO: {LM_STUDIO_API_KEY_CONFIG_KEY: "api_key"},
    LlmProviderNames.AZURE: {
        AZURE_AD_TOKEN_KWARG: AZURE_AD_TOKEN_KWARG,
        AZURE_AD_TOKEN_KWARG_ENV_VAR_FORMAT: AZURE_AD_TOKEN_KWARG,
    },
}

# UI form state stored in custom_config; exempt from validation, env injection, and drop warnings.
UI_ONLY_CONFIG_KEYS = frozenset({"BEDROCK_AUTH_METHOD"}) | SURFACE_SELECTION_CONFIG_KEYS


# os.environ is shared by every SDK in the process. An env-only key may only
# carry a provider credential; it must never redirect a credential chain, an
# endpoint, a file path, a proxy, TLS trust or the runtime.
_ENV_KEY_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]*$")
_INJECTABLE_ENV_KEY_SUFFIXES = (
    "_API_KEY",
    "_APIKEY",
    "_KEY",
    "_TOKEN",
    "_SECRET",
    "_PROJECT",
    "_PROJECT_ID",
    "_ACCOUNT_ID",
    "_TENANT_ID",
    "_ORG_ID",
    "_ORGANIZATION",
    "_REGION",
    "_LOCATION",
    "_API_VERSION",
)
_DENIED_ENV_KEY_PREFIXES = (
    "AWS_",
    "AMAZON_",
    "BOTO",
    "AZURE_",
    "MSI_",
    "IDENTITY_",
    "GOOGLE_",
    "GCLOUD_",
    "GCE_",
    "CLOUDSDK_",
    "KUBERNETES_",
    "PYTHON",
    "LD_",
    "DYLD_",
    "SSL_",
    "OPENSSL_",
    "REQUESTS_",
    "CURL_",
    "HTTPX_",
    "GRPC_",
    "LITELLM_",
)
_DENIED_ENV_KEYS = frozenset(
    {"HOME", "PATH", "TMPDIR", "TMP", "TEMP", "NETRC", "KUBECONFIG", "SHELL"}
)
# Read once: other calls inject their keys at run time, and those must not
# count as server configuration.
_PROCESS_ENV_KEYS = frozenset(os.environ)
_DENIED_ENV_KEY_FRAGMENTS = (
    "PROXY",
    "ENDPOINT",
    "_URL",
    "_URI",
    "_BASE",
    "_HOST",
    "_PORT",
    "_FILE",
    "_PATH",
    "_DIR",
    "_CONFIG",
    "_PROFILE",
    "_ROLE",
    "_CA_",
    "BUNDLE",
    "CERT",
    "METADATA",
)


def is_denied_env_key(key: str) -> bool:
    """Whether setting ``key`` as an environment variable could change the
    server's credentials, endpoints, files or runtime, or replace a value the
    server process already has."""
    upper = key.upper()
    return (
        key in _PROCESS_ENV_KEYS
        or upper in _DENIED_ENV_KEYS
        or upper.startswith(_DENIED_ENV_KEY_PREFIXES)
        or any(fragment in upper for fragment in _DENIED_ENV_KEY_FRAGMENTS)
    )


def is_injectable_env_key(key: str) -> bool:
    """Whether an env-only custom_config ``key`` may be injected into
    os.environ: an upper-case provider credential name that is not denied."""
    return (
        bool(_ENV_KEY_PATTERN.match(key))
        and key.endswith(_INJECTABLE_ENV_KEY_SUFFIXES)
        and not is_denied_env_key(key)
    )


_GOOGLE_STS_HOST = "sts.googleapis.com"
_GOOGLE_IAM_CREDENTIALS_HOST = "iamcredentials.googleapis.com"
_AWS_METADATA_HOSTS = frozenset({"169.254.169.254", "fd00:ec2::254"})
_AWS_METADATA_URL_KEYS = ("url", "region_url", "imdsv2_session_token_url")


def _url_host(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    parsed = urlparse(value)
    return parsed.hostname if parsed.scheme == "https" else None


def validate_vertex_credentials(value: str) -> None:
    """Refuse Vertex credentials that make the server read a local file, run
    a program, or send a server-held token to a host other than Google.
    LiteLLM treats a string that names an existing path as a file to read."""
    try:
        credentials = json.loads(value)
    except ValueError:
        raise ValueError("vertex_credentials must be the JSON of a credential")
    if not isinstance(credentials, dict):
        raise ValueError("vertex_credentials must be a JSON object")
    if credentials.get("type") != "external_account":
        return

    if _url_host(credentials.get("token_url")) != _GOOGLE_STS_HOST:
        raise ValueError(
            f"vertex_credentials token_url must use https://{_GOOGLE_STS_HOST}"
        )
    impersonation_url = credentials.get("service_account_impersonation_url")
    if (
        impersonation_url is not None
        and _url_host(impersonation_url) != _GOOGLE_IAM_CREDENTIALS_HOST
    ):
        raise ValueError(
            "vertex_credentials service_account_impersonation_url must use "
            f"https://{_GOOGLE_IAM_CREDENTIALS_HOST}"
        )
    source = credentials.get("credential_source")
    if not isinstance(source, dict):
        raise ValueError("vertex_credentials credential_source must be an object")
    if "file" in source or "executable" in source:
        raise ValueError(
            "vertex_credentials may not read a local file or run a program"
        )
    environment_id = source.get("environment_id")
    is_aws = isinstance(environment_id, str) and environment_id.startswith("aws")
    if "url" in source and not is_aws:
        raise ValueError("vertex_credentials may not fetch a credential from a URL")
    for key in _AWS_METADATA_URL_KEYS:
        if key not in source:
            continue
        url = source[key]
        host = urlparse(url).hostname if isinstance(url, str) else None
        if host not in _AWS_METADATA_HOSTS:
            raise ValueError(
                f"vertex_credentials credential_source {key} must be the AWS "
                "instance metadata service"
            )


class CustomConfigMapping(BaseModel):
    """Result of mapping a custom_config to LiteLLM kwargs.

    `consumed_keys` is a superset of the keys that produced kwargs: a
    recognized key can be superseded by an explicit provider-level setting
    (e.g. a stored api_key), exactly as an env var would have been.
    """

    model_config = ConfigDict(frozen=True)

    model_kwargs: dict[str, Any]
    consumed_keys: frozenset[str]


def _normalize_key(key: str) -> str:
    return key.upper().replace("_", "").replace("-", "")


def _map_vertex_config(
    custom_config: dict[str, str], *, validate: bool
) -> CustomConfigMapping:
    kwargs: dict[str, Any] = {}
    consumed: set[str] = set()

    workload_identity = (
        custom_config.get(VERTEX_AUTH_METHOD_KWARG)
        == VERTEX_AUTH_METHOD_WORKLOAD_IDENTITY
    )
    for key, value in custom_config.items():
        if key == VERTEX_AUTH_METHOD_KWARG:
            consumed.add(key)
        elif key in (
            VERTEX_CREDENTIALS_FILE_KWARG,
            VERTEX_CREDENTIALS_FILE_KWARG_ENV_VAR_FORMAT,
        ):
            consumed.add(key)
            # In Workload Identity mode, omit vertex_credentials so LiteLLM
            # falls back to google.auth.default() (the GKE metadata server).
            if not workload_identity:
                if validate:
                    validate_vertex_credentials(value)
                kwargs[VERTEX_CREDENTIALS_FILE_KWARG] = value
        elif key in (VERTEX_LOCATION_KWARG, VERTEX_PROJECT_KWARG):
            consumed.add(key)
            kwargs[key] = value

    return CustomConfigMapping(model_kwargs=kwargs, consumed_keys=frozenset(consumed))


def map_custom_config_to_model_kwargs(
    model_provider: str,
    custom_config: dict[str, str] | None,
    api_key: str | None,
    api_base: str | None,
    validate: bool = True,
) -> CustomConfigMapping:
    """Translate custom_config entries into litellm.completion kwargs.

    Provider-level `api_key` / `api_base` win over the generic
    `<PROVIDER>_API_KEY` / `<PROVIDER>_API_BASE` config keys, mirroring
    LiteLLM's param-over-env precedence. Provider-specific keys (e.g.
    Bedrock's bearer token) keep their historical clobber semantics and
    always produce a kwarg. ``validate`` raises ``ValueError`` for Vertex
    credentials that ``validate_vertex_credentials`` refuses.
    """
    if not custom_config:
        return CustomConfigMapping(model_kwargs={}, consumed_keys=frozenset())

    # Vertex AI authenticates via service-account credentials or workload
    # identity, never a bare API key, so it skips the generic matcher below.
    if model_provider == LlmProviderNames.VERTEX_AI:
        return _map_vertex_config(custom_config, validate=validate)

    kwargs: dict[str, Any] = {}
    consumed: set[str] = set()

    provider_kwargs = _PROVIDER_CUSTOM_CONFIG_KWARGS.get(model_provider, {})
    for key, value in custom_config.items():
        kwarg = provider_kwargs.get(key)
        if kwarg is not None:
            consumed.add(key)
            kwargs[kwarg] = value

    provider_normalized = _normalize_key(model_provider)
    for key, value in custom_config.items():
        if key in consumed:
            continue
        key_normalized = _normalize_key(key)
        if key_normalized == f"{provider_normalized}APIKEY":
            consumed.add(key)
            # A blank alias is unset, as saving drops it, so a later alias applies.
            if value and not api_key and "api_key" not in kwargs:
                kwargs["api_key"] = value
        elif key_normalized == f"{provider_normalized}APIBASE":
            consumed.add(key)
            if value and not api_base and "api_base" not in kwargs:
                kwargs["api_base"] = value

    return CustomConfigMapping(model_kwargs=kwargs, consumed_keys=frozenset(consumed))


def get_unsupported_custom_config_keys(
    model_provider: str,
    custom_config: dict[str, str] | None,
) -> set[str]:
    """Return the custom_config keys with no LiteLLM kwarg equivalent."""
    if not custom_config:
        return set()
    mapping = map_custom_config_to_model_kwargs(
        model_provider=model_provider,
        custom_config=custom_config,
        api_key=None,
        api_base=None,
        validate=False,
    )
    return set(custom_config) - set(mapping.consumed_keys) - UI_ONLY_CONFIG_KEYS


def unsafe_custom_config_problems(
    model_provider: str, custom_config: dict[str, str] | None
) -> list[str]:
    """Reasons to refuse ``custom_config`` when it is saved or tested."""
    if not custom_config:
        return []
    mapping = map_custom_config_to_model_kwargs(
        model_provider=model_provider,
        custom_config=custom_config,
        api_key=None,
        api_base=None,
        validate=False,
    )
    problems: list[str] = []
    denied = sorted(
        key
        for key in custom_config
        if key not in mapping.consumed_keys
        and key not in UI_ONLY_CONFIG_KEYS
        and is_denied_env_key(key)
    )
    if denied:
        problems.append(
            "These custom config keys may not be set, because they could change "
            "the server's credentials, endpoints or files: " + ", ".join(denied)
        )
    vertex_credentials = mapping.model_kwargs.get(VERTEX_CREDENTIALS_FILE_KWARG)
    if isinstance(vertex_credentials, str):
        try:
            validate_vertex_credentials(vertex_credentials)
        except ValueError as e:
            problems.append(str(e))
    return problems
