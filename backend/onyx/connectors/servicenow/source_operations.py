"""ServiceNow source-operations gateway: every ServiceNow call lives here.

The connector reads the Table API (`<instance>/api/now/table/<table>`) with
basic authentication or an OAuth client credentials token. The instance URL is
admin-supplied and receives the credential, so it passes the shared SSRF
checks before the first request.
"""

import threading
import time
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any, TypeVar
from urllib.parse import parse_qs, urlsplit

import requests
from pydantic import BaseModel, ValidationError
from requests.adapters import HTTPAdapter
from urllib3.response import BaseHTTPResponse
from urllib3.util.retry import Retry

from onyx.configs.constants import DocumentSource
from onyx.connectors.capabilities import CredentialCapability
from onyx.connectors.connector_config import BaseUrlCredentialBinding
from onyx.connectors.cross_connector_utils.server_wait import bound_server_wait
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    CredentialInvalidError,
    InsufficientPermissionsError,
)
from onyx.connectors.outbound_http import (
    connector_http_session,
    validate_connector_url,
)
from onyx.connectors.servicenow.models import (
    ServiceNowArticle,
    ServiceNowAuthMethod,
    ServiceNowCategory,
    ServiceNowCredential,
    ServiceNowKnowledgeBase,
    ServiceNowSlimArticle,
)
from onyx.connectors.source_operations import (
    OperationConsumes,
    SourceOperations,
    source_operation,
)
from onyx.utils.logger import setup_logger
from onyx.utils.url import SSRFException

if TYPE_CHECKING:
    from onyx.connectors.personal_index.token_source import IntegrationTokenSource

logger = setup_logger()

_TOKEN_SOURCE_ATTRIBUTE: str = "_integration_token_source"

_TIMEOUT_SECONDS: int = 60
# A token is fetched again this long before ServiceNow says it expires.
_TOKEN_EXPIRY_MARGIN_SECONDS: int = 60


class _BoundedRetry(Retry):
    """Retry whose server-requested waits go through bound_server_wait."""

    def get_retry_after(self, response: BaseHTTPResponse) -> float | None:
        retry_after = super().get_retry_after(response)
        if retry_after is None:
            return None
        return bound_server_wait(retry_after, "servicenow")


# urllib3 honors Retry-After on 429 and backs off on 5xx.
_RETRY: Retry = _BoundedRetry(
    total=8,
    backoff_factor=2,
    status_forcelist=(429, 500, 502, 503, 504),
    allowed_methods=frozenset({"GET"}),
)
# An article carries its HTML body, so it pages smaller than the slim walk.
ARTICLE_PAGE_SIZE: int = 100
SLIM_PAGE_SIZE: int = 1000
_LISTING_PAGE_SIZE: int = 1000
_PAGE_OVERLAP_DIVISOR: int = 10
_MAX_PAGES: int = 100_000
# Listings (knowledge bases, categories) are held in memory whole.
_MAX_LISTED_ITEMS: int = 250_000

KB_KNOWLEDGE_TABLE: str = "kb_knowledge"
KB_KNOWLEDGE_BASE_TABLE: str = "kb_knowledge_base"
KB_CATEGORY_TABLE: str = "kb_category"
KB_KNOWLEDGE_BLOCK_TABLE: str = "kb_knowledge_block"
SECURITY_ACL_TABLE: str = "sys_security_acl"
SYS_DB_OBJECT_TABLE: str = "sys_db_object"
SYS_USER_HAS_ROLE_TABLE: str = "sys_user_has_role"
# The instance replaces this query value with the caller's sys_id.
_CURRENT_USER_ID: str = "javascript:gs.getUserID()"
# A guard against a loop in a broken table hierarchy.
_MAX_TABLE_DEPTH: int = 20

_KNOWLEDGE_BASE_FIELDS: str = "sys_id,title,active"
_CATEGORY_FIELDS: str = "sys_id,label,kb_knowledge_base,parent_id,active"
_SLIM_ARTICLE_FIELDS: str = (
    "sys_id,kb_knowledge_base,kb_category,valid_to,sys_created_on"
)
_ARTICLE_FIELDS: str = (
    f"{_SLIM_ARTICLE_FIELDS},number,short_description,text,sys_updated_on"
)

ModelT = TypeVar("ModelT", bound=BaseModel)


class ServiceNowRequestError(RuntimeError):
    """ServiceNow answered with an error status, or kept failing until the
    retries ran out (no status then)."""

    def __init__(self, status_code: int | None, detail: str) -> None:
        super().__init__(f"ServiceNow request failed ({status_code}): {detail}")
        self.status_code = status_code


def validate_base_url(base_url: str) -> None:
    """The SSRF protection level decides how strict this is, through the
    shared connector policy: private hosts are reachable only when an admin
    relaxed it, and cloud metadata stays blocked either way."""
    try:
        validate_connector_url(base_url, https_only=True)
    except (SSRFException, ValueError) as e:
        raise ConnectorValidationError(
            f"Invalid ServiceNow URL '{base_url}': {e}"
        ) from e


def _error_detail(response: requests.Response) -> str:
    try:
        body: Any = response.json()
    except ValueError:
        return response.text[:500]
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            return str(error.get("detail") or error.get("message") or error)[:500]
        return str(body.get("error_description") or error or body)[:500]
    return str(body)[:500]


class _OAuthToken(BaseModel):
    access_token: str
    expires_in: int = 1800


def attach_integration_token_source(
    ops: "ServiceNowSourceOperations", token_source: "IntegrationTokenSource"
) -> None:
    """Makes the gateway act as the user of a personal index token source, in
    place of the credential of its credentials provider. A gateway takes no
    extra constructor argument, so the connector attaches the source after it
    builds the gateway, before the first call."""
    vars(ops)[_TOKEN_SOURCE_ATTRIBUTE] = token_source


def _token_source(ops: "ServiceNowSourceOperations") -> "IntegrationTokenSource | None":
    return vars(ops).get(_TOKEN_SOURCE_ATTRIBUTE)


class ServiceNowSourceOperations(SourceOperations):
    source = DocumentSource.SERVICENOW
    sdk_modules = ("requests",)
    config_keys = frozenset(BaseUrlCredentialBinding.model_fields)

    _lock: threading.Lock = threading.Lock()
    _session_cache: tuple[requests.Session, str, ServiceNowCredential | None] | None = (
        None
    )
    # A session with no retries, for the personal index re-check.
    _check_session_cache: requests.Session | None = None
    # (access token, monotonic time it stops being used)
    _token_cache: tuple[str, float] | None = None

    def _session(
        self,
    ) -> tuple[requests.Session, str, ServiceNowCredential | None]:
        """The session, the instance URL and the credential. With a personal
        index token source there is no credential: each request carries the
        user's token."""
        cached = self._session_cache
        if cached is not None:
            return cached
        binding = BaseUrlCredentialBinding.model_validate(
            self.connector_specific_config or {}
        )
        base_url: str = binding.base_url.rstrip("/")
        validate_base_url(base_url)
        credential: ServiceNowCredential | None = None
        if _token_source(self) is None:
            try:
                credential = ServiceNowCredential.model_validate(
                    self.credentials_provider.get_credentials()
                )
            except ValidationError as e:
                raise CredentialInvalidError(
                    f"The ServiceNow credential is incomplete: {e.errors()[0]['msg']}"
                ) from e
        session = requests.Session()
        session.headers.update({"Accept": "application/json"})
        if (
            credential is not None
            and credential.authentication_method is ServiceNowAuthMethod.BASIC
        ):
            session.auth = (
                credential.servicenow_username,
                credential.servicenow_password,
            )
        # Mounted on the API only, so a redirect elsewhere gets no retries and
        # the token request is not retried.
        session.mount(f"{base_url}/api/", HTTPAdapter(max_retries=_RETRY))
        connector_http_session(session)
        self._session_cache = (session, base_url, credential)
        return self._session_cache

    def _fetch_token(
        self,
        session: requests.Session,
        base_url: str,
        credential: ServiceNowCredential,
    ) -> str:
        try:
            response = session.post(
                f"{base_url}/oauth_token.do",
                data={
                    "grant_type": "client_credentials",
                    "client_id": credential.servicenow_client_id,
                    "client_secret": credential.servicenow_client_secret,
                },
                timeout=_TIMEOUT_SECONDS,
                allow_redirects=False,
            )
        except requests.RequestException as e:
            raise ServiceNowRequestError(None, f"token request failed: {e}") from e
        if response.status_code in (400, 401):
            raise CredentialInvalidError(
                "ServiceNow refused the OAuth client: "
                f"{_error_detail(response)}. Check the client ID and secret, and "
                "that the instance allows the client credentials grant."
            )
        if not response.ok:
            raise ServiceNowRequestError(response.status_code, _error_detail(response))
        token = _OAuthToken.model_validate(response.json())
        self._token_cache = (
            token.access_token,
            time.monotonic() + max(token.expires_in - _TOKEN_EXPIRY_MARGIN_SECONDS, 0),
        )
        return token.access_token

    def _bearer(self, *, renew: bool) -> str:
        """The client credentials token. One thread fetches it."""
        session, base_url, credential = self._session()
        if credential is None:
            raise RuntimeError("Bug: no client credentials in token source mode.")
        with self._lock:
            cached = self._token_cache
            if not renew and cached is not None and time.monotonic() < cached[1]:
                return cached[0]
            return self._fetch_token(session, base_url, credential)

    def _auth_headers(self, *, renew: bool) -> dict[str, str]:
        token_source = _token_source(self)
        if token_source is not None:
            # The source refreshes the token when it is near its end.
            return {
                "Authorization": f"Bearer {token_source.get_access_token().access_token}"
            }
        _, _, credential = self._session()
        if (
            credential is not None
            and credential.authentication_method
            is ServiceNowAuthMethod.OAUTH_CLIENT_CREDENTIALS
        ):
            return {"Authorization": f"Bearer {self._bearer(renew=renew)}"}
        return {}

    def _send(
        self,
        session: requests.Session,
        url: str,
        params: dict[str, str | int],
        renew: bool,
        timeout: float = _TIMEOUT_SECONDS,
    ) -> requests.Response:
        try:
            return session.get(
                url,
                params=params,
                headers=self._auth_headers(renew=renew),
                timeout=timeout,
                allow_redirects=False,
            )
        except requests.exceptions.RetryError as e:
            raise ServiceNowRequestError(None, f"retries exhausted on {url}") from e

    def _get(
        self, table: str, params: dict[str, str | int]
    ) -> tuple[list[dict[str, Any]], int | None]:
        """One page of a table: its rows, and the offset of the next page
        that ServiceNow links, if any."""
        session, base_url, credential = self._session()
        url: str = f"{base_url}/api/now/table/{table}"
        response = self._send(session, url, params, renew=False)
        if (
            response.status_code == 401
            and credential is not None
            and credential.authentication_method
            is ServiceNowAuthMethod.OAUTH_CLIENT_CREDENTIALS
        ):
            # The token can expire before its stated lifetime.
            response = self._send(session, url, params, renew=True)
        if response.status_code == 401 and credential is None:
            raise CredentialExpiredError(
                "ServiceNow refused the user's token. Reconnect ServiceNow."
            )
        if response.status_code == 401:
            raise CredentialInvalidError(
                "ServiceNow rejected the credential. Check that it is valid and "
                "that the user is active."
            )
        if response.status_code == 403:
            raise InsufficientPermissionsError(
                f"The ServiceNow credential cannot read {table}: {_error_detail(response)}"
            )
        if response.is_redirect:
            # Following it could send the credential to another host.
            location: str = response.headers.get("Location", "")
            raise ConnectorValidationError(
                f"ServiceNow redirected {table} to "
                f"{urlsplit(location).netloc or location}. Check the instance URL."
            )
        if not response.ok:
            raise ServiceNowRequestError(response.status_code, _error_detail(response))
        body: Any = response.json()
        rows: Any = body.get("result") if isinstance(body, dict) else None
        if not isinstance(rows, list):
            raise ServiceNowRequestError(response.status_code, "No result list")
        next_url: str | None = response.links.get("next", {}).get("url")
        if next_url is None:
            return rows, None
        offsets: list[str] = parse_qs(urlsplit(next_url).query).get(
            "sysparm_offset", []
        )
        if not offsets or not offsets[0].isdigit():
            raise ServiceNowRequestError(
                response.status_code, "Next link has no offset"
            )
        return rows, int(offsets[0])

    def _pages(
        self, table: str, query: str, fields: str, page_size: int
    ) -> Iterator[list[dict[str, Any]]]:
        """Each page of a listing until ServiceNow links no next page, without
        repeats. The access filter runs after the instance cuts a page, so a
        short or empty page does not end the listing. The next page starts at
        the offset ServiceNow links, which counts the rows the instance took
        (it can cap the page size), moved back by a tenth of the step. So rows
        deleted between two requests shift the listing back without pushing a
        live row past the next page's start: a missed row would read as
        deleted to pruning. A repeat can only come from the page before, so
        only its ids are kept."""
        offset: int = 0
        previous: set[str] = set()
        for _ in range(_MAX_PAGES):
            rows, next_offset = self._get(
                table,
                {
                    "sysparm_query": query,
                    "sysparm_fields": fields,
                    "sysparm_limit": page_size,
                    "sysparm_offset": offset,
                    "sysparm_exclude_reference_link": "true",
                    "sysparm_no_count": "true",
                },
            )
            fresh: list[dict[str, Any]] = [
                row for row in rows if row.get("sys_id") not in previous
            ]
            previous = {str(row.get("sys_id")) for row in rows}
            if fresh:
                yield fresh
            if next_offset is None:
                return
            if next_offset <= offset:
                raise ServiceNowRequestError(
                    None, f"Next link of {table} does not move past offset {offset}"
                )
            offset = max(
                next_offset - (next_offset - offset) // _PAGE_OVERLAP_DIVISOR,
                offset + 1,
            )
        raise RuntimeError(f"ServiceNow kept paging {table} past {_MAX_PAGES} pages")

    def _list(
        self, table: str, query: str, fields: str, model: type[ModelT]
    ) -> list[ModelT]:
        items: list[ModelT] = []
        for page in self._pages(table, query, fields, _LISTING_PAGE_SIZE):
            items.extend(model.model_validate(row) for row in page)
            if len(items) > _MAX_LISTED_ITEMS:
                raise RuntimeError(
                    f"ServiceNow {table} listed more than {_MAX_LISTED_ITEMS} items"
                )
        return items

    @source_operation(
        capabilities=(CredentialCapability.INDEXING,),
        consumes=OperationConsumes.BOTH,
    )
    def list_knowledge_bases(
        self, *, sys_ids: list[str] | None = None
    ) -> list[ServiceNowKnowledgeBase]:
        """Active knowledge bases the credential can read, all or the given
        ones."""
        query = "active=true^ORDERBYsys_id"
        if sys_ids:
            query = f"sys_idIN{','.join(sys_ids)}^{query}"
        return self._list(
            KB_KNOWLEDGE_BASE_TABLE,
            query,
            _KNOWLEDGE_BASE_FIELDS,
            ServiceNowKnowledgeBase,
        )

    @source_operation(
        capabilities=(CredentialCapability.INDEXING,),
        consumes=OperationConsumes.BOTH,
    )
    def list_categories(
        self, *, knowledge_base_ids: list[str]
    ) -> list[ServiceNowCategory]:
        """Active categories of the given knowledge bases."""
        if not knowledge_base_ids:
            return []
        query = (
            f"kb_knowledge_baseIN{','.join(knowledge_base_ids)}^active=true"
            "^ORDERBYsys_id"
        )
        return self._list(
            KB_CATEGORY_TABLE, query, _CATEGORY_FIELDS, ServiceNowCategory
        )

    @source_operation(
        capabilities=(CredentialCapability.INDEXING,),
        consumes=OperationConsumes.BOTH,
    )
    def iterate_articles(
        self, *, query: str, page_size: int = ARTICLE_PAGE_SIZE
    ) -> Iterator[list[ServiceNowArticle]]:
        """Pages of articles that match an encoded query, with their body."""
        for page in self._pages(KB_KNOWLEDGE_TABLE, query, _ARTICLE_FIELDS, page_size):
            yield [ServiceNowArticle.model_validate(row) for row in page]

    @source_operation(
        capabilities=(CredentialCapability.INDEXING,),
        consumes=OperationConsumes.BOTH,
    )
    def iterate_slim_articles(
        self, *, query: str, page_size: int = SLIM_PAGE_SIZE
    ) -> Iterator[list[ServiceNowSlimArticle]]:
        """Pages of article ids for pruning."""
        for page in self._pages(
            KB_KNOWLEDGE_TABLE, query, _SLIM_ARTICLE_FIELDS, page_size
        ):
            yield [ServiceNowSlimArticle.model_validate(row) for row in page]

    @source_operation(
        capabilities=(CredentialCapability.INDEXING,),
        consumes=OperationConsumes.BOTH,
        untested=(
            "Only the template content check (validate_connector_settings on a "
            "CONTENT pair) calls it; a capability check also runs for an "
            "ordinary connector, whose credential needs no admin role."
        ),
    )
    def has_knowledge_blocks(self) -> bool:
        """Whether the credential reads a knowledge block. A block has its
        own readers, apart from the articles that show it."""
        pages = self._pages(
            KB_KNOWLEDGE_BLOCK_TABLE, "ORDERBYsys_id", "sys_id", _LISTING_PAGE_SIZE
        )
        return next(pages, None) is not None

    @source_operation(
        capabilities=(CredentialCapability.INDEXING,),
        consumes=OperationConsumes.BOTH,
        untested=(
            "Only the template content check (validate_connector_settings on a "
            "CONTENT pair) calls it; a capability check also runs for an "
            "ordinary connector, whose credential needs no admin role."
        ),
    )
    def reads_access_controls(self) -> bool:
        """Whether the credential reads a row of the ACL table. Every
        instance has rows there, so no row means that the instance hides the
        table from the credential: an empty answer about ACLs then proves
        nothing."""
        pages = self._pages(
            SECURITY_ACL_TABLE, "ORDERBYsys_id", "sys_id", _LISTING_PAGE_SIZE
        )
        return next(pages, None) is not None

    @source_operation(
        capabilities=(CredentialCapability.INDEXING,),
        consumes=OperationConsumes.BOTH,
        untested=(
            "Only the template content check (validate_connector_settings on a "
            "CONTENT pair) calls it; a capability check also runs for an "
            "ordinary connector, whose credential needs no admin role."
        ),
    )
    def has_admin_role(self) -> bool:
        """Whether the credential's user has the active admin role. Only
        then does an empty answer about knowledge blocks and ACLs mean that
        the instance has none: the instance hides rows from other users
        without an error."""
        query = f"user={_CURRENT_USER_ID}^role.name=admin^state=active"
        pages = self._pages(SYS_USER_HAS_ROLE_TABLE, query, "sys_id", 1)
        return next(pages, None) is not None

    @source_operation(
        capabilities=(CredentialCapability.INDEXING,),
        consumes=OperationConsumes.BOTH,
        untested=(
            "Only the template content check (validate_connector_settings on a "
            "CONTENT pair) calls it; a capability check also runs for an "
            "ordinary connector, whose credential needs no admin role."
        ),
    )
    def article_table_names(self) -> list[str] | None:
        """kb_knowledge, the tables that it extends and the tables that
        extend it. A row of an extending table is also a kb_knowledge row,
        and ServiceNow checks the field ACLs of every table on the way.
        None when the credential cannot read the hierarchy."""
        fields = "sys_id,name,super_class"
        rows: list[dict[str, Any]] = [
            row
            for page in self._pages(
                SYS_DB_OBJECT_TABLE, f"name={KB_KNOWLEDGE_TABLE}", fields, 1
            )
            for row in page
        ]
        if not rows:
            return None
        names: list[str] = [KB_KNOWLEDGE_TABLE]
        parent_id: str = str(rows[0].get("super_class") or "")
        for _ in range(_MAX_TABLE_DEPTH):
            if not parent_id:
                break
            parents: list[dict[str, Any]] = [
                row
                for page in self._pages(
                    SYS_DB_OBJECT_TABLE, f"sys_id={parent_id}", fields, 1
                )
                for row in page
            ]
            if not parents:
                return None
            names.append(str(parents[0].get("name")))
            parent_id = str(parents[0].get("super_class") or "")
        else:
            return None
        level: list[str] = [str(rows[0].get("sys_id"))]
        for _ in range(_MAX_TABLE_DEPTH):
            if not level:
                break
            children: list[dict[str, Any]] = [
                row
                for page in self._pages(
                    SYS_DB_OBJECT_TABLE,
                    f"super_classIN{','.join(level)}^ORDERBYsys_id",
                    fields,
                    _LISTING_PAGE_SIZE,
                )
                for row in page
            ]
            names.extend(str(row.get("name")) for row in children)
            level = [str(row.get("sys_id")) for row in children]
        else:
            return None
        return names

    @source_operation(
        capabilities=(CredentialCapability.INDEXING,),
        consumes=OperationConsumes.BOTH,
        untested=(
            "Only the template content check (validate_connector_settings on a "
            "CONTENT pair) calls it; a capability check also runs for an "
            "ordinary connector, whose credential needs no admin role."
        ),
    )
    def list_article_field_read_acls(self, *, tables: list[str]) -> list[str]:
        """The names of the active read ACLs that ServiceNow can check for a
        field that indexing reads: ``<table>.<field>`` and ``<table>.*`` for
        each of ``tables`` and for ``*``. An ACL that the instance shipped
        with counts too: no record field tells a shipped ACL from an added
        one on every instance. Only an admin reads the ACL table."""
        acl_names: list[str] = [
            f"{table}.{field}"
            for table in [*tables, "*"]
            for field in [*_ARTICLE_FIELDS.split(","), "*"]
        ]
        query = f"nameIN{','.join(acl_names)}^operation=read^active=true^ORDERBYsys_id"
        names: list[str] = []
        for page in self._pages(
            SECURITY_ACL_TABLE, query, "sys_id,name", _LISTING_PAGE_SIZE
        ):
            names.extend(str(row.get("name")) for row in page)
        return sorted(names)

    def _check_session(self) -> tuple[requests.Session, str]:
        """A session with no retries: the re-check answers UNKNOWN for a
        failure, and the framework abandons a slow call."""
        _, base_url, _ = self._session()
        session = self._check_session_cache
        if session is None:
            session = requests.Session()
            session.headers.update({"Accept": "application/json"})
            connector_http_session(session)
            self._check_session_cache = session
        return session, base_url

    @source_operation(
        capabilities=(CredentialCapability.INDEXING,),
        consumes=OperationConsumes.BOTH,
        untested=(
            "The personal index re-check runs on a user's token; no capability "
            "check runs on one."
        ),
    )
    def read_records(
        self,
        *,
        table: str,
        sys_ids: list[str],
        fields: str,
        timeout_seconds: float,
    ) -> list[dict[str, Any]]:
        """The rows of the given sys_ids that the user can read, in one try.
        The limit equals the number of ids, so the access filter cannot push a
        readable row past the page. Raises CredentialExpiredError for a
        refused token, and ServiceNowRequestError for any other failure."""
        session, base_url = self._check_session()
        url: str = f"{base_url}/api/now/table/{table}"
        params: dict[str, str | int] = {
            "sysparm_query": f"sys_idIN{','.join(sys_ids)}",
            "sysparm_fields": fields,
            "sysparm_limit": len(sys_ids),
            "sysparm_exclude_reference_link": "true",
            "sysparm_no_count": "true",
        }
        try:
            response = self._send(
                session, url, params, renew=False, timeout=timeout_seconds
            )
        except requests.RequestException as e:
            raise ServiceNowRequestError(None, f"{table} check failed: {e}") from e
        if response.status_code == 401:
            raise CredentialExpiredError(
                "ServiceNow refused the user's token. Reconnect ServiceNow."
            )
        if not response.ok or response.is_redirect:
            raise ServiceNowRequestError(response.status_code, _error_detail(response))
        body: Any = response.json()
        rows: Any = body.get("result") if isinstance(body, dict) else None
        if not isinstance(rows, list):
            raise ServiceNowRequestError(response.status_code, "No result list")
        return rows
