import re
import traceback
from abc import ABC, abstractmethod
from collections.abc import Iterable, Sequence
from datetime import datetime
from enum import Enum
from functools import cached_property
from typing import Annotated, Any, Generic, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
)

from onyx.configs.constants import DocumentSource
from onyx.connectors.capabilities import CredentialCapability
from onyx.connectors.capability_checks.form_state import (
    ConfigT,
    FormState,
    validate_form_state,
)
from onyx.connectors.capability_checks.generic_row import (
    http_response_in_chain,
    ssrf_refusal_in_chain,
)
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    CredentialInvalidError,
    InconclusiveValidationError,
    InsufficientPermissionsError,
    RateLimitedValidationError,
    SourceApiError,
    TimedOutValidationError,
    UnreachableValidationError,
)
from onyx.connectors.interfaces import BaseConnector
from onyx.connectors.models import CheckRowText, InputType
from onyx.connectors.registry import CONNECTOR_CLASS_MAP
from onyx.connectors.source_operations import SourceOperations
from onyx.db.enums import AccessType, CapabilityCheckTrigger
from onyx.utils.logger import setup_logger
from onyx.utils.redaction import scrub_sensitive_values
from onyx.utils.text_processing import shorten

logger = setup_logger()


# Findings: structured information a capability check discovers about what a
# credential and config reach, beside its pass/fail outcome. A finding names what
# it describes with a closed ``key``; the frontend turns the key into a localized
# label, so findings carry no display text. ``field_name`` names the config field
# a finding informs, for a form that offers the finding's options in that field.
# Findings stay conservative: names and ids of containers (drives, spaces,
# channels, mailboxes) and counts. Never document content, and never lists of
# users: users are a count. A container name can still name a person, for
# example a personal Confluence space.

# TODO(evan-onyx): a search endpoint for sources whose listings exceed this.
MAX_FINDING_OPTIONS: int = 1000
# Longest option value, label or detail. Bounds the stored report and every
# draft snapshot write.
MAX_FINDING_TEXT_LENGTH: int = 500


class CheckFindingKey(str, Enum):
    SHARED_DRIVES = "shared_drives"
    VISIBLE_ORGANIZATION_USERS = "visible_organization_users"
    VISIBLE_SPACES = "visible_spaces"
    VISIBLE_PAGES = "visible_pages"
    READABLE_CHANNELS = "readable_channels"
    READABLE_MAILBOXES = "readable_mailboxes"
    READABLE_DRIVES = "readable_drives"


class CheckFindingType(str, Enum):
    COUNT = "count"
    OPTIONS = "options"


class CountFinding(BaseModel):
    type: Literal[CheckFindingType.COUNT] = CheckFindingType.COUNT
    key: CheckFindingKey
    field_name: str | None = None
    count: int = Field(ge=0)
    # The listing stopped at a cap, so the real count is at least ``count``.
    at_least: bool = False


class FindingOption(BaseModel):
    # What a form puts in the config field: an id or a URL.
    value: str = Field(max_length=MAX_FINDING_TEXT_LENGTH)
    # What the admin reads.
    label: str = Field(max_length=MAX_FINDING_TEXT_LENGTH)
    # An optional second line.
    detail: str | None = Field(default=None, max_length=MAX_FINDING_TEXT_LENGTH)


class OptionsFinding(BaseModel):
    type: Literal[CheckFindingType.OPTIONS] = CheckFindingType.OPTIONS
    key: CheckFindingKey
    field_name: str | None = None
    options: list[FindingOption] = Field(max_length=MAX_FINDING_OPTIONS)
    # The listing stopped at MAX_FINDING_OPTIONS.
    truncated: bool = False


CheckFinding = Annotated[CountFinding | OptionsFinding, Field(discriminator="type")]

_CHECK_FINDING_ADAPTER: TypeAdapter[CheckFinding] = TypeAdapter(CheckFinding)


def parse_known_findings(raw: Any) -> list[CheckFinding]:
    """Keeps the findings this version understands. A stored finding with a
    newer type or key is dropped, not an error, so a report written by a newer
    version still reads."""
    if not isinstance(raw, list):
        return []
    known: list[CheckFinding] = []
    for item in raw:
        try:
            known.append(_CHECK_FINDING_ADAPTER.validate_python(item))
        except ValidationError:
            logger.debug("Dropping an unknown capability check finding")
    return known


# Advisories: free text a check adds to its result, at any status. An advisory
# says what the check could not verify or what the admin should know, for
# example "the channel is empty, so thread reads were not verified".
# Advisories are not findings: the findings setting does not hide them, so they
# must not list what the credential reaches.
MAX_ADVISORY_LENGTH: int = 1000
MAX_CHECK_ADVISORIES: int = 20


class CheckAdvisory(BaseModel):
    message: str

    @field_validator("message")
    @classmethod
    def _bounded(cls, message: str) -> str:
        return shorten(message, MAX_ADVISORY_LENGTH)


class CheckOutput(BaseModel):
    """What a passing check returns: its row's short line (what it found),
    findings, and advisories about what it could not verify.

    ``partial`` marks a check that confirmed only part of its scope, such as a
    Find that found some selected items: it is INCOMPLETE, with
    ``description`` saying what is missing, and the checks after it run on
    what it found."""

    summary: str | None = None
    description: str | None = None
    partial: bool = False
    findings: list[CheckFinding] = []
    advisories: list[CheckAdvisory] = Field(default=[], max_length=MAX_CHECK_ADVISORIES)


class CheckNotApplicableError(Exception):
    """Raised by a check that learns at run time that it does not apply, for
    example a Grid-only check on a workspace that is not on Enterprise Grid.
    The result is SKIPPED and not applicable, like a check that the config
    excludes."""


class CapabilityCheckStatus(str, Enum):
    PASSED = "passed"
    # A ``ConnectorValidationError``-family failure: real and actionable.
    FAILED = "failed"
    # The check started but did not finish, or it could not decide: a timeout,
    # a rate limit, an unexpected response (``UnexpectedValidationError`` or
    # any unrecognized exception). Never proof that the credential is broken.
    INCOMPLETE = "incomplete"
    # Legacy: INCOMPLETE before it had its own value. Stored reports and run
    # history still hold it; no check result is written with it.
    INDETERMINATE = "indeterminate"
    # The check needs state (connector instance or config) that was not
    # supplied.
    SKIPPED = "skipped"
    # A required check the admin skipped on a form: it did not run, and it
    # holds Create. Only draft runs and pair dry runs hold it.
    STOPPED = "stopped"


INCOMPLETE_STATUSES: frozenset[CapabilityCheckStatus] = frozenset(
    {CapabilityCheckStatus.INCOMPLETE, CapabilityCheckStatus.INDETERMINATE}
)
# Statuses of a check that did not run. Neither is a pass.
NOT_RUN_STATUSES: frozenset[CapabilityCheckStatus] = frozenset(
    {CapabilityCheckStatus.SKIPPED, CapabilityCheckStatus.STOPPED}
)


class CheckErrorKind(str, Enum):
    """Why a check FAILED or is INCOMPLETE, for the form to show the right
    detail without reading the message."""

    # The source rejected the credential.
    REJECTED = "rejected"
    # The credential signs in, but lacks a permission or scope.
    PERMISSION = "permission"
    # Any other actionable failure: a setting or the source rules it out.
    INVALID = "invalid"
    RATE_LIMITED = "rate_limited"
    TIMEOUT = "timeout"
    UNREACHABLE = "unreachable"
    # The probe ran, but its sample cannot decide.
    INCONCLUSIVE = "inconclusive"
    # An error the check does not know.
    UNEXPECTED = "unexpected"


# Kinds that say nothing lasting about the credential: running the check again
# can give a different result.
TRANSIENT_ERROR_KINDS: frozenset[CheckErrorKind] = frozenset(
    {
        CheckErrorKind.RATE_LIMITED,
        CheckErrorKind.TIMEOUT,
        CheckErrorKind.UNREACHABLE,
        CheckErrorKind.UNEXPECTED,
    }
)


# Kinds whose cause the check does not know: their result keeps a stack trace.
_UNKNOWN_CAUSE_ERROR_KINDS: frozenset[CheckErrorKind] = frozenset(
    {CheckErrorKind.TIMEOUT, CheckErrorKind.UNREACHABLE, CheckErrorKind.UNEXPECTED}
)
# Bounds what a result stores of the source's response and of a stack trace:
# results live in stored reports and in every draft snapshot write.
MAX_RESPONSE_EXCERPT_CHARS: int = 500
MAX_STACK_TRACE_CHARS: int = 4000
# How much of a response body is redacted before the excerpt is cut from it.
# Redaction can shorten the text, so this bound can reach the excerpt.
_MAX_REDACTED_BODY_CHARS: int = 64 * 1024
# A URL anywhere in a text, with any scheme. Each match is rebuilt by
# ``_safe_location``, the parser the request line uses too.
_URL_PATTERN = re.compile(r"\b[a-z][a-z0-9+.\-]*://[^\s'\"<>]+", re.IGNORECASE)
_UNPARSABLE_URL = "[URL]"


class CheckErrorDetail(BaseModel):
    """What support needs about a check that did not pass, beyond its
    message. The form shows it as Error Details."""

    # The source's HTTP status, request and response, when the error carries
    # an HTTP response. The request has no query string, which can hold
    # secrets.
    status_code: int | None = None
    request: str | None = None
    response_excerpt: str | None = None
    # Only when the cause is unknown: a timeout, an unreachable source or an
    # unexpected error.
    stack_trace: str | None = None


def _safe_location(url: str) -> str:
    """A URL's host, port and path only: its user info, parameters, query
    string and fragment can hold secrets. A URL that does not parse is
    replaced whole."""
    try:
        parsed = urlsplit(url)
        port = parsed.port
        host = parsed.hostname or ""
    except ValueError:
        return _UNPARSABLE_URL
    # Any segment can carry `;params`, such as a session id.
    path = "/".join(segment.split(";", 1)[0] for segment in parsed.path.split("/"))
    return f"{host}{f':{port}' if port else ''}{path}"


def _request_line(method: str | None, url: str | None) -> str | None:
    if url is None:
        return None
    location = _safe_location(url)
    return f"{method} {location}" if method else location


def credential_strings(credential_json: Any) -> list[str]:
    """Every string in a credential's values, nested ones included, to redact
    from what a check stores."""
    if isinstance(credential_json, str):
        return [credential_json]
    if isinstance(credential_json, dict):
        return [
            text
            for value in credential_json.values()
            for text in credential_strings(value)
        ]
    if isinstance(credential_json, list):
        return [text for value in credential_json for text in credential_strings(value)]
    return []


def _scrubbed(text: str, secrets: Iterable[str]) -> str:
    without_urls = _URL_PATTERN.sub(lambda match: _safe_location(match[0]), text)
    return scrub_sensitive_values(without_urls, secrets)


def _cut_for_redaction(text: str, secrets: list[str]) -> str:
    """``text`` cut to the redaction bound, and before any secret that the
    bound would split: a partial secret does not match redaction."""
    cut = _MAX_REDACTED_BODY_CHARS
    if len(text) <= cut:
        return text
    for secret in secrets:
        if not secret:
            continue
        start = text.find(
            secret,
            max(_MAX_REDACTED_BODY_CHARS - len(secret) + 1, 0),
            _MAX_REDACTED_BODY_CHARS + len(secret) - 1,
        )
        if start != -1:
            cut = min(cut, start)
    return text[:cut]


def _http_detail(error: BaseException) -> CheckErrorDetail | None:
    """The HTTP response of the first error in the chain that has one, with
    the whole body: ``check_error_detail`` redacts it, then cuts it."""
    response = http_response_in_chain(error)
    if response is None:
        return None
    if isinstance(response, SourceApiError):
        return CheckErrorDetail(
            status_code=response.status_code,
            request=_request_line(response.method, response.url),
            response_excerpt=response.body or None,
        )
    return CheckErrorDetail(
        status_code=response.status_code,
        request=_request_line(
            response.request.method if response.request else None, response.url
        ),
        response_excerpt=response.text or None,
    )


def check_error_detail(
    error: Exception,
    error_kind: CheckErrorKind,
    secrets: Iterable[str],
    keep_trace: bool = False,
) -> CheckErrorDetail | None:
    """The detail of a check's exception: the HTTP response it carries, and a
    stack trace when the cause is unknown or ``keep_trace`` is set. None when
    it has neither. URL query
    strings and every value of ``secrets`` (the run's credential values) are
    removed from the response and the trace before either is cut to size,
    so a cut cannot leave part of a secret."""
    secrets = list(secrets)
    detail = _http_detail(error) or CheckErrorDetail()
    if detail.response_excerpt is not None:
        detail.response_excerpt = _scrubbed(
            _cut_for_redaction(detail.response_excerpt, secrets), secrets
        )[:MAX_RESPONSE_EXCERPT_CHARS]
    if keep_trace or error_kind in _UNKNOWN_CAUSE_ERROR_KINDS:
        trace = _scrubbed("".join(traceback.format_exception(error)), secrets)
        detail.stack_trace = trace[-MAX_STACK_TRACE_CHARS:]
    return detail if detail != CheckErrorDetail() else None


# In a hang-guard text's description, gives the guard's time limit, e.g.
# "10 minutes".
TIME_LIMIT_PLACEHOLDER = "{time_limit}"


def sign_in_timeout_text(source_name: str) -> CheckRowText:
    """The row text of a sign-in that the source did not answer in time."""
    return CheckRowText(
        summary="Sign-in timed out",
        description=(
            f"{source_name} did not answer the sign-in in time.\nRe-run, or "
            f"check that {source_name} is reachable from Onyx."
        ),
    )


class MicrosoftSignIn(BaseModel):
    """What a passing Microsoft sign-in check shows: its line, and caveats."""

    summary: str
    description: str | None = None
    caveats: list[str] = []


class CheckNotRunReason(str, Enum):
    """Why a SKIPPED or STOPPED check did not run: a gate of the run, or the
    admin."""

    # A check it depends on FAILED.
    DEPENDENCY_FAILED = "dependency_failed"
    # A check it depends on is INCOMPLETE.
    DEPENDENCY_INCOMPLETE = "dependency_incomplete"
    # A check it depends on was SKIPPED for a reason of its own, such as a
    # setting it needs.
    DEPENDENCY_SKIPPED = "dependency_skipped"
    # The source rate limited an earlier check, so the run stopped.
    RATE_LIMITED = "rate_limited"
    # The check found nothing in scope to test (``NothingToCheckError``).
    NOTHING_IN_SCOPE = "nothing_in_scope"
    # The admin skipped the check on a form: an optional check is SKIPPED, a
    # required one STOPPED.
    SKIPPED_BY_USER = "skipped_by_user"
    STOPPED_BY_USER = "stopped_by_user"


USER_NOT_RUN_REASONS: frozenset[CheckNotRunReason] = frozenset(
    {CheckNotRunReason.SKIPPED_BY_USER, CheckNotRunReason.STOPPED_BY_USER}
)


# Kinds that leave the check INCOMPLETE: they prove nothing about the
# credential.
_INCOMPLETE_ERROR_KINDS: frozenset[CheckErrorKind] = TRANSIENT_ERROR_KINDS | {
    CheckErrorKind.INCONCLUSIVE
}
_UNREACHABLE_ERROR_KINDS: frozenset[CheckErrorKind] = frozenset(
    {CheckErrorKind.TIMEOUT, CheckErrorKind.UNREACHABLE}
)


def check_error_kind(error: Exception) -> CheckErrorKind:
    """The kind of a check's exception, per the check exception contract."""
    # The security settings refuse the configured address.
    if ssrf_refusal_in_chain(error):
        return CheckErrorKind.INVALID
    if isinstance(error, (CredentialExpiredError, CredentialInvalidError)):
        return CheckErrorKind.REJECTED
    if isinstance(error, InsufficientPermissionsError):
        return CheckErrorKind.PERMISSION
    if isinstance(error, ConnectorValidationError):
        return CheckErrorKind.INVALID
    if isinstance(error, RateLimitedValidationError):
        return CheckErrorKind.RATE_LIMITED
    if isinstance(error, InconclusiveValidationError):
        return CheckErrorKind.INCONCLUSIVE
    if isinstance(error, (TimeoutError, TimedOutValidationError)):
        return CheckErrorKind.TIMEOUT
    if isinstance(error, UnreachableValidationError):
        return CheckErrorKind.UNREACHABLE
    return CheckErrorKind.UNEXPECTED


class CapabilityVerdict(str, Enum):
    PASSED = "passed"
    # Only non-required checks failed: the capability works with caveats.
    PASSED_WITH_WARNINGS = "passed_with_warnings"
    FAILED = "failed"
    INDETERMINATE = "indeterminate"
    SKIPPED = "skipped"
    # The source does not have this capability (e.g. no group sync for Slack).
    NOT_APPLICABLE = "not_applicable"


class CapabilityCheckContext(BaseModel):
    """Inputs available to a capability check at run time.

    ``connector`` and ``connector_specific_config`` are None for config-less
    credential-time runs; the runner skips checks that declare a requirement on
    them. ``instantiation_error`` is set when connector construction failed for
    a supplied config; the runner surfaces it on instance-requiring checks
    instead of skipping them.

    ``source_operations`` is the gateway migrated checks compose; it is None for
    sources without one. ``connector`` serves the fallback path only: migrated
    checks need no connector instance.
    """

    # ``BaseConnector`` and ``SourceOperations`` are not pydantic types;
    # validate by isinstance.
    model_config = ConfigDict(arbitrary_types_allowed=True)

    source: DocumentSource
    credential_json: dict[str, Any]
    connector: BaseConnector | None = None
    connector_specific_config: dict[str, Any] | None = None
    # The access type the connector is (or will be) created with. None when the
    # caller does not know it; checks limited to some access types then run.
    access_type: AccessType | None = None
    instantiation_error: Exception | None = None
    source_operations: SourceOperations | None = None

    @cached_property
    def form_state(self) -> FormState[Any] | None:
        """``connector_specific_config`` validated field by field against the
        source's config model. None when there is no config, or the source has
        no connector class."""
        if self.connector_specific_config is None:
            return None
        mapping = CONNECTOR_CLASS_MAP.get(self.source)
        if mapping is None:
            return None
        return validate_form_state(mapping.config_class, self.connector_specific_config)


class CheckStep(BaseModel):
    """Makes a check the second step of another check's row: a two-step row.
    The parent probes one item; the step lists or counts all of them, and its
    result fills the parent's row (``two_step.two_step_row``)."""

    # The check_id of the parent. The step runs after it, on its row.
    step_of: str
    # The row's line while the step runs after the parent passed.
    running_summary: str
    # The caveat on the parent's line when the step does not finish.
    unfinished_caveat: str


_PERM_SYNC_CAPABILITIES = frozenset(
    {
        CredentialCapability.DOC_PERMISSION_SYNC,
        CredentialCapability.EXTERNAL_GROUP_SYNC,
    }
)
_PERM_SYNCED_ACCESS_TYPES = frozenset(AccessType.perm_synced_types())


class CapabilityCheck(ABC, Generic[ConfigT]):
    """
    A named probe of one permission/capability assumption a connector makes.

    Concrete checks pass their metadata to ``__init__`` and implement ``run``,
    which raises a ``ValidationError``-family exception on failure and returns
    nothing or a ``CheckOutput`` on success; the runner maps exceptions to
    statuses.

    A check that reads the connector config sets ``config_class`` to the source's
    ``ConnectorConfig`` and reads it through ``config``. It declares:

    - ``requires_fields``: config fields that must hold a value for the check
      to mean anything. Name only fields with no usable empty state: a field
      whose absence means "all" (e.g. no channel filter) is read with its
      default instead.
    - ``access_types``: the access types the check applies to. Omitted or
      None, a check applies to all of them, except a permission-sync check,
      which applies to the permission-synced ones. Pass ``frozenset(AccessType)``
      to make a permission-sync check apply to all of them.
    - ``applies``: a predicate on the form state, for anything the two
      declarations above cannot express.
    - ``config_fields``: the config fields its result depends on, including
      reads through helpers. A form run then reuses its cached result while
      other fields change. Omitted or None, every field counts.

    ``validates_binding`` marks a check whose pass unlocks the rest of the
    create form: every source's sign-in check, and a check that proves the
    credential works with the credential-bound fields (e.g. it lists the
    site's spaces). Such a check may require only bound fields.

    ``reports_field`` names the one config field the check judges (e.g.
    Confluence's CQL query check judges ``cql_query``). The form shows the
    check's failure as that field's error.
    """

    # The source's config model. None for checks that never read the config.
    config_class: type[ConfigT] | None = None

    def __init__(
        self,
        *,
        capability: CredentialCapability,
        check_id: str,
        display_name: str,
        required: bool = True,
        requires_connector_instance: bool = True,
        requires_connector_config: bool = False,
        requires_fields: frozenset[str] = frozenset(),
        config_fields: frozenset[str] | None = None,
        access_types: frozenset[AccessType] | None = None,
        timeout_seconds: float | None = None,
        is_fallback: bool = False,
        remediation: str | None = None,
        docs_link: str | None = None,
        validates_binding: bool = False,
        discovery: bool = False,
        fails_when_unreachable: bool = False,
        depends_on: tuple[str, ...] = (),
        depends_on_any: tuple[str, ...] = (),
        row_id: str | None = None,
        step: CheckStep | None = None,
        timeout_text: CheckRowText | None = None,
        reports_field: str | None = None,
    ) -> None:
        self.capability = capability
        self.check_id = check_id
        self.display_name = display_name
        # Required checks gate the capability verdict; non-required checks only
        # downgrade PASSED to PASSED_WITH_WARNINGS (partial capability). A
        # discovery check is never required.
        self.required = required and not discovery
        # Retrieves findings (``findings.py``) that take much longer to gather
        # than validation. It never counts toward the verdict, runs after the
        # validation checks of its run, and does not run at pairing creation.
        self.discovery = discovery
        self.requires_connector_instance = requires_connector_instance
        # Needs a config to read, even if every field it reads is optional.
        # Implied by a non-empty ``requires_fields``.
        self.requires_connector_config = requires_connector_config or bool(
            requires_fields
        )
        self.requires_fields = requires_fields
        if config_fields is not None and not requires_fields <= config_fields:
            raise ValueError(
                f"{check_id} requires fields its config_fields leave out: "
                f"{sorted(requires_fields - config_fields)}."
            )
        self.config_fields = config_fields
        self.access_types = (
            access_types
            if access_types is not None
            else _PERM_SYNCED_ACCESS_TYPES
            if capability in _PERM_SYNC_CAPABILITIES
            else None
        )
        # Per-check hang guard in seconds; None falls back to the
        # ``CAPABILITY_CHECK_TIMEOUT_SECONDS`` default. Timing out maps to
        # INCOMPLETE, except as ``fails_when_unreachable`` says.
        self.timeout_seconds = timeout_seconds
        # True for synthesized wrappers around the legacy validation blobs
        # (``validate_connector_settings`` / ``validate_perm_sync``) rather than
        # named per-permission probes.
        self.is_fallback = is_fallback
        self.remediation = remediation
        self.docs_link = docs_link
        self.validates_binding = validates_binding
        self.reports_field = reports_field
        # A sign-in check: on a form run, a timeout or an unreachable source
        # FAILS it, because Onyx cannot use the account. Other runs keep it
        # INCOMPLETE, so a slow source never holds indexing.
        self.fails_when_unreachable = fails_when_unreachable
        # The check_ids this check runs after. A dependency that FAILED, is
        # INCOMPLETE or did not run stops the check. One that does not apply is
        # left out, so a check can list alternatives (e.g. both token types'
        # sign-in checks).
        self.depends_on = depends_on
        # Alternatives: the check runs after all of them and needs only one
        # to pass (or be partial). It stops only when every member that ran
        # failed, is INCOMPLETE or was stopped. A member that does not apply,
        # or that lacked its own config or instance, is left out.
        self.depends_on_any = depends_on_any
        # The row the check shows on. Checks that share one are one row: the
        # variants of a probe (token types, deployments) and a probe's
        # discovery step. Defaults to the parent's check_id for a step, else
        # to the check_id.
        self.row_id = row_id or (step.step_of if step is not None else check_id)
        # Set on the second step of a two-step row.
        self.step = step
        # The row text when the hang guard stops the check. None gives the
        # runner's default.
        self.timeout_text = timeout_text

    def outcome_status(
        self, error_kind: CheckErrorKind, form_run: bool
    ) -> CapabilityCheckStatus:
        """The status of a check that raised an error of ``error_kind``."""
        if error_kind not in _INCOMPLETE_ERROR_KINDS or (
            form_run
            and self.fails_when_unreachable
            and error_kind in _UNREACHABLE_ERROR_KINDS
        ):
            return CapabilityCheckStatus.FAILED
        return CapabilityCheckStatus.INCOMPLETE

    @abstractmethod
    def run(self, context: CapabilityCheckContext) -> CheckOutput | None:
        """Probes the capability; raises on failure, returns on success. A
        passing check may return a ``CheckOutput``: findings (what the
        credential and config reach) and advisories (what it could not
        verify)."""

    @property
    def dependency_ids(self) -> tuple[str, ...]:
        """Every check this check runs after: ``depends_on``, then the
        any-of group."""
        return self.depends_on + self.depends_on_any

    @property
    def reads_connector_config(self) -> bool:
        """True when the check reads the config, so an invalid field fails it.
        A check can read the config without requiring one: a config-less run
        then reads the defaults."""
        return self.requires_connector_config or self.config_class is not None

    def applies(
        self,
        form_state: FormState[ConfigT],  # noqa: ARG002
    ) -> bool:
        """False when the check means nothing for this form state. Called only
        for a config-reading check on a run with a config, once every
        ``requires_fields`` field is provided."""
        return True

    def config(self, context: CapabilityCheckContext) -> ConfigT:
        """The connector config, typed. Fields that were not provided hold their
        defaults; the runner guarantees ``requires_fields`` are provided."""
        if self.config_class is None:
            raise TypeError(
                f"{type(self).__name__} reads the config but sets no config_class."
            )
        return form_config(context, self.config_class)


def form_config(
    context: CapabilityCheckContext, config_class: type[ConfigT]
) -> ConfigT:
    """The context's connector config as ``config_class``, for helpers shared by
    several checks. Defaults only on a config-less run."""
    if context.form_state is None:
        return config_class.model_construct()
    if context.form_state.config_class is not config_class:
        raise TypeError(
            f"Expected a {config_class.__name__} form state, not "
            f"{context.form_state.config_class.__name__}."
        )
    return context.form_state.config


class CapabilityCheckResult(BaseModel):
    capability: CredentialCapability
    check_id: str
    display_name: str
    required: bool
    status: CapabilityCheckStatus
    # The row the check shows on; None in results stored before rows.
    row_id: str | None = None
    # Set on the second step of a two-step row; it names the parent.
    step: CheckStep | None = None
    # Exception text for failures, skip reason for skips, empty on success.
    message: str = ""
    # Exception class name, for support diagnosis.
    error_type: str | None = None
    # Why a FAILED or INCOMPLETE check did not pass.
    error_kind: CheckErrorKind | None = None
    error_detail: CheckErrorDetail | None = None
    # Why a SKIPPED check did not run, and the dependency that stopped it.
    not_run_reason: CheckNotRunReason | None = None
    blocked_by: str | None = None
    # An INCOMPLETE check that confirmed part of its scope; its dependents run.
    partial: bool = False
    # The row's text: a short line of what the check found or what is wrong,
    # and up to three lines of what happened and what is needed. None when
    # the check gives none; ``message`` stays the full text for support.
    summary: str | None = None
    description: str | None = None
    is_fallback: bool = False
    remediation: str | None = None
    docs_link: str | None = None
    duration_ms: int | None = None
    # False for a SKIPPED check that does not apply to the access type or the
    # config. It does not count toward the verdict.
    applicable: bool = True
    validates_binding: bool = False
    # A discovery check: never part of the verdict.
    discovery: bool = False
    # What a passing check found. Empty for every other status.
    findings: list[CheckFinding] = []
    advisories: list[CheckAdvisory] = []

    @field_validator("findings", mode="before")
    @classmethod
    def _known_findings(cls, findings: Any) -> Any:
        return parse_known_findings(findings)


class CredentialCapabilityReport(BaseModel):
    """The full outcome of one capability-check run for a credential."""

    credential_id: int
    source: DocumentSource
    # None means a config-less credential-time run.
    connector_id: int | None = None
    checked_at: datetime
    trigger: CapabilityCheckTrigger
    verdicts: dict[CredentialCapability, CapabilityVerdict]
    check_results: list[CapabilityCheckResult]

    def required_failures(self) -> list[CapabilityCheckResult]:
        """The failed checks that block indexing: required and applicable."""
        return [
            result
            for result in self.check_results
            if result.required
            and result.applicable
            and result.status == CapabilityCheckStatus.FAILED
        ]


class PendingCheck(BaseModel):
    """A named check with no result yet, as its definition describes it."""

    capability: CredentialCapability
    check_id: str
    display_name: str
    required: bool


class NamedCheckRun(BaseModel):
    """The outcome of the named checks after the blocking budget."""

    # Results of the checks that finished, reused draft results included.
    finished_results: list[CapabilityCheckResult]
    # Checks that were still running at the end of the budget.
    unfinished_checks: list[PendingCheck]

    @property
    def unfinished_check_ids(self) -> frozenset[str]:
        return frozenset(check.check_id for check in self.unfinished_checks)

    @property
    def failed_required_results(self) -> list[CapabilityCheckResult]:
        """The finished required checks that failed. Only these block a
        pairing."""
        return [
            result
            for result in self.finished_results
            if result.required and result.status == CapabilityCheckStatus.FAILED
        ]


class ProposedPairingValidation(BaseModel):
    """The result of validating a pairing state that is not stored."""

    # Set when the credential binding, the connector construction, or the
    # legacy validation failed. The named checks do not run then.
    validation_error: str | None = None
    # Named checks only: the finished results, and the checks still running at
    # the end of the blocking budget, by id and with their definitions.
    check_results: list[CapabilityCheckResult] = []
    unfinished_check_ids: frozenset[str] = frozenset()
    unfinished_checks: list[PendingCheck] = []

    @property
    def blocks_pairing(self) -> bool:
        """True when the validation failed or a finished required check
        failed."""
        return self.validation_error is not None or any(
            result.required and result.status == CapabilityCheckStatus.FAILED
            for result in self.check_results
        )


def aggregate_capability_verdict(
    applicable: bool,
    results: Sequence[CapabilityCheckResult],
) -> CapabilityVerdict:
    """Rolls the per-check results of one capability up into a single verdict.

    Pure function, evaluated in strict precedence order. Required checks gate
    the verdict: a required FAILED is FAILED, and a required INCOMPLETE or
    SKIPPED (or STOPPED) leaves the capability's core unverified, so no
    pass-ish claim may be made. Non-required failures and incomplete checks
    only downgrade to PASSED_WITH_WARNINGS (partial capability); non-required
    skips do not downgrade at all. Checks that do not apply are left out. An empty result
    list aggregates to SKIPPED: a capability is never PASSED on the basis of
    having checked nothing.
    """
    if not applicable:
        return CapabilityVerdict.NOT_APPLICABLE
    results = [
        result for result in results if result.applicable and not result.discovery
    ]
    if any(
        result.status == CapabilityCheckStatus.FAILED and result.required
        for result in results
    ):
        return CapabilityVerdict.FAILED
    if any(
        result.status in INCOMPLETE_STATUSES and result.required for result in results
    ):
        return CapabilityVerdict.INDETERMINATE
    if any(result.status in NOT_RUN_STATUSES and result.required for result in results):
        return CapabilityVerdict.SKIPPED
    if any(
        result.status == CapabilityCheckStatus.FAILED
        or result.status in INCOMPLETE_STATUSES
        for result in results
    ):
        return CapabilityVerdict.PASSED_WITH_WARNINGS
    if all(result.status in NOT_RUN_STATUSES for result in results):
        return CapabilityVerdict.SKIPPED
    return CapabilityVerdict.PASSED


def compute_capability_verdicts(
    applicable_capabilities: set[CredentialCapability],
    results: Sequence[CapabilityCheckResult],
) -> dict[CredentialCapability, CapabilityVerdict]:
    """Computes a verdict for every capability, applicable or not."""
    return {
        capability: aggregate_capability_verdict(
            capability in applicable_capabilities,
            [result for result in results if result.capability == capability],
        )
        for capability in CredentialCapability
    }


class DraftCheckActions(BaseModel):
    """The per-check actions of a draft run request: Run Check and Re-run
    Check (``check_ids``), Skip (``skip_check_ids``) and Start Now
    (``start_check_id``)."""

    # Only these checks run, ignoring their cached results. Every other check
    # keeps its result from the cache or from the latest run of the draft key,
    # and runs only when it has none.
    check_ids: list[str] | None = None
    # These do not run: an optional check is SKIPPED, a required one STOPPED.
    skip_check_ids: list[str] = []
    # Runs next: this check and the checks it depends on go first.
    start_check_id: str | None = None


class TwoStepEntry(BaseModel):
    """What the row rules read of one check: a result, or a draft state."""

    check_id: str
    row_id: str
    step: CheckStep | None = None
    # None while the check is pending or running.
    status: CapabilityCheckStatus | None
    applicable: bool = True
    partial: bool = False
    error_kind: CheckErrorKind | None = None
    not_run_reason: CheckNotRunReason | None = None
    summary: str | None = None

    @classmethod
    def of_result(cls, result: CapabilityCheckResult) -> "TwoStepEntry":
        return cls(
            check_id=result.check_id,
            row_id=result.row_id or result.check_id,
            step=result.step,
            status=result.status,
            applicable=result.applicable,
            partial=result.partial,
            error_kind=result.error_kind,
            not_run_reason=result.not_run_reason,
            summary=result.summary,
        )


class TwoStepRow(BaseModel):
    """How a two-step row shows. The row takes the state, line, description,
    details and findings of ``shown_check_id``, with two exceptions:
    ``counting`` makes it In progress, and ``caveat`` adds a caveat to the
    parent's Successful row. ``summary`` is the row's line in every case."""

    row_id: str
    parent_check_id: str
    step_check_id: str
    shown_check_id: str
    # The step runs after the parent passed.
    counting: bool = False
    summary: str | None = None
    # The step did not finish.
    caveat: str | None = None


class CheckReadinessKind(str, Enum):
    NOT_APPLICABLE = "not_applicable"
    MISSING_FIELDS = "missing_fields"
    INVALID_FIELDS = "invalid_fields"
    NEEDS_CONFIG = "needs_config"
    NEEDS_INSTANCE = "needs_instance"
    RUNNABLE = "runnable"


class CheckReadiness(BaseModel):
    """Whether a check can run in a context, and why not."""

    kind: CheckReadinessKind
    # The missing or invalid field names, for those kinds.
    fields: frozenset[str] = frozenset()
    message: str = ""


class CheckOutcome(BaseModel):
    """
    Outcome of one check execution, before it is joined with the check's
    metadata into a result row. Shared across checks with one check_id.
    """

    status: CapabilityCheckStatus
    message: str = ""
    error_type: str | None = None
    error_kind: CheckErrorKind | None = None
    error_detail: CheckErrorDetail | None = None
    not_run_reason: CheckNotRunReason | None = None
    blocked_by: str | None = None
    partial: bool = False
    summary: str | None = None
    description: str | None = None
    duration_ms: int | None = None
    applicable: bool = True
    findings: list[CheckFinding] = []
    advisories: list[CheckAdvisory] = []


class DraftCheckStateKind(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"
    INCOMPLETE = "incomplete"
    # Legacy: INCOMPLETE in runs started before it had its own value.
    INDETERMINATE = "indeterminate"
    SKIPPED = "skipped"
    # A required check the admin skipped: it holds Create until it runs.
    STOPPED = "stopped"
    # A required field is missing or invalid; the check runs once it is valid.
    WAITING = "waiting"
    # The access type or the check's ``applies`` excludes it.
    NOT_APPLICABLE = "not_applicable"


class DraftCheckState(BaseModel):
    check_id: str
    # The row the check shows on (``CapabilityCheck.row_id``). None in runs
    # started before rows, which read it as the check_id.
    row_id: str | None = None
    # Set on the second step of a two-step row; it names the parent.
    step: CheckStep | None = None
    display_name: str
    capability: CredentialCapability
    required: bool
    state: DraftCheckStateKind
    message: str = ""
    # Exception class name of a failure, for support diagnosis.
    error_type: str | None = None
    error_kind: CheckErrorKind | None = None
    error_detail: CheckErrorDetail | None = None
    # Why a SKIPPED check did not run, and the dependency that stopped it.
    not_run_reason: CheckNotRunReason | None = None
    blocked_by: str | None = None
    # An INCOMPLETE check that confirmed part of its scope.
    partial: bool = False
    # The row's short line and description.
    summary: str | None = None
    description: str | None = None
    is_fallback: bool = False
    missing_fields: list[str] = []
    invalid_fields: list[str] = []
    remediation: str | None = None
    docs_link: str | None = None
    duration_ms: int | None = None
    from_cache: bool = False
    # The config field whose error the check's failure is.
    reports_field: str | None = None
    # The check proves the credential works with the credential-bound fields.
    validates_binding: bool = False
    # A discovery check: it finds what the credential reaches and never
    # gates the form.
    discovery: bool = False
    # What the check found, once it passed.
    findings: list[CheckFinding] = []
    advisories: list[CheckAdvisory] = []

    @field_validator("findings", mode="before")
    @classmethod
    def _known_findings(cls, findings: Any) -> Any:
        return parse_known_findings(findings)


class DraftCheckPlan(BaseModel):
    """The checks a draft run would hold for a form, each in its state before
    anything runs: pending, waiting or not applicable."""

    source: DocumentSource
    access_type: AccessType | None
    # Field name to error message, for the form.
    form_errors: dict[str, str]
    unknown_fields: list[str]
    checks: list[DraftCheckState]


class DraftRunPairScope(BaseModel):
    """The existing cc-pair that a dry run proposes a state for."""

    cc_pair_id: int
    connector_id: int
    input_type: InputType | None


class CachedDraftResult(BaseModel):
    state: DraftCheckStateKind
    message: str
    duration_ms: int | None
    error_type: str | None = None
    error_kind: CheckErrorKind | None = None
    error_detail: CheckErrorDetail | None = None
    summary: str | None = None
    description: str | None = None
    # Set only on the admin's own skip or stop (``cache_user_skip``).
    not_run_reason: CheckNotRunReason | None = None
    findings: list[CheckFinding] = []
    advisories: list[CheckAdvisory] = []

    @field_validator("findings", mode="before")
    @classmethod
    def _known_findings(cls, findings: Any) -> Any:
        return parse_known_findings(findings)

    @property
    def skipped_by_user(self) -> bool:
        return self.not_run_reason == CheckNotRunReason.SKIPPED_BY_USER


class StoredRunProgress(BaseModel):
    """The run's finished checks, and the checks still to finish in run
    order: the first RUNNING, the rest PENDING."""

    check_results: list[CapabilityCheckResult]
    open_checks: list[DraftCheckState]
