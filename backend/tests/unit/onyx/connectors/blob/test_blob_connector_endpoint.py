import socket
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, cast
from unittest.mock import MagicMock, patch

import pytest
import requests
from botocore.exceptions import ClientError
from botocore.stub import Stubber
from pydantic import ValidationError

from onyx.configs.app_configs import S3_FILE_STORE_BUCKET_NAME
from onyx.configs.constants import BlobType, FileStoreType
from onyx.connectors.blob.config import (
    ENDPOINT_URL_FORMAT_ERROR,
    BlobStorageConnectorConfig,
    BlobStorageCredentialBinding,
)
from onyx.connectors.blob.connector import BlobStorageConnector
from onyx.connectors.config_diff import classify_config_change
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    UnreachableValidationError,
)
from onyx.connectors.models import ConnectorMissingCredentialError
from onyx.server.security.models import SSRFProtectionLevel
from onyx.utils.url import SSRFException

ENDPOINT = "https://objects.example.edu"
CREDENTIALS: dict[str, Any] = {
    "aws_access_key_id": "fake-key",
    "aws_secret_access_key": "fake-secret",
}


def _make_connector(
    endpoint_url: str | None = ENDPOINT,
    region_name: str | None = None,
    bucket_type: BlobType = BlobType.S3,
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


@pytest.mark.parametrize("virtual_hosted_style", [False, True])
def test_without_an_endpoint_the_connector_reads_amazon_s3(
    virtual_hosted_style: bool,
) -> None:
    """The form keeps the value of the style switch when the endpoint is
    cleared, so the switch alone changes nothing."""
    connector = BlobStorageConnector(
        bucket_type=BlobType.S3.value,
        bucket_name="docs",
        region_name="us-west-2",
        endpoint_url="  ",
        virtual_hosted_style=virtual_hosted_style,
    )

    with patch.object(BlobStorageConnector, "_detect_bucket_region"):
        connector.load_credentials(CREDENTIALS)

    assert connector.s3_client is not None
    assert connector.s3_client.meta.endpoint_url == "https://s3.us-west-2.amazonaws.com"
    assert connector._get_blob_link("a.txt") == (
        "https://s3.console.aws.amazon.com/s3/object/docs?region=us-west-2&prefix=a.txt"
    )


def test_both_keys_are_required() -> None:
    connector = _make_connector()

    with pytest.raises(ConnectorMissingCredentialError):
        _load_credentials(connector, {"aws_access_key_id": "fake-key"})


@pytest.mark.parametrize(
    "credentials",
    [
        {
            "authentication_method": "iam_role",
            "aws_role_arn": "arn:aws:iam::123456789012:role/onyx",
        },
        {"authentication_method": "assume_role"},
    ],
)
def test_endpoint_refuses_the_role_methods(credentials: dict[str, Any]) -> None:
    """A role would send the session token of Onyx's own AWS identity to the
    endpoint."""
    connector = _make_connector()

    with (
        patch("onyx.connectors.blob.connector.boto3.client") as mock_client,
        pytest.raises(ConnectorValidationError, match="access key and secret"),
    ):
        connector.load_credentials(credentials)

    mock_client.assert_not_called()


@pytest.mark.parametrize(
    "bucket_type, credentials",
    [
        (
            BlobType.R2,
            {
                "r2_access_key_id": "fake-key",
                "r2_secret_access_key": "fake-secret",
                "account_id": "fake-account",
            },
        ),
        (
            BlobType.GOOGLE_CLOUD_STORAGE,
            {"access_key_id": "fake-key", "secret_access_key": "fake-secret"},
        ),
    ],
)
def test_other_bucket_types_refuse_an_endpoint(
    bucket_type: BlobType, credentials: dict[str, Any]
) -> None:
    connector = _make_connector(bucket_type=bucket_type)

    with pytest.raises(ConnectorValidationError, match="on the S3 connector only"):
        _load_credentials(connector, credentials)


@pytest.mark.parametrize(
    "bucket_name, refusal",
    [
        ("arn:aws:s3::123456789012:accesspoint/alias.mrap", "not an ARN"),
        (S3_FILE_STORE_BUCKET_NAME, "its own file store"),
    ],
)
def test_endpoint_refuses_a_bucket_that_is_not_the_admins_to_read(
    bucket_name: str, refusal: str
) -> None:
    """An ARN sends the request to an AWS host instead of the endpoint, and
    the file store bucket holds every user's uploaded files."""
    connector = BlobStorageConnector(
        bucket_type=BlobType.S3.value, bucket_name=bucket_name, endpoint_url=ENDPOINT
    )

    with (
        patch("onyx.connectors.blob.connector.FILE_STORE_BACKEND", FileStoreType.S3),
        pytest.raises(ConnectorValidationError, match=refusal),
    ):
        _load_credentials(connector, CREDENTIALS)


def test_file_store_bucket_name_is_free_when_the_file_store_is_not_on_s3() -> None:
    connector = BlobStorageConnector(
        bucket_type=BlobType.S3.value,
        bucket_name=S3_FILE_STORE_BUCKET_NAME,
        endpoint_url=ENDPOINT,
    )

    with patch(
        "onyx.connectors.blob.connector.FILE_STORE_BACKEND", FileStoreType.POSTGRES
    ):
        mock_client = _load_credentials(connector, CREDENTIALS)

    mock_client.assert_called_once()


def test_multi_tenant_refuses_an_endpoint() -> None:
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


def _real_client(
    endpoint_url: str = ENDPOINT,
    bucket_name: str = "docs",
    virtual_hosted_style: bool = False,
) -> BlobStorageConnector:
    """A connector with a real boto3 client, which builds URLs and sends
    nothing until a request is made."""
    connector = BlobStorageConnector(
        bucket_type=BlobType.S3.value,
        bucket_name=bucket_name,
        endpoint_url=endpoint_url,
        virtual_hosted_style=virtual_hosted_style,
    )
    with (
        _ssrf_level(SSRFProtectionLevel.VALIDATE_LLM),
        patch("onyx.utils.url.socket.getaddrinfo", side_effect=socket.gaierror),
    ):
        connector.load_credentials(CREDENTIALS)
    return connector


def _listed_keys(connector: BlobStorageConnector) -> list[str]:
    return [obj["Key"] for page in connector._iter_object_pages() for obj in page]


def _object(key: str) -> dict[str, Any]:
    return {"Key": key, "Size": 1}


def _stubbed(connector: BlobStorageConnector) -> Stubber:
    assert connector.s3_client is not None
    return Stubber(connector.s3_client)


LISTING: dict[str, Any] = {"Bucket": "docs", "Prefix": ""}
TRUNCATED_WITHOUT_TOKEN: dict[str, Any] = {
    "IsTruncated": True,
    "Contents": [_object("a.txt"), _object("b.txt")],
}


def test_listing_follows_continuation_tokens() -> None:
    connector = _real_client()
    stub = _stubbed(connector)
    stub.add_response(
        "list_objects_v2",
        {
            "IsTruncated": True,
            "NextContinuationToken": "next",
            "Contents": [_object("a.txt")],
        },
        LISTING,
    )
    stub.add_response(
        "list_objects_v2",
        {"IsTruncated": False, "Contents": [_object("b.txt")]},
        {**LISTING, "ContinuationToken": "next"},
    )

    with stub:
        assert _listed_keys(connector) == ["a.txt", "b.txt"]
    stub.assert_no_pending_responses()


def test_listing_continues_with_list_objects_when_a_page_has_no_token() -> None:
    """A store without ListObjectsV2 paging truncates a page and gives no
    token. boto3 would end the listing there as if the bucket held no more.
    Each further page starts at the last listed key, not at the store's own
    next marker."""
    connector = _real_client()
    stub = _stubbed(connector)
    stub.add_response("list_objects_v2", TRUNCATED_WITHOUT_TOKEN, LISTING)
    stub.add_response(
        "list_objects",
        {"IsTruncated": True, "NextMarker": "zzz", "Contents": [_object("c.txt")]},
        {**LISTING, "Marker": "b.txt"},
    )
    stub.add_response(
        "list_objects",
        {"IsTruncated": False, "Contents": [_object("d.txt")]},
        {**LISTING, "Marker": "c.txt"},
    )

    with stub:
        assert _listed_keys(connector) == ["a.txt", "b.txt", "c.txt", "d.txt"]
    stub.assert_no_pending_responses()


@pytest.mark.parametrize(
    "stuck_page",
    [
        {"IsTruncated": True},
        {"IsTruncated": True, "Contents": [_object("b.txt")]},
    ],
)
def test_listing_that_cannot_continue_fails(stuck_page: dict[str, Any]) -> None:
    """A short listing would read as deleted objects in a prune."""
    connector = _real_client()
    stub = _stubbed(connector)
    stub.add_response("list_objects_v2", TRUNCATED_WITHOUT_TOKEN, LISTING)
    stub.add_response("list_objects", stuck_page, {**LISTING, "Marker": "b.txt"})

    with stub, pytest.raises(ConnectorValidationError, match="cut the object listing"):
        list(connector.retrieve_all_slim_docs())


NOT_A_LISTING = "did not answer with an S3 object listing"


def test_first_answer_that_is_not_a_listing_fails() -> None:
    """A console or a sign-in page answers 200 with no listing. Read as an
    empty bucket, it would let a prune delete every document."""
    connector = _real_client()
    stub = _stubbed(connector)
    stub.add_response("list_objects_v2", {}, LISTING)

    with stub, pytest.raises(ConnectorValidationError, match=NOT_A_LISTING):
        list(connector.retrieve_all_slim_docs())


def test_later_answer_that_is_not_a_listing_fails() -> None:
    connector = _real_client()
    stub = _stubbed(connector)
    stub.add_response("list_objects_v2", TRUNCATED_WITHOUT_TOKEN, LISTING)
    stub.add_response("list_objects", {}, {**LISTING, "Marker": "b.txt"})

    with stub, pytest.raises(ConnectorValidationError, match=NOT_A_LISTING):
        list(connector.retrieve_all_slim_docs())


def test_check_fails_on_an_answer_that_is_not_a_listing() -> None:
    connector = _make_connector()
    connector.s3_client = MagicMock()
    connector.s3_client.list_objects_v2.return_value = {
        "ResponseMetadata": {"HTTPStatusCode": 200}
    }

    with pytest.raises(ConnectorValidationError, match=NOT_A_LISTING):
        connector.validate_connector_settings()


def test_truncated_first_page_with_no_object_and_no_token_fails() -> None:
    connector = _real_client()
    stub = _stubbed(connector)
    stub.add_response("list_objects_v2", {"IsTruncated": True}, LISTING)

    with stub, pytest.raises(ConnectorValidationError, match="cut the object listing"):
        list(connector.retrieve_all_slim_docs())


@pytest.mark.parametrize(
    "endpoint_url, bucket_name, virtual_hosted_style, expected_link",
    [
        (
            "https://Objects.example.edu:8443/",
            "docs",
            False,
            "https://Objects.example.edu:8443/docs/reports/q1%20plan.pdf",
        ),
        (
            "https://objects.example.edu/gateway",
            "docs",
            True,
            "https://docs.objects.example.edu/gateway/reports/q1%20plan.pdf",
        ),
        # boto3 keeps the path form where a bucket subdomain cannot work.
        (
            "https://8.8.8.8:9000",
            "docs",
            True,
            "https://8.8.8.8:9000/docs/reports/q1%20plan.pdf",
        ),
        (
            ENDPOINT,
            "dotted.bucket",
            True,
            f"{ENDPOINT}/dotted.bucket/reports/q1%20plan.pdf",
        ),
    ],
)
def test_link_is_the_object_url_that_boto3_requests(
    endpoint_url: str, bucket_name: str, virtual_hosted_style: bool, expected_link: str
) -> None:
    connector = _real_client(endpoint_url, bucket_name, virtual_hosted_style)

    assert connector._get_blob_link("reports/q1 plan.pdf") == expected_link


def test_virtual_hosted_style_reaches_boto3_and_keeps_the_ids() -> None:
    connector = BlobStorageConnector(
        bucket_type=BlobType.S3.value,
        bucket_name="docs",
        endpoint_url="https://8.8.8.8:9000/gateway",
        virtual_hosted_style=True,
    )

    mock_client = _load_credentials(connector, CREDENTIALS)

    assert mock_client.call_args.kwargs["config"].s3 == {"addressing_style": "virtual"}
    # The ids do not depend on the style, so a change of style keeps them.
    assert (
        connector._document_id("a.txt") == "BlobType.S3:8.8.8.8:9000/gateway/docs:a.txt"
    )


def test_connection_failure_reads_as_unreachable() -> None:
    connector = _make_connector()
    connector.s3_client = MagicMock()
    connector.s3_client.list_objects_v2.side_effect = (
        requests.exceptions.ConnectionError("connection refused")
    )

    with pytest.raises(UnreachableValidationError, match=ENDPOINT):
        connector.validate_connector_settings()


def test_document_ids_carry_the_endpoint() -> None:
    connector = _make_connector(endpoint_url="https://Objects.example.edu:8443/")

    assert (
        connector._document_id("reports/q1 plan.pdf")
        == "BlobType.S3:objects.example.edu:8443/docs:reports/q1 plan.pdf"
    )


def test_stores_on_two_paths_of_one_host_get_different_ids() -> None:
    team_a = _make_connector(endpoint_url="https://objects.example.edu/team-a/")
    team_b = _make_connector(endpoint_url="https://objects.example.edu/team-b")

    assert (
        team_a._document_id("a.txt")
        == "BlobType.S3:objects.example.edu/team-a/docs:a.txt"
    )
    assert team_a._document_id("a.txt") != team_b._document_id("a.txt")


def test_amazon_s3_document_ids_are_unchanged() -> None:
    connector = _make_connector(endpoint_url=None)

    assert connector._document_id("a/b.txt") == "BlobType.S3:docs:a/b.txt"


# An Amazon S3 connector that exists already has none of the new keys.
SAVED_AMAZON_CONFIG: dict[str, Any] = {
    "bucket_type": "s3",
    "bucket_name": "docs",
    "prefix": "reports/",
}


def _is_no_change(saved: dict[str, Any], proposed: dict[str, Any]) -> bool:
    """Whether an edit plans nothing and a shared credential still matches."""
    return (
        classify_config_change(BlobStorageConnectorConfig, saved, proposed) == []
        and BlobStorageCredentialBinding.model_validate(proposed).comparison_values()
        == BlobStorageCredentialBinding.model_validate(saved).comparison_values()
    )


def test_config_saved_before_the_endpoint_fields_is_still_valid() -> None:
    config = BlobStorageConnectorConfig.model_validate(SAVED_AMAZON_CONFIG)

    assert config.endpoint_url is None
    assert config.virtual_hosted_style is False


@pytest.mark.parametrize(
    "form_values",
    [
        {"endpoint_url": "", "virtual_hosted_style": False},
        # The switch was turned on, then the endpoint was cleared.
        {"endpoint_url": "", "virtual_hosted_style": True},
    ],
)
def test_edit_form_of_a_saved_amazon_connector_proposes_no_change(
    form_values: dict[str, Any],
) -> None:
    assert _is_no_change(SAVED_AMAZON_CONFIG, {**SAVED_AMAZON_CONFIG, **form_values})


def test_respelled_endpoint_host_is_no_change() -> None:
    saved = {**SAVED_AMAZON_CONFIG, "endpoint_url": "https://S3.Example.edu/Gateway"}
    proposed = {**saved, "endpoint_url": "HTTPS://s3.example.edu/Gateway/"}

    assert _is_no_change(saved, proposed)
    assert (
        BlobStorageConnectorConfig.model_validate(saved).endpoint_url
        == "https://s3.example.edu/Gateway"
    )


def test_style_switch_counts_with_an_endpoint() -> None:
    saved = {**SAVED_AMAZON_CONFIG, "endpoint_url": ENDPOINT}

    assert not _is_no_change(saved, {**saved, "virtual_hosted_style": True})


@pytest.mark.parametrize("blank", ["", "   "])
def test_config_reads_a_blank_endpoint_as_unset(blank: str) -> None:
    config = BlobStorageConnectorConfig(
        bucket_type=BlobType.S3, bucket_name="docs", endpoint_url=blank
    )

    assert config.endpoint_url is None


def test_config_normalizes_the_endpoint() -> None:
    config = BlobStorageConnectorConfig(
        bucket_type=BlobType.S3,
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
            bucket_type=BlobType.S3,
            bucket_name="docs",
            endpoint_url=endpoint_url,
        )
