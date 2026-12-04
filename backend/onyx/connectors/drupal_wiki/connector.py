import functools
import mimetypes
from collections.abc import Callable
from io import BytesIO
from typing import Any

import requests
from pydantic import ValidationError
from typing_extensions import override

from onyx.configs.app_configs import (
    CONTINUE_ON_CONNECTOR_FAILURE,
    DRUPAL_WIKI_ATTACHMENT_SIZE_THRESHOLD,
    INDEX_BATCH_SIZE,
    REQUEST_TIMEOUT_SECONDS,
    SKIP_SPREADSHEET_CONTENT,
)
from onyx.configs.constants import DocumentSource, FileOrigin
from onyx.connectors.cross_connector_utils.miscellaneous_utils import (
    datetime_from_utc_timestamp,
)
from onyx.connectors.cross_connector_utils.rate_limit_wrapper import (
    rate_limit_builder,
    wrap_request_to_handle_ratelimiting,
)
from onyx.connectors.cross_connector_utils.tabular_section_utils import (
    is_tabular_file,
    tabular_file_to_sections,
)
from onyx.connectors.drupal_wiki.models import (
    DrupalWikiCheckpoint,
    DrupalWikiPage,
    DrupalWikiPageResponse,
    DrupalWikiSpaceResponse,
)
from onyx.connectors.drupal_wiki.utils import build_drupal_wiki_document_id
from onyx.connectors.exceptions import ConnectorValidationError
from onyx.connectors.interfaces import (
    CheckpointedConnector,
    CheckpointOutput,
    ConnectorFailure,
    GenerateSlimDocumentOutput,
    SecondsSinceUnixEpoch,
    SlimConnector,
)
from onyx.connectors.models import (
    ConnectorMissingCredentialError,
    Document,
    DocumentFailure,
    HierarchyNode,
    ImageSection,
    SlimDocument,
    TabularSection,
    TextSection,
)
from onyx.connectors.outbound_http import connector_http_session
from onyx.file_processing.extract_file_text import extract_text_and_images, get_file_ext
from onyx.file_processing.file_types import is_indexable_file_type
from onyx.file_processing.html_utils import parse_html_page_basic
from onyx.file_processing.image_utils import store_image_and_create_section
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface
from onyx.utils.b64 import get_image_type_from_bytes
from onyx.utils.logger import setup_logger
from onyx.utils.retry_wrapper import retry_builder
from onyx.utils.url import SSRFException

logger = setup_logger()

MAX_API_PAGE_SIZE = 2000  # max allowed by API
DRUPAL_WIKI_SPACE_KEY = "space"


class DrupalWikiConnector(
    CheckpointedConnector[DrupalWikiCheckpoint],
    SlimConnector,
):
    slim_listing_honors_indexing_start = True

    # Deprecated parameters that may exist in old connector configurations
    _DEPRECATED_PARAMS = {"drupal_wiki_scope", "include_all_spaces"}

    def __init__(
        self,
        base_url: str,
        spaces: list[str] | None = None,
        pages: list[str] | None = None,
        batch_size: int = INDEX_BATCH_SIZE,
        continue_on_failure: bool = CONTINUE_ON_CONNECTOR_FAILURE,
        include_attachments: bool = False,
        allow_images: bool = False,
        **kwargs: Any,
    ) -> None:
        """
        Initialize the Drupal Wiki connector.

        Args:
            base_url: The base URL of the Drupal Wiki instance (e.g., https://help.drupal-wiki.com)
            spaces: List of space IDs to index. If None and pages is also None, all spaces will be indexed.
            pages: List of page IDs to index. If provided, these specific pages will be indexed.
            batch_size: Number of documents to process in a batch.
            continue_on_failure: If True, continue indexing even if some documents fail.
            include_attachments: If True, enable processing of page attachments including images and documents.
            allow_images: If True, enable processing of image attachments.
        """

        #########################################################
        # TODO: Remove this after 02/01/2026 and remove **kwargs from the function signature
        # Check for deprecated parameters from old connector configurations
        # If attempting to update without deleting the connector:
        # Remove the deprecated parameters from the custom_connector_config in the relevant connector table rows
        deprecated_found = set(kwargs.keys()) & self._DEPRECATED_PARAMS
        if deprecated_found:
            raise ConnectorValidationError(
                f"Outdated Drupal Wiki connector configuration detected "
                f"(found deprecated parameters: {', '.join(deprecated_found)}). "
                f"Please delete and recreate this connector, or contact Onyx support "
                f"for assistance with updating the configuration without deleting the connector."
            )
        # Reject any other unexpected parameters
        if kwargs:
            raise ConnectorValidationError(
                f"Unexpected parameters for Drupal Wiki connector: {', '.join(kwargs.keys())}"
            )
        #########################################################

        self.base_url = base_url.rstrip("/")
        self.spaces = spaces or []
        self.pages = pages or []

        # If no specific spaces or pages are provided, index all spaces
        self.include_all_spaces = not self.spaces and not self.pages

        self.batch_size = batch_size
        self.continue_on_failure = continue_on_failure

        # Attachment processing configuration
        self.include_attachments = include_attachments
        self.allow_images = allow_images

        self.headers: dict[str, str] = {"Accept": "application/json"}
        self._api_token: str | None = None  # set by load_credentials
        # Set by load_credentials: a GET to the wiki, rate limited and retried.
        self._get: Callable[..., requests.Response] | None = None

    @property
    def _rate_limited_get(self) -> Callable[..., requests.Response]:
        if self._get is None:
            raise ConnectorMissingCredentialError("Drupal Wiki")
        return self._get

    def set_allow_images(self, value: bool) -> None:
        logger.info("Setting allow_images to %s.", value)
        self.allow_images = value

    def _get_page_attachments(self, page_id: int) -> list[dict[str, Any]]:
        """
        Get all attachments for a specific page.

        Args:
            page_id: ID of the page.

        Returns:
            List of attachment dictionaries.
        """
        url = f"{self.base_url}/api/rest/scope/api/attachment"
        params = {"pageId": str(page_id)}
        logger.debug("Fetching attachments for page %s from %s", page_id, url)

        try:
            response = self._rate_limited_get(url, headers=self.headers, params=params)
            response.raise_for_status()
            attachments = response.json()
            logger.info("Found %s attachments for page %s", len(attachments), page_id)
            return attachments
        except SSRFException:
            raise
        except Exception as e:
            logger.warning("Failed to fetch attachments for page %s: %s", page_id, e)
            return []

    def _download_attachment(self, attachment_id: int) -> bytes:
        """
        Download attachment content.

        Args:
            attachment_id: ID of the attachment to download.

        Returns:
            Raw bytes of the attachment.
        """
        url = f"{self.base_url}/api/rest/scope/api/attachment/{attachment_id}/download"
        logger.info("Downloading attachment %s from %s", attachment_id, url)

        # Use headers without Accept for binary downloads
        download_headers = {"Authorization": f"Bearer {self._api_token}"}

        response = self._rate_limited_get(url, headers=download_headers)
        response.raise_for_status()

        return response.content

    def _validate_attachment_filetype(self, attachment: dict[str, Any]) -> bool:
        """
        Validate if the attachment file type is supported.

        Args:
            attachment: Attachment dictionary from Drupal Wiki API.

        Returns:
            True if the file type is supported, False otherwise.
        """
        file_name = attachment.get("fileName", "")
        if not file_name:
            return False

        # allow_images is applied after the download, without an error.
        if is_indexable_file_type(file_name, None, allow_images=True):
            return True

        logger.warning(
            "Unsupported file type: %s for %s", get_file_ext(file_name), file_name
        )
        return False

    def _get_media_type_from_filename(self, filename: str) -> str:
        """
        Get media type from filename using the standard mimetypes library.

        Args:
            filename: The filename.

        Returns:
            Media type string.
        """
        mime_type, _encoding = mimetypes.guess_type(filename)
        return mime_type or "application/octet-stream"

    def _process_attachment(
        self,
        attachment: dict[str, Any],
        page_id: int,
        download_url: str,
    ) -> tuple[list[TextSection | ImageSection | TabularSection], str | None]:
        """
        Process a single attachment and return generated sections.

        Args:
            attachment: Attachment dictionary from Drupal Wiki API.
            page_id: ID of the parent page.
            download_url: Direct download URL for the attachment.

        Returns:
            Tuple of (sections, error_message). If error_message is not None, the
            sections list should be treated as invalid.
        """
        sections: list[TextSection | ImageSection | TabularSection] = []

        try:
            if not self._validate_attachment_filetype(attachment):
                return (
                    [],
                    f"Unsupported file type: {attachment.get('fileName', 'unknown')}",
                )

            attachment_id = attachment["id"]
            file_name = attachment.get("fileName", f"attachment_{attachment_id}")
            file_size = attachment.get("fileSize", 0)
            media_type = self._get_media_type_from_filename(file_name)

            if file_size > DRUPAL_WIKI_ATTACHMENT_SIZE_THRESHOLD:
                return [], f"Attachment too large: {file_size} bytes"

            try:
                raw_bytes = self._download_attachment(attachment_id)
            except SSRFException:
                raise
            except Exception as e:
                return [], f"Failed to download attachment: {e}"

            if media_type.startswith("image/"):
                if not self.allow_images:
                    logger.info(
                        "Skipping image attachment %s because allow_images is False",
                        file_name,
                    )
                    return [], None

                try:
                    image_section, _ = store_image_and_create_section(
                        image_data=raw_bytes,
                        file_id=str(attachment_id),
                        display_name=attachment.get(
                            "name", attachment.get("fileName", "Unknown")
                        ),
                        link=download_url,
                        media_type=media_type,
                        file_origin=FileOrigin.CONNECTOR,
                    )
                    sections.append(image_section)
                    logger.debug(
                        "Stored image attachment with file name: %s", file_name
                    )
                except Exception as e:
                    return [], f"Image storage failed: {e}"

                return sections, None

            # Tabular attachments (xlsx, csv, tsv) — produce
            # TabularSections instead of a flat TextSection.
            if is_tabular_file(file_name):
                if self.raw_file_callback is None:
                    logger.warning(
                        "Skipping tabular attachment %s because raw_file_callback is not set",
                        file_name,
                    )
                    return [], f"No content extracted from tabular file {file_name}"
                try:
                    sections.extend(
                        tabular_file_to_sections(
                            BytesIO(raw_bytes),
                            file_name=file_name,
                            stage=self.raw_file_callback,
                            link=download_url,
                            skip_content=SKIP_SPREADSHEET_CONTENT,
                        )
                    )
                except Exception:
                    logger.exception(
                        "Failed to extract tabular sections from %s", file_name
                    )
                if not sections:
                    return [], f"No content extracted from tabular file {file_name}"
                return sections, None

            image_counter = 0

            def _store_embedded_image(image_data: bytes, image_name: str) -> None:
                nonlocal image_counter

                if not self.allow_images:
                    return

                media_for_image = self._get_media_type_from_filename(image_name)
                if media_for_image == "application/octet-stream":
                    try:
                        media_for_image = get_image_type_from_bytes(image_data)
                    except ValueError:
                        logger.warning(
                            "Unable to determine media type for embedded image %s on attachment %s",
                            image_name,
                            file_name,
                        )

                image_counter += 1
                display_name = (
                    image_name
                    or f"{attachment.get('name', file_name)} - embedded image {image_counter}"
                )

                try:
                    image_section, _ = store_image_and_create_section(
                        image_data=image_data,
                        file_id=f"{attachment_id}_embedded_{image_counter}",
                        display_name=display_name,
                        link=download_url,
                        media_type=media_for_image,
                        file_origin=FileOrigin.CONNECTOR,
                    )
                    sections.append(image_section)
                except Exception as err:
                    logger.warning(
                        "Failed to store embedded image %s for attachment %s: %s",
                        image_name or image_counter,
                        file_name,
                        err,
                    )

            extraction_result = extract_text_and_images(
                file=BytesIO(raw_bytes),
                file_name=file_name,
                content_type=media_type,
                image_callback=_store_embedded_image if self.allow_images else None,
            )

            text_content = extraction_result.text_content.strip()
            if text_content:
                sections.insert(0, TextSection(text=text_content, link=download_url))
                logger.info(
                    "Extracted %s characters from %s", len(text_content), file_name
                )
            elif not sections:
                return [], f"No text extracted for {file_name}"

            return sections, None
        except SSRFException:
            raise
        except Exception as e:
            logger.error(
                "Failed to process attachment %s on page %s: %s",
                attachment.get("name", "unknown"),
                page_id,
                e,
            )
            return [], f"Failed to process attachment: {e}"

    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        """
        Load credentials for the Drupal Wiki connector.

        Args:
            credentials: Dictionary containing the API token.

        Returns:
            None
        """

        api_token = credentials.get("drupal_wiki_api_token", "").strip()

        if not api_token:
            raise ConnectorValidationError(
                "API token is required for Drupal Wiki connector"
            )

        self._api_token = api_token
        self._get = retry_builder()(
            rate_limit_builder(max_calls=10, period=1)(
                wrap_request_to_handle_ratelimiting(
                    functools.partial(
                        connector_http_session().get, timeout=REQUEST_TIMEOUT_SECONDS
                    )
                )
            )
        )
        self.headers.update(
            {
                "Authorization": f"Bearer {api_token}",
            }
        )

        return None

    def _get_space_ids(self) -> list[int]:
        """
        Get all space IDs from the Drupal Wiki instance.

        Returns:
            List of space IDs (deduplicated). The list is sorted to be deterministic.
        """
        url = f"{self.base_url}/api/rest/scope/api/space"
        size = MAX_API_PAGE_SIZE
        page = 0
        all_space_ids: set[int] = set()
        has_more = True
        last_num_ids = -1

        while has_more and len(all_space_ids) > last_num_ids:
            last_num_ids = len(all_space_ids)
            params = {"size": size, "page": page}
            logger.debug("Fetching spaces from %s (page=%s, size=%s)", url, page, size)
            response = self._rate_limited_get(url, headers=self.headers, params=params)
            response.raise_for_status()
            resp_json = response.json()
            space_response = DrupalWikiSpaceResponse.model_validate(resp_json)

            logger.info("Fetched %s spaces from %s", len(space_response.content), page)
            # Collect ids into the set to deduplicate
            for space in space_response.content:
                all_space_ids.add(space.id)

            # Continue if we got a full page, indicating there might be more
            has_more = len(space_response.content) >= size

            page += 1

        # Return a deterministic, sorted list of ids
        space_id_list = sorted(all_space_ids)
        logger.debug("Total spaces fetched: %s", len(space_id_list))
        return space_id_list

    def _get_pages_for_space(
        self, space_id: int, modified_after: SecondsSinceUnixEpoch | None = None
    ) -> list[DrupalWikiPage]:
        """
        Get all pages for a specific space, optionally filtered by modification time.

        Args:
            space_id: ID of the space.
            modified_after: Only return pages modified after this timestamp (seconds since Unix epoch).

        Returns:
            List of DrupalWikiPage objects.
        """
        url = f"{self.base_url}/api/rest/scope/api/page"
        size = MAX_API_PAGE_SIZE
        page = 0
        all_pages = []
        has_more = True

        while has_more:
            params: dict[str, str | int] = {
                DRUPAL_WIKI_SPACE_KEY: str(space_id),
                "size": size,
                "page": page,
            }

            # Add modifiedAfter parameter if provided
            if modified_after is not None:
                params["modifiedAfter"] = int(modified_after)

            logger.debug(
                "Fetching pages for space %s from %s (page=%r, size=%r, modified_after=%r)",
                space_id,
                url,
                page,
                size,
                modified_after,
            )
            response = self._rate_limited_get(url, headers=self.headers, params=params)
            response.raise_for_status()
            resp_json = response.json()

            try:
                page_response = DrupalWikiPageResponse.model_validate(resp_json)
            except Exception as e:
                logger.error("Failed to validate Drupal Wiki page response: %s", e)
                raise ConnectorValidationError(
                    "Drupal Wiki returned a page list in an unexpected format."
                ) from e

            logger.info(
                "Fetched %s pages in space %s (page=%s)",
                len(page_response.content),
                space_id,
                page,
            )

            # Pydantic should automatically parse content items as DrupalWikiPage objects
            # If validation fails, it will raise an exception which we should catch
            all_pages.extend(page_response.content)

            # Continue if we got a full page, indicating there might be more
            has_more = len(page_response.content) >= size

            page += 1

        logger.debug("Total pages fetched for space %s: %s", space_id, len(all_pages))
        return all_pages

    def _get_page_content(self, page_id: int) -> DrupalWikiPage:
        """
        Get the content of a specific page.

        Args:
            page_id: ID of the page.

        Returns:
            DrupalWikiPage object.
        """
        url = f"{self.base_url}/api/rest/scope/api/page/{page_id}"
        response = self._rate_limited_get(url, headers=self.headers)
        response.raise_for_status()

        return DrupalWikiPage.model_validate(response.json())

    def _process_page(self, page: DrupalWikiPage) -> Document | ConnectorFailure:
        """
        Process a page and convert it to a Document.

        Args:
            page: DrupalWikiPage object.

        Returns:
            Document object or ConnectorFailure.
        """
        try:
            # Extract text from HTML, handle None body
            text_content = parse_html_page_basic(page.body or "")

            # Ensure text_content is a string, not None
            if text_content is None:
                text_content = ""

            # Create document URL
            page_url = build_drupal_wiki_document_id(self.base_url, page.id)

            # Create sections with just the page content
            sections: list[TextSection | ImageSection | TabularSection] = [
                TextSection(text=text_content, link=page_url)
            ]

            # Only process attachments if self.include_attachments is True
            if self.include_attachments:
                attachments = self._get_page_attachments(page.id)
                for attachment in attachments:
                    logger.info(
                        "Processing attachment: %s (ID: %s)",
                        attachment.get("name", "Unknown"),
                        attachment["id"],
                    )
                    # Use downloadUrl from API; fallback to page URL
                    raw_download = attachment.get("downloadUrl")
                    if raw_download:
                        download_url = (
                            raw_download
                            if raw_download.startswith("http")
                            else f"{self.base_url.rstrip('/')}" + raw_download
                        )
                    else:
                        download_url = page_url
                    # Process the attachment
                    attachment_sections, error = self._process_attachment(
                        attachment, page.id, download_url
                    )
                    if error:
                        logger.warning(
                            "Error processing attachment %s: %s",
                            attachment.get("name", "Unknown"),
                            error,
                        )
                        continue

                    if attachment_sections:
                        sections.extend(attachment_sections)
                        logger.debug(
                            "Added %s section(s) for attachment %s",
                            len(attachment_sections),
                            attachment.get("name", "Unknown"),
                        )

            # Create metadata
            metadata: dict[str, str | list[str]] = {
                "space_id": str(page.homeSpace),
                "page_id": str(page.id),
                "type": page.type,
            }

            # Create document
            return Document(
                id=page_url,
                sections=sections,
                source=DocumentSource.DRUPAL_WIKI,
                semantic_identifier=page.title,
                metadata=metadata,
                doc_updated_at=datetime_from_utc_timestamp(page.lastModified),
            )
        except Exception as e:
            logger.error("Error processing page %s: %s", page.id, e)
            return ConnectorFailure(
                failed_document=DocumentFailure(
                    document_id=build_drupal_wiki_document_id(self.base_url, page.id),
                    document_link=build_drupal_wiki_document_id(self.base_url, page.id),
                ),
                failure_message=f"Error processing page {page.id}: {e}",
                exception=e,
            )

    @override
    def load_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: DrupalWikiCheckpoint,
    ) -> CheckpointOutput[DrupalWikiCheckpoint]:
        """
        Load documents from a checkpoint.

        Args:
            start: Start time as seconds since Unix epoch.
            end: End time as seconds since Unix epoch.
            checkpoint: Checkpoint to resume from.

        Returns:
            Generator yielding documents and the updated checkpoint.
        """
        # Ensure page_ids is not None
        if checkpoint.page_ids is None:
            checkpoint.page_ids = []

        # Initialize page_ids from self.pages if not already set
        if not checkpoint.page_ids and self.pages:
            logger.info("Initializing page_ids from self.pages: %s", self.pages)
            checkpoint.page_ids = [int(page_id.strip()) for page_id in self.pages]

        # Ensure spaces is not None
        if checkpoint.spaces is None:
            checkpoint.spaces = []

        while checkpoint.current_page_id_index < len(checkpoint.page_ids):
            page_id = checkpoint.page_ids[checkpoint.current_page_id_index]
            logger.debug("Processing page ID: %s", page_id)

            try:
                # Get the page content directly
                page = self._get_page_content(page_id)

                # Skip pages outside the time range
                if not self._is_page_in_time_range(page.lastModified, start, end):
                    logger.info("Skipping page %s - outside time range", page_id)
                    checkpoint.current_page_id_index += 1
                    continue

                # Process the page
                doc_or_failure = self._process_page(page)
                yield doc_or_failure

            except Exception as e:
                logger.error("Error processing page ID %s: %s", page_id, e)
                yield ConnectorFailure(
                    failed_document=DocumentFailure(
                        document_id=build_drupal_wiki_document_id(
                            self.base_url, page_id
                        ),
                        document_link=build_drupal_wiki_document_id(
                            self.base_url, page_id
                        ),
                    ),
                    failure_message=f"Error processing page ID {page_id}: {e}",
                    exception=e,
                )

            # Move to the next page ID
            checkpoint.current_page_id_index += 1

        # TODO: The main benefit of CheckpointedConnectors is that they can "save their work"
        # by storing a checkpoint so transient errors are easy to recover from: simply resume
        # from the last checkpoint. The way to get checkpoints saved is to return them somewhere
        # in the middle of this function. The guarantee our checkpointing system gives to you,
        # the connector implementer, is that when you return a checkpoint, this connector will
        # at a later time (generally within a few seconds) call the load_from_checkpoint function
        # again with the checkpoint you last returned as long as has_more=True.

        # Process spaces if include_all_spaces is True or spaces are provided
        if self.include_all_spaces or self.spaces:
            # If include_all_spaces is True, always fetch all spaces
            if self.include_all_spaces:
                logger.info("Fetching all spaces")
                # Fetch all spaces
                all_space_ids = self._get_space_ids()
                # checkpoint.spaces expects a list of ints; assign returned list
                checkpoint.spaces = all_space_ids
                logger.info("Found %s spaces to process", len(checkpoint.spaces))
            # Otherwise, use provided spaces if checkpoint is empty
            elif not checkpoint.spaces:
                logger.info("Using provided spaces: %s", self.spaces)
                # Use provided spaces
                checkpoint.spaces = [int(space_id.strip()) for space_id in self.spaces]

            # Process spaces from the checkpoint
            while checkpoint.current_space_index < len(checkpoint.spaces):
                space_id = checkpoint.spaces[checkpoint.current_space_index]
                logger.debug("Processing space ID: %s", space_id)

                # Get pages for the current space, filtered by start time if provided
                pages = self._get_pages_for_space(space_id, modified_after=start)

                # Process pages from the checkpoint
                while checkpoint.current_page_index < len(pages):
                    page = pages[checkpoint.current_page_index]
                    logger.debug("Processing page: %s (ID: %s)", page.title, page.id)

                    # For space-based pages, we already filtered by modifiedAfter in the API call
                    # Only need to check the end time boundary
                    if end and page.lastModified >= end:
                        logger.info(
                            "Skipping page %s - outside time range (after end)", page.id
                        )
                        checkpoint.current_page_index += 1
                        continue

                    # Process the page
                    doc_or_failure = self._process_page(page)
                    yield doc_or_failure

                    # Move to the next page
                    checkpoint.current_page_index += 1

                # Move to the next space
                checkpoint.current_space_index += 1
                checkpoint.current_page_index = 0

        # All spaces and pages processed
        logger.info("Finished processing all spaces and pages")
        checkpoint.has_more = False
        return checkpoint

    @override
    def build_dummy_checkpoint(self) -> DrupalWikiCheckpoint:
        """
        Build a dummy checkpoint.

        Returns:
            DrupalWikiCheckpoint with default values.
        """
        return DrupalWikiCheckpoint(
            has_more=True,
            current_space_index=0,
            current_page_index=0,
            current_page_id_index=0,
            spaces=[],
            page_ids=[],
            is_processing_specific_pages=False,
        )

    @override
    def validate_checkpoint_json(self, checkpoint_json: str) -> DrupalWikiCheckpoint:
        """
        Validate a checkpoint JSON string.

        Args:
            checkpoint_json: JSON string representing a checkpoint.

        Returns:
            Validated DrupalWikiCheckpoint.
        """
        return DrupalWikiCheckpoint.model_validate_json(checkpoint_json)

    # TODO: unify approach with load_from_checkpoint.
    # Ideally slim retrieval shares a lot of the same code with non-slim
    # and we pass in a param is_slim to the main helper function
    # that does the retrieval.
    @override
    def retrieve_all_slim_docs(
        self,
        start: SecondsSinceUnixEpoch | None = None,
        end: SecondsSinceUnixEpoch | None = None,
        callback: IndexingHeartbeatInterface | None = None,
    ) -> GenerateSlimDocumentOutput:
        """
        Retrieve all slim documents.

        Args:
            start: Start time as seconds since Unix epoch.
            end: End time as seconds since Unix epoch.
            callback: Callback for indexing heartbeat.

        Returns:
            Generator yielding batches of SlimDocument objects.
        """
        slim_docs: list[SlimDocument | HierarchyNode] = []
        logger.info(
            "Starting retrieve_all_slim_docs with include_all_spaces=%s, spaces=%s",
            self.include_all_spaces,
            self.spaces,
        )

        # Process specific page IDs if provided
        if self.pages:
            logger.info("Processing specific pages: %s", self.pages)
            for page_id in self.pages:
                try:
                    # Get the page content directly
                    page_content = self._get_page_content(int(page_id.strip()))

                    # Skip pages outside the time range
                    if not self._is_page_in_time_range(
                        page_content.lastModified, start, end
                    ):
                        logger.info("Skipping page %s - outside time range", page_id)
                        continue

                    # Create slim document for the page
                    page_url = build_drupal_wiki_document_id(
                        self.base_url, page_content.id
                    )
                    slim_docs.append(
                        SlimDocument(
                            id=page_url,
                        )
                    )
                    logger.debug("Added slim document for page %s", page_content.id)

                    # Process attachments for this page
                    attachments = self._get_page_attachments(page_content.id)
                    for attachment in attachments:
                        if self._validate_attachment_filetype(attachment):
                            attachment_url = f"{page_url}#attachment-{attachment['id']}"
                            slim_docs.append(
                                SlimDocument(
                                    id=attachment_url,
                                )
                            )
                            logger.debug(
                                "Added slim document for attachment %s",
                                attachment["id"],
                            )

                    # Yield batch if it reaches the batch size
                    if len(slim_docs) >= self.batch_size:
                        logger.debug(
                            "Yielding batch of %s slim documents", len(slim_docs)
                        )
                        yield slim_docs
                        slim_docs = []

                        if callback and callback.should_stop():
                            return
                        if callback:
                            callback.progress("retrieve_all_slim_docs", 1)

                except Exception:
                    # Do not swallow this. The slim document list is the
                    # authoritative "what still exists" set for pruning
                    # (celery_utils.extract_ids_from_runnable_connector), and a
                    # page omitted from it is deleted from the index. Logging and
                    # continuing turns a transient fetch error into data loss.
                    # The spaces branch below already lets errors propagate.
                    logger.exception(
                        "Failed to retrieve page ID %s for slim documents; "
                        "aborting so pruning does not delete it",
                        page_id,
                    )
                    raise

        # Process spaces if include_all_spaces is True or spaces are provided
        if self.include_all_spaces or self.spaces:
            logger.info("Processing spaces for slim documents")
            # Get spaces to process
            spaces_to_process = []
            if self.include_all_spaces:
                logger.info("Fetching all spaces for slim documents")
                # Fetch all spaces
                all_space_ids = self._get_space_ids()
                spaces_to_process = all_space_ids
                logger.info("Found %s spaces to process", len(spaces_to_process))
            else:
                logger.info("Using provided spaces: %s", self.spaces)
                # Use provided spaces
                spaces_to_process = [int(space_id.strip()) for space_id in self.spaces]

            # Process each space
            for space_id in spaces_to_process:
                logger.info("Processing space ID: %s", space_id)
                # Get pages for the current space, filtered by start time if provided
                pages = self._get_pages_for_space(space_id, modified_after=start)

                # Process each page
                for page in pages:
                    logger.debug("Processing page: %s (ID: %s)", page.title, page.id)
                    # Skip pages outside the time range
                    if end and page.lastModified >= end:
                        logger.info(
                            "Skipping page %s - outside time range (after end)", page.id
                        )
                        continue

                    # Create slim document for the page
                    page_url = build_drupal_wiki_document_id(self.base_url, page.id)
                    slim_docs.append(
                        SlimDocument(
                            id=page_url,
                        )
                    )
                    logger.info("Added slim document for page %s", page.id)

                    # Process attachments for this page
                    attachments = self._get_page_attachments(page.id)
                    for attachment in attachments:
                        if self._validate_attachment_filetype(attachment):
                            attachment_url = f"{page_url}#attachment-{attachment['id']}"
                            slim_docs.append(
                                SlimDocument(
                                    id=attachment_url,
                                )
                            )
                            logger.info(
                                "Added slim document for attachment %s",
                                attachment["id"],
                            )

                    # Yield batch if it reaches the batch size
                    if len(slim_docs) >= self.batch_size:
                        logger.info(
                            "Yielding batch of %s slim documents", len(slim_docs)
                        )
                        yield slim_docs
                        slim_docs = []

                        if callback and callback.should_stop():
                            return
                        if callback:
                            callback.progress("retrieve_all_slim_docs", 1)

        # Yield remaining documents
        if slim_docs:
            logger.debug("Yielding final batch of %s slim documents", len(slim_docs))
            yield slim_docs

    def validate_connector_settings(self) -> None:
        """
        Validate the connector settings.

        Raises:
            ConnectorValidationError: If the settings are invalid.
        """
        if not self.headers:
            raise ConnectorMissingCredentialError("Drupal Wiki")

        try:
            # Try to fetch spaces to validate the connection
            # Call the new helper which returns the list of space ids
            self._get_space_ids()
        except requests.exceptions.RequestException as e:
            raise ConnectorValidationError(f"Failed to connect to Drupal Wiki: {e}")
        except ValidationError as e:
            logger.error("Unexpected Drupal Wiki space list: %s", e)
            raise ConnectorValidationError(
                "Drupal Wiki returned a space list in an unexpected format."
            ) from e

    def _is_page_in_time_range(
        self,
        last_modified: int,
        start: SecondsSinceUnixEpoch | None,
        end: SecondsSinceUnixEpoch | None,
    ) -> bool:
        """
        Check if a page's last modified timestamp falls within the specified time range.

        Args:
            last_modified: The page's last modified timestamp.
            start: Start time as seconds since Unix epoch (inclusive).
            end: End time as seconds since Unix epoch (exclusive).

        Returns:
            True if the page is within the time range, False otherwise.
        """
        return (not start or last_modified >= start) and (
            not end or last_modified < end
        )
