"""Holds a pair's first index attempt until its required capability checks
pass.

The attempt is created as usual, but its docfetching task is sent only when
no hold applies. The hold reads the pair's connector-scoped report (credential
+ connector):

- A run in flight holds.
- A dead run holds: FAILED_TO_RUN, or a RUNNING mark past its deadline (the
  sweep retires it to FAILED_TO_RUN). The admin re-runs the checks. A
  stored report that cannot be read holds the same way.
- A required, applicable check that FAILED holds. INCOMPLETE (or the legacy
  INDETERMINATE) and SKIPPED do not.
- A finished report that ran with another config (e.g. an edit's proposed
  config that apply rejected) counts as no report.

A pair with a dispatched index attempt, a pair without a report, and a source
without named checks are never held. An admin can release the hold; the
release outranks any run started before it, and a later run holds again.
Nothing is held while CONNECTOR_CHECKS_ENABLED is off.
"""

from datetime import datetime

from pydantic import ValidationError
from sqlalchemy.orm import Session

from onyx.configs.app_configs import CONNECTOR_CHECKS_ENABLED
from onyx.connectors.capability_checks.indexing_hold_models import (
    HeldCheck,
    IndexingHold,
    IndexingHoldReason,
)
from onyx.connectors.capability_checks.models import (
    CapabilityCheckStatus,
    CredentialCapabilityReport,
)
from onyx.connectors.capability_checks.registry import has_named_capability_checks
from onyx.connectors.config_hash import compute_connector_config_hash
from onyx.db.credential_capability import (
    effective_run_status,
    get_capability_report_row,
    get_capability_report_rows_by_pair_keys,
    get_connector_configs_by_ids,
)
from onyx.db.engine.time_utils import get_db_current_time
from onyx.db.enums import CapabilityReportRunStatus
from onyx.db.index_attempt import (
    cc_pair_has_dispatched_index_attempts,
    cc_pair_ids_with_dispatched_index_attempts,
)
from onyx.db.models import ConnectorCredentialPair, CredentialCapabilityReportRow
from onyx.utils.logger import setup_logger

logger = setup_logger()


def decide_indexing_hold(
    row: CredentialCapabilityReportRow,
    *,
    live_config_hash: str | None,
    now: datetime,
) -> IndexingHold | None:
    """The hold that the report row puts on a pair's first index attempt.
    ``live_config_hash`` is the hash of the pair's saved config."""
    run_status = effective_run_status(row, now)
    if run_status == CapabilityReportRunStatus.RUNNING:
        return IndexingHold(reason=IndexingHoldReason.CHECKS_RUNNING)
    if run_status == CapabilityReportRunStatus.FAILED_TO_RUN:
        return IndexingHold(reason=IndexingHoldReason.CHECKS_FAILED_TO_RUN)
    if row.report is None or row.connector_config_hash != live_config_hash:
        return None
    try:
        report = CredentialCapabilityReport.model_validate(row.report)
    except ValidationError:
        # Fail closed: a report that cannot be read is treated as a dead run.
        logger.exception(
            "Unreadable capability report %s; it holds indexing as failed to run.",
            row.id,
        )
        return IndexingHold(reason=IndexingHoldReason.CHECKS_FAILED_TO_RUN)
    failed = [
        HeldCheck(
            check_id=result.check_id,
            capability=result.capability,
            display_name=result.display_name,
            message=result.message,
            remediation=result.remediation,
            docs_link=result.docs_link,
        )
        for result in report.check_results
        if result.required
        and result.applicable
        and result.status == CapabilityCheckStatus.FAILED
    ]
    if not failed:
        return None
    return IndexingHold(
        reason=IndexingHoldReason.REQUIRED_CHECKS_FAILED, failed_checks=failed
    )


def get_first_indexing_hold(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> IndexingHold | None:
    """The hold on the pair's first index attempt, or None when its docfetching
    task can be sent. With CONNECTOR_CHECKS_ENABLED off, nothing is held."""
    if not CONNECTOR_CHECKS_ENABLED:
        return None
    source = cc_pair.connector.source
    if not has_named_capability_checks(source):
        return None
    if cc_pair_has_dispatched_index_attempts(db_session, cc_pair.id):
        return None
    row = get_capability_report_row(
        db_session, cc_pair.credential_id, cc_pair.connector_id
    )
    if row is None:
        return None
    released_at = cc_pair.indexing_hold_released_at
    if released_at is not None and (
        row.run_started_at is None or row.run_started_at <= released_at
    ):
        return None
    return decide_indexing_hold(
        row,
        live_config_hash=compute_connector_config_hash(
            cc_pair.connector.connector_specific_config
        ),
        now=get_db_current_time(db_session),
    )


def get_first_indexing_hold_reasons_by_pair(
    db_session: Session, cc_pairs: list[ConnectorCredentialPair]
) -> dict[int, IndexingHoldReason]:
    """Per pair, the hold reason blocking its first index attempt, loaded in bulk."""
    if not CONNECTOR_CHECKS_ENABLED or not cc_pairs:
        return {}
    candidates = [
        cc_pair
        for cc_pair in cc_pairs
        if has_named_capability_checks(cc_pair.connector.source)
    ]
    if not candidates:
        return {}

    dispatched = cc_pair_ids_with_dispatched_index_attempts(
        db_session, [cc_pair.id for cc_pair in candidates]
    )
    undispatched = [cc_pair for cc_pair in candidates if cc_pair.id not in dispatched]
    if not undispatched:
        return {}

    reports = get_capability_report_rows_by_pair_keys(
        db_session,
        [(cc_pair.credential_id, cc_pair.connector_id) for cc_pair in undispatched],
    )
    if not reports:
        return {}

    active_pairs = [
        (cc_pair, row)
        for cc_pair in undispatched
        if (row := reports.get((cc_pair.credential_id, cc_pair.connector_id)))
        is not None
        and not (
            cc_pair.indexing_hold_released_at is not None
            and (
                row.run_started_at is None
                or row.run_started_at <= cc_pair.indexing_hold_released_at
            )
        )
    ]
    if not active_pairs:
        return {}

    configs = get_connector_configs_by_ids(
        db_session,
        list({cc_pair.connector_id for cc_pair, _ in active_pairs}),
    )
    now = get_db_current_time(db_session)
    reasons: dict[int, IndexingHoldReason] = {}
    for cc_pair, row in active_pairs:
        config = configs.get(cc_pair.connector_id)
        if config is None:
            continue
        hold = decide_indexing_hold(
            row,
            live_config_hash=compute_connector_config_hash(config),
            now=now,
        )
        if hold is not None:
            reasons[cc_pair.id] = hold.reason
    return reasons
