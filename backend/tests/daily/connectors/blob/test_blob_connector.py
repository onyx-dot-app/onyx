import os
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, unquote, urlparse

import pytest

from onyx.configs.constants import BlobType
from onyx.connectors.blob.connector import BlobStorageConnector
from onyx.connectors.cross_connector_utils.tabular_section_utils import is_tabular_file
from onyx.connectors.models import Document, HierarchyNode, TabularSection, TextSection
from onyx.file_processing.extract_file_text import get_file_ext
from onyx.file_processing.file_types import OnyxFileExtensions
from tests.daily.connectors.utils import set_test_staging_callback
from tests.utils.secret_names import TestSecret

pytestmark = pytest.mark.secrets(
    TestSecret.AWS_ACCESS_KEY_ID_DAILY_CONNECTOR_TESTS,
    TestSecret.AWS_SECRET_ACCESS_KEY_DAILY_CONNECTOR_TESTS,
    TestSecret.R2_ACCESS_KEY_ID_DAILY_CONNECTOR_TESTS,
    TestSecret.R2_SECRET_ACCESS_KEY_DAILY_CONNECTOR_TESTS,
    TestSecret.GCS_ACCESS_KEY_ID_DAILY_CONNECTOR_TESTS,
    TestSecret.GCS_SECRET_ACCESS_KEY_DAILY_CONNECTOR_TESTS,
)


@pytest.fixture
def blob_connector(
    request: pytest.FixtureRequest,
    test_secrets: dict[TestSecret, str],
) -> BlobStorageConnector:
    """Fixture requires (BlobType, bucket_name) and optional init kwargs.

    Param format: (BlobType, bucket_name, {optional init kwargs})
    - The 3rd element is optional and, if provided, must be a dict.
    - Extra kwargs are passed to BlobStorageConnector.__init__.

    Example:
      @pytest.mark.parametrize(
          "blob_connector",
          [(BlobType.S3, "my-bucket"), (BlobType.S3, "my-bucket", {"prefix": "foo/"})],
          indirect=True,
      )
    """
    try:
        bucket_type, bucket_name, *rest = request.param
    except Exception as e:
        raise AssertionError(
            "blob_connector requires (BlobType, bucket_name, [init_kwargs])"
        ) from e

    init_kwargs = rest[0] if rest else {}
    if rest and not isinstance(init_kwargs, dict):
        raise AssertionError("init_kwargs must be a dict if provided")

    if not isinstance(bucket_type, BlobType):
        bucket_type = BlobType(bucket_type)

    connector = BlobStorageConnector(
        bucket_type=bucket_type, bucket_name=bucket_name, **init_kwargs
    )

    if bucket_type == BlobType.S3:
        creds = {
            "aws_access_key_id": test_secrets[
                TestSecret.AWS_ACCESS_KEY_ID_DAILY_CONNECTOR_TESTS
            ],
            "aws_secret_access_key": test_secrets[
                TestSecret.AWS_SECRET_ACCESS_KEY_DAILY_CONNECTOR_TESTS
            ],
        }
    elif bucket_type == BlobType.R2:
        creds = {
            "account_id": os.environ["R2_ACCOUNT_ID_DAILY_CONNECTOR_TESTS"],
            "r2_access_key_id": test_secrets[
                TestSecret.R2_ACCESS_KEY_ID_DAILY_CONNECTOR_TESTS
            ],
            "r2_secret_access_key": test_secrets[
                TestSecret.R2_SECRET_ACCESS_KEY_DAILY_CONNECTOR_TESTS
            ],
        }
    elif bucket_type == BlobType.GOOGLE_CLOUD_STORAGE:
        creds = {
            "access_key_id": test_secrets[
                TestSecret.GCS_ACCESS_KEY_ID_DAILY_CONNECTOR_TESTS
            ],
            "secret_access_key": test_secrets[
                TestSecret.GCS_SECRET_ACCESS_KEY_DAILY_CONNECTOR_TESTS
            ],
        }
    else:
        # Until we figure out the Oracle log in, this fixture only supports S3, R2, and GCS.
        raise AssertionError(f"Unsupported bucket type: {bucket_type}")

    connector.load_credentials(creds)
    return connector


def _s3_compatible_twin(
    dedicated: BlobStorageConnector,
    test_secrets: dict[TestSecret, str],
    virtual_hosted_style: bool,
) -> BlobStorageConnector:
    """The S3-compatible connector for the bucket of ``dedicated``, on the same
    endpoint and with the same keys."""
    assert dedicated.s3_client is not None
    endpoint_url: str = dedicated.s3_client.meta.endpoint_url
    if dedicated.bucket_type == BlobType.S3:
        # The client of the Amazon S3 connector has the global endpoint.
        endpoint_url = f"https://s3.{dedicated.bucket_region}.amazonaws.com"
        access_key = test_secrets[TestSecret.AWS_ACCESS_KEY_ID_DAILY_CONNECTOR_TESTS]
        secret_key = test_secrets[
            TestSecret.AWS_SECRET_ACCESS_KEY_DAILY_CONNECTOR_TESTS
        ]
    elif dedicated.bucket_type == BlobType.R2:
        access_key = test_secrets[TestSecret.R2_ACCESS_KEY_ID_DAILY_CONNECTOR_TESTS]
        secret_key = test_secrets[TestSecret.R2_SECRET_ACCESS_KEY_DAILY_CONNECTOR_TESTS]
    else:
        access_key = test_secrets[TestSecret.GCS_ACCESS_KEY_ID_DAILY_CONNECTOR_TESTS]
        secret_key = test_secrets[
            TestSecret.GCS_SECRET_ACCESS_KEY_DAILY_CONNECTOR_TESTS
        ]

    twin = BlobStorageConnector(
        bucket_type=BlobType.S3_COMPATIBLE,
        bucket_name=dedicated.bucket_name,
        endpoint_url=endpoint_url,
        virtual_hosted_style=virtual_hosted_style,
    )
    twin.load_credentials(
        {"access_key_id": access_key, "secret_access_key": secret_key}
    )
    return twin


def _indexed(connector: BlobStorageConnector) -> list[Document]:
    return [
        doc
        for doc_batch in connector.load_from_state()
        for doc in doc_batch
        if not isinstance(doc, HierarchyNode)
    ]


def _content(
    documents: list[Document], staged_csvs: dict[str, bytes]
) -> list[tuple[str, str | None, int | None, str | bytes]]:
    """What each document holds, without the ids and links that differ by
    connector type."""
    content: list[tuple[str, str | None, int | None, str | bytes]] = []
    for doc in documents:
        section = doc.sections[0]
        if isinstance(section, TabularSection):
            body: str | bytes = staged_csvs[section.csv_file_id]
        else:
            assert isinstance(section, TextSection)
            body = section.text
        content.append(
            (doc.semantic_identifier, doc.source_mime_type, doc.source_size_bytes, body)
        )
    return sorted(content, key=repr)


@patch(
    "onyx.file_processing.extract_file_text.get_unstructured_api_key",
    return_value=None,
)
@pytest.mark.parametrize(
    "blob_connector", [(BlobType.S3, "onyx-connector-tests")], indirect=True
)
def test_blob_s3_connector(
    mock_get_api_key: MagicMock,  # noqa: ARG001
    blob_connector: BlobStorageConnector,
) -> None:
    """
    Plain and document file types should be fully indexed.

    Multimedia and unknown file types will be indexed be skipped unless `set_allow_images`
    is called with `True`.

    This is intentional in order to allow searching by just the title even if we can't
    index the file content.
    """
    staged_csvs = set_test_staging_callback(blob_connector)
    all_docs: list[Document] = []
    document_batches = blob_connector.load_from_state()
    for doc_batch in document_batches:
        for doc in doc_batch:
            if isinstance(doc, HierarchyNode):
                continue
            all_docs.append(doc)

    assert len(all_docs) == 15

    for doc in all_docs:
        section = doc.sections[0]

        if is_tabular_file(doc.semantic_identifier):
            assert isinstance(section, TabularSection)
            assert section.csv_file_id
            assert len(staged_csvs[section.csv_file_id]) > 0
            continue

        assert isinstance(section, TextSection)
        file_extension = get_file_ext(doc.semantic_identifier)
        if file_extension in OnyxFileExtensions.TEXT_AND_DOCUMENT_EXTENSIONS:
            assert len(section.text) > 0
        else:
            assert len(section.text) == 0


@patch(
    "onyx.file_processing.extract_file_text.get_unstructured_api_key",
    return_value=None,
)
@pytest.mark.parametrize(
    "blob_connector", [(BlobType.S3, "s3-role-connector-test")], indirect=True
)
def test_blob_s3_cross_region_and_citation_link(
    mock_get_api_key: MagicMock,  # noqa: ARG001
    blob_connector: BlobStorageConnector,
) -> None:
    """Buckets in a different region should be accessible and links should reflect the correct region.

    Validates that using the same credentials we can access a bucket in a
    different AWS region and that the generated object URL includes the bucket's
    region and is a valid S3 dashboard URL.
    """

    assert blob_connector.bucket_region == "ap-south-1"

    all_docs: list[Document] = []
    for doc_batch in blob_connector.load_from_state():
        all_docs.extend(
            [doc for doc in doc_batch if not isinstance(doc, HierarchyNode)]
        )

    assert len(all_docs) == 1
    doc = all_docs[0]
    assert doc.semantic_identifier == "Chapter 6.pdf"
    assert doc.source_mime_type == "application/pdf"
    assert doc.source_size_bytes is not None and doc.source_size_bytes > 0

    assert len(doc.sections) >= 1
    link = doc.sections[0].link
    assert link is not None and isinstance(link, str) and len(link) > 0

    parsed = urlparse(link)
    assert parsed.netloc == "s3.console.aws.amazon.com"
    assert parsed.path == "/s3/object/s3-role-connector-test"

    query = parse_qs(parsed.query)
    assert query.get("region") == ["ap-south-1"]
    assert "prefix" in query and len(query["prefix"]) == 1
    prefix_val = query["prefix"][0]
    decoded_prefix = unquote(prefix_val)
    assert decoded_prefix == "Chapter 6.pdf" or decoded_prefix.endswith(
        "/Chapter 6.pdf"
    )


@patch(
    "onyx.file_processing.extract_file_text.get_unstructured_api_key",
    return_value=None,
)
@pytest.mark.parametrize(
    "blob_connector", [(BlobType.R2, "asia-pacific-bucket")], indirect=True
)
def test_blob_r2_connector(
    mock_get_api_key: MagicMock,  # noqa: ARG001
    blob_connector: BlobStorageConnector,
) -> None:
    """Validate basic R2 connector creation and document loading"""

    all_docs: list[Document] = []
    for doc_batch in blob_connector.load_from_state():
        all_docs.extend(
            [doc for doc in doc_batch if not isinstance(doc, HierarchyNode)]
        )

    assert len(all_docs) >= 1
    doc = all_docs[0]
    assert len(doc.sections) >= 1


@patch(
    "onyx.file_processing.extract_file_text.get_unstructured_api_key",
    return_value=None,
)
@pytest.mark.parametrize(
    "blob_connector",
    [(BlobType.R2, "onyx-daily-connector-tests", {"european_residency": True})],
    indirect=True,
)
def test_blob_r2_eu_residency_connector(
    mock_get_api_key: MagicMock,  # noqa: ARG001
    blob_connector: BlobStorageConnector,
) -> None:
    """Validate R2 connector with European residency setting"""

    all_docs: list[Document] = []
    for doc_batch in blob_connector.load_from_state():
        all_docs.extend(
            [doc for doc in doc_batch if not isinstance(doc, HierarchyNode)]
        )

    assert len(all_docs) >= 1
    doc = all_docs[0]
    assert len(doc.sections) >= 1


@patch(
    "onyx.file_processing.extract_file_text.get_unstructured_api_key",
    return_value=None,
)
@pytest.mark.parametrize(
    "blob_connector", [(BlobType.GOOGLE_CLOUD_STORAGE, "onyx-test-1")], indirect=True
)
def test_blob_gcs_connector(
    mock_get_api_key: MagicMock,  # noqa: ARG001
    blob_connector: BlobStorageConnector,
) -> None:
    all_docs: list[Document] = []
    for doc_batch in blob_connector.load_from_state():
        all_docs.extend(
            [doc for doc in doc_batch if not isinstance(doc, HierarchyNode)]
        )

    assert len(all_docs) >= 1
    doc = all_docs[0]
    assert len(doc.sections) >= 1


@patch(
    "onyx.file_processing.extract_file_text.get_unstructured_api_key",
    return_value=None,
)
@pytest.mark.parametrize(
    "blob_connector",
    [
        (BlobType.S3, "onyx-connector-tests"),
        (BlobType.R2, "asia-pacific-bucket"),
        (BlobType.R2, "onyx-daily-connector-tests", {"european_residency": True}),
        (BlobType.GOOGLE_CLOUD_STORAGE, "onyx-test-1"),
    ],
    indirect=True,
)
@pytest.mark.parametrize("virtual_hosted_style", [False, True])
def test_s3_compatible_connector_matches_the_dedicated_connector(
    mock_get_api_key: MagicMock,  # noqa: ARG001
    blob_connector: BlobStorageConnector,
    test_secrets: dict[TestSecret, str],
    virtual_hosted_style: bool,
) -> None:
    """Amazon S3, Cloudflare R2 and Google Cloud Storage each have their own
    connector. Pointed at the same endpoint, the S3-compatible connector must
    index the same documents with the same content, in both addressing styles."""
    twin = _s3_compatible_twin(blob_connector, test_secrets, virtual_hosted_style)
    twin.validate_connector_settings()

    # The callback must be in place before the documents load.
    expected_csvs = set_test_staging_callback(blob_connector)
    dedicated_documents = _indexed(blob_connector)
    expected = _content(dedicated_documents, expected_csvs)
    twin_csvs = set_test_staging_callback(twin)
    twin_documents = _indexed(twin)
    assert len(expected) >= 1
    assert _content(twin_documents, twin_csvs) == expected

    assert twin.endpoint_url is not None
    host = urlparse(twin.endpoint_url).netloc
    id_prefix = f"{BlobType.S3_COMPATIBLE}:{host}/{twin.bucket_name}:"
    link_prefix = (
        f"https://{twin.bucket_name}.{host}/"
        if virtual_hosted_style
        else f"{twin.endpoint_url}/{twin.bucket_name}/"
    )
    # A file can name its own link in its Onyx metadata. Both connectors keep it.
    links_from_metadata = {doc.sections[0].link for doc in dedicated_documents}
    for doc in twin_documents:
        assert doc.id.startswith(id_prefix)
        link = doc.sections[0].link
        assert link is not None
        assert link in links_from_metadata or link.startswith(link_prefix)
