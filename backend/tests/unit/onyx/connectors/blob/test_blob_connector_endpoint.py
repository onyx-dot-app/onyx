import socket
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, cast
from unittest.mock import MagicMock, patch

import boto3
import pytest
import requests
from botocore.exceptions import ClientError
from botocore.stub import Stubber
from pydantic import ValidationError

from onyx.configs.constants import BlobType
from onyx.connectors.blob.config import (
    ENDPOINT_URL_FORMAT_ERROR,
    BlobStorageConnectorConfig,
)
from onyx.connectors.blob.connector import BlobStorageConnector
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    UnreachableValidationError,
)
from onyx.connectors.models import ConnectorMissingCredentialError, SlimDocument
from onyx.server.security.models import SSRFProtectionLevel
from onyx.utils.url import SSRFException

ENDPOINT = "https://objects.example.edu"
CREDENTIALS: dict[str, Any] = {
    "access_key_id": "fake-key",
    "secret_access_key": "fake-secret",
}


def _make_connector(
    endpoint_url: str | None = ENDPOINT,
    region_name: str | None = None,
    bucket_type: BlobType = BlobType.S3_COMPATIBLE,
) -> BlobStorageConnector:
    return BlobStorageConnector(
        bucket_type=bucket_type.value,
        bucket_name="docs",
        region_name=region_name,
        endpoint_url=endpoint_url,
    )


@contextmanager
def _ssrf_level(level: SSRFProtectionLevel) -> Iterator[None]:
    with patch(
        "onyx.connectors.outbound_http.get_security_settings",
        return_value=MagicMock(ssrf_protection_level=level),
    ):
        yield


def _load_credentials(
    connector: BlobStorageConnector,
    credentials: dict[str, Any],
    level: SSRFProtectionLevel = SSRFProtectionLevel.VALIDATE_ALL,
) -> MagicMock:
    with (
        patch("onyx.connectors.blob.connector.boto3.client") as mock_client,
        _ssrf_level(level),
    ):
        connector.load_credentials(credentials)
    return mock_client


def _addresses(ip: str) -> list[tuple[Any, ...]]:
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 80))]


@pytest.mark.parametrize(
    "region_name, expected_region", [(None, "us-east-1"), ("eu-west-2", "eu-west-2")]
)
def test_client_uses_the_endpoint_with_path_style_and_a_signing_region(
    region_name: str | None, expected_region: str
) -> None:
    connector = _make_connector(
        endpoint_url="https://8.8.8.8:9000/", region_name=region_name
    )

    mock_client = _load_credentials(connector, CREDENTIALS)

    kwargs = mock_client.call_args.kwargs
    assert mock_client.call_args.args == ("s3",)
    assert kwargs["endpoint_url"] == "https://8.8.8.8:9000"
    assert kwargs["aws_access_key_id"] == "fake-key"
    assert kwargs["aws_secret_access_key"] == "fake-secret"
    assert kwargs["region_name"] == expected_region
    assert kwargs["config"].s3 == {"addressing_style": "path"}
    assert kwargs["config"].request_checksum_calculation == "when_required"
    assert kwargs["config"].response_checksum_validation == "when_required"


def test_endpoint_is_required() -> None:
    connector = _make_connector(endpoint_url="  ")

    with pytest.raises(ConnectorValidationError, match="needs the endpoint URL"):
        _load_credentials(connector, CREDENTIALS)


def test_both_keys_are_required() -> None:
    connector = _make_connector()

    with pytest.raises(ConnectorMissingCredentialError):
        _load_credentials(connector, {"access_key_id": "fake-key"})


@pytest.mark.parametrize(
    "bucket_type, credentials",
    [
        (
            BlobType.S3,
            {"aws_access_key_id": "fake-key", "aws_secret_access_key": "fake-secret"},
        ),
        (
            BlobType.R2,
            {
                "r2_access_key_id": "fake-key",
                "r2_secret_access_key": "fake-secret",
                "account_id": "fake-account",
            },
        ),
    ],
)
def test_other_bucket_types_refuse_an_endpoint(
    bucket_type: BlobType, credentials: dict[str, Any]
) -> None:
    connector = _make_connector(bucket_type=bucket_type)

    with pytest.raises(
        ConnectorValidationError, match="can be set on the S3-compatible"
    ):
        _load_credentials(connector, credentials)


def test_multi_tenant_refuses_the_connector() -> None:
    connector = _make_connector()

    with (
        patch("onyx.connectors.blob.connector.MULTI_TENANT", True),
        pytest.raises(ConnectorValidationError, match="self-hosted"),
    ):
        _load_credentials(connector, CREDENTIALS)


@pytest.mark.parametrize(
    "endpoint_url", ["http://10.20.30.40", "http://127.0.0.1:9000"]
)
def test_private_endpoint_follows_the_ssrf_protection_level(endpoint_url: str) -> None:
    connector = _make_connector(endpoint_url=endpoint_url)

    with pytest.raises(ConnectorValidationError, match="SSRF protection level"):
        _load_credentials(connector, CREDENTIALS)

    mock_client = _load_credentials(
        connector, CREDENTIALS, level=SSRFProtectionLevel.VALIDATE_LLM
    )
    assert mock_client.call_args.kwargs["endpoint_url"] == endpoint_url


def test_cloud_metadata_endpoint_is_refused_at_every_level() -> None:
    connector = _make_connector(endpoint_url="http://169.254.169.254")

    for level in SSRFProtectionLevel:
        with pytest.raises(ConnectorValidationError):
            _load_credentials(connector, CREDENTIALS, level=level)


def test_host_that_does_not_resolve_is_left_to_the_request() -> None:
    """A DNS outage must fail the run, not refuse the endpoint: a refusal
    marks the pair invalid until an admin acts."""
    connector = _make_connector()

    with patch("onyx.utils.url.socket.getaddrinfo", side_effect=socket.gaierror):
        mock_client = _load_credentials(connector, CREDENTIALS)

    mock_client.assert_called_once()


def test_host_that_rebinds_to_a_private_address_is_refused_when_it_connects() -> None:
    """The URL check and the connection resolve the name separately, so the
    address of the connection is checked too."""
    connector = _make_connector(endpoint_url="http://objects.example.edu")
    lookups = [_addresses("93.184.216.34")]

    def _resolve(*_: Any, **__: Any) -> list[tuple[Any, ...]]:
        return lookups.pop() if lookups else _addresses("10.0.0.5")

    with (
        _ssrf_level(SSRFProtectionLevel.VALIDATE_ALL),
        patch("onyx.utils.url.socket.getaddrinfo", side_effect=_resolve),
    ):
        connector.load_credentials(CREDENTIALS)
        assert connector.s3_client is not None
        with pytest.raises(SSRFException, match="10.0.0.5"):
            connector.s3_client.list_objects_v2(Bucket="docs", MaxKeys=1)


def test_endpoint_that_boto3_cannot_use_is_a_validation_error() -> None:
    connector = _make_connector(endpoint_url="http://my_store.example.edu")

    with (
        _ssrf_level(SSRFProtectionLevel.VALIDATE_ALL),
        patch("onyx.utils.url.socket.getaddrinfo", side_effect=socket.gaierror),
        pytest.raises(ConnectorValidationError, match="not an endpoint Onyx can use"),
    ):
        connector.load_credentials(CREDENTIALS)


def test_rejected_key_advice_does_not_mention_aws_regions() -> None:
    connector = _make_connector()
    connector.s3_client = MagicMock()
    connector.s3_client.list_objects_v2.side_effect = ClientError(
        error_response=cast(
            Any,
            {
                "Error": {"Code": "InvalidAccessKeyId"},
                "ResponseMetadata": {"HTTPStatusCode": 403},
            },
        ),
        operation_name="ListObjectsV2",
    )

    with pytest.raises(CredentialExpiredError) as rejected:
        connector.validate_connector_settings()

    assert "access key" in str(rejected.value)
    assert "GovCloud" not in str(rejected.value)


def test_refusal_when_the_connection_opens_is_a_validation_error() -> None:
    connector = _make_connector()
    connector.s3_client = MagicMock()
    connector.s3_client.list_objects_v2.side_effect = SSRFException(
        "Hostname 'objects.example.edu' resolves to internal/private IP address."
    )

    with (
        _ssrf_level(SSRFProtectionLevel.VALIDATE_ALL),
        pytest.raises(ConnectorValidationError, match="SSRF protection level"),
    ):
        connector.validate_connector_settings()


def _stubbed_client() -> tuple[Any, Stubber]:
    client = boto3.client(
        "s3",
        endpoint_url=ENDPOINT,
        aws_access_key_id="fake-key",
        aws_secret_access_key="fake-secret",
        region_name="us-east-1",
    )
    return client, Stubber(client)


def test_listing_continues_with_list_objects_when_a_page_has_no_token() -> None:
    """A store without ListObjectsV2 paging truncates a page and gives no
    token. boto3 would end the listing there as if the bucket held no more."""
    connector = _make_connector()
    connector.s3_client, stub = _stubbed_client()
    stub.add_response(
        "list_objects_v2",
        {
            "IsTruncated": True,
            "Contents": [{"Key": "a.txt", "Size": 1}, {"Key": "b.txt", "Size": 1}],
        },
        {"Bucket": "docs", "Prefix": ""},
    )
    stub.add_response(
        "list_objects",
        {"IsTruncated": True, "Contents": [{"Key": "c.txt", "Size": 1}]},
        {"Bucket": "docs", "Prefix": "", "Marker": "b.txt"},
    )
    stub.add_response(
        "list_objects",
        {"IsTruncated": False, "Contents": [{"Key": "d.txt", "Size": 1}]},
        {"Bucket": "docs", "Prefix": "", "Marker": "c.txt"},
    )

    with stub:
        listed = [
            doc.id.rsplit(":", 1)[1]
            for batch in connector.retrieve_all_slim_docs()
            for doc in batch
            if isinstance(doc, SlimDocument)
        ]

    assert listed == ["a.txt", "b.txt", "c.txt", "d.txt"]
    stub.assert_no_pending_responses()


def test_listing_with_tokens_does_not_use_list_objects() -> None:
    connector = _make_connector()
    connector.s3_client, stub = _stubbed_client()
    stub.add_response(
        "list_objects_v2",
        {
            "IsTruncated": True,
            "NextContinuationToken": "next",
            "Contents": [{"Key": "a.txt", "Size": 1}],
        },
        {"Bucket": "docs", "Prefix": ""},
    )
    stub.add_response(
        "list_objects_v2",
        {"IsTruncated": False, "Contents": [{"Key": "b.txt", "Size": 1}]},
        {"Bucket": "docs", "Prefix": "", "ContinuationToken": "next"},
    )

    with stub:
        pages = list(connector._iter_object_pages())

    assert [obj["Key"] for page in pages for obj in page] == ["a.txt", "b.txt"]
    stub.assert_no_pending_responses()


def test_truncated_page_with_no_object_and_no_token_fails_the_listing() -> None:
    connector = _make_connector()
    connector.s3_client, stub = _stubbed_client()
    stub.add_response(
        "list_objects_v2", {"IsTruncated": True}, {"Bucket": "docs", "Prefix": ""}
    )

    with stub, pytest.raises(ConnectorValidationError, match="cut the object listing"):
        list(connector.retrieve_all_slim_docs())


def test_virtual_hosted_style_addresses_the_bucket_as_a_subdomain() -> None:
    connector = BlobStorageConnector(
        bucket_type=BlobType.S3_COMPATIBLE.value,
        bucket_name="docs",
        endpoint_url="https://8.8.8.8:9000/gateway",
        virtual_hosted_style=True,
    )

    mock_client = _load_credentials(connector, CREDENTIALS)

    assert mock_client.call_args.kwargs["config"].s3 == {"addressing_style": "virtual"}
    assert (
        connector._get_blob_link("reports/q1 plan.pdf")
        == "https://docs.8.8.8.8:9000/gateway/reports/q1%20plan.pdf"
    )
    # The ids do not depend on the style, so a change of style keeps them.
    assert (
        connector._document_id("a.txt")
        == "BlobType.S3_COMPATIBLE:8.8.8.8:9000/gateway/docs:a.txt"
    )


def test_bucket_name_that_cannot_be_a_host_label_keeps_the_path_link() -> None:
    connector = BlobStorageConnector(
        bucket_type=BlobType.S3_COMPATIBLE.value,
        bucket_name="Dotted.Bucket",
        endpoint_url=ENDPOINT,
        virtual_hosted_style=True,
    )
    connector.s3_client = MagicMock()

    assert connector._get_blob_link("a.txt") == f"{ENDPOINT}/Dotted.Bucket/a.txt"


def test_other_bucket_types_refuse_virtual_hosted_style() -> None:
    connector = BlobStorageConnector(
        bucket_type=BlobType.S3.value, bucket_name="docs", virtual_hosted_style=True
    )

    with pytest.raises(
        ConnectorValidationError, match="can be set on the S3-compatible"
    ):
        _load_credentials(
            connector,
            {"aws_access_key_id": "fake-key", "aws_secret_access_key": "fake-secret"},
        )


def test_connection_failure_reads_as_unreachable() -> None:
    connector = _make_connector()
    connector.s3_client = MagicMock()
    connector.s3_client.list_objects_v2.side_effect = (
        requests.exceptions.ConnectionError("connection refused")
    )

    with pytest.raises(UnreachableValidationError, match=ENDPOINT):
        connector.validate_connector_settings()


def test_document_ids_and_links_carry_the_endpoint() -> None:
    connector = _make_connector(endpoint_url="https://Objects.example.edu:8443/")
    connector.s3_client = MagicMock()

    assert (
        connector._document_id("reports/q1 plan.pdf")
        == "BlobType.S3_COMPATIBLE:objects.example.edu:8443/docs:reports/q1 plan.pdf"
    )
    assert (
        connector._get_blob_link("reports/q1 plan.pdf")
        == "https://Objects.example.edu:8443/docs/reports/q1%20plan.pdf"
    )


def test_stores_on_two_paths_of_one_host_get_different_ids() -> None:
    team_a = _make_connector(endpoint_url="https://objects.example.edu/team-a/")
    team_b = _make_connector(endpoint_url="https://objects.example.edu/team-b")

    assert (
        team_a._document_id("a.txt")
        == "BlobType.S3_COMPATIBLE:objects.example.edu/team-a/docs:a.txt"
    )
    assert team_a._document_id("a.txt") != team_b._document_id("a.txt")


def test_amazon_s3_document_ids_are_unchanged() -> None:
    connector = _make_connector(endpoint_url=None, bucket_type=BlobType.S3)

    assert connector._document_id("a/b.txt") == "BlobType.S3:docs:a/b.txt"


@pytest.mark.parametrize("blank", ["", "   "])
def test_config_reads_a_blank_endpoint_as_unset(blank: str) -> None:
    config = BlobStorageConnectorConfig(
        bucket_type=BlobType.S3_COMPATIBLE, bucket_name="docs", endpoint_url=blank
    )

    assert config.endpoint_url is None


def test_config_normalizes_the_endpoint() -> None:
    config = BlobStorageConnectorConfig(
        bucket_type=BlobType.S3_COMPATIBLE,
        bucket_name="docs",
        endpoint_url=f" {ENDPOINT}/ ",
    )

    assert config.endpoint_url == ENDPOINT


@pytest.mark.parametrize(
    "endpoint_url",
    [
        "objects.example.edu",
        "ftp://objects.example.edu",
        "https://user:secret@objects.example.edu",
        "https://objects.example.edu?x=1",
        "https://objects.example.edu#",
        "https://objects.example.edu:99999",
    ],
)
def test_config_rejects_a_malformed_endpoint(endpoint_url: str) -> None:
    with pytest.raises(ValidationError, match=ENDPOINT_URL_FORMAT_ERROR):
        BlobStorageConnectorConfig(
            bucket_type=BlobType.S3_COMPATIBLE,
            bucket_name="docs",
            endpoint_url=endpoint_url,
        )
