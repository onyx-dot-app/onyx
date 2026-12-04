"""DB helpers for the targeted-reindex flow.

The API path takes a list of error IDs (failure-driven retry) or a list
of `(cc_pair_id, document_id)` tuples (arbitrary reindex), validates +
dedups them, then writes:

    1. one `targeted_reindex_job` row,
    2. N `targeted_reindex_job_target` rows (one per doc),
    3. one synthetic `IndexAttempt` per `(cc_pair_id, search_settings_id)`
       tuple the targets span. The synthetic attempts carry
       `targeted_reindex_job_id` and skip the
       `try_create_index_attempt` fence (full crawls are allowed to
       overlap with retries by design).

Nothing here enqueues celery work — that's the caller's job. Helpers
return the job_id + per-request counts for the API response.
"""

from collections import defaultdict
from collections.abc import Sequence
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel
from sqlalchemy import and_, case, func, or_, select, tuple_, update
from sqlalchemy.orm import Session

from onyx.configs.constants import (
    TARGETED_REINDEX_TASK_EXPIRES,
    TARGETED_REINDEX_TIMEOUT,
)
from onyx.connectors.models import ConnectorFailure, DocumentFailure
from onyx.db.cc_pair_run_resolution import index_attempt_error_closure
from onyx.db.document import (
    filter_existing_cc_pair_document_ids,
    get_external_user_emails_by_document_id,
)
from onyx.db.enums import (
    IndexAttemptErrorResolvedReason,
    IndexingStatus,
    IndexModelStatus,
)
from onyx.db.index_attempt import (
    get_connector_config_hash_for_cc_pair,
    get_document_ids_failed_by_indexing,
)
from onyx.db.models import (
    ConnectorCredentialPair,
    IndexAttempt,
    IndexAttemptError,
    SearchSettings,
    TargetedReindexJob,
    TargetedReindexJobTarget,
)
from onyx.db.search_settings import get_active_search_settings_list
from onyx.utils.logger import setup_logger

logger = setup_logger()


# Cap per request. Holds at the API layer; documented in the design doc.
MAX_TARGETS_PER_REQUEST = 100


class TargetSpec(BaseModel):
    """A doc the caller wants reindexed.

    `source_error_id` is set when the API resolved this target from an
    `IndexAttemptError`; NULL when the request came in as an arbitrary
    `(cc_pair_id, document_id)` pair.
    """

    cc_pair_id: int
    document_id: str
    source_error_id: int | None = None


class CreateTargetedReindexJobResult(BaseModel):
    """Return value of `create_targeted_reindex_job`.

    - `targeted_reindex_job_id`: row id; the FE polls the GET status
      endpoint with this value.
    - `celery_task_id`: pre-allocated UUID. Caller (API endpoint) uses
      this as the `task_id` arg to `apply_async` so the orphan-detector
      can clean up if dispatch fails after the DB rows commit.
    - `queued_count`: targets that survived dedup and got persisted.
    - `skipped_count`: dedup + caller-supplied upstream skips, persisted
      on the job row so the GET endpoint returns it before the task
      runs.
    - `cc_pair_search_settings_pairs`: the (cc_pair_id, search_settings_id)
      tuples we spawned synthetic IndexAttempts for. Mostly informational
      — the task re-queries by `targeted_reindex_job_id` and doesn't
      need this field directly.
    - `synthetic_attempt_ids`: the IndexAttempt rows the task will
      transition through the lifecycle.
    """

    targeted_reindex_job_id: int
    celery_task_id: str
    queued_count: int
    skipped_count: int
    cc_pair_search_settings_pairs: list[tuple[int, int]]
    synthetic_attempt_ids: list[int]


def resolve_error_ids_to_targets(
    db_session: Session, error_ids: Sequence[int]
) -> tuple[list[TargetSpec], int]:
    """Convert a list of error IDs into target specs.

    Returns `(targets, skipped_count)` where `skipped_count` counts
    errors that were already resolved at request time (no work to do)
    and errors that were entity-level (not document-level) and so can't
    be retried per-doc.
    """
    if not error_ids:
        return [], 0

    rows = (
        db_session.execute(
            select(IndexAttemptError).where(IndexAttemptError.id.in_(error_ids))
        )
        .scalars()
        .all()
    )

    targets: list[TargetSpec] = []
    skipped = 0
    for err in rows:
        if err.is_resolved:
            skipped += 1
            continue
        if err.document_id is None:
            # Entity-level error (e.g. a Confluence space failed); not
            # reindexable per-document.
            skipped += 1
            continue
        targets.append(
            TargetSpec(
                cc_pair_id=err.connector_credential_pair_id,
                document_id=err.document_id,
                source_error_id=err.id,
            )
        )
    # Errors not found in DB (caller passed invalid IDs) are also skipped.
    found_ids = {err.id for err in rows}
    skipped += len(set(error_ids) - found_ids)
    return targets, skipped


def create_targeted_reindex_job(
    db_session: Session,
    requested_by_user_id: UUID | None,
    targets: Sequence[TargetSpec],
    upstream_skipped_count: int = 0,
) -> CreateTargetedReindexJobResult:
    """Persist a targeted reindex request.

    Writes the job row, target rows, and one synthetic IndexAttempt per
    `(cc_pair_id, search_settings_id)` tuple. Pre-allocates the celery
    task UUID so the stale-job validator can clean up if enqueue fails
    after this returns.

    `upstream_skipped_count` is added to the dedup-skipped count and
    persisted on the job row so the GET status endpoint can return the
    full at-create-time skip count (e.g. error_ids that resolved to
    already-resolved or entity-level rows in the API layer). The task
    later folds in any runtime skips.

    The caller (API endpoint) is responsible for enqueueing the celery
    task with the returned `celery_task_id` after this commits.
    """
    if not targets:
        raise ValueError("at least one target required")
    if len(targets) > MAX_TARGETS_PER_REQUEST:
        raise ValueError(
            "too many targets: %s > %s" % (len(targets), MAX_TARGETS_PER_REQUEST)
        )

    # Validate cc_pair_ids exist before writing anything.
    cc_pair_ids = {t.cc_pair_id for t in targets}
    existing_pairs = {
        row[0]
        for row in db_session.execute(
            select(ConnectorCredentialPair.id).where(
                ConnectorCredentialPair.id.in_(cc_pair_ids)
            )
        ).all()
    }
    missing = cc_pair_ids - existing_pairs
    if missing:
        raise ValueError("unknown cc_pair_ids: %s" % sorted(missing))

    celery_task_id = str(uuid4())

    # Dedup at the (cc_pair_id, document_id) level — composite PK on the
    # target table would catch this anyway, but better to error early.
    # When the same (cc_pair, doc) appears more than once, prefer the
    # spec that carries `source_error_id`. The API can hand us derived
    # (failure-driven) and manual specs in any order; the linkage-bearing
    # one must win or the task can't mark the original error resolved.
    by_key: dict[tuple[int, str], TargetSpec] = {}
    for t in targets:
        key = (t.cc_pair_id, t.document_id)
        existing = by_key.get(key)
        if existing is None or (
            existing.source_error_id is None and t.source_error_id is not None
        ):
            by_key[key] = t
    deduped: list[TargetSpec] = list(by_key.values())

    dedup_skipped = len(targets) - len(deduped)
    initial_skipped = dedup_skipped + upstream_skipped_count

    job = TargetedReindexJob(
        requested_by_user_id=requested_by_user_id,
        celery_task_id=celery_task_id,
        status=IndexingStatus.NOT_STARTED,
        skipped_count=initial_skipped,
    )
    db_session.add(job)
    db_session.flush()

    for t in deduped:
        db_session.add(
            TargetedReindexJobTarget(
                targeted_reindex_job_id=job.id,
                cc_pair_id=t.cc_pair_id,
                document_id=t.document_id,
                source_error_id=t.source_error_id,
            )
        )

    # Spawn a synthetic IndexAttempt per (cc_pair_id, search_settings_id).
    # These bypass try_create_index_attempt — full crawls are allowed to
    # overlap with retries (per-document write locks keep their writes apart
    # while the locks are held).
    # Active search settings = primary plus the secondary if a model swap
    # is in progress (FUTURE); reusing the canonical helper here keeps
    # the targeted-reindex flow aligned with the main indexing path.
    cc_pair_ids = {t.cc_pair_id for t in deduped}
    active_search_settings = get_active_search_settings_list(db_session)
    attempt_ids: list[int] = []
    pairs: list[tuple[int, int]] = []
    for cc_pair_id in cc_pair_ids:
        connector_config_hash = get_connector_config_hash_for_cc_pair(
            db_session, cc_pair_id
        )
        for search_settings in active_search_settings:
            attempt = IndexAttempt(
                connector_credential_pair_id=cc_pair_id,
                search_settings_id=search_settings.id,
                from_beginning=False,
                status=IndexingStatus.NOT_STARTED,
                targeted_reindex_job_id=job.id,
                # Mirror celery_task_id so the orphan sweeper skips this row.
                celery_task_id=celery_task_id,
                connector_config_hash=connector_config_hash,
            )
            db_session.add(attempt)
            db_session.flush()
            attempt_ids.append(attempt.id)
            pairs.append((cc_pair_id, search_settings.id))

    db_session.commit()
    db_session.refresh(job)

    return CreateTargetedReindexJobResult(
        targeted_reindex_job_id=job.id,
        celery_task_id=celery_task_id,
        queued_count=len(deduped),
        skipped_count=initial_skipped,
        cc_pair_search_settings_pairs=pairs,
        synthetic_attempt_ids=attempt_ids,
    )


def get_targeted_reindex_job(
    db_session: Session, job_id: int, *, for_update: bool = False
) -> TargetedReindexJob | None:
    stmt = select(TargetedReindexJob).where(TargetedReindexJob.id == job_id)
    if for_update:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return db_session.scalar(stmt)


def count_targets_for_job(db_session: Session, job_id: int) -> int:
    return (
        db_session.query(TargetedReindexJobTarget)
        .filter(TargetedReindexJobTarget.targeted_reindex_job_id == job_id)
        .count()
    )


def get_targets_for_job(
    db_session: Session, job_id: int
) -> list[TargetedReindexJobTarget]:
    """All target rows for a targeted-reindex job, in insertion order."""
    return (
        db_session.query(TargetedReindexJobTarget)
        .filter(TargetedReindexJobTarget.targeted_reindex_job_id == job_id)
        .all()
    )


def get_index_attempts_for_targeted_reindex_job(
    db_session: Session, job_id: int
) -> list[IndexAttempt]:
    """All synthetic IndexAttempts spawned for a targeted-reindex job."""
    return (
        db_session.query(IndexAttempt)
        .filter(IndexAttempt.targeted_reindex_job_id == job_id)
        .all()
    )


def get_retry_attempt_ids_by_cc_pair(
    db_session: Session, job_id: int
) -> dict[int, int]:
    """Each pair's attempt of the job: the current model's, when the job made
    one per model."""
    rows: Sequence[tuple[int, int]] = (
        db_session.execute(
            select(IndexAttempt.connector_credential_pair_id, IndexAttempt.id)
            .join(SearchSettings)
            .where(IndexAttempt.targeted_reindex_job_id == job_id)
            .distinct(IndexAttempt.connector_credential_pair_id)
            .order_by(
                IndexAttempt.connector_credential_pair_id,
                case((SearchSettings.status == IndexModelStatus.PRESENT, 0), else_=1),
                IndexAttempt.id,
            )
        )
        .tuples()
        .all()
    )
    return dict(rows)


def resolve_failure_derived_targets(
    db_session: Session,
    job_id: int,
    landed_keys: set[tuple[int, str]] | None = None,
    retry_attempt_ids: dict[int, int] | None = None,
) -> tuple[int, list[dict[str, Any]]]:
    """Mark `IndexAttemptError` rows resolved by retry, with the job's attempt
    on their pair, for every failure-derived target. Rows an admin resolved
    without retry are still open here. Returns `(resolved_count, summary)`.
    `retry_attempt_ids` is `get_retry_attempt_ids_by_cc_pair`'s map, looked up
    when None.

    `landed_keys` gates the resolution set as `(cc_pair_id, document_id)`
    tuples. The pair is required (not just `document_id`) because the
    same Drive doc can be a target across multiple cc_pairs — landing
    it on cc_pair A does NOT clear an error filed against cc_pair B
    where the doc is still failing. When `landed_keys` is None (caller
    has no per-doc outcome) every failure-derived target resolves —
    that matches the stub-task behavior the C PR shipped before the
    connector wiring landed.

    `summary` is a snapshot of the cleared error rows captured before
    we update them, so it survives the eventual retention cleanup of
    `index_attempt_errors`.
    """
    base_filters = [
        TargetedReindexJobTarget.targeted_reindex_job_id == job_id,
        TargetedReindexJobTarget.source_error_id.isnot(None),
    ]
    if landed_keys is not None:
        if not landed_keys:
            return 0, []
        base_filters.append(
            tuple_(
                TargetedReindexJobTarget.cc_pair_id,
                TargetedReindexJobTarget.document_id,
            ).in_(landed_keys)
        )

    target_rows = db_session.query(TargetedReindexJobTarget).filter(*base_filters).all()
    if not target_rows:
        return 0, []

    error_ids = [
        t.source_error_id for t in target_rows if t.source_error_id is not None
    ]
    error_rows = (
        db_session.query(IndexAttemptError)
        .filter(
            IndexAttemptError.id.in_(error_ids),
            IndexAttemptError.is_resolved.is_(False),
        )
        .all()
    )

    summary = [
        {
            "id": e.id,
            "document_id": e.document_id,
            "failure_message": e.failure_message,
            "error_type": e.error_type,
            "connector_credential_pair_id": e.connector_credential_pair_id,
            "index_attempt_id": e.index_attempt_id,
        }
        for e in error_rows
    ]

    if retry_attempt_ids is None:
        retry_attempt_ids = get_retry_attempt_ids_by_cc_pair(db_session, job_id)
    error_ids_by_pair: defaultdict[int, list[int]] = defaultdict(list)
    for e in error_rows:
        error_ids_by_pair[e.connector_credential_pair_id].append(e.id)
    for cc_pair_id, pair_error_ids in error_ids_by_pair.items():
        db_session.execute(
            update(IndexAttemptError)
            .where(
                IndexAttemptError.id.in_(pair_error_ids),
                # Rechecked under the row lock, so a concurrent Retry that
                # closed the row first keeps its attempt and time.
                ~IndexAttemptError.is_resolved,
            )
            .values(
                **index_attempt_error_closure(
                    IndexAttemptErrorResolvedReason.RETRY,
                    retry_attempt_ids[cc_pair_id],
                )
            )
            .execution_options(synchronize_session="fetch")
        )

    return len(error_rows), summary


def _merged_reader_hints(*hint_lists: list[str] | None) -> list[str] | None:
    merged = list(dict.fromkeys(h for hints in hint_lists for h in hints or []))
    return merged or None


def targets_to_connector_failures(
    targets: Sequence[TargetedReindexJobTarget],
    db_session: Session,
    with_reader_hints: bool = True,
) -> list[ConnectorFailure]:
    """Build the `ConnectorFailure` list `Resolver.reindex` expects.

    Targets carrying a `source_error_id` are rehydrated from the
    original `IndexAttemptError` so the connector sees the same
    failure context (message, link) it failed on. Arbitrary targets
    (no source error) are synthesized with a generic
    `failure_message` — `Resolver.reindex` only consumes
    `failed_document.document_id`, so the message body is informational.

    With `with_reader_hints`, a target the cc-pair already owns (a normal
    indexing run of the cc-pair failed on it, or the cc-pair links the
    document) is marked `in_connector_scope`, and its `reader_hints` hold
    the readers the original error recorded, then the external user emails
    stored for the document. A connector that impersonates users reads only
    such a target as users other than its admin: an admin can target any
    document id, and a file outside the connector's scope must not be read
    as an arbitrary user. Without it, no document row is read: the failures
    only record an outcome, and keep the readers their errors saved.
    """
    owned: set[tuple[int, str]] = set()
    readers_by_doc_id: dict[str, list[str]] = {}
    if with_reader_hints:
        doc_ids_by_pair: dict[int, list[str]] = defaultdict(list)
        for t in targets:
            doc_ids_by_pair[t.cc_pair_id].append(t.document_id)
        for pair_id, doc_ids in doc_ids_by_pair.items():
            owned.update(
                (pair_id, doc_id)
                for doc_id in filter_existing_cc_pair_document_ids(
                    db_session, pair_id, doc_ids
                )
                | get_document_ids_failed_by_indexing(db_session, pair_id, doc_ids)
            )
        readers_by_doc_id = get_external_user_emails_by_document_id(
            db_session, [t.document_id for t in targets]
        )
    error_ids = [t.source_error_id for t in targets if t.source_error_id is not None]
    error_rows: dict[int, IndexAttemptError] = {}
    if error_ids:
        rows = (
            db_session.query(IndexAttemptError)
            .filter(IndexAttemptError.id.in_(error_ids))
            .all()
        )
        error_rows = {r.id: r for r in rows}

    failures: list[ConnectorFailure] = []
    for t in targets:
        err = (
            error_rows.get(t.source_error_id) if t.source_error_id is not None else None
        )
        in_scope = (t.cc_pair_id, t.document_id) in owned
        failures.append(
            ConnectorFailure(
                failed_document=DocumentFailure(
                    document_id=t.document_id,
                    document_link=err.document_link if err else None,
                    # The readers the error saved are always kept, so a
                    # failure filed from this one keeps them too. The
                    # connector reads as them only for an in-scope target.
                    reader_hints=_merged_reader_hints(
                        err.reader_hints if err else None,
                        readers_by_doc_id.get(t.document_id) if in_scope else None,
                    ),
                    in_connector_scope=in_scope,
                ),
                failure_message=(
                    err.failure_message
                    if err
                    else "Targeted reindex requested by admin (no prior failure)"
                ),
            )
        )
    return failures


def fail_stale_targeted_reindex_jobs(db_session: Session) -> None:
    """Fails a job that did not start before its task expired, or one in
    progress whose attempts showed no activity for the task timeout: no
    start and no indexed batch. A pair can take longer than the timeout
    while its batches keep landing."""
    # GREATEST ignores NULL, so an attempt with no batch yet counts its start.
    last_activity = (
        select(
            func.max(
                func.greatest(
                    IndexAttempt.time_started, IndexAttempt.last_progress_time
                )
            )
        )
        .where(IndexAttempt.targeted_reindex_job_id == TargetedReindexJob.id)
        .correlate(TargetedReindexJob)
        .scalar_subquery()
    )
    grace = timedelta(minutes=5)
    jobs = db_session.scalars(
        select(TargetedReindexJob)
        .where(
            or_(
                and_(
                    TargetedReindexJob.status == IndexingStatus.NOT_STARTED,
                    TargetedReindexJob.requested_at
                    < func.now()
                    - timedelta(seconds=TARGETED_REINDEX_TASK_EXPIRES)
                    - grace,
                ),
                and_(
                    TargetedReindexJob.status == IndexingStatus.IN_PROGRESS,
                    func.coalesce(last_activity, TargetedReindexJob.requested_at)
                    < func.now() - timedelta(seconds=TARGETED_REINDEX_TIMEOUT) - grace,
                ),
            )
        )
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ).all()
    for job in jobs:
        for attempt in get_index_attempts_for_targeted_reindex_job(db_session, job.id):
            if not attempt.status.is_terminal():
                attempt.status = IndexingStatus.FAILED
                attempt.error_msg = (
                    "Targeted reindex did not start or finish before its deadline."
                )
                attempt.time_finished = func.now()
        job.status = IndexingStatus.FAILED
        job.completed_at = func.now()
    db_session.commit()
