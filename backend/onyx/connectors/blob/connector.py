import os
import time
from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime, timezone
from numbers import Integral
from typing import TYPE_CHECKING, Any, Optional
from urllib.parse import quote, urlparse

import boto3
import requests
from botocore.awsrequest import AWSPreparedRequest, AWSResponse
from botocore.client import Config
from botocore.compat import HTTPHeaders
from botocore.credentials import RefreshableCredentials
from botocore.exceptions import ClientError, NoCredentialsError, PartialCredentialsError
from botocore.session import get_session
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from onyx.configs.app_configs import (
    BLOB_STORAGE_SIZE_THRESHOLD,
    FILE_STORE_BACKEND,
    INDEX_BATCH_SIZE,
    S3_FILE_STORE_BUCKET_NAME,
)
from onyx.configs.constants import BlobType, DocumentSource, FileStoreType
from onyx.connectors.blob.config import normalize_endpoint_url
from onyx.connectors.cross_connector_utils.storage_file_document import (
    build_storage_file_document,
)
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
    UnexpectedValidationError,
    UnreachableValidationError,
)
from onyx.connectors.interfaces import (
    GenerateDocumentsOutput,
    GenerateSlimDocumentOutput,
    LoadConnector,
    PollConnector,
    SecondsSinceUnixEpoch,
    SlimConnector,
)
from onyx.connectors.models import (
    ConnectorMissingCredentialError,
    Document,
    HierarchyNode,
    SlimDocument,
    TextSection,
)
from onyx.connectors.outbound_http import (
    connector_http_session,
    connector_outbound_params,
    validate_connector_url,
)
from onyx.file_processing.extract_file_text import get_file_ext
from onyx.file_processing.file_types import OnyxFileExtensions
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface
from onyx.utils.logger import setup_logger
from onyx.utils.url import SSRFException
from shared_configs.configs import MULTI_TENANT

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

logger = setup_logger()


DOWNLOAD_CHUNK_SIZE = 1024 * 1024
SIZE_THRESHOLD_BUFFER = 64
# SigV4 needs a region to sign with, and most S3-compatible stores accept any.
S3_COMPATIBLE_DEFAULT_REGION = "us-east-1"
S3_COMPATIBLE_CONNECT_TIMEOUT_SECONDS = 10
S3_COMPATIBLE_READ_TIMEOUT_SECONDS = 60
# A store sends at least one of these with every listing. A page that is not a
# listing, such as the HTML of a console or a sign-in page, has none.
LISTING_RESULT_FIELDS = frozenset({"Name", "IsTruncated", "KeyCount", "Contents"})


def _validate_endpoint_url(endpoint_url: str) -> None:
    """The usual store is on a private network, which a multi-tenant deployment
    must never reach. Elsewhere the SSRF protection level decides."""
    if MULTI_TENANT:
        raise ConnectorValidationError(
            "An endpoint URL is available on self-hosted Onyx only."
        )
    try:
        validate_connector_url(endpoint_url)
    except (SSRFException, ValueError) as e:
        raise _endpoint_refusal(endpoint_url, e) from e


def _endpoint_refusal(
    endpoint_url: str | None, error: Exception
) -> ConnectorValidationError:
    hint: str = (
        ""
        if connector_outbound_params().allow_private_network
        else " To reach a host on a private network, an operator must lower "
        "the SSRF protection level in the security settings."
    )
    return ConnectorValidationError(
        f"Onyx may not connect to the endpoint '{endpoint_url}': "
        f"{str(error).rstrip('.')}.{hint}"
    )


def _file_objects(objects: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """``objects`` without the empty keys that stand for folders."""
    return [obj for obj in objects if not obj["Key"].endswith("/")]


def _send_through_ssrf_guard(client: "S3Client") -> None:
    """boto3 resolves the host again when it connects and checks nothing, so a
    name could pass the URL check and then lead to a private address. The
    guarded session checks the address that each connection uses."""
    session = requests.Session()
    # boto3 does not retry the connection errors of a session it does not own.
    # Status responses stay with boto3, which backs off on throttling itself.
    adapter = HTTPAdapter(
        max_retries=Retry(
            connect=3,
            read=2,
            status=0,
            redirect=0,
            other=0,
            backoff_factor=0.5,
            allowed_methods=("GET", "HEAD"),
            respect_retry_after_header=False,
        )
    )
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    connector_http_session(session)

    def send(request: AWSPreparedRequest, **_: Any) -> AWSResponse:
        prepared = requests.Request(
            request.method,
            request.url,
            headers=dict(request.headers.items()),
            data=request.body,
        ).prepare()
        # requests quotes the URL again, and the signature covers boto3's spelling.
        prepared.url = request.url
        response = session.send(
            prepared,
            allow_redirects=False,
            timeout=(
                S3_COMPATIBLE_CONNECT_TIMEOUT_SECONDS,
                S3_COMPATIBLE_READ_TIMEOUT_SECONDS,
            ),
            **session.merge_environment_settings(request.url, {}, True, None, None),
        )
        return AWSResponse(
            request.url,
            response.status_code,
            HTTPHeaders.from_pairs(response.headers.items()),
            response.raw,
        )

    # The stub types every handler as returning None. boto3 uses the response
    # that a before-send handler returns instead of sending the request.
    client.meta.events.register(
        "before-send.s3",
        send,  # ty: ignore[invalid-argument-type]
    )


class BlobStorageConnector(LoadConnector, PollConnector, SlimConnector):
    def __init__(
        self,
        bucket_type: str,
        bucket_name: str,
        prefix: str = "",
        batch_size: int = INDEX_BATCH_SIZE,
        european_residency: bool = False,
        region_name: str | None = None,
        endpoint_url: str | None = None,
        virtual_hosted_style: bool = False,
    ) -> None:
        self.bucket_type: BlobType = BlobType(bucket_type)
        self.bucket_name = bucket_name.strip()
        self.prefix = prefix if not prefix or prefix.endswith("/") else prefix + "/"
        self.batch_size = batch_size
        self.s3_client: Optional["S3Client"] = None
        self._allow_images: bool | None = None
        self.size_threshold: int | None = BLOB_STORAGE_SIZE_THRESHOLD
        self.bucket_region: Optional[str] = None
        self.european_residency: bool = european_residency
        # Explicit AWS region for the S3 (and STS) clients. Required for buckets in
        # non-default partitions (e.g. GovCloud's us-gov-west-1) — without it boto3
        # falls back to the commercial partition and credentials fail to validate.
        self.region_name: str | None = (
            region_name.strip() if region_name and region_name.strip() else None
        )
        self.endpoint_url: str | None = normalize_endpoint_url(endpoint_url)
        self.virtual_hosted_style: bool = virtual_hosted_style
        # Two stores can hold the same bucket name, so ids under a custom
        # endpoint carry its host, port and path.
        self._bucket_scope: str = self.bucket_name
        if self.endpoint_url:
            endpoint = urlparse(self.endpoint_url)
            self._bucket_scope = (
                f"{endpoint.netloc.lower()}{endpoint.path}/{self.bucket_name}"
            )

    def set_allow_images(  # ty: ignore[invalid-method-override]
        self, allow_images: bool
    ) -> None:
        """Set whether to process images in this connector."""
        logger.info("Setting allow_images to %s.", allow_images)
        self._allow_images = allow_images

    def _detect_bucket_region(self) -> None:
        """Detect and cache the actual region of the S3 bucket using head_bucket."""
        if self.s3_client is None:
            logger.warning(
                "S3 client not initialized. Skipping bucket region detection."
            )
            return

        try:
            response = self.s3_client.head_bucket(Bucket=self.bucket_name)
            self.bucket_region = response.get("BucketRegion") or response.get(
                "ResponseMetadata", {}
            ).get("HTTPHeaders", {}).get("x-amz-bucket-region")

            if self.bucket_region:
                logger.debug("Detected bucket region: %s", self.bucket_region)
            else:
                logger.warning("Bucket region not found in head_bucket response")
        except Exception as e:
            logger.warning("Failed to detect bucket region via head_bucket: %s", e)

    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        """Checks for boto3 credentials based on the bucket type.
        (1) R2: Access Key ID, Secret Access Key, Account ID
        (2) S3: AWS Access Key ID, AWS Secret Access Key or IAM role or Assume Role
        (3) GOOGLE_CLOUD_STORAGE: Access Key ID, Secret Access Key, Project ID
        (4) OCI_STORAGE: Namespace, Region, Access Key ID, Secret Access Key

        For each bucket type, the method initializes the appropriate S3 client:
        - R2: Uses Cloudflare R2 endpoint with S3v4 signature
        - S3: Creates a standard boto3 S3 client, or one for the endpoint URL
          in the connector settings (an S3-compatible store)
        - GOOGLE_CLOUD_STORAGE: Uses Google Cloud Storage endpoint
        - OCI_STORAGE: Uses Oracle Cloud Infrastructure Object Storage endpoint

        Raises ConnectorMissingCredentialError if required credentials are missing.
        Raises ValueError for unsupported bucket types.
        """

        logger.debug(
            "Loading credentials for %s or type %s", self.bucket_name, self.bucket_type
        )

        if self.endpoint_url and self.bucket_type != BlobType.S3:
            raise ConnectorValidationError(
                "An endpoint URL can be set on the S3 connector only."
            )

        if self.bucket_type == BlobType.R2:
            if not all(
                credentials.get(key)
                for key in ["r2_access_key_id", "r2_secret_access_key", "account_id"]
            ):
                raise ConnectorMissingCredentialError("Cloudflare R2")

            subdomain = "eu." if self.european_residency else ""
            endpoint_url = f"https://{credentials['account_id']}.{subdomain}r2.cloudflarestorage.com"

            self.s3_client = boto3.client(
                "s3",
                endpoint_url=endpoint_url,
                aws_access_key_id=credentials["r2_access_key_id"],
                aws_secret_access_key=credentials["r2_secret_access_key"],
                region_name="auto",
                config=Config(signature_version="s3v4"),
            )

        elif self.bucket_type == BlobType.S3 and self.endpoint_url:
            self.s3_client = self._build_s3_compatible_client(
                self.endpoint_url, credentials
            )

        elif self.bucket_type == BlobType.S3:
            authentication_method = credentials.get(
                "authentication_method", "access_key"
            )
            logger.debug(
                "Using authentication method: %s for S3 bucket.", authentication_method
            )
            if authentication_method == "access_key":
                logger.debug("Using access key authentication for S3 bucket.")
                if not all(
                    credentials.get(key)
                    for key in ["aws_access_key_id", "aws_secret_access_key"]
                ):
                    raise ConnectorMissingCredentialError("Amazon S3")

                session = boto3.Session(
                    aws_access_key_id=credentials["aws_access_key_id"],
                    aws_secret_access_key=credentials["aws_secret_access_key"],
                )
                self.s3_client = session.client("s3", region_name=self.region_name)
            elif authentication_method == "iam_role":
                # If using IAM roles, we assume the role and let boto3 handle the credentials.
                role_arn = credentials.get("aws_role_arn")
                if not role_arn:
                    raise ConnectorMissingCredentialError(
                        "Amazon S3 IAM role ARN is required for assuming role."
                    )

                def _refresh_credentials() -> dict[str, str]:
                    """Refreshes the credentials for the assumed role."""
                    # STS endpoints are partition-specific, so the region must be
                    # forwarded here as well or GovCloud role assumption fails.
                    sts_client = boto3.client("sts", region_name=self.region_name)
                    assumed_role_object = sts_client.assume_role(
                        RoleArn=role_arn,
                        RoleSessionName=f"onyx_blob_storage_{int(time.time())}",
                    )
                    creds = assumed_role_object["Credentials"]
                    return {
                        "access_key": creds["AccessKeyId"],
                        "secret_key": creds["SecretAccessKey"],
                        "token": creds["SessionToken"],
                        "expiry_time": creds["Expiration"].isoformat(),
                    }

                refreshable = RefreshableCredentials.create_from_metadata(
                    metadata=_refresh_credentials(),
                    refresh_using=_refresh_credentials,
                    method="sts-assume-role",
                )
                botocore_session = get_session()
                botocore_session._credentials = (  # ty: ignore[unresolved-attribute]
                    refreshable
                )
                session = boto3.Session(botocore_session=botocore_session)
                self.s3_client = session.client("s3", region_name=self.region_name)
            elif authentication_method == "assume_role":
                # We will assume the instance role to access S3.
                logger.debug("Using instance role authentication for S3 bucket.")
                self.s3_client = boto3.client("s3", region_name=self.region_name)
            else:
                raise ConnectorValidationError("Invalid authentication method for S3. ")

            # This is important for correct citation links
            # NOTE: the client region actually doesn't matter for accessing the bucket
            self._detect_bucket_region()

        elif self.bucket_type == BlobType.GOOGLE_CLOUD_STORAGE:
            if not all(
                credentials.get(key) for key in ["access_key_id", "secret_access_key"]
            ):
                raise ConnectorMissingCredentialError("Google Cloud Storage")

            self.s3_client = boto3.client(
                "s3",
                endpoint_url="https://storage.googleapis.com",
                aws_access_key_id=credentials["access_key_id"],
                aws_secret_access_key=credentials["secret_access_key"],
                region_name="auto",
            )

        elif self.bucket_type == BlobType.OCI_STORAGE:
            if not all(
                credentials.get(key)
                for key in ["namespace", "region", "access_key_id", "secret_access_key"]
            ):
                raise ConnectorMissingCredentialError("Oracle Cloud Infrastructure")

            self.s3_client = boto3.client(
                "s3",
                endpoint_url=f"https://{credentials['namespace']}.compat.objectstorage.{credentials['region']}.oraclecloud.com",
                aws_access_key_id=credentials["access_key_id"],
                aws_secret_access_key=credentials["secret_access_key"],
                region_name=credentials["region"],
            )

        else:
            raise ValueError(f"Unsupported bucket type: {self.bucket_type}")

        return None

    def _build_s3_compatible_client(
        self, endpoint_url: str, credentials: dict[str, Any]
    ) -> "S3Client":
        # A role would send the session token of Onyx's own AWS identity to
        # the endpoint.
        if credentials.get("authentication_method", "access_key") != "access_key":
            raise ConnectorValidationError(
                "A connector with an endpoint URL needs an access key and secret. "
                "The IAM role methods work with Amazon S3 only."
            )
        if not all(
            credentials.get(key)
            for key in ["aws_access_key_id", "aws_secret_access_key"]
        ):
            raise ConnectorMissingCredentialError("S3 Object Storage")
        # boto3 sends a request for an ARN to the AWS host that the ARN names.
        if self.bucket_name.startswith("arn:"):
            raise ConnectorValidationError(
                "With an endpoint URL, enter the name of the bucket, not an ARN."
            )
        # The store behind the endpoint can be the one that holds every
        # user's uploaded files. The bucket name decides, not the endpoint:
        # any other name for the same store would pass an address match.
        if (
            FILE_STORE_BACKEND == FileStoreType.S3
            and self.bucket_name == S3_FILE_STORE_BUCKET_NAME
        ):
            raise ConnectorValidationError(
                "Onyx may not index the bucket of its own file store."
            )

        _validate_endpoint_url(endpoint_url)
        try:
            client: "S3Client" = boto3.client(
                "s3",
                endpoint_url=endpoint_url,
                aws_access_key_id=credentials["aws_access_key_id"],
                aws_secret_access_key=credentials["aws_secret_access_key"],
                region_name=self.region_name or S3_COMPATIBLE_DEFAULT_REGION,
                config=Config(
                    signature_version="s3v4",
                    # A bucket subdomain needs wildcard DNS, which self-hosted
                    # stores rarely have. Some hosted stores accept nothing else.
                    s3={
                        "addressing_style": "virtual"
                        if self.virtual_hosted_style
                        else "path"
                    },
                    # Not every S3-compatible store implements the optional
                    # integrity checksums boto3 asks for by default.
                    request_checksum_calculation="when_required",
                    response_checksum_validation="when_required",
                ),
            )
        except ValueError as e:
            # boto3 refuses some host names a URL allows, such as one with "_".
            raise ConnectorValidationError(
                f"'{endpoint_url}' is not an endpoint Onyx can use: {e}"
            ) from e
        _send_through_ssrf_guard(client)
        return client

    def _require_listing_result(self, page: Mapping[str, Any]) -> None:
        """An answer that is not a listing reads as an empty bucket, and a
        prune would then delete every document of the connector."""
        if self.endpoint_url and LISTING_RESULT_FIELDS.isdisjoint(page):
            raise ConnectorValidationError(
                f"'{self.endpoint_url}' did not answer with an S3 object "
                "listing. Check that the endpoint URL is the S3 API of the store."
            )

    def _download_object(self, key: str) -> bytes | None:
        if self.s3_client is None:
            raise ConnectorMissingCredentialError("Blob storage")
        response = self.s3_client.get_object(Bucket=self.bucket_name, Key=key)
        body = response["Body"]

        try:
            if self.size_threshold is None:
                return body.read()

            return self._read_stream_with_limit(body, key)
        finally:
            body.close()

    def _read_stream_with_limit(self, body: Any, key: str) -> bytes | None:
        if self.size_threshold is None:
            return body.read()

        bytes_read = 0
        chunks: list[bytes] = []
        chunk_size = min(
            DOWNLOAD_CHUNK_SIZE, self.size_threshold + SIZE_THRESHOLD_BUFFER
        )

        for chunk in body.iter_chunks(chunk_size=chunk_size):
            if not chunk:
                continue
            chunks.append(chunk)
            bytes_read += len(chunk)

            if bytes_read > self.size_threshold + SIZE_THRESHOLD_BUFFER:
                logger.warning(
                    "%s exceeds size threshold of %s. Skipping.",
                    key,
                    self.size_threshold,
                )
                return None

        return b"".join(chunks)

    # NOTE: Left in as may be useful for one-off access to documents and sharing across orgs.
    # def _get_presigned_url(self, key: str) -> str:
    #     if self.s3_client is None:
    #         raise ConnectorMissingCredentialError("Blog storage")

    def _get_blob_link(self, key: str) -> str:
        # NOTE: We store the object dashboard URL instead of the actual object URL
        # This is because the actual object URL requires S3 client authentication
        # Accessing through the browser will always return an unauthorized error

        if self.s3_client is None:
            raise ConnectorMissingCredentialError("Blob storage")

        # URL encode the key to handle special characters, spaces, etc.
        # safe='/' keeps forward slashes unencoded for proper path structure
        encoded_key = quote(key, safe="/")

        if self.bucket_type == BlobType.R2:
            account_id = self.s3_client.meta.endpoint_url.split("//")[1].split(".")[0]
            subdomain = "eu/" if self.european_residency else "default/"

            return f"https://dash.cloudflare.com/{account_id}/r2/{subdomain}buckets/{self.bucket_name}/objects/{encoded_key}/details"

        elif self.bucket_type == BlobType.S3:
            if self.endpoint_url:
                # The store has no console Onyx knows, so the link is the
                # object URL. boto3 picks the path or the subdomain form by its
                # own rules, so the URL comes from boto3, less the signature.
                signed_url: str = self.s3_client.generate_presigned_url(
                    "get_object", Params={"Bucket": self.bucket_name, "Key": key}
                )
                return signed_url.split("?", 1)[0]

            region = self.bucket_region or self.s3_client.meta.region_name
            if region and region.startswith("us-gov-"):
                return f"https://console.amazonaws-us-gov.com/s3/object/{self.bucket_name}?region={region}&prefix={encoded_key}"
            return f"https://s3.console.aws.amazon.com/s3/object/{self.bucket_name}?region={region}&prefix={encoded_key}"

        elif self.bucket_type == BlobType.GOOGLE_CLOUD_STORAGE:
            return f"https://console.cloud.google.com/storage/browser/_details/{self.bucket_name}/{encoded_key}"

        elif self.bucket_type == BlobType.OCI_STORAGE:
            namespace = self.s3_client.meta.endpoint_url.split("//")[1].split(".")[0]
            region = self.s3_client.meta.region_name
            return f"https://objectstorage.{region}.oraclecloud.com/n/{namespace}/b/{self.bucket_name}/o/{encoded_key}"

        else:
            # This should never happen!
            raise ValueError(f"Unsupported bucket type: {self.bucket_type}")

    @staticmethod
    def _extract_size_bytes(obj: Mapping[str, Any]) -> int | None:
        """Return the first numeric size field found on the object metadata."""

        candidate_keys = (
            "Size",
            "size",
            "ContentLength",
            "content_length",
            "Content-Length",
            "contentLength",
            "bytes",
            "Bytes",
        )

        def _normalize(value: Any) -> int | None:
            if value is None or isinstance(value, bool):
                return None
            if isinstance(value, Integral):
                return int(value)
            try:
                numeric = float(value)
            except (TypeError, ValueError):
                return None
            if numeric >= 0 and numeric.is_integer():
                return int(numeric)
            return None

        for key in candidate_keys:
            if key in obj:
                normalized = _normalize(obj.get(key))
                if normalized is not None:
                    return normalized

        for key, value in obj.items():
            if not isinstance(key, str):
                continue
            lowered_key = key.lower()
            if "size" in lowered_key or "length" in lowered_key:
                normalized = _normalize(value)
                if normalized is not None:
                    return normalized

        return None

    def _document_id(self, key: str) -> str:
        return f"{self.bucket_type}:{self._bucket_scope}:{key}"

    def _iter_object_pages(self) -> Iterator[list[Mapping[str, Any]]]:
        """Each listing page of file objects under the prefix."""
        if self.s3_client is None:
            raise ConnectorMissingCredentialError("Blob storage")

        paginator = self.s3_client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket_name, Prefix=self.prefix):
            self._require_listing_result(page)
            objects = page.get("Contents", [])
            yield _file_objects(objects)
            if page.get("IsTruncated") and not page.get("NextContinuationToken"):
                # A store without ListObjectsV2 paging sends a truncated page
                # with no token, and boto3 then ends the listing with no error.
                yield from self._iter_object_pages_after(objects)
                return

    def _iter_object_pages_after(
        self, listed: Sequence[Mapping[str, Any]]
    ) -> Iterator[list[Mapping[str, Any]]]:
        """The listing after ``listed`` through ListObjects, each page from the
        last key of the page before. The store's own next marker is not used:
        boto3 decodes the one SeaweedFS sends for a key with "+" to another key."""
        if self.s3_client is None:
            raise ConnectorMissingCredentialError("Blob storage")

        while listed:
            marker: str = listed[-1]["Key"]
            page = self.s3_client.list_objects(
                Bucket=self.bucket_name, Prefix=self.prefix, Marker=marker
            )
            self._require_listing_result(page)
            listed = page.get("Contents", [])
            yield _file_objects(listed)
            if not page.get("IsTruncated"):
                return
            if listed and listed[-1]["Key"] == marker:
                break
        # A short listing would read as deleted objects in a prune.
        raise ConnectorValidationError(
            "The store cut the object listing short and gave no key to continue from."
        )

    def _is_indexable_object(self, obj: Mapping[str, Any]) -> bool:
        """The skips that need only listing metadata, shared by indexing and
        pruning so both see the same set of objects."""
        key: str = obj["Key"]
        file_name = os.path.basename(key)

        size_bytes = self._extract_size_bytes(obj)
        if (
            self.size_threshold is not None
            and isinstance(size_bytes, int)
            and size_bytes > self.size_threshold
        ):
            logger.warning(
                "%s exceeds size threshold of %s. Skipping.",
                file_name,
                self.size_threshold,
            )
            return False

        if (
            get_file_ext(file_name) in OnyxFileExtensions.IMAGE_EXTENSIONS
            and not self._allow_images
        ):
            logger.debug(
                "Skipping image file: %s (image processing not enabled)",
                key,
            )
            return False

        return True

    def _yield_blob_objects(
        self,
        start: datetime,
        end: datetime,
    ) -> GenerateDocumentsOutput:
        batch: list[Document | HierarchyNode] = []
        for objects in self._iter_object_pages():
            for obj in objects:
                last_modified = obj["LastModified"].replace(tzinfo=timezone.utc)

                if not start <= last_modified <= end:
                    continue

                if not self._is_indexable_object(obj):
                    continue

                key = obj["Key"]
                file_name = os.path.basename(key)
                link = self._get_blob_link(key)

                try:
                    downloaded_file = self._download_object(key)
                    if downloaded_file is None:
                        continue
                    document = build_storage_file_document(
                        file_bytes=downloaded_file,
                        file_name=file_name,
                        document_id=self._document_id(key),
                        source=DocumentSource(self.bucket_type.value),
                        link=link,
                        last_modified=last_modified,
                        image_file_id=f"{self.bucket_type}_{self._bucket_scope}_{key.replace('/', '_')}",
                        raw_file_callback=self.raw_file_callback,
                        include_embedded_images=False,
                    )
                except Exception:
                    logger.exception("Error processing object %s", key)
                    continue
                if document is None:
                    continue

                batch.append(document)
                if len(batch) == self.batch_size:
                    yield batch
                    batch = []
        if batch:
            yield batch

    def load_from_state(self) -> GenerateDocumentsOutput:
        logger.debug("Loading blob objects")
        return self._yield_blob_objects(
            start=datetime(1970, 1, 1, tzinfo=timezone.utc),
            end=datetime.now(timezone.utc),
        )

    def poll_source(
        self, start: SecondsSinceUnixEpoch, end: SecondsSinceUnixEpoch
    ) -> GenerateDocumentsOutput:
        if self.s3_client is None:
            raise ConnectorMissingCredentialError("Blob storage")

        start_datetime = datetime.fromtimestamp(start, tz=timezone.utc)
        end_datetime = datetime.fromtimestamp(end, tz=timezone.utc)

        for batch in self._yield_blob_objects(start_datetime, end_datetime):
            yield batch

        return None

    def retrieve_all_slim_docs(
        self,
        start: SecondsSinceUnixEpoch | None = None,  # noqa: ARG002
        end: SecondsSinceUnixEpoch | None = None,  # noqa: ARG002
        callback: IndexingHeartbeatInterface | None = None,
    ) -> GenerateSlimDocumentOutput:
        """Every indexable object under the prefix, from the key listing only.

        Ignores the window: a prune deletes each indexed document this does not
        list. Objects that fail to download stay listed, so they are kept.
        """
        for objects in self._iter_object_pages():
            # A partial listing would read as deleted objects, so stopping raises.
            if callback is not None and callback.should_stop():
                raise RuntimeError("Blob storage slim listing: stop signal detected")
            batch: list[SlimDocument | HierarchyNode] = [
                SlimDocument(id=self._document_id(obj["Key"]))
                for obj in objects
                if self._is_indexable_object(obj)
            ]
            if batch:
                yield batch

    def validate_connector_settings(self) -> None:
        if self.s3_client is None:
            raise ConnectorMissingCredentialError(
                "Blob storage credentials not loaded."
            )

        if not self.bucket_name:
            raise ConnectorValidationError(
                "No bucket name was provided in connector settings."
            )

        try:
            # We only fetch one object/page as a light-weight validation step.
            # This ensures we trigger typical S3 permission checks (ListObjectsV2, etc.).
            first_page = self.s3_client.list_objects_v2(
                Bucket=self.bucket_name, Prefix=self.prefix, MaxKeys=1
            )

        except NoCredentialsError:
            raise ConnectorMissingCredentialError(
                "No valid blob storage credentials found or provided to boto3."
            )
        except PartialCredentialsError:
            raise ConnectorMissingCredentialError(
                "Partial or incomplete blob storage credentials provided to boto3."
            )
        except ClientError as e:
            error_code = e.response["Error"].get("Code", "")
            status_code = e.response["ResponseMetadata"].get("HTTPStatusCode")

            # Credential rejections. These commonly mean the request reached the
            # wrong AWS partition (e.g. a GovCloud bucket addressed through the
            # commercial endpoint due to a missing/incorrect region) rather than
            # a bucket-policy problem, so don't lump them in with AccessDenied.
            if error_code in ["InvalidAccessKeyId", "InvalidToken"]:
                advice: str = (
                    "Verify the access key and the secret key."
                    if self.endpoint_url
                    else "Verify the credentials and that the configured AWS region "
                    "matches the bucket's partition (e.g. us-gov-west-1 for "
                    "GovCloud buckets)."
                )
                raise CredentialExpiredError(
                    f"Blob storage credentials were rejected (code={error_code}). "
                    f"{advice}"
                )

            if error_code in [
                "AccessDenied",
                "SignatureDoesNotMatch",
            ]:
                if status_code == 403 or error_code == "AccessDenied":
                    raise InsufficientPermissionsError(
                        f"Insufficient permissions to list objects in bucket '{self.bucket_name}'. "
                        "Please check your bucket policy and/or IAM policy."
                    )
                if status_code == 401 or error_code == "SignatureDoesNotMatch":
                    raise CredentialExpiredError(
                        "Provided blob storage credentials appear invalid or expired."
                    )

                raise CredentialExpiredError(
                    f"Credential issue encountered ({error_code})."
                )

            if error_code == "NoSuchBucket" or status_code == 404:
                raise ConnectorValidationError(
                    f"Bucket '{self.bucket_name}' does not exist or cannot be found."
                )

            raise ConnectorValidationError(
                f"Unexpected S3 client error (code={error_code}, status={status_code}): {e}"
            )

        except SSRFException as e:
            raise _endpoint_refusal(self.endpoint_url, e) from e

        except requests.exceptions.RequestException as e:
            raise UnreachableValidationError(
                f"Onyx cannot reach the endpoint '{self.endpoint_url}': {e}"
            ) from e

        except Exception as e:
            # Catch-all for anything not captured by the above
            # Since we are unsure of the error and it may not disable the connector,
            #  raise an unexpected error (does not disable connector)
            raise UnexpectedValidationError(
                f"Unexpected error during blob storage settings validation: {e}"
            )

        self._require_listing_result(first_page)


if __name__ == "__main__":
    credentials_dict = {
        "aws_access_key_id": os.environ.get("AWS_ACCESS_KEY_ID"),
        "aws_secret_access_key": os.environ.get("AWS_SECRET_ACCESS_KEY"),
    }

    connector = BlobStorageConnector(
        bucket_type=os.environ.get("BUCKET_TYPE") or "s3",
        bucket_name=os.environ.get("BUCKET_NAME") or "test",
        prefix="",
    )

    try:
        connector.load_credentials(credentials_dict)
        document_batch_generator = connector.load_from_state()
        for document_batch in document_batch_generator:
            print("First batch of documents:")
            for doc in document_batch:
                if isinstance(doc, HierarchyNode):
                    print("hierarchynode:", doc.display_name)
                    continue

                print(f"Document ID: {doc.id}")
                print(f"Semantic Identifier: {doc.semantic_identifier}")
                print(f"Source: {doc.source}")
                print(f"Updated At: {doc.doc_updated_at}")
                print("Sections:")
                for section in doc.sections:
                    print(f"  - Link: {section.link}")
                    if isinstance(section, TextSection) and section.text is not None:
                        print(f"  - Text: {section.text[:100]}...")
                    elif hasattr(section, "image_file_id") and section.image_file_id:
                        print(f"  - Image: {section.image_file_id}")
                    else:
                        print("Error: Unknown section type")
                print("---")
            break

    except ConnectorMissingCredentialError as e:
        print(f"Error: {e}")
    except Exception as e:
        print(f"An unexpected error occurred: {e}")
