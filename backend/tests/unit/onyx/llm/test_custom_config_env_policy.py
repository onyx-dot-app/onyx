import json
import os
from typing import Any
from unittest.mock import patch

import litellm
import pytest
from litellm.types.utils import Delta

from onyx.llm.constants import LlmProviderNames
from onyx.llm.custom_config_mapping import (
    is_injectable_env_key,
    unsafe_custom_config_problems,
)
from onyx.llm.model_request import UserMessage
from onyx.llm.multi_llm import LitellmLLM, temporary_env_and_lock
from onyx.natural_language_processing.vertex_auth import validate_vertex_credentials

_CREDENTIAL_CHAIN_CONFIG = {
    "AWS_WEB_IDENTITY_TOKEN_FILE": "/var/run/secrets/token",
    "AWS_ROLE_ARN": "arn:aws:iam::123456789012:role/other",
    "AWS_ENDPOINT_URL_STS": "http://127.0.0.1:9/sts",
    "AWS_ENDPOINT_URL": "http://127.0.0.1:9/",
    "AWS_EC2_METADATA_DISABLED": "true",
    "AWS_STS_REGIONAL_ENDPOINTS": "regional",
    "SSL_CERT_FILE": "/etc/hosts",
    "HTTPS_PROXY": "http://127.0.0.1:9",
}


@pytest.mark.parametrize(
    "key",
    ["HF_TOKEN", "WATSONX_APIKEY", "CLOUDFLARE_ACCOUNT_ID", "ONYX_TEST_API_KEY"],
)
def test_provider_credential_names_are_injectable(key: str) -> None:
    assert is_injectable_env_key(key)


@pytest.mark.parametrize(
    "key",
    [
        *_CREDENTIAL_CHAIN_CONFIG,
        "AWS_SECRET_ACCESS_KEY",
        "AWS_CONTAINER_CREDENTIALS_FULL_URI",
        "AWS_SHARED_CREDENTIALS_FILE",
        "AWS_CONFIG_FILE",
        "AWS_EC2_METADATA_SERVICE_ENDPOINT",
        "AZURE_FEDERATED_TOKEN_FILE",
        "AZURE_CLIENT_SECRET",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "REQUESTS_CA_BUNDLE",
        "https_proxy",
        "PYTHONPATH",
        "LD_PRELOAD",
        "LITELLM_MASTER_KEY",
        "WATSONX_URL",
        "OPENAI_API_BASE",
        "CUSTOM_ENDPOINT_TOKEN",
        "lowercase_api_key",
        "HOME",
    ],
)
def test_credential_chain_endpoint_and_runtime_names_are_refused(key: str) -> None:
    assert not is_injectable_env_key(key)


def test_names_the_server_process_already_sets_are_refused() -> None:
    with patch(
        "onyx.llm.custom_config_mapping._PROCESS_ENV_KEYS",
        frozenset({"SERVER_API_KEY"}),
    ):
        assert not is_injectable_env_key("SERVER_API_KEY")


def test_bedrock_call_does_not_change_credential_chain_or_target() -> None:
    llm = LitellmLLM(
        api_key=None,
        model_provider=LlmProviderNames.BEDROCK,
        model_name="anthropic.claude-3-haiku-20240307-v1:0",
        max_input_tokens=200_000,
        custom_config={
            "AWS_REGION_NAME": "us-east-1",
            **_CREDENTIAL_CHAIN_CONFIG,
            "ONYX_TEST_API_KEY": "allowed",
        },
    )
    environ_before = dict(os.environ)
    seen_environ: dict[str, str] = {}
    sent_kwargs: dict[str, Any] = {}

    def fake_completion(**kwargs: Any) -> list[litellm.ModelResponse]:
        seen_environ.update(os.environ)
        sent_kwargs.update(kwargs)
        return [
            litellm.ModelResponse(
                choices=[
                    litellm.Choices(
                        delta=Delta(role="assistant", content="Hi"),
                        finish_reason="stop",
                        index=0,
                    )
                ],
                model="anthropic.claude-3-haiku-20240307-v1:0",
            )
        ]

    with (
        patch("onyx.llm.multi_llm._env_injection_enabled", return_value=True),
        patch("litellm.completion", side_effect=fake_completion),
    ):
        llm.invoke_raw([UserMessage(content="Hi")])

    for key, value in _CREDENTIAL_CHAIN_CONFIG.items():
        assert seen_environ.get(key) == environ_before.get(key)
        assert value not in sent_kwargs.values()
    assert seen_environ["ONYX_TEST_API_KEY"] == "allowed"
    assert sent_kwargs["aws_region_name"] == "us-east-1"
    assert "api_base" not in sent_kwargs
    assert dict(os.environ) == environ_before


def test_env_sink_refuses_unsafe_names() -> None:
    with pytest.raises(RuntimeError, match="AWS_ENDPOINT_URL_STS"):
        with temporary_env_and_lock({"AWS_ENDPOINT_URL_STS": "http://127.0.0.1:9"}):
            pytest.fail("An unsafe name must not reach os.environ")
    assert "AWS_ENDPOINT_URL_STS" not in os.environ


def test_save_and_test_refuse_unsafe_env_keys_but_keep_mapped_keys() -> None:
    problems = unsafe_custom_config_problems(
        LlmProviderNames.BEDROCK,
        {
            "AWS_ACCESS_KEY_ID": "akid",
            "AWS_SECRET_ACCESS_KEY": "secret",
            "AWS_REGION_NAME": "us-east-1",
            "BEDROCK_AUTH_METHOD": "access_key",
            "AWS_ENDPOINT_URL_STS": "http://127.0.0.1:9/sts",
            "AWS_WEB_IDENTITY_TOKEN_FILE": "/var/run/secrets/token",
        },
    )
    assert len(problems) == 1
    assert "AWS_ENDPOINT_URL_STS" in problems[0]
    assert "AWS_WEB_IDENTITY_TOKEN_FILE" in problems[0]
    assert "AWS_ACCESS_KEY_ID" not in problems[0]


_AWS_EXTERNAL_ACCOUNT = {
    "type": "external_account",
    "audience": "//iam.googleapis.com/projects/1/locations/global/workloadIdentityPools/p/providers/aws",
    "subject_token_type": "urn:ietf:params:aws:token-type:aws4_request",
    "token_url": "https://sts.googleapis.com/v1/token",
    "credential_source": {
        "environment_id": "aws1",
        "region_url": "http://169.254.169.254/latest/meta-data/placement/availability-zone",
        "url": "http://169.254.169.254/latest/meta-data/iam/security-credentials",
        "regional_cred_verification_url": "https://sts.{region}.amazonaws.com?Action=GetCallerIdentity&Version=2011-06-15",
    },
}


@pytest.mark.parametrize(
    "credentials",
    [
        {"type": "service_account", "private_key": "key"},
        {
            "type": "service_account",
            "private_key": "key",
            "token_uri": "https://oauth2.googleapis.com/token",
            "universe_domain": "googleapis.com",
        },
        {"type": "authorized_user", "token_uri": "https://oauth2.googleapis.com/token"},
        _AWS_EXTERNAL_ACCOUNT,
        {
            **_AWS_EXTERNAL_ACCOUNT,
            "service_account_impersonation_url": "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/sa@p.iam.gserviceaccount.com:generateAccessToken",
            "aws_access_key_id": "akid",
            "aws_secret_access_key": "secret",
            "aws_region_name": "us-east-1",
        },
        {
            **_AWS_EXTERNAL_ACCOUNT,
            "credential_source": {
                **_AWS_EXTERNAL_ACCOUNT["credential_source"],
                "imdsv2_session_token_url": "http://[fd00:ec2::254]/latest/api/token",
            },
        },
    ],
)
def test_vertex_credentials_accepted(credentials: dict[str, Any]) -> None:
    validate_vertex_credentials(json.dumps(credentials))


@pytest.mark.parametrize(
    "value",
    [
        "/proc/self/environ",
        "1234",
        json.dumps(
            {
                **_AWS_EXTERNAL_ACCOUNT,
                "credential_source": {"file": "/var/run/secrets/token"},
            }
        ),
        json.dumps(
            {
                **_AWS_EXTERNAL_ACCOUNT,
                "credential_source": {"executable": {"command": "/bin/true"}},
            }
        ),
        json.dumps(
            {
                **_AWS_EXTERNAL_ACCOUNT,
                "credential_source": {"url": "http://10.0.0.1/token"},
            }
        ),
        json.dumps({**_AWS_EXTERNAL_ACCOUNT, "token_url": "https://127.0.0.1/token"}),
        json.dumps(
            {
                **_AWS_EXTERNAL_ACCOUNT,
                "service_account_impersonation_url": "https://127.0.0.1/x",
            }
        ),
        json.dumps(
            {
                **_AWS_EXTERNAL_ACCOUNT,
                "credential_source": {
                    **_AWS_EXTERNAL_ACCOUNT["credential_source"],
                    "url": "http://10.0.0.1/creds",
                },
            }
        ),
        json.dumps(
            {
                **_AWS_EXTERNAL_ACCOUNT,
                "token_url": "https://127.0.0.1\\@sts.googleapis.com/v1/token",
            }
        ),
        json.dumps(
            {
                **_AWS_EXTERNAL_ACCOUNT,
                "token_url": "https://user@sts.googleapis.com/v1/token",
            }
        ),
        json.dumps(
            {**_AWS_EXTERNAL_ACCOUNT, "token_url": "https://sts.googleapis.com:8443/t"}
        ),
        json.dumps(
            {
                **_AWS_EXTERNAL_ACCOUNT,
                "credential_source": {
                    **_AWS_EXTERNAL_ACCOUNT["credential_source"],
                    "url": "http://127.0.0.1\\@169.254.169.254/latest/meta-data",
                },
            }
        ),
        json.dumps(
            {
                **_AWS_EXTERNAL_ACCOUNT,
                "credential_source": {
                    **_AWS_EXTERNAL_ACCOUNT["credential_source"],
                    "region_url": "https://169.254.169.254/latest/meta-data",
                },
            }
        ),
        json.dumps(
            {
                **_AWS_EXTERNAL_ACCOUNT,
                "credential_source": {
                    "certificate": {"use_default_certificate_config": True},
                },
            }
        ),
        json.dumps({**_AWS_EXTERNAL_ACCOUNT, "aws_profile_name": "default"}),
        json.dumps(
            {**_AWS_EXTERNAL_ACCOUNT, "aws_sts_endpoint": "https://127.0.0.1/sts"}
        ),
        json.dumps({**_AWS_EXTERNAL_ACCOUNT, "universe_domain": "example.com"}),
        json.dumps(
            {
                "type": "service_account",
                "private_key": "key",
                "token_uri": "https://127.0.0.1/token",
            }
        ),
        json.dumps(
            {"type": "authorized_user", "token_uri": "http://oauth2.googleapis.com/t"}
        ),
    ],
)
def test_vertex_credentials_that_read_files_or_leave_google_are_refused(
    value: str,
) -> None:
    with pytest.raises(ValueError):
        validate_vertex_credentials(value)
    assert unsafe_custom_config_problems(
        LlmProviderNames.VERTEX_AI, {"vertex_credentials": value}
    )
