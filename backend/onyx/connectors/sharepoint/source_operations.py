"""The SharePoint source-operations gateway: every Graph and SharePoint REST
call the connector and its permission sync make, as plain data.

Sites and drives come from the office365 Graph SDK, site pages and items from
the raw Graph client the drive helpers in ``microsoft_utils`` already use, and
the permission reads from ``sharepoint_rest``. This is the only file under
``connectors/sharepoint`` and its EE permission package that imports the SDKs.
"""

import threading
import time
from collections.abc import Callable, Generator
from datetime import datetime
from typing import Any

import msal
import requests
from office365.entity_collection import EntityCollection
from office365.graph_client import GraphClient
from office365.onedrive.drives.drive import Drive
from office365.onedrive.lists.list import List as GraphList
from office365.onedrive.sites.site import Site
from office365.onedrive.sites.sites_with_root import SitesWithRoot
from office365.sharepoint.client_context import ClientContext

from onyx.configs.app_configs import (
    REQUEST_TIMEOUT_SECONDS,
    SHAREPOINT_CONNECTOR_SIZE_THRESHOLD,
)
from onyx.configs.constants import DocumentSource
from onyx.connectors.capabilities import CredentialCapability
from onyx.connectors.exceptions import ConnectorValidationError
from onyx.connectors.microsoft_utils.config import (
    DEFAULT_AUTHORITY_HOST,
    DEFAULT_GRAPH_API_HOST,
)
from onyx.connectors.microsoft_utils.drive_delta import (
    DEFAULT_DRIVE_DELTA_PAGE_SIZE,
    DRIVE_ITEM_FOLDER_PROPERTY,
    DRIVE_ITEM_ID_PROPERTY,
    ODATA_DELTA_LINK_PROPERTY,
    ODATA_NEXT_LINK_PROPERTY,
    DriveDeltaFetchResult,
    fetch_drive_delta_checkpoint_page,
)
from onyx.connectors.microsoft_utils.drive_items import (
    DRIVE_ITEM_SELECT_FIELDS,
    DriveFolderReference,
    DriveItemContent,
    DriveItemData,
    download_via_graph_api,
    download_with_cap,
    drive_item_in_time_window,
    extract_drive_item_content,
    iter_drive_items_delta,
    iter_drive_items_paged,
    resolve_drive_folder,
    scrub_url_credentials,
)
from onyx.connectors.microsoft_utils.entra import (
    ENTRA_NAMED_GROUP_SELECT,
    ENTRA_PAGE_SIZE,
    EntraDirectoryObject,
    EntraGroup,
    EntraPage,
    fetch_entra_page,
)
from onyx.connectors.microsoft_utils.graph_auth import (
    MicrosoftAuthContext,
    MicrosoftAuthMethod,
    acquire_token_for_rest,
)
from onyx.connectors.microsoft_utils.graph_client import (
    GRAPH_API_MAX_RETRIES,
    GraphApiClient,
    sleep_and_retry,
)
from onyx.connectors.microsoft_utils.graph_env import (
    MicrosoftGraphEnvironment,
    resolve_microsoft_environment,
)
from onyx.connectors.microsoft_utils.graph_errors import (
    MicrosoftGraphError,
    raise_microsoft_errors,
)
from onyx.connectors.microsoft_utils.graph_gateway import (
    MicrosoftGraphAuthConfig,
    MicrosoftGraphGateway,
)
from onyx.connectors.microsoft_utils.models import (
    EntraMember,
    MicrosoftTokenInfo,
    SharepointLibraryInheritance,
    SharepointPrincipal,
    SharepointRoleAssignment,
    SharepointSecurable,
)
from onyx.connectors.microsoft_utils.request_pacer import (
    THROTTLE_STATUSES,
    MicrosoftCall,
    MicrosoftRequestPacer,
    prepare_sdk_client,
)
from onyx.connectors.microsoft_utils.sharepoint_rest import SharepointRestReads
from onyx.connectors.sharepoint.connector_utils import (
    tenant_domain_from_site_urls,
    validate_site_url_host,
)
from onyx.connectors.sharepoint.listing import LISTING_SELECT_FIELDS
from onyx.connectors.sharepoint.models import (
    DriveChildrenPage,
    SharepointCredentials,
    SharepointDrive,
    SitePagesPage,
    SiteUrlListing,
)
from onyx.connectors.source_operations import (
    OperationConsumes,
    SourceOperations,
    source_operation,
)
from onyx.file_store.staging import RawFileCallback
from onyx.utils.logger import setup_logger

logger = setup_logger()

GRAPH_API_VERSION = "v1.0"
CONFIG_AUTHORITY_HOST = "authority_host"
CONFIG_GRAPH_API_HOST = "graph_api_host"
CONFIG_SITES = "sites"
DRIVE_LIST_PROPERTY = "list"
DRIVE_SELECT_FIELDS = ["id", "name", "webUrl", "driveType"]
DRIVE_EXPAND_FIELDS = [f"{DRIVE_LIST_PROPERTY}($select=id)"]
SITE_PAGE_TYPE = "microsoft.graph.sitePage"
CANVAS_EXPAND_PARAMS = {"$expand": "canvasLayout"}

# The SDK's ClientContext caches its token and asks for a new one only after the
# stated expiry, by this machine's clock. So the app and its contexts are rebuilt
# well inside the token's 60-75 minute life.
REST_CTX_MAX_AGE_S = 30 * 60


def _drive(drive: Drive) -> SharepointDrive:
    expanded_list: object = drive.properties.get(DRIVE_LIST_PROPERTY)
    if expanded_list is not None and not isinstance(expanded_list, GraphList):
        raise ValueError("Graph drive list relationship has an unexpected type")
    return SharepointDrive(
        id=drive.id,
        name=drive.name,
        web_url=drive.web_url,
        drive_type=drive.drive_type,
        list_id=expanded_list.id if expanded_list is not None else None,
    )


def _execute_with_retry(build: Callable[[], Any], label: str) -> Any:
    """Runs an office365 SDK read with the shared Graph back-off: 429 and 503
    wait for Retry-After, or back off with jitter, up to
    ``GRAPH_API_MAX_RETRIES`` times. ``build`` makes the query again for each
    retry. A refusal raises ``MicrosoftGraphError``."""
    with raise_microsoft_errors():
        return sleep_and_retry(
            build(), label, max_retries=GRAPH_API_MAX_RETRIES, rebuild=build
        )


def _read_site_listing(sites: SitesWithRoot, max_pages: int | None) -> SiteUrlListing:
    site_urls: list[str] = []
    pages: int = 0
    while sites:
        if sites.current_page:
            site_urls.extend(
                site.web_url for site in sites.current_page if site.web_url
            )
        pages += 1
        if not sites.has_next or (max_pages is not None and pages >= max_pages):
            break
        sites = _execute_with_retry(sites._get_next, "list_site_urls")
    return SiteUrlListing(site_urls=site_urls, complete=not sites or not sites.has_next)


class SharepointSourceOperations(SourceOperations):
    source = DocumentSource.SHAREPOINT
    sdk_modules = ("msal", "requests", "office365")
    # The hosts bind the credential to a cloud, and the configured sites name
    # the tenant the REST token is minted for.
    config_keys = frozenset(
        {CONFIG_AUTHORITY_HOST, CONFIG_GRAPH_API_HOST, CONFIG_SITES}
    )

    _environment: MicrosoftGraphEnvironment | None = None
    _graph_gateway: MicrosoftGraphGateway | None = None
    _sdk_client: GraphClient | None = None
    _tenant_domain_cache: str | None = None
    # The MSAL app that signs in for SharePoint REST, and when it was taken.
    _rest_sign_in: tuple[msal.ConfidentialClientApplication, float] | None = None
    # Paces every Graph and REST call. None: the calls are not limited.
    request_pacer: MicrosoftRequestPacer | None = None

    def _config(self, key: str, default: str) -> str:
        return str((self.connector_specific_config or {}).get(key) or default).rstrip(
            "/"
        )

    def _sites(self) -> list[str]:
        sites = (self.connector_specific_config or {}).get(CONFIG_SITES) or []
        return [str(site) for site in sites]

    def _env(self) -> MicrosoftGraphEnvironment:
        if self._environment is None:
            self._environment = resolve_microsoft_environment(
                self._config(CONFIG_GRAPH_API_HOST, DEFAULT_GRAPH_API_HOST),
                self._config(CONFIG_AUTHORITY_HOST, DEFAULT_AUTHORITY_HOST),
            )
        return self._environment

    def _credentials(self) -> SharepointCredentials:
        return SharepointCredentials.model_validate(
            self.credentials_provider.get_credentials()
        )

    def _gateway(self) -> MicrosoftGraphGateway:
        # Read once: another thread's REST rebuild may reset the attribute.
        gateway: MicrosoftGraphGateway | None = self._graph_gateway
        if gateway is not None:
            return gateway
        credential: SharepointCredentials = self._credentials()
        gateway = MicrosoftGraphGateway(
            auth_config=MicrosoftGraphAuthConfig(
                client_id=credential.sp_client_id,
                directory_id=credential.sp_directory_id,
                authority_host=self._env().authority_host,
                auth_method=credential.authentication_method,
                client_secret=credential.sp_client_secret,
                private_key_b64=credential.sp_private_key,
                certificate_password=credential.sp_certificate_password,
            ),
            graph_api_host=self._env().graph_host,
            graph_api_version=GRAPH_API_VERSION,
            get_pacer=lambda: self.request_pacer,
        )
        self._graph_gateway = gateway
        return gateway

    def _auth(self) -> MicrosoftAuthContext:
        return self._gateway().auth_context

    def _base(self) -> str:
        return self._gateway().graph_api_base

    def _graph_api(self) -> GraphApiClient:
        return self._gateway().client

    def _get(self, url: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        return self._graph_api().get_json(url, params)

    def _graph_client(self) -> GraphClient:
        """The office365 SDK client, for the site, drive and permission reads.
        A failed query stays queued on its client and runs again with the next
        one, so every read gets its own client. Tests set ``_sdk_client``."""
        if self._sdk_client is not None:
            return self._sdk_client
        return prepare_sdk_client(
            GraphClient(
                self._gateway().token_response, environment=self._env().environment
            ),
            lambda: self.request_pacer,
        )

    def _tenant_domain(self) -> str:
        """The tenant label the REST token is minted for: from the configured
        site URLs, else from the root site, which needs no extra grant."""
        if self._tenant_domain_cache is not None:
            return self._tenant_domain_cache
        from_sites: str | None = tenant_domain_from_site_urls(self._sites())
        if from_sites:
            logger.info("Resolved tenant domain '%s' from site URLs", from_sites)
            self._tenant_domain_cache = from_sites
            return from_sites
        logger.info("No site URLs available; resolving tenant domain from root site")
        root_site: Site = _execute_with_retry(
            lambda: self._graph_client().sites.root.get(), "get_root_site"
        )
        hostname: str | None = root_site.site_collection.hostname
        if not hostname:
            raise ConnectorValidationError(
                "Could not determine tenant domain from root site"
            )
        tenant_domain: str = hostname.split(".")[0]
        logger.info(
            "Resolved tenant domain '%s' from root site hostname '%s'",
            tenant_domain,
            hostname,
        )
        self._tenant_domain_cache = tenant_domain
        return tenant_domain

    def _rest_contexts(self) -> threading.local:
        """This thread's cached REST context. Threads must not share one: an
        office365 context queues its queries on itself. ``dict.setdefault`` is
        atomic under the GIL, so no guard lock is needed."""
        return vars(self).setdefault("_rest_ctx_local", threading.local())

    def _current_rest_sign_in(self) -> tuple[msal.ConfidentialClientApplication, float]:
        """The MSAL app for REST tokens, and when it was taken. A token is for
        the host, not for one site, so every site and thread shares the app and
        its token. The app is rebuilt when it ages out: an empty token cache
        gives a fresh token. The age is that of the app, because a new context
        can get a cached token."""
        sign_in = self._rest_sign_in
        if sign_in is not None:
            elapsed: float = time.monotonic() - sign_in[1]
            if elapsed <= REST_CTX_MAX_AGE_S:
                return sign_in
            logger.info("Signing in to SharePoint REST again after %.0fs", elapsed)
            self._graph_gateway = None
        taken_at = time.monotonic()
        sign_in = (self._auth().app, taken_at)
        self._rest_sign_in = sign_in
        return sign_in

    def _rest_context(self, site_url: str) -> ClientContext:
        """A SharePoint REST context for one site, kept per thread until the
        thread changes site or the MSAL app is rebuilt."""
        suffix: str = self._env().sharepoint_domain_suffix
        # Re-checked here because group sync and discovered sites reach this
        # without validation.
        validate_site_url_host(site_url, suffix, self._tenant_domain())

        local: threading.local = self._rest_contexts()
        sign_in = self._current_rest_sign_in()
        cached: (
            tuple[ClientContext, str, tuple[msal.ConfidentialClientApplication, float]]
            | None
        ) = vars(local).get("entry")
        if cached is not None:
            context, cached_url, cached_sign_in = cached
            if cached_url == site_url and cached_sign_in is sign_in:
                return context

        msal_app = sign_in[0]
        tenant_domain: str = self._tenant_domain()
        context = prepare_sdk_client(
            ClientContext(site_url).with_access_token(
                lambda: acquire_token_for_rest(msal_app, tenant_domain, suffix)
            ),
            lambda: self.request_pacer,
            MicrosoftCall.REST,
        )
        local.entry = (context, site_url, sign_in)
        return context

    def _reads(self) -> SharepointRestReads:
        return SharepointRestReads(
            self._rest_context, self._graph_client(), self._graph_api()
        )

    def _site_pages_url(self, site_id: str) -> str:
        return f"{self._base()}/sites/{site_id}/pages"

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def check_token(self) -> MicrosoftTokenInfo:
        return self._gateway().token_info()

    @source_operation(
        capabilities={
            CredentialCapability.DOC_PERMISSION_SYNC,
            CredentialCapability.EXTERNAL_GROUP_SYNC,
        },
        consumes=OperationConsumes.CREDENTIAL,
    )
    def get_auth_method(self) -> MicrosoftAuthMethod:
        """Which credential type signed in. SharePoint REST accepts an app-only
        token only from a certificate."""
        return self._auth().method

    @source_operation(
        capabilities={
            CredentialCapability.DOC_PERMISSION_SYNC,
            CredentialCapability.EXTERNAL_GROUP_SYNC,
        },
        consumes=OperationConsumes.CREDENTIAL,
    )
    def get_certificate_not_after(self) -> datetime | None:
        """The end date of the account's certificate, read from the .pfx with
        no call. None for a client secret."""
        return self._auth().certificate_not_after

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
        untested=(
            "Read only by the connector's host validation, from the configured "
            "site URLs. The configured-sites check applies the same host rule "
            "through the shared helper."
        ),
    )
    def resolve_tenant_domain(self) -> str:
        return self._tenant_domain()

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def list_site_urls(self, *, max_pages: int | None = None) -> SiteUrlListing:
        """Site collections in the tenant, by web URL: every one, or the first
        ``max_pages`` listing pages for a probe."""
        sites: SitesWithRoot = _execute_with_retry(
            lambda: self._graph_client().sites.get_all_sites(), "list_site_urls"
        )
        return _read_site_listing(sites, max_pages)

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def get_site_id(self, *, site_url: str) -> str:
        site: Site = _execute_with_retry(
            lambda: self._graph_client().sites.get_by_url(site_url), "get_site_id"
        )
        if not site.id:
            raise RuntimeError(f"Graph answered site {site_url} without an id")
        return site.id

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def list_drives(self, *, site_url: str) -> list[SharepointDrive]:

        def build_query() -> Any:
            site: Site = self._graph_client().sites.get_by_url(site_url)
            return (
                site.drives.select(DRIVE_SELECT_FIELDS)
                .expand(DRIVE_EXPAND_FIELDS)
                .get_all(page_loaded=lambda _: None)
            )

        drives: EntityCollection[Drive] = _execute_with_retry(
            build_query, "list_drives"
        )
        return [_drive(drive) for drive in drives]

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def list_site_pages(
        self, *, site_id: str, next_link: str | None = None, expand_canvas: bool
    ) -> SitePagesPage:
        """One listing page of a site's modern pages. A next link already
        embeds the query, so the canvas expansion applies to the first page."""
        url: str = next_link or f"{self._site_pages_url(site_id)}/{SITE_PAGE_TYPE}"
        params: dict[str, str] | None = (
            CANVAS_EXPAND_PARAMS if expand_canvas and next_link is None else None
        )
        with raise_microsoft_errors():
            data: dict[str, Any] = self._get(url, params)
        return SitePagesPage(
            pages=data.get("value", []), next_link=data.get("@odata.nextLink")
        )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def get_site_page(
        self, *, site_id: str, page_id: str, expand_canvas: bool
    ) -> dict[str, Any]:
        url: str = f"{self._site_pages_url(site_id)}/{page_id}/{SITE_PAGE_TYPE}"
        with raise_microsoft_errors():
            return self._get(url, CANVAS_EXPAND_PARAMS if expand_canvas else None)

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
        untested=(
            "Runs only for a configured folder path, which the coverage spy's "
            "empty config never has."
        ),
    )
    def resolve_folder(
        self, *, drive_id: str, folder_path: str
    ) -> DriveFolderReference:
        with raise_microsoft_errors():
            return resolve_drive_folder(self._graph_api(), drive_id, folder_path)

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
        untested=(
            "The walk pages through folders until it finds a file, which no "
            "probe can bound. The documents check reads the delta page under "
            "the same grant."
        ),
    )
    def iter_folder_items(
        self,
        *,
        drive_id: str,
        folder_id: str | None,
        start: datetime | None,
        end: datetime | None,
    ) -> Generator[DriveItemData, None, None]:
        """Every file under a folder, the drive root when ``folder_id`` is
        None, one children page at a time."""
        with raise_microsoft_errors():
            yield from iter_drive_items_paged(
                self._graph_api(),
                drive_id=drive_id,
                folder_id=folder_id,
                start=start,
                end=end,
            )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
        untested=(
            "The slim walk reads the delta endpoint the documents check reads "
            "through get_delta_page."
        ),
    )
    def iter_delta_items(
        self, *, drive_id: str, start: datetime | None, end: datetime | None
    ) -> Generator[DriveItemData, None, None]:
        """Every changed file of a drive through the delta API, uncheckpointed,
        for the slim walks."""
        with raise_microsoft_errors():
            yield from iter_drive_items_delta(
                self._graph_api(), drive_id=drive_id, start=start, end=end
            )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def get_delta_page(
        self,
        *,
        drive_id: str,
        page_url: str,
        allow_full_resync: bool,
        select_fields: str = DRIVE_ITEM_SELECT_FIELDS,
    ) -> DriveDeltaFetchResult:
        """One page of a drive's delta. ``select_fields`` is the ``$select`` of
        the URL that a 410 resync starts."""
        with raise_microsoft_errors():
            return fetch_drive_delta_checkpoint_page(
                self._graph_api(),
                page_url=page_url,
                drive_id=drive_id,
                select_fields=select_fields,
                allow_full_resync=allow_full_resync,
            )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
        untested=(
            "Reads the delta endpoint that the documents check reads through "
            "get_delta_page, with the token `latest`."
        ),
    )
    def get_latest_delta_link(self, *, drive_id: str) -> str | None:
        """The delta cursor of the drive's state now. Graph answers
        ``token=latest`` with no items and the link. A later read of the
        link returns the changes after this call, with the fields of this
        call's ``$select``."""
        with raise_microsoft_errors():
            data: dict[str, Any] = self._get(
                f"{self._base()}/drives/{drive_id}/root/delta",
                {"token": "latest", "$select": LISTING_SELECT_FIELDS},
            )
        link: object = data.get(ODATA_DELTA_LINK_PROPERTY)
        return link if isinstance(link, str) and link else None

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
        untested=(
            "Reads the children endpoint that iter_folder_items reads, one "
            "page for each call."
        ),
    )
    def get_children_page(
        self,
        *,
        drive_id: str,
        folder_id: str | None = None,
        next_link: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> DriveChildrenPage:
        """One page of the children of a folder, the drive root when
        ``folder_id`` is None, or the page behind ``next_link``. The files
        are those in the time window."""
        base: str = f"{self._base()}/drives/{drive_id}"
        params: dict[str, str] | None = None
        url: str
        if next_link is not None:
            url = next_link
        else:
            url = (
                f"{base}/items/{folder_id}/children"
                if folder_id
                else f"{base}/root/children"
            )
            params = {
                "$top": str(DEFAULT_DRIVE_DELTA_PAGE_SIZE),
                "$select": LISTING_SELECT_FIELDS,
            }
        with raise_microsoft_errors():
            data: dict[str, Any] = self._get(url, params)
        files: list[DriveItemData] = []
        folder_ids: list[str] = []
        for item in data.get("value", []):
            if DRIVE_ITEM_FOLDER_PROPERTY in item:
                folder_ids.append(item[DRIVE_ITEM_ID_PROPERTY])
            elif drive_item_in_time_window(item, start, end):
                files.append(DriveItemData.from_graph_json(item))
        return DriveChildrenPage(
            files=files,
            folder_ids=folder_ids,
            next_link=data.get(ODATA_NEXT_LINK_PROPERTY),
        )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def get_drive_item(self, *, drive_id: str, item_id: str) -> DriveItemData | None:
        """None when the item is not in this drive."""
        try:
            with raise_microsoft_errors():
                item: dict[str, Any] = self._get(
                    f"{self._base()}/drives/{drive_id}/items/{item_id}"
                )
        except MicrosoftGraphError as error:
            if error.status == 404:
                return None
            raise
        return DriveItemData.from_graph_json(item)

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def read_item_bytes(
        self, *, drive_id: str, item: DriveItemData, max_bytes: int
    ) -> int:
        """Reads an item's content and answers its size, for a probe that must
        not extract or store anything. The download link is tried first and
        Graph's content endpoint second, the way indexing reads a file."""
        with raise_microsoft_errors():
            if item.download_url:
                try:
                    return len(
                        download_with_cap(
                            item.download_url,
                            REQUEST_TIMEOUT_SECONDS,
                            max_bytes,
                            self.request_pacer,
                        )
                    )
                except requests.RequestException as error:
                    if (
                        error.response is not None
                        and error.response.status_code in THROTTLE_STATUSES
                    ):
                        raise
                    logger.warning(
                        "Download link of '%s' refused (%s). Reading through Graph.",
                        item.name,
                        scrub_url_credentials(str(error)),
                    )
            gateway: MicrosoftGraphGateway = self._gateway()
            content: bytes = download_via_graph_api(
                gateway.access_token,
                drive_id,
                item.id,
                max_bytes,
                self._base(),
                self.request_pacer,
            )
        return len(content)

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
        untested=(
            "Extracts and stores content, which needs the file store. The "
            "documents check reads the bytes with read_item_bytes under the same "
            "grant."
        ),
    )
    def download_item(
        self,
        *,
        item: DriveItemData,
        raw_file_callback: RawFileCallback | None = None,
    ) -> DriveItemContent | None:
        return extract_drive_item_content(
            item,
            SHAREPOINT_CONNECTOR_SIZE_THRESHOLD,
            self._base(),
            self._gateway().access_token,
            raw_file_callback,
            self.request_pacer,
        )

    @source_operation(
        capabilities={
            CredentialCapability.DOC_PERMISSION_SYNC,
            CredentialCapability.EXTERNAL_GROUP_SYNC,
        },
        consumes=OperationConsumes.CREDENTIAL,
    )
    def list_role_assignments(
        self,
        *,
        site_url: str,
        securable: SharepointSecurable,
        max_rows: int | None = None,
    ) -> list[SharepointRoleAssignment]:
        return self._reads().list_role_assignments(
            site_url=site_url, securable=securable, max_rows=max_rows
        )

    @source_operation(
        capabilities={
            CredentialCapability.DOC_PERMISSION_SYNC,
            CredentialCapability.EXTERNAL_GROUP_SYNC,
        },
        consumes=OperationConsumes.CREDENTIAL,
    )
    def list_site_group_users(
        self, *, site_url: str, group_name: str, max_rows: int | None = None
    ) -> list[SharepointPrincipal]:
        return self._reads().list_site_group_users(
            site_url=site_url, group_name=group_name, max_rows=max_rows
        )

    @source_operation(
        capabilities={CredentialCapability.DOC_PERMISSION_SYNC},
        consumes=OperationConsumes.CREDENTIAL,
        untested=(
            "Reads the items of a library over the REST context that "
            "list_role_assignments uses, which the permission check reads. "
            "A failure only makes each file read its own permissions."
        ),
    )
    def get_library_inheritance(
        self, *, site_url: str, list_id: str
    ) -> SharepointLibraryInheritance | None:
        """For each file and folder of the library, if it has role
        assignments of its own. One read for each 5,000 items. None for a
        library too large to read (LIBRARY_INHERITANCE_MAX_ITEMS)."""
        return self._reads().get_library_inheritance(site_url=site_url, list_id=list_id)

    @source_operation(
        capabilities={CredentialCapability.DOC_PERMISSION_SYNC},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def get_folder_unique_id(self, *, site_url: str, server_relative_path: str) -> str:
        return self._reads().get_folder_unique_id(
            site_url=site_url, server_relative_path=server_relative_path
        )

    @source_operation(
        capabilities={CredentialCapability.DOC_PERMISSION_SYNC},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def get_list_item_id(self, *, item: DriveItemData) -> int | None:
        return self._reads().get_list_item_id(item=item)

    @source_operation(
        capabilities={CredentialCapability.DOC_PERMISSION_SYNC},
        consumes=OperationConsumes.CREDENTIAL,
        untested=(
            "Read only when treat_sharing_link_as_public is on. The document "
            "permissions check reads it under that setting."
        ),
    )
    def list_sharing_link_scopes(
        self, *, item: DriveItemData, max_rows: int | None = None
    ) -> list[str]:
        return self._reads().list_sharing_link_scopes(item=item, max_rows=max_rows)

    @source_operation(
        capabilities={
            CredentialCapability.DOC_PERMISSION_SYNC,
            CredentialCapability.EXTERNAL_GROUP_SYNC,
        },
        consumes=OperationConsumes.CREDENTIAL,
    )
    def find_entra_group_id(self, *, display_name: str) -> str | None:
        return self._reads().find_entra_group_id(display_name=display_name)

    @source_operation(
        capabilities={CredentialCapability.EXTERNAL_GROUP_SYNC},
        consumes=OperationConsumes.CREDENTIAL,
        untested=(
            "Reads every member of a group. The group members check reads one "
            "page through list_entra_group_member_page under the same grant."
        ),
    )
    def list_entra_group_members(self, *, group_id: str) -> list[EntraMember]:
        return self._reads().list_entra_group_members(group_id=group_id)

    @source_operation(
        capabilities={CredentialCapability.EXTERNAL_GROUP_SYNC},
        consumes=OperationConsumes.CREDENTIAL,
        untested=(
            "Reads every owner of a Microsoft 365 group, under the same grant as "
            "list_entra_group_members. The group members check reads one page "
            "of members through list_entra_group_member_page."
        ),
    )
    def list_entra_group_owners(self, *, group_id: str) -> list[EntraMember]:
        return self._reads().list_entra_group_owners(group_id=group_id)

    @source_operation(
        capabilities={CredentialCapability.DOC_PERMISSION_SYNC},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def list_nested_entra_groups(
        self, *, group_id: str, max_rows: int | None = None
    ) -> list[EntraGroup]:
        return self._reads().list_nested_entra_groups(
            group_id=group_id, max_rows=max_rows
        )

    @source_operation(
        capabilities={CredentialCapability.EXTERNAL_GROUP_SYNC},
        consumes=OperationConsumes.CREDENTIAL,
        untested=(
            "Sync does not list the tenant's groups. The group members check "
            "lists one page only to find a sample group when no probe site "
            "names one."
        ),
    )
    def list_entra_groups(
        self, *, next_link: str | None = None, page_size: int = ENTRA_PAGE_SIZE
    ) -> EntraPage[EntraGroup]:
        """Named groups, a page at a time."""
        with raise_microsoft_errors():
            return fetch_entra_page(
                self._graph_api().get_json,
                url=f"{self._base()}/groups",
                item_model=EntraGroup,
                select_fields=ENTRA_NAMED_GROUP_SELECT,
                next_link=next_link,
                page_size=page_size,
            )

    @source_operation(
        capabilities={CredentialCapability.EXTERNAL_GROUP_SYNC},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def list_entra_group_member_page(
        self, *, group_id: str, next_link: str | None = None
    ) -> EntraPage[EntraDirectoryObject]:
        return self._reads().list_entra_group_member_page(
            group_id=group_id, next_link=next_link
        )
