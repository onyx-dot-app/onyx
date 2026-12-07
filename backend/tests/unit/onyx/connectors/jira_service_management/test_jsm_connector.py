from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import sys
import types
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from pydantic import BaseModel
except ModuleNotFoundError:
    pydantic_stub = types.ModuleType("pydantic")

    class BaseModel:  # type: ignore[no-redef]
        def __init__(self, **kwargs: Any) -> None:
            cls = type(self)
            annotations: dict[str, Any] = {}
            for base in reversed(cls.__mro__):
                annotations.update(getattr(base, "__annotations__", {}))
            for attr_name in annotations:
                if attr_name in kwargs:
                    val = kwargs[attr_name]
                elif hasattr(cls, attr_name):
                    val = getattr(cls, attr_name)
                else:
                    raise ValueError(f"Missing required field: {attr_name}")
                setattr(self, attr_name, val)
            for attr_name, val in kwargs.items():
                setattr(self, attr_name, val)
            for name in dir(cls):
                fn = getattr(cls, name, None)
                fields = getattr(fn, "__pydantic_fields__", None)
                if fields:
                    for field_name in fields:
                        if hasattr(self, field_name):
                            setattr(self, field_name, fn(getattr(self, field_name)))

    def field_validator(*field_names: str):  # type: ignore[no-redef]
        def _decorator(fn: Any) -> Any:
            target = fn.__func__ if isinstance(fn, classmethod) else fn
            target.__pydantic_fields__ = field_names
            return fn

        return _decorator

    pydantic_stub.BaseModel = BaseModel
    pydantic_stub.field_validator = field_validator
    sys.modules["pydantic"] = pydantic_stub

# Ensure backend/ is importable when running unittest directly from deliverables/bounty_prs/...
_TESTS_ROOT = Path(__file__).resolve().parents[5]
if str(_TESTS_ROOT) not in sys.path:
    sys.path.insert(0, str(_TESTS_ROOT))


def _install_minimal_onyx_stubs() -> None:
    """Install lightweight stubs only for sibling onyx modules absent in standalone test runs."""
    if "onyx.connectors.jira.connector" in sys.modules:
        return
    try:
        import onyx.connectors.jira.connector  # type: ignore  # noqa: F401
        return
    except ModuleNotFoundError:
        pass

    def _ensure_pkg(name: str) -> types.ModuleType:
        if name in sys.modules:
            return sys.modules[name]
        mod = types.ModuleType(name)
        pkg_dir = _TESTS_ROOT / name.replace(".", "/")
        mod.__path__ = [str(pkg_dir)] if pkg_dir.is_dir() else []  # type: ignore[attr-defined]
        sys.modules[name] = mod
        return mod

    for pkg in [
        "onyx",
        "onyx.configs",
        "onyx.connectors",
        "onyx.connectors.cross_connector_utils",
        "onyx.connectors.jira",
        "onyx.db",
        "onyx.indexing",
        "onyx.utils",
    ]:
        _ensure_pkg(pkg)

    # onyx.configs.app_configs
    app_configs = types.ModuleType("onyx.configs.app_configs")
    app_configs.INDEX_BATCH_SIZE = 8
    app_configs.JIRA_CONNECTOR_LABELS_TO_SKIP = []
    app_configs.JIRA_CONNECTOR_MAX_TICKET_SIZE = 100000
    app_configs.JIRA_SLIM_PAGE_SIZE = 50
    app_configs.INTEGRATION_TESTS_MODE = False
    sys.modules["onyx.configs.app_configs"] = app_configs

    # onyx.connectors.atlassian_query
    atlassian_query = types.ModuleType("onyx.connectors.atlassian_query")
    atlassian_query.has_order_by = lambda value: "order by" in value.lower()
    sys.modules["onyx.connectors.atlassian_query"] = atlassian_query

    # onyx.connectors.field_policy
    field_policy = types.ModuleType("onyx.connectors.field_policy")

    class FieldClass(str, Enum):
        IDENTITY = "identity"
        SCOPE = "scope"
        BEHAVIOR = "behavior"
        COSMETIC = "cosmetic"

    class ScopeDirection(str, Enum):
        NONE = "none"

    class ScopeInclude:
        def __init__(self, empty_means_all: bool = False) -> None:
            self.empty_means_all = empty_means_all

    class ScopeExclude:
        pass

    class ScopeOpaque:
        pass

    class FieldPolicy:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.args = args
            self.kwargs = kwargs

    field_policy.FieldClass = FieldClass
    field_policy.FieldPolicy = FieldPolicy
    field_policy.ScopeDirection = ScopeDirection
    field_policy.ScopeExclude = ScopeExclude
    field_policy.ScopeInclude = ScopeInclude
    field_policy.ScopeOpaque = ScopeOpaque
    sys.modules["onyx.connectors.field_policy"] = field_policy

    # onyx.connectors.connector_config
    connector_config = types.ModuleType("onyx.connectors.connector_config")

    class ConnectorConfig(BaseModel):
        pass

    class CredentialBinding(BaseModel):
        pass

    connector_config.ConnectorConfig = ConnectorConfig
    connector_config.CredentialBinding = CredentialBinding
    connector_config.field_format_error = lambda msg: ValueError(msg)
    sys.modules["onyx.connectors.connector_config"] = connector_config

    # onyx.connectors.planning_rule
    planning_rule = types.ModuleType("onyx.connectors.planning_rule")

    @dataclass
    class ConnectorChangeOverride:
        scope_directions: dict[str, Any] = field(default_factory=dict)

    planning_rule.ConnectorChangeOverride = ConnectorChangeOverride
    sys.modules["onyx.connectors.planning_rule"] = planning_rule

    # onyx.connectors.jira.config
    jira_config = types.ModuleType("onyx.connectors.jira.config")
    jira_config.JQL_ORDER_BY_ERROR = (
        "Unsupported clause: ORDER BY. Jira does not allow it inside the sync filter."
    )

    class JiraCredentialBinding(CredentialBinding):
        jira_base_url: str
        scoped_token: bool = False

    class JiraConnectorConfig(JiraCredentialBinding, ConnectorConfig):
        project_key: Optional[str] = None
        comment_email_blacklist: Optional[List[str]] = None
        batch_size: int = 8
        labels_to_skip: List[str] = []
        jql_query: Optional[str] = None

    jira_config.JiraCredentialBinding = JiraCredentialBinding
    jira_config.JiraConnectorConfig = JiraConnectorConfig
    sys.modules["onyx.connectors.jira.config"] = jira_config

    #Stub all other ConnectorConfig imports referenced by registry.py
    _registry_configs = [
        ("airtable", "AirtableConnectorConfig"),
        ("asana", "AsanaConnectorConfig"),
        ("axero", "AxeroConnectorConfig"),
        ("azure_datalake", "AzureDataLakeConnectorConfig"),
        ("bitbucket", "BitbucketConnectorConfig"),
        ("blob", "BlobStorageConnectorConfig"),
        ("bookstack", "BookstackConnectorConfig"),
        ("box", "BoxConnectorConfig"),
        ("braintrust", "BraintrustConnectorConfig"),
        ("canvas", "CanvasConnectorConfig"),
        ("clickup", "ClickupConnectorConfig"),
        ("coda", "CodaConnectorConfig"),
        ("confluence", "ConfluenceConnectorConfig"),
        ("discord", "DiscordConnectorConfig"),
        ("discourse", "DiscourseConnectorConfig"),
        ("document360", "Document360ConnectorConfig"),
        ("dropbox", "DropboxConnectorConfig"),
        ("drupal_wiki", "DrupalWikiConnectorConfig"),
        ("egnyte", "EgnyteConnectorConfig"),
        ("file", "LocalFileConnectorConfig"),
        ("fireflies", "FirefliesConnectorConfig"),
        ("freshdesk", "FreshdeskConnectorConfig"),
        ("gitbook", "GitbookConnectorConfig"),
        ("github", "GithubConnectorConfig"),
        ("gitlab", "GitlabConnectorConfig"),
        ("gmail", "GmailConnectorConfig"),
        ("gong", "GongConnectorConfig"),
        ("google_drive", "GoogleDriveConnectorConfig"),
        ("google_site", "GoogleSitesConnectorConfig"),
        ("guru", "GuruConnectorConfig"),
        ("highspot", "HighspotConnectorConfig"),
        ("hubspot", "HubSpotConnectorConfig"),
        ("imap", "ImapConnectorConfig"),
        ("linear", "LinearConnectorConfig"),
        ("loopio", "LoopioConnectorConfig"),
        ("lumapps", "LumAppsConnectorConfig"),
        ("mediawiki", "MediaWikiConnectorConfig"),
        ("mock_connector", "MockConnectorConfig"),
        ("notion", "NotionConnectorConfig"),
        ("onedrive", "OneDriveConnectorConfig"),
        ("outline", "OutlineConnectorConfig"),
        ("outlook", "OutlookConnectorConfig"),
        ("productboard", "ProductboardConnectorConfig"),
        ("salesforce", "SalesforceConnectorConfig"),
        ("sharepoint", "SharepointConnectorConfig"),
        ("slab", "SlabConnectorConfig"),
        ("slack", "SlackConnectorConfig"),
        ("teams", "TeamsConnectorConfig"),
        ("testrail", "TestRailConnectorConfig"),
        ("web", "WebConnectorConfig"),
        ("wikipedia", "WikipediaConnectorConfig"),
        ("xenforo", "XenforoConnectorConfig"),
        ("youtrack", "YouTrackConnectorConfig"),
        ("zendesk", "ZendeskConnectorConfig"),
        ("zoom", "ZoomConnectorConfig"),
        ("zulip", "ZulipConnectorConfig"),
    ]
    for mod_suffix, cls_name in _registry_configs:
        m = types.ModuleType(f"onyx.connectors.{mod_suffix}.config")
        setattr(m, cls_name, type(cls_name, (ConnectorConfig,), {}))
        sys.modules[f"onyx.connectors.{mod_suffix}.config"] = m

    # onyx.configs.constants extra enums imported by other modules if needed
    # Real constants.py is loaded from backend/onyx/configs/constants.py,
    # it only needs OnyxCeleryTask? Let's check: constants.py has its own enums!

    # onyx.connectors.exceptions
    exceptions = types.ModuleType("onyx.connectors.exceptions")

    class ConnectorValidationError(Exception):
        pass

    class CredentialExpiredError(ConnectorValidationError):
        pass

    class InsufficientPermissionsError(ConnectorValidationError):
        pass

    class UnexpectedValidationError(ConnectorValidationError):
        pass

    exceptions.ConnectorValidationError = ConnectorValidationError
    exceptions.CredentialExpiredError = CredentialExpiredError
    exceptions.InsufficientPermissionsError = InsufficientPermissionsError
    exceptions.UnexpectedValidationError = UnexpectedValidationError
    sys.modules["onyx.connectors.exceptions"] = exceptions

    # onyx.connectors.credentials_provider
    creds_mod = types.ModuleType("onyx.connectors.credentials_provider")

    class OnyxStaticCredentialsProvider:
        def __init__(self, tenant_id: Any, source: str, credentials: dict[str, Any]) -> None:
            self.tenant_id = tenant_id
            self.source = source
            self.credentials = credentials

    creds_mod.OnyxStaticCredentialsProvider = OnyxStaticCredentialsProvider
    sys.modules["onyx.connectors.credentials_provider"] = creds_mod

    # onyx.connectors.cross_connector_utils.miscellaneous_utils
    misc_mod = types.ModuleType("onyx.connectors.cross_connector_utils.miscellaneous_utils")

    def time_str_to_utc(val: str | None) -> datetime | None:
        if not val:
            return None
        return datetime.fromisoformat(val.replace("Z", "+00:00")).astimezone(timezone.utc)

    misc_mod.time_str_to_utc = time_str_to_utc
    misc_mod.is_atlassian_date_error = lambda e: False
    sys.modules["onyx.connectors.cross_connector_utils.miscellaneous_utils"] = misc_mod

    # onyx.connectors.interfaces
    interfaces = types.ModuleType("onyx.connectors.interfaces")
    interfaces.SecondsSinceUnixEpoch = float
    interfaces.GenerateSlimDocumentOutput = Any
    sys.modules["onyx.connectors.interfaces"] = interfaces

    # onyx.connectors.models
    models = types.ModuleType("onyx.connectors.models")

    @dataclass
    class ConnectorCheckpoint:
        has_more: bool = True

    @dataclass
    class TextSection:
        link: str
        text: str

    @dataclass
    class Document:
        id: str
        sections: list[TextSection]
        source: Any
        semantic_identifier: str
        title: str
        doc_updated_at: datetime | None = None
        doc_created_at: datetime | None = None
        primary_owners: Any = None
        metadata: dict[str, Any] = field(default_factory=dict)
        parent_hierarchy_raw_node_id: str | None = None
        external_access: Any = None

    @dataclass
    class SlimDocument:
        id: str
        external_access: Any = None
        parent_hierarchy_raw_node_id: str | None = None
        doc_created_at: datetime | None = None

    @dataclass
    class HierarchyNode:
        raw_node_id: str
        raw_parent_id: str | None
        display_name: str
        link: str
        node_type: Any

    models.ConnectorCheckpoint = ConnectorCheckpoint
    models.Document = Document
    models.HierarchyNode = HierarchyNode
    models.SlimDocument = SlimDocument
    models.TextSection = TextSection
    sys.modules["onyx.connectors.models"] = models

    # onyx.db.enums
    db_enums = types.ModuleType("onyx.db.enums")

    class HierarchyNodeType(str, Enum):
        PROJECT = "project"
        FOLDER = "folder"

    db_enums.HierarchyNodeType = HierarchyNodeType
    sys.modules["onyx.db.enums"] = db_enums

    # onyx.indexing.indexing_heartbeat
    hb_mod = types.ModuleType("onyx.indexing.indexing_heartbeat")
    hb_mod.IndexingHeartbeatInterface = object
    sys.modules["onyx.indexing.indexing_heartbeat"] = hb_mod

    # onyx.utils.logger
    import logging

    logger_mod = types.ModuleType("onyx.utils.logger")
    logger_mod.setup_logger = lambda: logging.getLogger("onyx.test")
    sys.modules["onyx.utils.logger"] = logger_mod

    # onyx.connectors.jira.source_operations
    jira_ops = types.ModuleType("onyx.connectors.jira.source_operations")

    class JiraApiError(Exception):
        def __init__(self, status_code: int, message: str = "", body: str = "") -> None:
            super().__init__(message)
            self.status_code = status_code
            self.body = body

    class JiraSourceOperations:
        def __init__(self, credentials_provider: Any, connector_specific_config: dict[str, Any]) -> None:
            self.credentials_provider = credentials_provider
            self.connector_specific_config = connector_specific_config

        def list_projects(self, *, fast: bool = False) -> list[dict[str, Any]]:
            return []

        def get_project(self, *, project_key: str, fast: bool = False) -> dict[str, Any]:
            return {"key": project_key}

    jira_ops.JiraApiError = JiraApiError
    jira_ops.JiraSourceOperations = JiraSourceOperations
    sys.modules["onyx.connectors.jira.source_operations"] = jira_ops

    # onyx.connectors.jira.utils
    jira_utils = types.ModuleType("onyx.connectors.jira.utils")
    jira_utils.build_jira_url = lambda base, key: f"{base.rstrip('/')}/browse/{key}"
    jira_utils.get_issue_field = lambda issue, name: (issue.get("fields") or {}).get(name)
    sys.modules["onyx.connectors.jira.utils"] = jira_utils

    # onyx.connectors.jira.connector
    jira_conn = types.ModuleType("onyx.connectors.jira.connector")
    jira_conn._FIELD_CREATED = "created"
    jira_conn._FIELD_KEY = "key"
    jira_conn._FIELD_PARENT = "parent"
    jira_conn._FIELD_PROJECT = "project"
    jira_conn._issue_key = lambda issue: str(issue["key"])

    class JiraConnectorCheckpoint(ConnectorCheckpoint):
        def __init__(self, has_more: bool = True) -> None:
            self.has_more = has_more
            self.all_issue_ids: list[list[str]] = []
            self.ids_done = False
            self.cursor: str | None = None
            self.offset: int | None = None
            self.seen_hierarchy_node_ids: list[str] = []

    def make_checkpoint_callback(checkpoint: JiraConnectorCheckpoint):
        def _cb(issue_ids: Any, page_token: str | None) -> None:
            for batch in issue_ids:
                checkpoint.all_issue_ids.append(batch)
            checkpoint.cursor = page_token
            checkpoint.ids_done = page_token is None

        return _cb

    def _perform_jql_search(**kwargs: Any):
        source_operations = kwargs["source_operations"]
        return source_operations.search_issues(
            jql=kwargs["jql"],
            start_at=kwargs.get("start", 0),
            max_results=kwargs.get("max_results", 50),
        )

    class JiraConnector:
        def __init__(
            self,
            jira_base_url: str,
            project_key: str | None = None,
            comment_email_blacklist: list[str] | None = None,
            batch_size: int = 8,
            labels_to_skip: list[str] = (),
            jql_query: str | None = None,
            scoped_token: bool = False,
        ) -> None:
            self.jira_base = jira_base_url.rstrip("/")
            self.jira_project = (project_key or "").strip() or None
            self._comment_email_blacklist = list(comment_email_blacklist or [])
            self.batch_size = batch_size
            self.labels_to_skip = set(labels_to_skip)
            self.jql_query = (jql_query or "").strip() or None
            self.scoped_token = scoped_token
            self._source_operations: Any = None

        @property
        def source_operations(self) -> Any:
            return self._source_operations

        def _get_jql_query(self, start: float, end: float) -> str:
            if self.jql_query:
                return self.jql_query
            if self.jira_project:
                return f'project = "{self.jira_project}"'
            return f"updated >= {int(start)}"

        def _is_epic(self, issue: dict[str, Any]) -> bool:
            itype = ((issue.get("fields") or {}).get("issuetype") or {}).get("name")
            return isinstance(itype, str) and itype.lower() == "epic"

        def _yield_project_hierarchy_node(
            self, project_key: str, project_name: str | None, seen: set[str]
        ):
            if project_key in seen:
                return
            seen.add(project_key)
            yield HierarchyNode(
                raw_node_id=project_key,
                raw_parent_id=None,
                display_name=project_name or project_key,
                link=f"{self.jira_base}/projects/{project_key}",
                node_type=HierarchyNodeType.PROJECT,
            )

        def _yield_parent_hierarchy_node_if_epic(self, parent: Any, project_key: str, seen: set[str]):
            return iter(())

        def _yield_epic_hierarchy_node(self, issue: Any, project_key: str, seen: set[str]):
            return iter(())

        def _get_parent_hierarchy_raw_node_id(self, issue: dict[str, Any], project_key: str) -> str:
            return project_key

        def _get_project_permissions(self, project_key: str) -> Any:
            return {"project": project_key}

        def build_dummy_checkpoint(self) -> JiraConnectorCheckpoint:
            return JiraConnectorCheckpoint(has_more=True)

        def update_checkpoint_for_next_run(
            self, checkpoint: JiraConnectorCheckpoint, current: int, prev: int, page_size: int
        ) -> None:
            checkpoint.has_more = (current - prev) >= page_size

        def _issue_to_items(
            self,
            issue: dict[str, Any],
            seen_hierarchy_node_ids: set[str],
            include_permissions: bool,
        ):
            from onyx.configs.constants import DocumentSource

            fields = issue.get("fields") or {}
            labels = fields.get("labels") or []
            if any(lbl in self.labels_to_skip for lbl in labels):
                return
            project = fields.get("project") or {}
            project_key = project.get("key")
            if project_key:
                yield from self._yield_project_hierarchy_node(
                    project_key, project.get("name"), seen_hierarchy_node_ids
                )
            key = issue["key"]
            summary = fields.get("summary", "")
            desc = fields.get("description") or ""
            if isinstance(desc, dict):
                desc = str(desc)
            url = jira_utils.build_jira_url(self.jira_base, key)
            yield Document(
                id=url,
                sections=[TextSection(link=url, text=desc)],
                source=DocumentSource.JIRA,
                semantic_identifier=f"{key}: {summary}",
                title=f"{key} {summary}",
                doc_updated_at=time_str_to_utc(fields.get("updated")),
                doc_created_at=time_str_to_utc(fields.get("created")),
                metadata={"key": key, "project": project_key or ""},
                external_access=self._get_project_permissions(project_key) if include_permissions and project_key else None,
            )

        def validate_connector_settings(self) -> None:
            if self.jira_project:
                try:
                    self.source_operations.get_project(project_key=self.jira_project)
                except Exception as exc:
                    self._handle_jira_connector_settings_error(exc)
            else:
                try:
                    self.source_operations.list_projects()
                except Exception as exc:
                    self._handle_jira_connector_settings_error(exc)

        def _handle_jira_connector_settings_error(self, exc: Exception) -> None:
            status_code = getattr(exc, "status_code", None)
            if status_code == 401:
                raise CredentialExpiredError("HTTP 401")
            if status_code == 403:
                raise InsufficientPermissionsError("HTTP 403")
            raise ConnectorValidationError(f"HTTP {status_code}")

    jira_conn.JiraConnector = JiraConnector
    jira_conn.JiraConnectorCheckpoint = JiraConnectorCheckpoint
    jira_conn.JiraIssue = dict[str, Any]
    jira_conn._perform_jql_search = _perform_jql_search
    jira_conn.make_checkpoint_callback = make_checkpoint_callback
    sys.modules["onyx.connectors.jira.connector"] = jira_conn


_install_minimal_onyx_stubs()

from onyx.configs.constants import DocumentSource, DocumentSourceDescription
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
)
from onyx.connectors.jira.source_operations import JiraApiError
from onyx.connectors.jira_service_management.config import (
    JiraServiceManagementConnectorConfig,
    jsm_planning_rule,
)
from onyx.connectors.jira_service_management.connector import (
    JiraServiceManagementConnector,
    extract_jsm_metadata,
)
from onyx.connectors.models import Document, HierarchyNode, SlimDocument
from onyx.connectors.registry import CONNECTOR_CLASS_MAP


class _FakeJsmSourceOps:
    def __init__(
        self,
        projects: list[dict[str, Any]],
        issues: list[dict[str, Any]],
        project_error: Exception | None = None,
    ) -> None:
        self._projects = projects
        self._issues = issues
        self._project_error = project_error
        self.list_projects_calls = 0

    def _is_cloud(self) -> bool:
        return False

    def list_projects(self, *, fast: bool = False) -> list[dict[str, Any]]:
        self.list_projects_calls += 1
        return self._projects

    def get_project(self, *, project_key: str, fast: bool = False) -> dict[str, Any]:
        if self._project_error is not None:
            raise self._project_error
        for proj in self._projects:
            if proj.get("key") == project_key:
                return proj
        raise JiraApiError(404, "Not found", "Project missing")

    def search_issues(
        self, *, jql: str, start_at: int = 0, max_results: int = 50, fields: str | None = None
    ) -> list[dict[str, Any]]:
        if start_at > 0:
            return []
        return self._issues


class TestJiraServiceManagementConnector(unittest.TestCase):
    def _sample_issue(
        self,
        key: str = "ITSD-42",
        project_key: str = "ITSD",
        project_type: str | None = "service_desk",
        include_customfield: bool = True,
        labels: list[str] | None = None,
    ) -> dict[str, Any]:
        project: dict[str, Any] = {"key": project_key, "name": f"Project {project_key}"}
        if project_type is not None:
            project["projectTypeKey"] = project_type
        fields: dict[str, Any] = {
            "summary": "VPN access broken on macOS",
            "description": "Unable to authenticate to corporate VPN gateway.",
            "created": "2026-12-01T10:00:00Z",
            "updated": "2026-12-02T12:30:00Z",
            "labels": labels or [],
            "project": project,
        }
        if include_customfield:
            fields["customfield_10010"] = {
                "requestType": {
                    "id": "17",
                    "name": "Report a system problem",
                    "serviceDeskId": "3",
                },
                "currentStatus": {"status": "Waiting for support"},
            }
        return {"key": key, "fields": fields}

    def test_document_source_and_registry_registration(self) -> None:
        self.assertEqual(
            DocumentSource.JIRA_SERVICE_MANAGEMENT.value,
            "jira_service_management",
        )
        self.assertIn(DocumentSource.JIRA_SERVICE_MANAGEMENT, DocumentSourceDescription)
        mapping = CONNECTOR_CLASS_MAP[DocumentSource.JIRA_SERVICE_MANAGEMENT]
        self.assertEqual(
            mapping.module_path,
            "onyx.connectors.jira_service_management.connector",
        )
        self.assertEqual(mapping.class_name, "JiraServiceManagementConnector")
        self.assertIs(mapping.config_class, JiraServiceManagementConnectorConfig)

    def test_config_rejects_order_by_and_planning_rule(self) -> None:
        with self.assertRaises(ValueError):
            JiraServiceManagementConnectorConfig(
                jira_base_url="https://acme.atlassian.net",
                jql_query="project = ITSD ORDER BY created DESC",
            )
        old_cfg = JiraServiceManagementConnectorConfig(
            jira_base_url="https://acme.atlassian.net",
            project_key="ITSD",
            jql_query="status = Open",
        )
        new_cfg = JiraServiceManagementConnectorConfig(
            jira_base_url="https://acme.atlassian.net",
            project_key="HRSD",
            jql_query="status = Open",
        )
        override = jsm_planning_rule(old_cfg, new_cfg)
        self.assertIsNotNone(override)

    def test_extract_jsm_metadata_handles_customfield_and_missing(self) -> None:
        meta = extract_jsm_metadata(self._sample_issue())
        self.assertEqual(meta["request_type"], "Report a system problem")
        self.assertEqual(meta["portal_status"], "Waiting for support")
        self.assertEqual(meta["service_desk_id"], "3")
        self.assertEqual(extract_jsm_metadata({"key": "ITSD-1", "fields": {}}), {})

    def test_issue_to_items_tags_jsm_source_and_filters_non_service_desk_in_everything_scope(self) -> None:
        conn = JiraServiceManagementConnector(
            jira_base_url="https://acme.atlassian.net",
            service_desk_only=True,
        )
        conn.load_credentials({"jira_user_email": "ops@acme.com", "jira_api_token": "tok"})
        fake_ops = _FakeJsmSourceOps(
            projects=[
                {"key": "ITSD", "projectTypeKey": "service_desk"},
                {"key": "ENG", "projectTypeKey": "software"},
            ],
            issues=[],
        )
        conn._source_operations = fake_ops

        jsm_items = list(conn._issue_to_items(self._sample_issue(), set(), include_permissions=False))
        docs = [it for it in jsm_items if isinstance(it, Document)]
        nodes = [it for it in jsm_items if isinstance(it, HierarchyNode)]
        self.assertEqual(len(nodes), 1)
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0].source, DocumentSource.JIRA_SERVICE_MANAGEMENT)
        self.assertEqual(docs[0].metadata["request_type"], "Report a system problem")
        self.assertEqual(docs[0].metadata["portal_status"], "Waiting for support")

        # Software project without projectTypeKey in issue payload falls back to cached list_projects()
        eng_issue = self._sample_issue(key="ENG-9", project_key="ENG", project_type=None)
        eng_items = list(conn._issue_to_items(eng_issue, set(), include_permissions=False))
        self.assertEqual(eng_items, [])
        self.assertEqual(fake_ops.list_projects_calls, 1)

    def test_slim_docs_matches_jsm_scope_filtering(self) -> None:
        conn = JiraServiceManagementConnector(
            jira_base_url="https://acme.atlassian.net",
            service_desk_only=True,
        )
        conn._source_operations = _FakeJsmSourceOps(
            projects=[
                {"key": "ITSD", "projectTypeKey": "service_desk"},
                {"key": "ENG", "projectTypeKey": "software"},
            ],
            issues=[
                self._sample_issue(key="ITSD-42", project_key="ITSD", project_type="service_desk"),
                self._sample_issue(key="ENG-99", project_key="ENG", project_type="software"),
            ],
        )
        batches = list(conn._retrieve_all_slim_docs(include_permissions=True))
        all_items = [item for batch in batches for item in batch]
        slim_docs = [item for item in all_items if isinstance(item, SlimDocument)]
        self.assertEqual(len(slim_docs), 1)
        self.assertEqual(slim_docs[0].id, "https://acme.atlassian.net/browse/ITSD-42")

    def test_validate_connector_settings_rejects_non_jsm_project_and_maps_401(self) -> None:
        conn = JiraServiceManagementConnector(
            jira_base_url="https://acme.atlassian.net",
            project_key="ENG",
            service_desk_only=True,
        )
        conn._source_operations = _FakeJsmSourceOps(
            projects=[{"key": "ENG", "projectTypeKey": "software"}],
            issues=[],
        )
        with self.assertRaises(ConnectorValidationError):
            conn.validate_connector_settings()

        conn_unauth = JiraServiceManagementConnector(
            jira_base_url="https://acme.atlassian.net",
            project_key="ITSD",
        )
        conn_unauth._source_operations = _FakeJsmSourceOps(
            projects=[],
            issues=[],
            project_error=JiraApiError(401, "Unauthorized", "bad token"),
        )
        with self.assertRaises(CredentialExpiredError):
            conn_unauth.validate_connector_settings()


if __name__ == "__main__":
    unittest.main()
