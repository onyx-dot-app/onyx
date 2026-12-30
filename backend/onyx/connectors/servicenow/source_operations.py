"""ServiceNow source-operations gateway: every ServiceNow call lives here.

The connector reads the Table API (`<instance>/api/now/table/<table>`) with
basic authentication or an OAuth client credentials token. The instance URL is
admin-supplied and receives the credential, so it passes the shared SSRF
checks before the first request.
"""

import threading
import time
from collections.abc import Iterator
from typing import Any, TypeVar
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

logger = setup_logger()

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


class ServiceNowSourceOperations(SourceOperations):
    source = DocumentSource.SERVICENOW
    sdk_modules = ("requests",)
    config_keys = frozenset(BaseUrlCredentialBinding.model_fields)

    _lock: threading.Lock = threading.Lock()
    _session_cache: tuple[requests.Session, str, ServiceNowCredential] | None = None
    # (access token, monotonic time it stops being used)
    _token_cache: tuple[str, float] | None = None

    def _session(self) -> tuple[requests.Session, str, ServiceNowCredential]:
        """The session, the instance URL and the credential."""
        cached = self._session_cache
        if cached is not None:
            return cached
        binding = BaseUrlCredentialBinding.model_validate(
            self.connector_specific_config or {}
        )
        base_url: str = binding.base_url.rstrip("/")
        validate_base_url(base_url)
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
        if credential.authentication_method is ServiceNowAuthMethod.BASIC:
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
        with self._lock:
            cached = self._token_cache
            if not renew and cached is not None and time.monotonic() < cached[1]:
                return cached[0]
            return self._fetch_token(session, base_url, credential)

    def _send(
        self,
        session: requests.Session,
        url: str,
        params: dict[str, str | int],
        renew: bool,
    ) -> requests.Response:
        _, _, credential = self._session()
        headers: dict[str, str] = {}
        if (
            credential.authentication_method
            is ServiceNowAuthMethod.OAUTH_CLIENT_CREDENTIALS
        ):
            headers["Authorization"] = f"Bearer {self._bearer(renew=renew)}"
        try:
            return session.get(
                url,
                params=params,
                headers=headers,
                timeout=_TIMEOUT_SECONDS,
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
            and credential.authentication_method
            is ServiceNowAuthMethod.OAUTH_CLIENT_CREDENTIALS
        ):
            # The token can expire before its stated lifetime.
            response = self._send(session, url, params, renew=True)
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
