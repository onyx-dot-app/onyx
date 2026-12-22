import abc
from collections.abc import Callable, Generator, Iterator, Sequence
from types import TracebackType
from typing import TYPE_CHECKING, Any, ClassVar, Generic, TypeAlias, TypeVar

from pydantic import BaseModel, Field

from onyx.configs.constants import DocumentSource
from onyx.connectors.models import (
    ConnectorCheckpoint,
    ConnectorFailure,
    Document,
    DocumentFailure,
    HierarchyNode,
    ListingCounts,
    ListingPayload,
    ResolveTarget,
    SlimDocument,
)
from onyx.connectors.personal_index.models import AccessResult, DocumentAccessCheck
from onyx.db.enums import CCPairRole, HierarchyNodeType
from onyx.file_store.staging import RawFileCallback
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface
from onyx.utils.variable_functionality import fetch_ee_implementation_or_noop

if TYPE_CHECKING:
    # The token source reads the database; connector modules must not
    # import it at load time.
    from onyx.connectors.personal_index.token_source import IntegrationTokenSource

SecondsSinceUnixEpoch = float

GenerateDocumentsOutput = Iterator[list[Document | HierarchyNode]]
GenerateSlimDocumentOutput = Iterator[list[SlimDocument | HierarchyNode]]

CT = TypeVar("CT", bound=ConnectorCheckpoint)


class NormalizationResult(BaseModel):
    """Result of URL normalization attempt.

    Attributes:
        normalized_url: The normalized URL string, or None if normalization failed
        use_default: If True, fall back to default normalizer. If False, return None.
        candidate_document_ids: Additional canonical Document.id values a single URL
            may map to (e.g. a Google Drive file id whose type isn't encoded in the
            pasted URL). Resolution matches whichever candidate exists in the index.
    """

    normalized_url: str | None
    use_default: bool = False
    candidate_document_ids: list[str] = Field(default_factory=list)


class SourceApiLimiter(abc.ABC):
    """A budget for calls to a source API, which every worker that uses the
    same credential shares. The worker builds it and passes it to the
    connector, like the credentials provider. A connector must not build one:
    connector code has no cache client."""

    @abc.abstractmethod
    def acquire(
        self,
        api: str,
        cost: int,
        user: str | None = None,
        request_count: int = 1,
        *,
        bulk: bool = False,
    ) -> None:
        """Waits until the call fits the budget of ``api``, and of ``user``
        when the source also limits each user. Call it before each request.
        ``request_count`` is the number of requests in the call, more than 1 for a
        batch: a source that counts requests charges that number, not
        ``cost``. A ``bulk`` call, such as a content read of conversion, waits
        after the other calls."""
        raise NotImplementedError

    @abc.abstractmethod
    def report_rate_limit(
        self, api: str, user: str | None, user_scope: bool, count: int = 1
    ) -> None:
        """Tells the limiter that the source refused ``count`` requests for
        its rate. Report each refused try, from the thread that acquired its
        slot: the limiter cuts on the refused share of the recent requests,
        not on one refusal, and does not count a refusal of a request sent
        before its last cut. ``user_scope`` is True when the source limited
        the user, and False when it limited the whole credential."""
        raise NotImplementedError

    def report_retry_after(self, api: str, seconds: float) -> None:  # noqa: ARG002
        """Tells the limiter that the source asked its callers to wait
        ``seconds`` before the next request (Retry-After). A limiter with a
        shared pause then holds every call of every worker for that time.
        The default does nothing."""
        return None


class RunScopedCache(abc.ABC):
    """A store of short-lived values that every worker of one listing run
    shares, such as the permission lookups of conversion. The worker builds
    it and passes it to the connector, like the source API limiter. A
    connector names its entries and gives each one a lifetime. Both methods
    fail soft: when the store cannot be reached, ``get`` returns None and
    ``set`` keeps nothing."""

    @abc.abstractmethod
    def get(self, key: str) -> str | None:
        raise NotImplementedError

    @abc.abstractmethod
    def set(self, key: str, value: str, ttl_seconds: int) -> None:
        raise NotImplementedError


# Builds the cache of one listing run, from the run id.
RunScopedCacheFactory: TypeAlias = Callable[[str], RunScopedCache]


class BaseConnector(abc.ABC, Generic[CT]):
    REDIS_KEY_PREFIX = "da_connector_data:"

    raw_file_callback: RawFileCallback | None = None

    source_api_limiter: SourceApiLimiter | None = None

    # Optional builder of the cache that the workers of a listing run share.
    run_scoped_cache_factory: RunScopedCacheFactory | None = None

    # True when the slim listing filters `start` by the same date as indexing,
    # so a prune can list only the documents from the indexing start.
    slim_listing_honors_indexing_start: ClassVar[bool] = False

    @abc.abstractmethod
    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        raise NotImplementedError

    def validate_connector_settings(self) -> None:
        """
        Override this if your connector needs to validate credentials or settings.
        Raise an exception if invalid, otherwise do nothing.

        Default is a no-op (always successful).
        """

    def validate_perm_sync(self) -> None:
        """
        Don't override this; add a function to perm_sync_valid.py in the ee package
        to do permission sync validation
        """
        validate_connector_settings_fn = fetch_ee_implementation_or_noop(
            "onyx.connectors.perm_sync_valid",
            "validate_perm_sync",
            noop_return_value=None,
        )
        validate_connector_settings_fn(self)

    def set_allow_images(self, value: bool) -> None:
        """Implement if the underlying connector wants to skip/allow image downloading
        based on the application level image analysis setting."""

    def set_source_api_limiter(self, limiter: SourceApiLimiter) -> None:
        """Inject the shared budget for this connector's source API calls. A
        connector that does not limit its calls ignores it."""
        self.source_api_limiter = limiter

    def set_run_scoped_cache_factory(self, factory: RunScopedCacheFactory) -> None:
        """Inject the builder of the cache that the workers of one listing
        run share. A connector that keeps nothing between workers ignores
        it."""
        self.run_scoped_cache_factory = factory

    def set_raw_file_callback(self, callback: RawFileCallback) -> None:
        """Inject the per-attempt raw-file persistence callback.

        Wired up by the docfetching entrypoint via `instantiate_connector`.
        Connectors that don't care about persisting raw bytes can ignore this
        — `raw_file_callback` simply stays `None`.
        """
        self.raw_file_callback = callback

    @classmethod
    def normalize_url(cls, url: str) -> "NormalizationResult":  # noqa: ARG003
        """Normalize a URL to match the canonical Document.id format used during ingestion.

        Connectors that use URLs as document IDs should override this method.
        Returns NormalizationResult with use_default=True if not implemented.
        """
        return NormalizationResult(normalized_url=None, use_default=True)

    def build_dummy_checkpoint(self) -> CT:
        return ConnectorCheckpoint(has_more=True)  # ty: ignore[invalid-return-type]


class LoadConnector(BaseConnector):
    @abc.abstractmethod
    def load_from_state(self) -> GenerateDocumentsOutput:
        raise NotImplementedError


class PollConnector(BaseConnector):
    @abc.abstractmethod
    def poll_source(
        self, start: SecondsSinceUnixEpoch, end: SecondsSinceUnixEpoch
    ) -> GenerateDocumentsOutput:
        raise NotImplementedError


class SlimConnector(BaseConnector):
    @abc.abstractmethod
    def retrieve_all_slim_docs(
        self,
        start: SecondsSinceUnixEpoch | None = None,
        end: SecondsSinceUnixEpoch | None = None,
        callback: IndexingHeartbeatInterface | None = None,
    ) -> GenerateSlimDocumentOutput:
        raise NotImplementedError


class SlimConnectorWithPermSync(BaseConnector):
    @abc.abstractmethod
    def retrieve_all_slim_docs_perm_sync(
        self,
        start: SecondsSinceUnixEpoch | None = None,
        end: SecondsSinceUnixEpoch | None = None,
        callback: IndexingHeartbeatInterface | None = None,
    ) -> GenerateSlimDocumentOutput:
        raise NotImplementedError


class OAuthConnector(BaseConnector):
    supports_pkce: ClassVar[bool] = False
    supports_manual_credentials: ClassVar[bool] = False

    class AdditionalOauthKwargs(BaseModel):
        pass

    @classmethod
    def oauth_enabled(cls) -> bool:
        return True

    @classmethod
    @abc.abstractmethod
    def oauth_id(cls) -> DocumentSource:
        raise NotImplementedError

    @classmethod
    @abc.abstractmethod
    def oauth_authorization_url(
        cls,
        base_domain: str,
        state: str,
        additional_kwargs: dict[str, str],
        code_challenge: str | None = None,
    ) -> str:
        raise NotImplementedError

    @classmethod
    @abc.abstractmethod
    def oauth_code_to_token(
        cls,
        base_domain: str,
        code: str,
        additional_kwargs: dict[str, str],
        code_verifier: str | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError


T = TypeVar("T", bound="CredentialsProviderInterface")


class CredentialsProviderInterface(abc.ABC, Generic[T]):
    @abc.abstractmethod
    def __enter__(self) -> T:
        raise NotImplementedError

    @abc.abstractmethod
    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        raise NotImplementedError

    @abc.abstractmethod
    def get_tenant_id(self) -> str | None:
        raise NotImplementedError

    @abc.abstractmethod
    def get_provider_key(self) -> str:
        """a unique key that the connector can use to lock around a credential
        that might be used simultaneously.

        Will typically be the credential id, but can also just be something random
        in cases when there is nothing to lock (aka static credentials)
        """
        raise NotImplementedError

    @abc.abstractmethod
    def get_credentials(self) -> dict[str, Any]:
        raise NotImplementedError

    @abc.abstractmethod
    def set_credentials(self, credential_json: dict[str, Any]) -> None:
        raise NotImplementedError

    @abc.abstractmethod
    def is_dynamic(self) -> bool:
        """If dynamic, the credentials may change during usage ... meaning the client
        needs to use the locking features of the credentials provider to operate
        correctly.

        If static, the client can simply reference the credentials once and use them
        through the entire indexing run.
        """
        raise NotImplementedError


class CredentialsConnector(BaseConnector):
    """Implement this if the connector needs to be able to read and write credentials
    on the fly. Typically used with shared credentials/tokens that might be renewed
    at any time."""

    @abc.abstractmethod
    def set_credentials_provider(
        self, credentials_provider: CredentialsProviderInterface
    ) -> None:
        raise NotImplementedError


class IntegrationTokenConnector(BaseConnector):
    """A connector that can run on a user's ``integration_connection`` (a
    user pair of a personal index template). When the credential uses an
    integration token, ``instantiate_connector`` calls
    ``set_integration_token_source`` and does NOT call ``load_credentials``.
    The connector reads the token from the source before each request, or
    reuses it until its ``expires_at``."""

    # Scopes the index use needs on the integration's grant (for example
    # "https://www.googleapis.com/auth/drive.readonly"). Connect requests the
    # missing ones.
    personal_index_scopes: ClassVar[tuple[str, ...]] = ()

    @classmethod
    def personal_index_scope_covers(cls, granted: str, needed: str) -> bool:
        """Whether a granted scope gives what a needed scope of
        ``personal_index_scopes`` gives. A source whose broader scopes cover
        narrower ones (Google: ``drive`` covers ``drive.readonly``) overrides
        this, so a user whose grant already has the broader scope is not
        asked to sign in again."""
        return granted == needed

    @abc.abstractmethod
    def set_integration_token_source(
        self, token_source: "IntegrationTokenSource"
    ) -> None:
        raise NotImplementedError

    def source_api_budget_key(self, token_source: "IntegrationTokenSource") -> str:
        """Key of the shared source-API budget for every pair and re-check of
        this integration. Override to add the workspace (Slack team, Notion
        workspace), but never the user or the credential: the source's quota
        is per app and workspace, and 1,000 user pairs must not get 1,000
        budgets."""
        return f"integration:{token_source.integration_id}"


class PermissionRecheckConnector(IntegrationTokenConnector):
    """A source that can be Per user. The re-check asks the source, with the
    user's token, whether the user can still read each document. All calls
    use the token source, never ``load_credentials``."""

    # The eligibility flag: True only when every reader sees the same content
    # for a document, so two users can share one indexed copy.
    same_content_for_every_reader: ClassVar[bool] = False
    # The connector can run a listing-only attempt
    # (CheckpointedSlimConnector) with the user's token.
    supports_listing_only: ClassVar[bool] = False
    # Largest batch the framework sends in one call. The framework splits
    # larger sets.
    recheck_batch_size: ClassVar[int] = 100
    # Seconds after a listing-only user pair's first listing at which it
    # lists a second time, when that is sooner than the template's
    # relist_freq. For a source whose search lags new shares, so the pages
    # that a user just shared do not wait one relist_freq. None: no early
    # second listing.
    second_listing_after_s: ClassVar[int | None] = None
    # Template create refuses the source without an admin content
    # credential: its user pairs cannot download the content with each
    # user's token.
    requires_content_credential: ClassVar[bool] = False

    def personal_index_workspace(self) -> str | None:
        """The workspace that the connector's credential reads (a Notion
        workspace, a Slack team), as an opaque string. Template create stores
        it for the admin content credential, and a user pair's listing is
        refused when the user's sign-in reads another workspace: that listing
        would match nothing the content pair indexed. May call the source.
        Default: None, the source has no workspace or does not say. Called
        only on a class that overrides it."""
        return None

    def set_personal_index_role(self, role: CCPairRole) -> None:  # noqa: ARG002
        """``instantiate_connector`` calls this for a USER or CONTENT pair of
        a template, before the run. A connector whose template documents
        must differ from its ordinary documents overrides it: for example,
        it leaves out text that only some readers of a document can see, so
        that the eligibility rule above holds. The content pair runs on an
        admin credential, so the credential alone does not tell the
        connector. Default: no change."""
        return None

    @abc.abstractmethod
    def check_document_access(
        self,
        checks: Sequence[DocumentAccessCheck],
        *,
        deadline_monotonic: float | None = None,
    ) -> dict[str, AccessResult]:
        """Keyed by document_id. A missing id counts as UNKNOWN. An auth
        failure raises CredentialExpiredError or CredentialInvalidError, never
        REVOKED. Must not write anything and must not wait longer than the
        caller's time budget. ``deadline_monotonic`` is the
        ``time.monotonic()`` value at which the framework abandons the call,
        and with it every answer of the call; None means no deadline. A
        source that makes one request per document returns the answers it
        has before then."""
        raise NotImplementedError

    @abc.abstractmethod
    def check_hierarchy_node_access(
        self,
        raw_node_ids: Sequence[str],
        *,
        deadline_monotonic: float | None = None,
    ) -> dict[str, AccessResult]:
        """Keyed by raw node id. Same rules as ``check_document_access``, for
        hierarchy nodes (folders, channels)."""
        raise NotImplementedError


CheckpointOutput: TypeAlias = Generator[
    Document | HierarchyNode | ConnectorFailure, None, CT
]

HierarchyOutput: TypeAlias = Generator[HierarchyNode, None, None]

SlimCheckpointOutput: TypeAlias = Generator[
    SlimDocument | HierarchyNode | ConnectorFailure, None, CT
]


class CheckpointedConnector(BaseConnector[CT]):
    @abc.abstractmethod
    def load_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: CT,
    ) -> CheckpointOutput[CT]:
        """Yields back documents or failures. Final return is the new checkpoint.

        Final return can be access via either:

        ```
        try:
            for document_or_failure in connector.load_from_checkpoint(start, end, checkpoint):
                print(document_or_failure)
        except StopIteration as e:
            checkpoint = e.value  # Extracting the return value
            print(checkpoint)
        ```

        OR

        ```
        checkpoint = yield from connector.load_from_checkpoint(start, end, checkpoint)
        ```
        """
        raise NotImplementedError

    @abc.abstractmethod
    def build_dummy_checkpoint(self) -> CT:
        raise NotImplementedError

    @abc.abstractmethod
    def validate_checkpoint_json(self, checkpoint_json: str) -> CT:
        """Validate the checkpoint json and return the checkpoint object"""
        raise NotImplementedError


class CheckpointedConnectorWithPermSync(CheckpointedConnector[CT]):
    @abc.abstractmethod
    def load_from_checkpoint_with_perm_sync(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: CT,
    ) -> CheckpointOutput[CT]:
        raise NotImplementedError


class NewParentBackfillConnector(CheckpointedConnector[CT]):
    """Optional. For a source whose update run reads a parent (a channel, a
    space) only over the run's window. When a run links a node of
    ``backfill_parent_node_type`` to the pair for the first time, and it does
    not read that parent from the indexing start (an update run, a prune, a
    retry of failed documents), indexing queues a backfill of the parent
    from the indexing start (``onyx.db.new_parent_backfill``). So the
    parent's older documents arrive without a full re-index.

    Yield the node of each parent that a run reads, and only when the run can
    read it. A pair queues backfills after one complete run has linked its
    parents, so a parent that such a run reads without a node looks new
    later. A node that is linked while the parent is closed never gets the
    backfill. Set ``HierarchyNode.created_at`` when the source gives it."""

    backfill_parent_node_type: ClassVar[HierarchyNodeType]

    @abc.abstractmethod
    def build_parent_backfill_checkpoint(self, parent_raw_node_ids: list[str]) -> CT:
        """The start checkpoint of a run that reads only these parents, with
        the saved scope. The run skips a parent that left the scope or that
        it cannot open: the request retries until a run succeeds, so one
        closed parent must not fail every run."""
        raise NotImplementedError


class CheckpointedSlimConnector(BaseConnector[CT]):
    """Optional. A slim listing that can stop and continue, with the same
    contract as ``CheckpointedConnector``. One call lists a part of the
    source, and the checkpoint it returns covers exactly what it yielded.

    A connector that also implements ``CheckpointedConnector`` uses one
    checkpoint model for the two listings. Do not move one checkpoint between
    them."""

    @abc.abstractmethod
    def retrieve_slim_docs_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: CT,
        include_permissions: bool = False,
    ) -> SlimCheckpointOutput[CT]:
        """Yields slim documents, hierarchy nodes and failures. Returns the
        next checkpoint. The listing is complete when its ``has_more`` is
        False. A connector can yield ``SlimDocumentStub`` for a document that
        the indexing filters keep."""
        raise NotImplementedError

    @abc.abstractmethod
    def build_dummy_checkpoint(self) -> CT:
        raise NotImplementedError

    @abc.abstractmethod
    def validate_checkpoint_json(self, checkpoint_json: str) -> CT:
        raise NotImplementedError

    def listing_counts(self, checkpoint: CT) -> ListingCounts | None:  # noqa: ARG002
        """Optional. What the listing behind ``checkpoint`` found, by document
        type. None when the connector keeps no count."""
        return None


class Resolver(BaseConnector):
    _reindex_progress_callback: Callable[[], None] | None = None

    def set_reindex_progress_callback(self, callback: Callable[[], None]) -> None:
        """`callback` runs when `reindex` reports progress while it reads for a
        long time between documents, so the caller can show that it is alive
        and handle the documents yielded so far."""
        self._reindex_progress_callback = callback

    def report_reindex_progress(self) -> None:
        if self._reindex_progress_callback is not None:
            self._reindex_progress_callback()

    @abc.abstractmethod
    def reindex(
        self,
        errors: list[ConnectorFailure],
        include_permissions: bool = False,
    ) -> Generator[Document | ConnectorFailure | HierarchyNode, None, None]:
        """Attempts to yield back ALL the documents described by the errors, no checkpointing.

        Caller's responsibility is to delete the old ConnectorFailures and replace with the new ones.
        If include_permissions is True, the documents will have permissions synced.
        May also yield HierarchyNode objects for ancestor folders of resolved documents.
        """
        raise NotImplementedError

    # The `ListingPayload` subclass the connector's listing writes, so a
    # stored stub batch loads with its fields. None: the connector has none.
    listing_payload_type: ClassVar[type[ListingPayload] | None] = None

    def resolve_targets(
        self,
        targets: list[ResolveTarget],
        include_permissions: bool = False,
    ) -> Generator[Document | ConnectorFailure | HierarchyNode, None, None]:
        """Yields the documents for the targets. The default turns each
        target into a failure and calls `reindex`, so it ignores the listing
        payload. A connector overrides it to convert from the payload with
        no more source calls than it needs."""
        yield from self.reindex(
            [
                ConnectorFailure(
                    failed_document=DocumentFailure(
                        document_id=target.document_id,
                        document_link=target.document_link,
                    ),
                    failure_message="Conversion target",
                )
                for target in targets
            ],
            include_permissions,
        )


class HierarchyConnector(BaseConnector):
    @abc.abstractmethod
    def load_hierarchy(
        self,
        start: SecondsSinceUnixEpoch,  # may be unused if the connector must load the full hierarchy each time
        end: SecondsSinceUnixEpoch,
    ) -> HierarchyOutput:
        raise NotImplementedError


def prune_listing_honors_indexing_start(
    connector_class: type[BaseConnector],
) -> bool:
    """True if a prune lists only the documents from the indexing start.
    Follows the listing order of ``extract_ids_from_runnable_connector``: a
    slim listing honors it only if the connector says so, a full load cannot
    filter, and a poll or checkpoint run filters as indexing does."""
    if issubclass(connector_class, (SlimConnector, SlimConnectorWithPermSync)):
        return connector_class.slim_listing_honors_indexing_start
    if issubclass(connector_class, LoadConnector):
        return False
    return issubclass(connector_class, (PollConnector, CheckpointedConnector))
