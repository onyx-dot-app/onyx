import importlib
from collections.abc import Callable
from datetime import datetime
from enum import Enum
from typing import Any, Type
from uuid import UUID

import pydantic
from pydantic import BaseModel
from sqlalchemy.orm import Session

from onyx.auth.permissions import has_global_permission
from onyx.configs.app_configs import (
    ENABLED_CONNECTOR_TYPES,
    INTEGRATION_TESTS_MODE,
    REQUEST_TIMEOUT_SECONDS,
)
from onyx.configs.constants import DocumentSource
from onyx.configs.llm_configs import get_image_extraction_and_analysis_enabled
from onyx.connectors.capability_checks.models import ProposedPairingValidation
from onyx.connectors.capability_checks.recorder import (
    record_blocking_validation_outcome,
)
from onyx.connectors.connector_config import CredentialBinding
from onyx.connectors.credential_families import to_source_credential_json
from onyx.connectors.credentials_provider import build_db_credentials_provider
from onyx.connectors.event_inbox.connector import EventInboxConnector
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    TimedOutValidationError,
    ValidationError,
)
from onyx.connectors.interfaces import (
    BaseConnector,
    CheckpointedConnector,
    CredentialsConnector,
    IntegrationTokenConnector,
    LoadConnector,
    NewParentBackfillConnector,
    PermissionRecheckConnector,
    PollConnector,
    prune_listing_honors_indexing_start,
)
from onyx.connectors.models import InputType
from onyx.connectors.personal_index.token_source import (
    ConnectionTokenSource,
    uses_integration_token,
)
from onyx.connectors.registry import CONNECTOR_CLASS_MAP
from onyx.connectors.source_api_limiter import build_source_api_limiter
from onyx.db.backfill_models import NewParentBackfill
from onyx.db.connector import fetch_connector_by_id
from onyx.db.connector_credential_pair import (
    fetch_cc_pair_role,
    get_cc_pairs_using_credential,
)
from onyx.db.credentials import (
    CREDENTIAL_PERMISSIONS_TO_IGNORE,
    backend_update_credential_json,
    fetch_credential_by_id,
    fetch_credential_by_id_for_user,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    AccessType,
    CapabilityCheckTrigger,
    CCPairRole,
    Permission,
)
from onyx.db.models import ConnectorCredentialPair, Credential, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.staging import RawFileCallback
from onyx.redis.redis_run_scoped_cache import RedisRunScopedCache
from onyx.utils.credential_audit import emit_credential_access
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import run_with_timeout
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()


class ConnectorMissingException(Exception):
    pass


# Cache for already imported connector classes
_connector_cache: dict[DocumentSource, Type[BaseConnector]] = {}


def _load_connector_class(source: DocumentSource) -> Type[BaseConnector]:
    """Dynamically load and cache a connector class."""
    if source in _connector_cache:
        return _connector_cache[source]

    if source not in CONNECTOR_CLASS_MAP:
        raise ConnectorMissingException(f"Connector not found for source={source}")

    mapping = CONNECTOR_CLASS_MAP[source]

    try:
        module = importlib.import_module(mapping.module_path)
        connector_class = getattr(module, mapping.class_name)  # ods: ignore[getattr]
        _connector_cache[source] = connector_class
        return connector_class
    except (ImportError, AttributeError) as e:
        raise ConnectorMissingException(
            f"Failed to import {mapping.class_name} from {mapping.module_path}: {e}"
        )


def _validate_connector_supports_input_type(
    connector: Type[BaseConnector],
    input_type: InputType | None,
    source: DocumentSource,
) -> None:
    """Validate that a connector supports the requested input type."""
    if input_type is None:
        return

    # Check each input type requirement separately for clarity
    load_state_unsupported = input_type == InputType.LOAD_STATE and not issubclass(
        connector, LoadConnector
    )

    poll_unsupported = (
        input_type == InputType.POLL
        # Either poll or checkpoint works for this, in the future
        # all connectors should be checkpoint connectors
        and (
            not issubclass(connector, PollConnector)
            and not issubclass(connector, CheckpointedConnector)
        )
    )

    # EVENT needs nothing of the source's own class: the drain reads the
    # inbox, and the per-source meaning of a row comes from the handler
    # registry, which reports a row-level failure when a source has none.

    if any([load_state_unsupported, poll_unsupported]):
        raise ConnectorMissingException(
            f"Connector for source={source} does not accept input_type={input_type}"
        )


def identify_connector_class(
    source: DocumentSource,
    input_type: InputType | None = None,
) -> Type[BaseConnector]:
    # An event pair is drained, not fetched: every source shares one
    # connector, so the source's own class is never loaded.
    if input_type == InputType.EVENT:
        return EventInboxConnector

    # Load the connector class using lazy loading
    connector = _load_connector_class(source)

    # Validate connector supports the requested input_type
    _validate_connector_supports_input_type(connector, input_type, source)

    return connector


def source_supports_windowed_runs(source: DocumentSource) -> bool:
    """True if the source's connector fetches only a requested time window.
    ConnectorRunner gives the window to checkpointed and poll connectors; a
    load-state-only connector fetches everything, so a windowed backfill of
    it is a full run. A source without a connector class (e.g. the ingestion
    API) runs nothing."""
    if source not in CONNECTOR_CLASS_MAP:
        return False
    connector_class = _load_connector_class(source)
    return issubclass(connector_class, (CheckpointedConnector, PollConnector))


def source_has_settings_probe(source: DocumentSource) -> bool:
    """True if the source's connector overrides ``validate_connector_settings``.
    The default is a no-op that reaches nothing, so it tests nothing."""
    if source not in CONNECTOR_CLASS_MAP:
        return False
    connector_class = _load_connector_class(source)
    return (
        connector_class.validate_connector_settings
        is not BaseConnector.validate_connector_settings
    )


def source_prune_honors_indexing_start(source: DocumentSource) -> bool:
    """True if a prune of the source removes documents older than the
    indexing start. A source without a connector class prunes nothing."""
    if source not in CONNECTOR_CLASS_MAP:
        return False
    return prune_listing_honors_indexing_start(_load_connector_class(source))


def source_new_parent_backfill(
    source: DocumentSource, covered_from: datetime | None
) -> NewParentBackfill | None:
    """The backfill that a run queues for a parent of ``source`` that it
    links to a pair for the first time (see ``NewParentBackfillConnector``).
    None when the source needs no such backfill. ``covered_from`` is the time
    from which the pair's update runs read the parent, or None to backfill
    every new parent."""
    if source not in CONNECTOR_CLASS_MAP:
        return None
    connector_class = _load_connector_class(source)
    if not issubclass(connector_class, NewParentBackfillConnector):
        return None
    return NewParentBackfill(
        node_type=connector_class.backfill_parent_node_type,
        covered_from=covered_from,
    )


def validate_connector_allowed(source: DocumentSource) -> None:
    """Raises ``ValueError`` when the deployment does not allow the source
    (``ENABLED_CONNECTOR_TYPES``, or the mock connector outside test mode)."""
    # The registry has the mock connector only in test mode.
    if source == DocumentSource.MOCK_CONNECTOR and source not in CONNECTOR_CLASS_MAP:
        raise ValueError("The mock connector is available only in test mode.")

    valid_connectors = [
        x for x in ENABLED_CONNECTOR_TYPES.replace("_", "").split(",") if x
    ]
    if not valid_connectors:
        return
    for connector_type in valid_connectors:
        if source.value.lower().replace("_", "") == connector_type:
            return

    raise ValueError(
        "This connector type has been disabled by your system admin. Please contact them to get it enabled if you wish to use it."
    )


def validate_connector_config(
    source: DocumentSource, connector_specific_config: dict[str, Any]
) -> None:
    """Raises ``pydantic.ValidationError`` (a ``ValueError``) if the config does
    not match the source's typed config. Sources without a connector class
    (e.g. ingestion API) are not checked."""
    mapping = CONNECTOR_CLASS_MAP.get(source)
    if mapping is None:
        return
    mapping.config_class.model_validate(connector_specific_config)


def build_connector_kwargs(
    source: DocumentSource, connector_specific_config: dict[str, Any]
) -> dict[str, Any]:
    """Validates a stored config into the ``__init__`` kwargs of the connector.

    Only keys present in the stored config are passed, so constructor defaults
    still apply. A stored config that fails validation is passed through as-is,
    since rows written before typed configs existed may not conform.
    """
    mapping = CONNECTOR_CLASS_MAP.get(source)
    if mapping is None:
        return connector_specific_config
    try:
        config = mapping.config_class.model_validate(connector_specific_config)
    except pydantic.ValidationError as e:
        # TODO(evan-onyx): raise here once no stored config fails validation.
        logger.warning(
            "Stored connector config does not match its typed config; using it as-is: source=%s errors=%s",
            source,
            e,
        )
        return connector_specific_config
    return config.model_dump(exclude_unset=True)


def instantiate_connector(
    db_session: Session,
    source: DocumentSource,
    input_type: InputType | None,
    connector_specific_config: dict[str, Any],
    credential: Credential,
    raw_file_callback: RawFileCallback | None = None,
    # Ends a wait for the shared source-API budget, for example on cancel.
    should_stop: Callable[[], bool] | None = None,
    # Every source-API call of the connector waits after the calls of other
    # workers, for a worker with many threads such as docconversion.
    bulk_source_api_calls: bool = False,
    # The pair that the connector runs for. A Microsoft connector with its
    # own rate budget keys the budget by it.
    cc_pair_id: int | None = None,
) -> BaseConnector:
    connector_class = identify_connector_class(source, input_type)

    connector = (
        EventInboxConnector()
        if input_type == InputType.EVENT
        else connector_class(
            **build_connector_kwargs(source, connector_specific_config)
        )
    )

    if cc_pair_id is not None and isinstance(connector, PermissionRecheckConnector):
        role = fetch_cc_pair_role(db_session, cc_pair_id)
        if role is not None and role != CCPairRole.STANDARD:
            connector.set_personal_index_role(role)

    # The credential in the source's own keys, read only when the limiter
    # needs it.
    load_credential_json: Callable[[], dict[str, Any]]
    source_api_budget_key: str | None = None
    if uses_integration_token(db_session, credential):
        # A personal index user pair: the credential references the user's
        # integration connection and holds no secret, so load_credentials
        # has nothing to load and nothing to write back.
        if not isinstance(connector, IntegrationTokenConnector):
            raise ConnectorValidationError(
                f"Source {source} cannot run on an integration connection."
            )
        token_source = ConnectionTokenSource(get_current_tenant_id(), credential.id)
        connector.set_integration_token_source(token_source)
        source_api_budget_key = connector.source_api_budget_key(token_source)

        def load_credential_json() -> dict[str, Any]:
            return {}

    elif isinstance(connector, CredentialsConnector):
        provider = build_db_credentials_provider(source, credential.id)
        connector.set_credentials_provider(provider)
        load_credential_json = provider.get_credentials
    else:
        if credential.credential_json:
            # Distinct decrypt site from OnyxDBCredentialsProvider (static /
            # non-dynamic connectors load creds directly here), so this is not
            # double-logged. Audit is best-effort and never raises.
            emit_credential_access(
                credential_type="connector",
                provider=str(source),
                row_id=credential.id,
            )
        credential_json = to_source_credential_json(
            source,
            (
                credential.credential_json.get_value(apply_mask=False)
                if credential.credential_json
                else {}
            ),
        )
        new_credentials = connector.load_credentials(credential_json)

        def load_credential_json() -> dict[str, Any]:
            return credential_json

        if new_credentials is not None:
            backend_update_credential_json(
                credential, source, new_credentials, db_session
            )

    connector.set_allow_images(get_image_extraction_and_analysis_enabled())

    if raw_file_callback is not None:
        connector.set_raw_file_callback(raw_file_callback)

    connector.set_run_scoped_cache_factory(RedisRunScopedCache)

    source_api_limiter = build_source_api_limiter(
        source,
        credential.id,
        should_stop,
        bulk_source_api_calls,
        load_credential_json=load_credential_json,
        cc_pair_id=cc_pair_id,
        connector_specific_config=connector_specific_config,
        budget_key=source_api_budget_key,
    )
    if source_api_limiter is not None:
        connector.set_source_api_limiter(source_api_limiter)

    return connector


def instantiate_connector_isolated(
    *,
    source: DocumentSource,
    input_type: InputType | None,
    connector_specific_config: dict[str, Any],
    credential_id: int,
) -> tuple[BaseConnector, dict[str, Any]]:
    """Instantiates the connector on a session owned by the calling thread.

    ``run_with_timeout`` abandons its thread on timeout while the thread keeps
    executing, and instantiation can write: ``load_credentials`` may return
    refreshed tokens, which ``backend_update_credential_json`` persists with a
    commit. Owning the session and the credential instance here keeps an
    abandoned thread from committing through state the caller still uses.
    Returns the connector and the credential material as loaded after
    instantiation, so a refreshed token reaches checks instead of the caller's
    pre-refresh copy.
    """
    with get_session_with_current_tenant() as db_session:
        credential = fetch_credential_by_id(credential_id, db_session)
        if credential is None:
            raise RuntimeError(f"Credential {credential_id} does not exist.")
        # Construction can call the source, so no transaction stays open
        # through it.
        db_session.commit()
        connector = instantiate_connector(
            db_session=db_session,
            source=source,
            input_type=input_type,
            connector_specific_config=connector_specific_config,
            credential=credential,
        )
        credential_json = to_source_credential_json(
            source,
            (
                credential.credential_json.get_value(apply_mask=False)
                if credential.credential_json
                else {}
            ),
        )
        return connector, credential_json


def _credential_binding_class(
    source: DocumentSource,
) -> type[CredentialBinding] | None:
    mapping = CONNECTOR_CLASS_MAP.get(source)
    return mapping.config_class.credential_binding_class() if mapping else None


def parse_credential_binding(
    source: DocumentSource, connector_specific_config: dict[str, Any]
) -> CredentialBinding | None:
    """The config's credential-bound values, or ``None`` if the source has no
    binding model or the stored config does not match it (rows written before
    typed configs existed may not conform)."""
    binding_class = _credential_binding_class(source)
    if binding_class is None:
        return None
    try:
        return binding_class.model_validate(connector_specific_config)
    except pydantic.ValidationError as e:
        logger.warning(
            "Stored connector config does not match its binding model: source=%s errors=%s",
            source,
            e,
        )
        return None


def validate_credential_binding(
    source: DocumentSource,
    connector_specific_config: dict[str, Any],
    credential: Credential,
) -> None:
    """Raises ``ConnectorValidationError`` if the config's credential-bound
    values cannot be used with the credential, or cannot be checked because they
    do not match the source's binding model."""
    # A source without a connector class fails at instantiation with a clearer
    # error.
    binding_class = _credential_binding_class(source)
    # Skip the decrypt when the source has no binding rule.
    if (
        binding_class is None
        or binding_class.validate_credential is CredentialBinding.validate_credential
    ):
        return
    try:
        binding = binding_class.model_validate(connector_specific_config)
    except pydantic.ValidationError as e:
        raise ConnectorValidationError(
            f"The connector's credential-bound settings are invalid: {e}"
        ) from e
    if not credential.credential_json:
        return
    emit_credential_access(
        credential_type="connector", provider=str(source), row_id=credential.id
    )
    binding.validate_credential(
        to_source_credential_json(
            source, credential.credential_json.get_value(apply_mask=False)
        )
    )


def _bound_values(
    binding_class: type[CredentialBinding] | None,
    connector_specific_config: dict[str, Any],
) -> dict[str, Any] | None:
    """The config's credential-bound values as the binding model compares them
    (``CredentialBinding.comparison_values``). None when they do not
    validate."""
    if binding_class is None:
        return {}
    try:
        return binding_class.model_validate(
            connector_specific_config
        ).comparison_values()
    except pydantic.ValidationError:
        return None


def credential_bound_fields_changed(
    source: DocumentSource,
    old_config: dict[str, Any],
    new_config: dict[str, Any],
) -> list[str]:
    """The credential-bound fields whose compared value differs between the
    two configs. A new config that does not validate counts every bound
    field as changed."""
    binding_class = _credential_binding_class(source)
    if binding_class is None:
        return []
    old_values = _bound_values(binding_class, old_config) or {}
    new_values = _bound_values(binding_class, new_config)
    if new_values is None:
        return sorted(
            set(binding_class.model_fields) - binding_class.credential_derived_fields
        )
    return sorted(
        field
        for field in set(old_values) | set(new_values)
        if old_values.get(field) != new_values.get(field)
    )


def credential_use_refusal(
    db_session: Session,
    *,
    user: User,
    credential: Credential,
    source: DocumentSource,
    connector_specific_config: dict[str, Any] | None,
    current_pair: ConnectorCredentialPair | None = None,
) -> OnyxError | None:
    """The rule for every use of a credential with a ``source`` config: a
    pairing, a credential swap, an edit and every check run. Returns the error
    that refuses the use, or None when the use is allowed. Uses go through
    ``assert_user_can_use_credential``; the binding check and the account list
    report the refusal instead.

    The use is allowed when one of these is true:

    - ``current_pair`` uses the credential with the same bound values. The
      caller has authorized the user for that pair, so the use adds nothing.
    - The user owns the credential, or it has no owner and the user holds
      MANAGE_CONNECTORS globally (an admin).
    - The user can see the credential (it is shared with them) and its source
      has no credential-bound fields other than ``credential_derived_fields``,
      so no setting can send it elsewhere.
    - The user can see the credential and the bound values equal those of a
      pair that uses it. The pairs record the values the credential is used
      with; a shared credential of a bound source with no pair is for its
      owner only. A config of None (a config-less run) supplies no bound
      values but still needs such a pair.
    - The user can see the credential and its source has no real secret
      (``CREDENTIAL_PERMISSIONS_TO_IGNORE``).

    ``validate_credential_binding`` is a different check: it compares the
    values with what the credential itself records.

    The refusal is CREDENTIAL_NOT_FOUND when the user cannot see the
    credential and INSUFFICIENT_PERMISSIONS when the bound values match no
    pair.
    """
    binding_class = _credential_binding_class(source)

    def _matches(pair: ConnectorCredentialPair) -> bool:
        if connector_specific_config is None:
            return True
        requested = _bound_values(binding_class, connector_specific_config)
        return requested is not None and requested == _bound_values(
            binding_class, pair.connector.connector_specific_config
        )

    if (
        current_pair is not None
        and current_pair.credential_id == credential.id
        and current_pair.connector.source == source
        and _matches(current_pair)
    ):
        return None

    if (
        fetch_credential_by_id_for_user(
            credential.id, user, db_session, include_own_drafts=True
        )
        is None
    ):
        return OnyxError(
            OnyxErrorCode.CREDENTIAL_NOT_FOUND,
            f"Credential {credential.id} does not exist or is not accessible.",
        )
    if credential.user_id == user.id or (
        credential.user_id is None
        and has_global_permission(user, Permission.MANAGE_CONNECTORS)
    ):
        return None
    if credential.source in CREDENTIAL_PERMISSIONS_TO_IGNORE:
        return None
    bound_fields = (
        sorted(
            set(binding_class.model_fields) - binding_class.credential_derived_fields
        )
        if binding_class
        else []
    )
    if not bound_fields:
        return None
    if any(
        _matches(pair)
        for pair in get_cc_pairs_using_credential(db_session, credential.id, source)
    ):
        return None

    return OnyxError(
        OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
        f"Credential {credential.id} is shared with you. You can use it only "
        "with the settings of a connector that already uses it "
        f"({', '.join(bound_fields)}).",
    )


def assert_user_can_use_credential(
    db_session: Session,
    *,
    user: User,
    credential: Credential,
    source: DocumentSource,
    connector_specific_config: dict[str, Any] | None,
    current_pair: ConnectorCredentialPair | None = None,
) -> None:
    """Raises the refusal of ``credential_use_refusal``. Call it before
    anything builds a connector with the credential."""
    refusal = credential_use_refusal(
        db_session,
        user=user,
        credential=credential,
        source=source,
        connector_specific_config=connector_specific_config,
        current_pair=current_pair,
    )
    if refusal is not None:
        raise refusal


class CredentialBindingFieldErrorKind(str, Enum):
    MISSING = "missing"
    INVALID = "invalid"


class CredentialBindingFieldError(BaseModel):
    kind: CredentialBindingFieldErrorKind
    # English text from the binding model's validation. Clients show their
    # own message for ``kind`` and may add this as detail.
    detail: str


_MISSING_FIELD_DETAIL = "This field is required."


def credential_binding_field_errors(
    source: DocumentSource, connector_specific_config: dict[str, Any]
) -> dict[str, CredentialBindingFieldError]:
    """Field name to error for the config's credential-bound fields. A required
    bound field that is absent or blank is ``MISSING``. Empty when the source
    has no binding model. Details never echo the input value."""
    binding_class = _credential_binding_class(source)
    if binding_class is None:
        return {}
    errors: dict[str, CredentialBindingFieldError] = {}
    for name, field in binding_class.model_fields.items():
        value = connector_specific_config.get(name)
        if field.is_required() and (
            value is None or (isinstance(value, str) and not value.strip())
        ):
            errors[name] = CredentialBindingFieldError(
                kind=CredentialBindingFieldErrorKind.MISSING,
                detail=_MISSING_FIELD_DETAIL,
            )
    try:
        binding_class.model_validate(
            {
                name: value
                for name, value in connector_specific_config.items()
                if name in binding_class.model_fields and name not in errors
            }
        )
    except pydantic.ValidationError as e:
        for detail in e.errors():
            loc = detail["loc"]
            name = str(loc[0]) if loc else ""
            if name in binding_class.model_fields and name not in errors:
                errors[name] = CredentialBindingFieldError(
                    kind=CredentialBindingFieldErrorKind.INVALID,
                    detail=str(detail["msg"]),
                )
    return errors


def validate_connector_credential_bindings(
    connector_id: int,
    source: DocumentSource,
    connector_specific_config: dict[str, Any],
    db_session: Session,
    *,
    user: User,
) -> None:
    """Checks a config edit against every credential the connector is already
    paired with. Pairing checks the same in ``validate_ccpair_for_user``.

    Raises:
        OnyxError: ``assert_user_can_use_credential`` refuses the user.
        ConnectorValidationError: The config cannot be used with a credential.
    """
    connector = fetch_connector_by_id(connector_id, db_session)
    if connector is None:
        return
    for cc_pair in connector.credentials:
        assert_user_can_use_credential(
            db_session,
            user=user,
            credential=cc_pair.credential,
            source=source,
            connector_specific_config=connector_specific_config,
            current_pair=cc_pair,
        )
        validate_credential_binding(
            source, connector_specific_config, cc_pair.credential
        )


# Pairing validation does not apply to these sources.
_SOURCES_WITHOUT_PAIRING_VALIDATION = frozenset({DocumentSource.INGESTION_API})
# Pairing and edit validations run the named checks; indexing and perm-sync
# attempts keep the legacy validation.
_NAMED_CHECK_TRIGGERS = frozenset(
    {
        CapabilityCheckTrigger.CC_PAIR_VALIDATION,
        CapabilityCheckTrigger.CONNECTOR_CONFIG_UPDATE,
    }
)


def _build_and_validate_connector(
    db_session: Session,
    *,
    source: DocumentSource,
    input_type: InputType | None,
    connector_specific_config: dict[str, Any],
    credential: Credential,
    access_type: AccessType,
    run_legacy_validation: bool,
    time_limit_seconds: float,
) -> None:
    """Checks the credential binding and builds the connector. Construction
    validates parts of the config (for example the Microsoft hosts), so it
    gates the named checks too. With ``run_legacy_validation``, also runs the
    connector's settings validation, and its perm-sync validation for a
    perm-synced access type.

    Commits ``db_session`` first: construction and validation call the
    source, and an open transaction would hold its connection and snapshot for
    as long as the source takes. They run on their own thread and session for
    at most ``time_limit_seconds``. Then reloads ``credential`` and commits.

    Raises:
        TimedOutValidationError: The time limit passed. The thread is
            abandoned and runs on until the source answers.
    """
    validate_credential_binding(source, connector_specific_config, credential)
    db_session.commit()

    def build_and_validate() -> None:
        runnable_connector, _ = instantiate_connector_isolated(
            source=source,
            input_type=input_type,
            connector_specific_config=connector_specific_config,
            credential_id=credential.id,
        )
        if not run_legacy_validation:
            return
        runnable_connector.validate_connector_settings()
        if access_type.is_perm_synced():
            runnable_connector.validate_perm_sync()

    try:
        run_with_timeout(time_limit_seconds, build_and_validate)
    except TimeoutError as e:
        raise TimedOutValidationError(
            f"The source did not finish validation within {time_limit_seconds} seconds."
        ) from e
    finally:
        # Construction can store a refreshed token, also when validation then
        # fails, and callers keep using this credential (for example the
        # perm-sync crawl).
        db_session.refresh(credential)
        db_session.commit()


def validate_proposed_pairing(
    db_session: Session,
    *,
    connector_id: int | None,
    cc_pair_id: int | None,
    source: DocumentSource,
    input_type: InputType | None,
    connector_specific_config: dict[str, Any],
    credential: Credential,
    access_type: AccessType,
    user_id: UUID,
) -> ProposedPairingValidation:
    """Validates a proposed pairing as creation does, from the given values
    instead of the stored connector.

    ``cc_pair_id`` is the pair an edit proposes this state for, so fresh
    results of its dry runs are reused; None for a new pairing.

    Writes no capability report, starts no background run, and records no
    validation outcome. Like any construction, ``instantiate_connector`` can
    still store a credential that the connector refreshed. Commits
    ``db_session`` before it calls the source (see
    ``_build_and_validate_connector``).
    """
    if INTEGRATION_TESTS_MODE or source in _SOURCES_WITHOUT_PAIRING_VALIDATION:
        return ProposedPairingValidation()

    # Inline imports: see validate_ccpair_for_user.
    from onyx.connectors.capability_checks.creation import (
        run_named_checks_within_budget,
    )
    from onyx.connectors.capability_checks.registry import (
        has_named_capability_checks,
    )

    use_named_checks = has_named_capability_checks(source)
    try:
        _build_and_validate_connector(
            db_session,
            source=source,
            input_type=input_type,
            connector_specific_config=connector_specific_config,
            credential=credential,
            access_type=access_type,
            run_legacy_validation=not use_named_checks,
            time_limit_seconds=REQUEST_TIMEOUT_SECONDS,
        )
    except ValidationError as e:
        return ProposedPairingValidation(validation_error=str(e))
    except Exception as e:
        logger.exception(
            "Unexpected error while validating a proposed %s pairing", source
        )
        return ProposedPairingValidation(validation_error=str(e))

    if not use_named_checks:
        return ProposedPairingValidation()
    run = run_named_checks_within_budget(
        connector_id=connector_id,
        cc_pair_id=cc_pair_id,
        source=source,
        input_type=input_type,
        connector_specific_config=connector_specific_config,
        credential=credential,
        access_type=access_type,
        user_id=user_id,
    )
    return ProposedPairingValidation(
        check_results=run.finished_results,
        unfinished_check_ids=run.unfinished_check_ids,
        unfinished_checks=run.unfinished_checks,
    )


def validate_ccpair_for_user(
    connector_id: int,
    credential_id: int,
    access_type: AccessType,
    db_session: Session,
    enforce_creation: bool = True,
    trigger: CapabilityCheckTrigger = CapabilityCheckTrigger.CC_PAIR_VALIDATION,
    *,
    user: User | None,
    time_limit_seconds: float | None = None,
) -> bool:
    """Validates pairing the connector with the credential. ``user`` is who
    asks for the pairing, held to ``assert_user_can_use_credential`` before
    anything builds the connector; None only for system work on an existing
    pair (for example a perm-sync attempt). ``time_limit_seconds`` bounds the
    calls to the source; None means the request time limit, and work that no
    request waits on passes a longer one.
    Commits ``db_session`` before it calls the source (see
    ``_build_and_validate_connector``)."""
    connector = fetch_connector_by_id(connector_id, db_session)
    credential = fetch_credential_by_id(
        credential_id,
        db_session,
    )

    if not connector:
        raise ValueError("Connector not found")
    if not credential:
        raise ValueError("Credential not found")

    if user is not None:
        assert_user_can_use_credential(
            db_session,
            user=user,
            credential=credential,
            source=connector.source,
            connector_specific_config=connector.connector_specific_config,
        )

    if (
        INTEGRATION_TESTS_MODE
        or connector.source in _SOURCES_WITHOUT_PAIRING_VALIDATION
    ):
        return True

    return validate_and_record_pairing(
        db_session,
        connector_id=connector_id,
        cc_pair_id=None,
        source=connector.source,
        input_type=connector.input_type,
        connector_specific_config=connector.connector_specific_config,
        credential=credential,
        access_type=access_type,
        enforce_creation=enforce_creation,
        trigger=trigger,
        user_id=user.id if user is not None else None,
        time_limit_seconds=time_limit_seconds,
    )


def validate_and_record_pairing(
    db_session: Session,
    *,
    connector_id: int,
    cc_pair_id: int | None,
    source: DocumentSource,
    input_type: InputType | None,
    connector_specific_config: dict[str, Any],
    credential: Credential,
    access_type: AccessType,
    enforce_creation: bool,
    trigger: CapabilityCheckTrigger,
    user_id: UUID | None,
    time_limit_seconds: float | None = None,
) -> bool:
    """Validates a pairing from the given values and records the outcome as
    the pairing's capability report under ``trigger``. ``cc_pair_id`` is the
    edited pair whose fresh dry-run results are reused; None for a new
    pairing. ``user_id`` is who asks for it, whose check skips are reused. An edit passes its proposed values before it writes them.
    ``time_limit_seconds`` bounds the calls to the source; None means the
    request time limit.
    Commits ``db_session`` before it calls the source (see
    ``_build_and_validate_connector``).

    Raises:
        ValidationError: The binding, the construction or a required check
            failed and ``enforce_creation`` is True. An unexpected error is
            raised as ``ConnectorValidationError``.
    """
    if INTEGRATION_TESTS_MODE or source in _SOURCES_WITHOUT_PAIRING_VALIDATION:
        return True
    credential_id = credential.id

    def _record_outcome(error: Exception | None, perm_sync_validated: bool) -> None:
        # Best-effort scribe for the outcome below; never raises and never
        # touches this function's session or semantics.
        record_blocking_validation_outcome(
            credential_id=credential_id,
            connector_id=connector_id,
            source=source,
            trigger=trigger,
            error=error,
            perm_sync_validated=perm_sync_validated,
            connector_specific_config=connector_specific_config,
        )

    # Inline imports: the creation module imports the runner, which imports
    # this module, and the registry eagerly imports every migrated connector's
    # check module.
    from onyx.connectors.capability_checks.creation import (
        validate_pairing_with_named_checks,
    )
    from onyx.connectors.capability_checks.registry import (
        has_named_capability_checks,
    )

    use_named_checks = trigger in _NAMED_CHECK_TRIGGERS and has_named_capability_checks(
        source
    )
    try:
        _build_and_validate_connector(
            db_session,
            source=source,
            input_type=input_type,
            connector_specific_config=connector_specific_config,
            credential=credential,
            access_type=access_type,
            run_legacy_validation=not use_named_checks,
            time_limit_seconds=(
                REQUEST_TIMEOUT_SECONDS
                if time_limit_seconds is None
                else time_limit_seconds
            ),
        )
    except ValidationError as e:
        _record_outcome(e, perm_sync_validated=False)
        raise
    except Exception as e:
        # Record ``e`` itself: wrapping first would misreport an unexpected
        # error as FAILED and erase the real ``error_type``.
        _record_outcome(e, perm_sync_validated=False)
        if enforce_creation:
            raise ConnectorValidationError(str(e))
        return False

    if use_named_checks:
        return validate_pairing_with_named_checks(
            connector_id=connector_id,
            cc_pair_id=cc_pair_id,
            trigger=trigger,
            source=source,
            input_type=input_type,
            connector_specific_config=connector_specific_config,
            credential=credential,
            access_type=access_type,
            enforce_creation=enforce_creation,
            user_id=user_id,
        )

    _record_outcome(None, perm_sync_validated=access_type.is_perm_synced())
    return True
