from __future__ import annotations

import time
from collections.abc import Generator
from datetime import timedelta
from typing import Any

from onyx.configs.app_configs import (
    INDEX_BATCH_SIZE,
    JIRA_CONNECTOR_LABELS_TO_SKIP,
    JIRA_SLIM_PAGE_SIZE,
)
from onyx.configs.constants import DocumentSource
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.cross_connector_utils.miscellaneous_utils import time_str_to_utc
from onyx.connectors.exceptions import ConnectorValidationError
from onyx.connectors.interfaces import GenerateSlimDocumentOutput, SecondsSinceUnixEpoch
from onyx.connectors.jira.connector import (
    _FIELD_CREATED,
    _FIELD_KEY,
    _FIELD_PARENT,
    _FIELD_PROJECT,
    JiraConnector,
    JiraIssue,
    _issue_key,
    _perform_jql_search,
    make_checkpoint_callback,
)
from onyx.connectors.jira.source_operations import JiraSourceOperations
from onyx.connectors.jira.utils import build_jira_url, get_issue_field
from onyx.connectors.models import Document, HierarchyNode, SlimDocument
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface
from onyx.utils.logger import setup_logger

logger = setup_logger()

JSM_PROJECT_TYPE_KEY = "service_desk"
_JSM_REQUEST_TYPE_FIELD = "customfield_10010"


def extract_jsm_metadata(issue: JiraIssue) -> dict[str, str]:
    """Extract Jira Service Management request type and portal status metadata."""
    fields = issue.get("fields")
    if not isinstance(fields, dict):
        return {}

    metadata: dict[str, str] = {}
    request_field = fields.get(_JSM_REQUEST_TYPE_FIELD)
    if not isinstance(request_field, dict):
        request_field = fields.get("requestType")

    if isinstance(request_field, dict):
        req_type = request_field.get("requestType")
        if isinstance(req_type, dict):
            name = req_type.get("name")
            if isinstance(name, str) and name.strip():
                metadata["request_type"] = name.strip()
            sd_id = req_type.get("serviceDeskId")
            if sd_id is not None and str(sd_id).strip():
                metadata["service_desk_id"] = str(sd_id).strip()
        elif isinstance(request_field.get("name"), str) and request_field["name"].strip():
            metadata["request_type"] = request_field["name"].strip()

        current_status = request_field.get("currentStatus")
        if isinstance(current_status, dict):
            portal_status = current_status.get("status")
            if isinstance(portal_status, str) and portal_status.strip():
                metadata["portal_status"] = portal_status.strip()

        if "service_desk_id" not in metadata and request_field.get("serviceDeskId") is not None:
            sd_val = str(request_field["serviceDeskId"]).strip()
            if sd_val:
                metadata["service_desk_id"] = sd_val
    elif isinstance(request_field, str) and request_field.strip():
        metadata["request_type"] = request_field.strip()

    if "portal_status" not in metadata:
        top_status = fields.get("currentStatus")
        if isinstance(top_status, dict):
            status_val = top_status.get("status")
            if isinstance(status_val, str) and status_val.strip():
                metadata["portal_status"] = status_val.strip()

    return metadata


class JiraServiceManagementConnector(JiraConnector):
    """Connector for Jira Service Management service desk projects and tickets."""

    def __init__(
        self,
        jira_base_url: str,
        project_key: str | None = None,
        comment_email_blacklist: list[str] | None = None,
        batch_size: int = INDEX_BATCH_SIZE,
        labels_to_skip: list[str] = JIRA_CONNECTOR_LABELS_TO_SKIP,
        jql_query: str | None = None,
        scoped_token: bool = False,
        service_desk_only: bool = True,
        include_request_type_metadata: bool = True,
    ) -> None:
        super().__init__(
            jira_base_url=jira_base_url,
            project_key=project_key,
            comment_email_blacklist=comment_email_blacklist,
            batch_size=batch_size,
            labels_to_skip=labels_to_skip,
            jql_query=jql_query,
            scoped_token=scoped_token,
        )
        self.service_desk_only = service_desk_only
        self.include_request_type_metadata = include_request_type_metadata
        self._service_desk_project_keys: set[str] | None = None

    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        self._source_operations = JiraSourceOperations(
            credentials_provider=OnyxStaticCredentialsProvider(
                None, DocumentSource.JIRA_SERVICE_MANAGEMENT.value, credentials
            ),
            connector_specific_config={
                "jira_base_url": self.jira_base,
                "scoped_token": self.scoped_token,
            },
        )
        self._service_desk_project_keys = None
        return None

    def _get_service_desk_project_keys(self) -> set[str] | None:
        if self._service_desk_project_keys is not None:
            return self._service_desk_project_keys
        try:
            projects = self.source_operations.list_projects()
        except Exception as exc:
            logger.warning(
                "Unable to list projects for service_desk filtering; skipping type cache: %s",
                exc,
            )
            return None

        keys = {
            str(proj["key"])
            for proj in projects
            if isinstance(proj, dict)
            and proj.get("key")
            and proj.get("projectTypeKey") == JSM_PROJECT_TYPE_KEY
        }
        self._service_desk_project_keys = keys
        return keys

    def _is_jsm_project_in_scope(self, project: dict[str, Any] | None) -> bool:
        if not self.service_desk_only or self.jira_project or self.jql_query:
            return True
        if not isinstance(project, dict):
            return False

        project_type = project.get("projectTypeKey")
        if isinstance(project_type, str) and project_type:
            return project_type == JSM_PROJECT_TYPE_KEY

        project_key = project.get(_FIELD_KEY)
        if not project_key:
            return False
        service_desk_keys = self._get_service_desk_project_keys()
        if service_desk_keys is None:
            return True
        return str(project_key) in service_desk_keys

    def _issue_to_items(
        self,
        issue: JiraIssue,
        seen_hierarchy_node_ids: set[str],
        include_permissions: bool,
    ) -> Generator[Document | HierarchyNode, None, None]:
        project = get_issue_field(issue, _FIELD_PROJECT)
        if not self._is_jsm_project_in_scope(project):
            return

        jsm_meta = (
            extract_jsm_metadata(issue)
            if self.include_request_type_metadata
            else {}
        )
        for item in super()._issue_to_items(
            issue=issue,
            seen_hierarchy_node_ids=seen_hierarchy_node_ids,
            include_permissions=include_permissions,
        ):
            if isinstance(item, Document):
                item.source = DocumentSource.JIRA_SERVICE_MANAGEMENT
                if jsm_meta:
                    item.metadata = {**(item.metadata or {}), **jsm_meta}
            yield item

    def _retrieve_all_slim_docs(
        self,
        start: SecondsSinceUnixEpoch | None = None,
        end: SecondsSinceUnixEpoch | None = None,
        callback: IndexingHeartbeatInterface | None = None,  # noqa: ARG002
        *,
        include_permissions: bool,
    ) -> GenerateSlimDocumentOutput:
        one_day = timedelta(hours=24).total_seconds()
        start = start or 0
        end = end or time.time() + one_day

        jql = self._get_jql_query(start, end)
        checkpoint = self.build_dummy_checkpoint()
        checkpoint_callback = make_checkpoint_callback(checkpoint)
        prev_offset = 0
        current_offset = 0
        slim_doc_batch: list[SlimDocument | HierarchyNode] = []
        seen_hierarchy_node_ids: set[str] = set()

        while checkpoint.has_more:
            for issue in _perform_jql_search(
                source_operations=self.source_operations,
                jql=jql,
                start=current_offset,
                max_results=JIRA_SLIM_PAGE_SIZE,
                all_issue_ids=checkpoint.all_issue_ids,
                checkpoint_callback=checkpoint_callback,
                nextPageToken=checkpoint.cursor,
                ids_done=checkpoint.ids_done,
            ):
                current_offset += 1
                project = get_issue_field(issue, _FIELD_PROJECT)
                project_key = project[_FIELD_KEY] if project else None
                project_name = project.get("name") if project else None
                if not project_key or not self._is_jsm_project_in_scope(project):
                    continue

                slim_doc_batch.extend(
                    self._yield_project_hierarchy_node(
                        project_key, project_name, seen_hierarchy_node_ids
                    )
                )
                parent = get_issue_field(issue, _FIELD_PARENT)
                if parent:
                    slim_doc_batch.extend(
                        self._yield_parent_hierarchy_node_if_epic(
                            parent, project_key, seen_hierarchy_node_ids
                        )
                    )
                if self._is_epic(issue):
                    slim_doc_batch.extend(
                        self._yield_epic_hierarchy_node(
                            issue, project_key, seen_hierarchy_node_ids
                        )
                    )

                doc_id = build_jira_url(self.jira_base, _issue_key(issue))
                created = get_issue_field(issue, _FIELD_CREATED)
                slim_doc_batch.append(
                    SlimDocument(
                        id=doc_id,
                        external_access=(
                            self._get_project_permissions(project_key)
                            if include_permissions
                            else None
                        ),
                        parent_hierarchy_raw_node_id=self._get_parent_hierarchy_raw_node_id(
                            issue, project_key
                        ),
                        doc_created_at=time_str_to_utc(created) if created else None,
                    )
                )
                if len(slim_doc_batch) >= JIRA_SLIM_PAGE_SIZE:
                    yield slim_doc_batch
                    slim_doc_batch = []

            self.update_checkpoint_for_next_run(
                checkpoint, current_offset, prev_offset, JIRA_SLIM_PAGE_SIZE
            )
            prev_offset = current_offset

        if slim_doc_batch:
            yield slim_doc_batch

    def validate_connector_settings(self) -> None:
        super().validate_connector_settings()
        if self.jira_project and self.service_desk_only and not self.jql_query:
            try:
                project = self.source_operations.get_project(
                    project_key=self.jira_project
                )
            except Exception as exc:
                self._handle_jira_connector_settings_error(exc)
                return
            project_type = (
                project.get("projectTypeKey") if isinstance(project, dict) else None
            )
            if project_type and project_type != JSM_PROJECT_TYPE_KEY:
                raise ConnectorValidationError(
                    f"Project '{self.jira_project}' has projectTypeKey='{project_type}', "
                    f"expected '{JSM_PROJECT_TYPE_KEY}'."
                )
