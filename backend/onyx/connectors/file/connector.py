import os
from datetime import datetime, timezone
from io import BytesIO
from itertools import batched
from pathlib import Path
from typing import IO, Any

from onyx.configs.app_configs import INDEX_BATCH_SIZE, SKIP_SPREADSHEET_CONTENT
from onyx.configs.constants import DocumentSource, FileOrigin
from onyx.connectors.cross_connector_utils.miscellaneous_utils import (
    process_onyx_metadata,
)
from onyx.connectors.cross_connector_utils.tabular_section_utils import (
    is_tabular_file,
    tabular_file_to_sections,
)
from onyx.connectors.file.metadata import (
    file_document_id,
    load_zip_metadata,
    zip_metadata_entry,
    zip_metadata_uploaded_at,
)
from onyx.connectors.interfaces import (
    GenerateDocumentsOutput,
    GenerateSlimDocumentOutput,
    LoadConnector,
    SecondsSinceUnixEpoch,
    SlimConnector,
)
from onyx.connectors.models import (
    Document,
    HierarchyNode,
    ImageSection,
    SlimDocument,
    TabularSection,
    TextSection,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.file_record import get_filerecords_by_file_ids
from onyx.file_processing.extract_file_text import (
    ExtractionResult,
    extract_text_and_images,
    get_file_ext,
)
from onyx.file_processing.file_types import OnyxFileExtensions, is_indexable_file_type
from onyx.file_processing.image_utils import store_image_and_create_section
from onyx.file_store.file_store import get_default_file_store
from onyx.file_store.staging import RawFileCallback
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface
from onyx.utils.logger import setup_logger

logger = setup_logger()


def _create_image_section(
    image_data: bytes,
    parent_file_name: str,
    display_name: str,
    media_type: str | None = None,
    link: str | None = None,
    idx: int = 0,
) -> tuple[ImageSection, str | None]:
    """
    Creates an ImageSection for an image file or embedded image.
    Stores the image in FileStore but does not generate a summary.

    Args:
        image_data: Raw image bytes
        db_session: Database session
        parent_file_name: Name of the parent file (for embedded images)
        display_name: Display name for the image
        idx: Index for embedded images

    Returns:
        Tuple of (ImageSection, stored_file_name or None)
    """
    file_id = f"{parent_file_name}_embedded_{idx}" if idx > 0 else parent_file_name

    try:
        section, stored_file_name = store_image_and_create_section(
            image_data=image_data,
            file_id=file_id,
            display_name=display_name,
            media_type=(
                media_type if media_type is not None else "application/octet-stream"
            ),
            link=link,
            file_origin=FileOrigin.CONNECTOR,
        )
        return section, stored_file_name
    except Exception as e:
        logger.error("Failed to store image %s: %s", display_name, e)
        raise e


class FileProcessingError(Exception):
    """A file that holds content but failed to process."""

    def __init__(self, document_id: str, message: str) -> None:
        super().__init__(message)
        self.document_id = document_id


def _process_file(
    file_id: str,
    file_name: str,
    file: IO[Any],
    metadata: dict[str, Any] | None,
    pdf_pass: str | None,
    file_type: str | None,
    stage: RawFileCallback | None,
    skip_spreadsheet_content: bool = False,
    file_size: int | None = None,
    uploaded_at: datetime | None = None,
    fail_on_error: bool = False,
) -> list[Document]:
    """
    Process a file and return a list of Documents.
    For images, creates ImageSection objects without summarization.
    For documents with embedded images, extracts and stores the images.
    ``fail_on_error`` raises FileProcessingError where it would skip a file.
    """
    if metadata is None:
        metadata = {}

    extension = get_file_ext(file_name)

    if not is_indexable_file_type(file_name, None, allow_images=True):
        logger.warning(
            "Skipping file '%s' with unrecognized extension '%s'", file_name, extension
        )
        return []

    onyx_metadata, custom_tags = process_onyx_metadata(metadata)
    file_display_name = onyx_metadata.file_display_name or os.path.basename(file_name)
    # Stable unless the file or its metadata changes, so the hash gate can skip.
    time_updated = onyx_metadata.doc_updated_at or uploaded_at
    primary_owners = onyx_metadata.primary_owners
    secondary_owners = onyx_metadata.secondary_owners
    link = onyx_metadata.link

    source_type = onyx_metadata.source_type or DocumentSource.FILE

    doc_id = file_document_id(file_id, onyx_metadata.document_id)
    title = metadata.get("title") or file_display_name

    if extension in OnyxFileExtensions.IMAGE_EXTENSIONS:
        image_data = file.read()
        if not image_data:
            logger.warning("Empty image file: %s", file_name)
            return []

        try:
            section, _ = _create_image_section(
                image_data=image_data,
                parent_file_name=file_id,
                display_name=title,
                media_type=file_type,
            )

            return [
                Document(
                    id=doc_id,
                    sections=[section],
                    source=source_type,
                    semantic_identifier=file_display_name,
                    title=title,
                    doc_updated_at=time_updated,
                    primary_owners=primary_owners,
                    secondary_owners=secondary_owners,
                    metadata=custom_tags,
                    file_id=file_id,
                    source_mime_type=file_type,
                    source_size_bytes=file_size,
                )
            ]
        except Exception as e:
            if fail_on_error:
                raise FileProcessingError(doc_id, str(e)) from e
            logger.error("Failed to process image file %s: %s", file_name, e)
            return []

    # 2) Otherwise: text-based approach. Possibly with embedded images.
    file.seek(0)

    extraction_result: ExtractionResult
    if (
        skip_spreadsheet_content
        and extension in OnyxFileExtensions.SPREADSHEET_EXTENSIONS
    ):
        extraction_result = ExtractionResult(
            text_content="", embedded_images=[], metadata={}
        )
    else:
        extraction_result = extract_text_and_images(
            file=file,
            file_name=file_name,
            pdf_pass=pdf_pass,
            content_type=file_type,
        )

    # Each file may have file-specific ONYX_METADATA https://docs.onyx.app/admins/connectors/official/file
    # If so, we should add it to any metadata processed so far
    if extraction_result.metadata:
        logger.debug(
            "Found file-specific metadata for %s: %s",
            file_name,
            extraction_result.metadata,
        )
        onyx_metadata, more_custom_tags = process_onyx_metadata(
            extraction_result.metadata
        )

        custom_tags.update(more_custom_tags)

        # File-specific metadata overrides metadata processed so far
        source_type = onyx_metadata.source_type or source_type
        primary_owners = onyx_metadata.primary_owners or primary_owners
        secondary_owners = onyx_metadata.secondary_owners or secondary_owners
        time_updated = onyx_metadata.doc_updated_at or time_updated
        file_display_name = onyx_metadata.file_display_name or file_display_name
        title = onyx_metadata.title or onyx_metadata.file_display_name or title
        link = onyx_metadata.link or link

    # Build sections: first the text as a single Section
    sections: list[TextSection | ImageSection | TabularSection] = []
    # TODO(auth-perf): documents indexed before every upload stamped
    # `Document.file_id` still need the JSONB fallback in
    # `_user_can_access_connector_file`. A backfill lets us drop it.
    if is_tabular_file(file_name):
        if stage is None:
            logger.warning(
                "Skipping tabular file %s because raw_file_callback is not set",
                file_name,
            )
            return []

        lowered_name = file_name.lower()
        if lowered_name.endswith(tuple(OnyxFileExtensions.SPREADSHEET_EXTENSIONS)):
            file.seek(0)
            tabular_source: IO[bytes] = file
        else:
            tabular_source = BytesIO(
                extraction_result.text_content.encode("utf-8", errors="replace")
            )
        try:
            sections.extend(
                tabular_file_to_sections(
                    file=tabular_source,
                    file_name=file_name,
                    stage=stage,
                    link=link or "",
                    skip_content=skip_spreadsheet_content,
                )
            )
        except Exception as e:
            if fail_on_error:
                raise FileProcessingError(doc_id, str(e)) from e
            logger.error("Failed to process tabular file %s: %s", file_name, e)
            return []
        if not sections:
            logger.warning("No content extracted from tabular file %s", file_name)
            return []
    elif extraction_result.text_content.strip():
        logger.debug("Creating TextSection for %s with link: %s", file_name, link)
        sections.append(
            TextSection(link=link, text=extraction_result.text_content.strip())
        )

    for idx, (img_data, _img_name) in enumerate(
        extraction_result.embedded_images, start=1
    ):
        try:
            image_section, stored_file_name = _create_image_section(
                image_data=img_data,
                parent_file_name=file_id,
                display_name=f"{title} - image {idx}",
                media_type="application/octet-stream",  # Default media type for embedded images
                idx=idx,
            )
            sections.append(image_section)
            logger.debug(
                "Created ImageSection for embedded image %s in %s, stored as: %s",
                idx,
                file_name,
                stored_file_name,
            )
        except Exception as e:
            logger.warning(
                "Failed to process embedded image %s in %s: %s", idx, file_name, e
            )

    return [
        Document(
            id=doc_id,
            sections=sections,
            source=source_type,
            semantic_identifier=file_display_name,
            title=title,
            doc_updated_at=time_updated,
            primary_owners=primary_owners,
            secondary_owners=secondary_owners,
            metadata=custom_tags,
            file_id=file_id,
            source_mime_type=file_type,
            source_size_bytes=file_size,
        )
    ]


class LocalFileConnector(LoadConnector, SlimConnector):
    """
    Connector that reads files from Postgres and yields Documents, including
    embedded image extraction without summarization.

    file_locations are S3/Filestore UUIDs
    file_names are the names of the files
    """

    # Note: file_names is a required parameter, but should not break backwards compatibility.
    # If add_file_names migration is not run, old file connector configs will not have file_names.
    # file_names is only used for display purposes in the UI and file_locations is used as a fallback.
    def __init__(
        self,
        file_locations: list[Path | str],
        file_names: list[str] | None = None,  # noqa: ARG002
        zip_metadata_file_id: str | None = None,
        zip_metadata: dict[str, Any] | None = None,  # Deprecated, for backwards compat
        batch_size: int = INDEX_BATCH_SIZE,
    ) -> None:
        self.file_locations = [str(loc) for loc in file_locations]
        # Not an __init__ parameter, so it stays out of the connector config.
        # The user file loader sets it to False to keep spreadsheet content.
        self.skip_spreadsheet_content: bool = SKIP_SPREADSHEET_CONTENT
        self.batch_size = batch_size
        self.pdf_pass: str | None = None
        self._zip_metadata_file_id = zip_metadata_file_id
        self._zip_metadata_deprecated = zip_metadata

    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        self.pdf_pass = credentials.get("pdf_password")

        return None

    def retrieve_all_slim_docs(
        self,
        start: SecondsSinceUnixEpoch | None = None,  # noqa: ARG002
        end: SecondsSinceUnixEpoch | None = None,  # noqa: ARG002
        callback: IndexingHeartbeatInterface | None = None,  # noqa: ARG002
    ) -> GenerateSlimDocumentOutput:
        """List the IDs assigned before content extraction, without opening the files."""
        if not self.file_locations:
            return
        metadata = load_zip_metadata(
            self._zip_metadata_file_id, self._zip_metadata_deprecated, strict=True
        )
        has_missing_records = False
        for batch in batched(self.file_locations, 500, strict=False):
            file_ids = set(batch)
            with get_session_with_current_tenant() as db_session:
                records = get_filerecords_by_file_ids(list(file_ids), db_session)
                missing = file_ids.difference(record.file_id for record in records)
                has_missing_records = has_missing_records or bool(missing)
                documents: list[SlimDocument | HierarchyNode] = [
                    SlimDocument(id=file_document_id(file_id, None))
                    for file_id in missing
                ]
                for record in records:
                    name = record.display_name
                    if not is_indexable_file_type(name, None, allow_images=True):
                        continue
                    if (
                        record.file_size == 0
                        and get_file_ext(name) in OnyxFileExtensions.IMAGE_EXTENSIONS
                    ):
                        continue
                    entry = zip_metadata_entry(metadata, name)
                    document_id = process_onyx_metadata(entry)[0].document_id
                    documents.append(
                        SlimDocument(id=file_document_id(record.file_id, document_id))
                    )
            yield documents

        if has_missing_records:
            # Indexing looks up custom IDs by the stored display name. Without
            # that row any ID in the current manifest could belong to the upload.
            logger.warning(
                "Some configured uploads have no file record. Pruning keeps their "
                "default IDs and the custom IDs still in the manifest."
            )
            custom_ids = (
                entry["id"]
                for entry in metadata.values()
                if isinstance(entry, dict)
                and isinstance(entry.get("id"), str)
                and entry["id"]
            )
            for ids in batched(custom_ids, 500, strict=False):
                yield [SlimDocument(id=doc_id) for doc_id in ids]

    def load_from_state(self) -> GenerateDocumentsOutput:
        """
        Iterates over each file path, fetches from Postgres, tries to parse text
        or images, and yields Document batches.
        """
        zip_metadata = self._load_zip_metadata(strict=False)
        metadata_uploaded_at = zip_metadata_uploaded_at(self._zip_metadata_file_id)
        if not self._zip_metadata_file_id and self._zip_metadata_deprecated:
            # Inline metadata has no upload time, so keep the old always-advance date.
            metadata_uploaded_at = datetime.now(timezone.utc)

        documents: list[Document | HierarchyNode] = []
        for file_id in self.file_locations:
            documents.extend(
                self._process_stored_file(
                    file_id,
                    zip_metadata,
                    metadata_uploaded_at=metadata_uploaded_at,
                    fail_on_error=False,
                )
            )

            if len(documents) >= self.batch_size:
                yield documents

                documents = []

        if documents:
            yield documents

    def retrieve_all_slim_docs(
        self,
        start: SecondsSinceUnixEpoch | None = None,  # noqa: ARG002
        end: SecondsSinceUnixEpoch | None = None,  # noqa: ARG002
        callback: IndexingHeartbeatInterface | None = None,  # noqa: ARG002
    ) -> GenerateSlimDocumentOutput:
        """The prune listing. A file that failed to process keeps its id, so
        the prune does not delete what indexing stored for it."""
        zip_metadata = self._load_zip_metadata(strict=True)
        slim_docs: list[SlimDocument | HierarchyNode] = []
        for file_id in self.file_locations:
            try:
                slim_docs.extend(
                    SlimDocument(
                        id=doc.id,
                        external_access=doc.external_access,
                        doc_created_at=doc.doc_created_at,
                    )
                    for doc in self._process_stored_file(
                        file_id, zip_metadata, fail_on_error=True
                    )
                )
            except FileProcessingError as e:
                logger.warning(
                    "Failed to process file %s, keeping its document: %s",
                    file_id,
                    e,
                )
                slim_docs.append(SlimDocument(id=e.document_id))

            if len(slim_docs) >= self.batch_size:
                yield slim_docs
                slim_docs = []

        if slim_docs:
            yield slim_docs

    def _load_zip_metadata(self, *, strict: bool) -> dict[str, Any]:
        # Metadata can set document ids, so the prune listing needs it.
        return load_zip_metadata(
            self._zip_metadata_file_id, self._zip_metadata_deprecated, strict=strict
        )

    def _process_stored_file(
        self,
        file_id: str,
        zip_metadata: dict[str, Any],
        *,
        metadata_uploaded_at: datetime | None = None,
        fail_on_error: bool,
    ) -> list[Document]:
        file_store = get_default_file_store()
        file_record = file_store.read_file_record(file_id=file_id)
        if not file_record:
            # typically an unsupported extension
            logger.warning("No file record found for '%s' in PG; skipping.", file_id)
            return []

        metadata = zip_metadata_entry(zip_metadata, file_record.display_name)
        file_io = file_store.read_file(file_id=file_id, mode="b")
        return _process_file(
            file_id=file_id,
            file_name=file_record.display_name,
            file=file_io,
            metadata=metadata,
            pdf_pass=self.pdf_pass,
            file_type=file_record.file_type,
            stage=self.raw_file_callback,
            skip_spreadsheet_content=self.skip_spreadsheet_content,
            file_size=file_record.file_size,
            uploaded_at=max(
                filter(None, [file_record.created_at, metadata_uploaded_at]),
                default=None,
            ),
            fail_on_error=fail_on_error,
        )


if __name__ == "__main__":
    connector = LocalFileConnector(
        file_locations=[os.environ["TEST_FILE"]],
        file_names=[os.environ["TEST_FILE"]],
    )
    connector.load_credentials({"pdf_password": os.environ.get("PDF_PASSWORD")})
    doc_batches = connector.load_from_state()
    for batch in doc_batches:
        print("BATCH:", batch)
