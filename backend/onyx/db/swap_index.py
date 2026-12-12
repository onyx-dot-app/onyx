import time
from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from onyx.cache.factory import get_cache_backend
from onyx.configs.app_configs import (
    DISABLE_VECTOR_DB,
    DOCUMENT_INDEX_NUM_ATTEMPTS_ON_STARTUP,
    PORT_SWAP_VERIFY_DOCS_PER_UNIT,
    PORT_SWAP_VERIFY_RETRY_DELAY_S,
)
from onyx.configs.constants import KV_REINDEX_KEY, DocumentSource
from onyx.db.chat import flag_chat_artifacts_for_reindex__no_commit
from onyx.db.connector_credential_pair import (
    fetch_indexable_standard_connector_credential_pair_ids,
    get_connector_credential_pairs,
    resync_cc_pair,
)
from onyx.db.document import (
    PortedScope,
    clear_content_hash_for_cc_pair_since__no_commit,
    clear_content_hash_for_failed_documents__no_commit,
    delete_all_documents_for_connector_credential_pair__no_commit,
    filter_existing_document_ids,
    mark_secondary_pending_documents_needs_sync__no_commit,
    sample_ported_document_ids,
)
from onyx.db.enums import (
    ConnectorCredentialPairStatus,
    IndexModelStatus,
    SwitchoverType,
)
from onyx.db.index_attempt import (
    any_running_index_attempt_for_cc_pairs,
    cancel_indexing_attempts_for_search_settings,
    count_unique_active_cc_pairs_with_successful_index_attempts,
    count_unique_cc_pairs_with_successful_index_attempts,
)
from onyx.db.models import ConnectorCredentialPair, SearchSettings
from onyx.db.port_attempt import (
    all_user_scopes_ported,
    cancel_active_port_attempts,
    get_active_port_attempt,
    get_latest_port_attempt,
    latest_port_bounds_by_user,
)
from onyx.db.reindex_clear import get_pair_clear_bounds
from onyx.db.search_settings import (
    get_current_search_settings,
    get_secondary_search_settings,
    update_search_settings_status__no_commit,
)
from onyx.db.user_file import (
    PortedUserScope,
    any_user_file_reconcile_pending_for_users,
    fetch_port_scope_user_ids,
    filter_existing_user_file_ids_any_owner,
    sample_ported_user_file_ids,
)
from onyx.document_index.factory import get_default_document_index
from onyx.document_index.opensearch.new_deployment import (
    set_new_deployment_vector_quantization,
)
from onyx.document_index.opensearch.port_copy import (
    find_documents_missing_from_index,
    find_documents_with_no_chunks,
)
from onyx.document_index.opensearch.pre_swap_warmup import pre_swap_warmup_finished
from onyx.file_store.staging import delete_files_best_effort
from onyx.key_value_store.factory import get_kv_store
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()


def lock_index_swap(db_session: Session) -> None:
    """Holds the tenant's index swap lock until ``db_session`` commits or rolls
    back. A swap and a cancel of the FUTURE settings take it before they read
    the FUTURE status. An advisory lock, not a row lock: an indexing batch takes
    a share lock on the FUTURE row while it holds document rows that an INSTANT
    swap deletes."""
    db_session.execute(
        select(
            func.pg_advisory_xact_lock(
                func.hashtext(f"index_swap:{get_current_tenant_id()}")
            )
        )
    )


def _perform_index_swap(
    db_session: Session,
    new_search_settings: SearchSettings,
    all_cc_pairs: list[ConnectorCredentialPair],
    cleanup_documents: bool = False,
    clear_for_cc_pairs: list[ConnectorCredentialPair] | None = None,
) -> SearchSettings | None:
    """Swap the indices and expire the old one.

    `clear_for_cc_pairs` (the non-INSTANT port flow) clears what FUTURE may
    lack inside the flip's transaction and once more right after the commit;
    see _clear_what_future_missed__no_commit. An empty list still clears the
    documents a FUTURE attempt failed on.

    Returns the old search settings if the swap was successful, otherwise None.
    """
    # Startup and the indexing beat can both get here, and an admin can cancel
    # the FUTURE row meanwhile. Nothing below may commit before the flip, so a
    # caller that waited reads the committed flip and does nothing.
    lock_index_swap(db_session)
    if (
        db_session.scalar(
            select(SearchSettings.status).where(
                SearchSettings.id == new_search_settings.id
            )
        )
        != IndexModelStatus.FUTURE
    ):
        return None

    current_search_settings = get_current_search_settings(db_session)
    deleted_file_ids: list[str] = []
    if len(all_cc_pairs) > 0:
        kv_store = get_kv_store()
        kv_store.store(KV_REINDEX_KEY, False)

        cancel_indexing_attempts_for_search_settings(
            search_settings_id=current_search_settings.id,
            db_session=db_session,
        )

        for cc_pair in all_cc_pairs:
            resync_cc_pair(
                cc_pair=cc_pair,
                search_settings_id=new_search_settings.id,
                db_session=db_session,
                commit=False,
            )

        if cleanup_documents:
            # clean up all DocumentByConnectorCredentialPair / Document rows, since we're
            # doing an instant swap and no documents will exist in the new index.
            for cc_pair in all_cc_pairs:
                deleted_file_ids.extend(
                    delete_all_documents_for_connector_credential_pair__no_commit(
                        db_session=db_session,
                        connector_id=cc_pair.connector_id,
                        credential_id=cc_pair.credential_id,
                    )
                )

    # Record the index being promoted-from so the INSTANT post-swap port keeps
    # reading it once it becomes PAST. Only INSTANT backfills after the swap; setting
    # this for a non-INSTANT swap wrongly keeps the old index un-deletable, since a
    # lingering FAILED port row keeps is_active_port_backfill_source True forever.
    if (
        new_search_settings.use_port_flow
        and new_search_settings.switchover_type == SwitchoverType.INSTANT
    ):
        new_search_settings.port_backfill_source_id = current_search_settings.id

    # Swap both statuses (and the backfill pin above) in one commit. Two commits leave
    # a window with no PRESENT row, and readers such as run_port_attempt fail in it.
    update_search_settings_status__no_commit(
        search_settings=current_search_settings,
        new_status=IndexModelStatus.PAST,
        db_session=db_session,
    )
    update_search_settings_status__no_commit(
        search_settings=new_search_settings,
        new_status=IndexModelStatus.PRESENT,
        db_session=db_session,
    )
    # Published files are not ported: the indexing beat writes them into the
    # new index after the swap.
    flag_chat_artifacts_for_reindex__no_commit(db_session)
    if clear_for_cc_pairs is not None:
        # After the status updates, in the same transaction: every stamp that
        # was in flight has committed by now, and a row still locked belongs to
        # a batch that will read PAST and stamp nothing, so skip it rather
        # than wait (waiting here could deadlock with that batch).
        _clear_what_future_missed__no_commit(
            db_session, new_search_settings, clear_for_cc_pairs, skip_locked=True
        )
    db_session.commit()
    delete_files_best_effort(deleted_file_ids)
    if clear_for_cc_pairs is not None:
        # Once more after the commit, for the rows that were skipped: they are
        # free now, and nothing can stamp into the old index anymore.
        _clear_what_future_missed__no_commit(
            db_session, new_search_settings, clear_for_cc_pairs, skip_locked=False
        )
        db_session.commit()

    # FUTURE is now live: cancel stragglers that dropped out of the required set
    # (paused/INVALID) so they stop writing into the live index. Skip for INSTANT —
    # there the swap is deliberately mid-port and the ports keep backfilling.
    if (
        new_search_settings.use_port_flow
        and new_search_settings.switchover_type != SwitchoverType.INSTANT
    ):
        cancel_active_port_attempts(
            db_session,
            new_search_settings.id,
            reason="Canceled: FUTURE promoted by index swap",
        )

    # Check for and possibly create the index for the new search settings. On a
    # new deployment this creates the first index, for the default model's
    # FUTURE row from the migrations.
    set_new_deployment_vector_quantization(db_session, new_search_settings)
    document_index = get_default_document_index(new_search_settings, None)

    WAIT_SECONDS = 5

    success = False
    for x in range(DOCUMENT_INDEX_NUM_ATTEMPTS_ON_STARTUP):
        try:
            logger.notice(
                "Document index %s swap (attempt %s/%s)...",
                document_index.__class__.__name__,
                x + 1,
                DOCUMENT_INDEX_NUM_ATTEMPTS_ON_STARTUP,
            )
            document_index.verify_and_create_index_if_necessary(
                embedding_dim=new_search_settings.final_embedding_dim,
            )

            logger.notice("Document index swap complete.")
            success = True
            break
        except Exception:
            logger.exception(
                "Document index swap for %s did not succeed. The document index services may not be ready yet. Retrying in %s seconds.",
                document_index.__class__.__name__,
                WAIT_SECONDS,
            )
            time.sleep(WAIT_SECONDS)

    if not success:
        logger.error(
            "Document index swap for %s did not succeed. Attempt limit reached. (%s)",
            document_index.__class__.__name__,
            DOCUMENT_INDEX_NUM_ATTEMPTS_ON_STARTUP,
        )
        return None

    return current_search_settings


def _required_cc_pairs_for_switchover(
    db_session: Session,
    all_cc_pairs: list[ConnectorCredentialPair],
    switchover_type: SwitchoverType,
) -> list[ConnectorCredentialPair]:
    """The cc_pairs whose port must finish before a port-flow swap.

    Scoped through the SAME helper check_for_port uses, so the gated set stays a
    subset of what the watchdog ports — gating on a cc_pair it never ports (e.g.
    INVALID, excluded by indexable_statuses()) would deadlock the swap. ACTIVE_ONLY
    restricts to active statuses; other modes also include PAUSED. The Ingestion
    pair is kept in: check_for_port ports it too, so its port must gate the swap.
    """
    portable_ids = set(
        fetch_indexable_standard_connector_credential_pair_ids(
            db_session,
            active_cc_pairs_only=(switchover_type == SwitchoverType.ACTIVE_ONLY),
        )
    )
    return [cc_pair for cc_pair in all_cc_pairs if cc_pair.id in portable_ids]


def _verification_backoff_key(search_settings_id: int) -> str:
    return f"port_swap_verify_failed:{search_settings_id}"


def _ported_documents_present_in_new_index(
    db_session: Session,
    new_search_settings: SearchSettings,
    cc_pair_scopes: Sequence[PortedScope],
    user_scopes: Sequence[PortedUserScope],
) -> bool:
    """Spot-checks that documents the ports reported as copied exist in the new index.

    This is the only swap condition that reads the new index; the others read the
    port's own records. It samples PORT_SWAP_VERIFY_DOCS_PER_UNIT documents per
    cc_pair and per user, so it catches an empty or wrong index but not a few missing
    documents. After a failure it holds the swap for PORT_SWAP_VERIFY_RETRY_DELAY_S
    seconds before checking again.
    """
    if PORT_SWAP_VERIFY_DOCS_PER_UNIT == 0:
        return True

    cache = get_cache_backend()
    backoff_key = _verification_backoff_key(new_search_settings.id)
    if cache.exists(backoff_key):
        return False

    connector_document_ids = sample_ported_document_ids(
        db_session, cc_pair_scopes, per_scope_limit=PORT_SWAP_VERIFY_DOCS_PER_UNIT
    )
    user_file_ids = sample_ported_user_file_ids(
        db_session, user_scopes, per_scope_limit=PORT_SWAP_VERIFY_DOCS_PER_UNIT
    )
    sampled_document_ids = connector_document_ids + user_file_ids
    if not sampled_document_ids:
        return True

    def hold_and_back_off() -> bool:
        # The cache rejects ex=0, and a delay of 0 means retry on the next tick anyway.
        if PORT_SWAP_VERIFY_RETRY_DELAY_S > 0:
            cache.set(backoff_key, "1", ex=PORT_SWAP_VERIFY_RETRY_DELAY_S)
        return False

    try:
        missing_document_ids = find_documents_missing_from_index(
            new_search_settings, sampled_document_ids
        )
    except Exception:
        logger.exception(
            "Pre-swap check could not reach the new index %s; holding the swap.",
            new_search_settings.index_name,
        )
        return hold_and_back_off()

    # Drop documents deleted since the sample, which are rightly missing. User files
    # live in their own table; checking them in `document` would report all of them
    # as deleted.
    if missing_document_ids:
        sampled_user_file_ids = set(user_file_ids)
        still_exist = filter_existing_document_ids(
            db_session,
            [i for i in missing_document_ids if i not in sampled_user_file_ids],
        ) | filter_existing_user_file_ids_any_owner(
            db_session,
            [i for i in missing_document_ids if i in sampled_user_file_ids],
        )
        missing_document_ids = [
            document_id
            for document_id in missing_document_ids
            if document_id in still_exist
        ]

    # A document with no chunks in the source index was never copied by the port, so
    # it is not a loss. Without this check it would hold the swap forever.
    if missing_document_ids:
        try:
            absent_from_source = set(
                find_documents_with_no_chunks(
                    get_current_search_settings(db_session), missing_document_ids
                )
            )
        except Exception:
            logger.exception(
                "Pre-swap check could not reach the source index; holding the swap."
            )
            return hold_and_back_off()
        missing_document_ids = [
            document_id
            for document_id in missing_document_ids
            if document_id not in absent_from_source
        ]

    if missing_document_ids:
        logger.error(
            "Pre-swap check found %d of %d sampled documents missing from index %s; "
            "holding the swap. Missing: %s",
            len(missing_document_ids),
            len(sampled_document_ids),
            new_search_settings.index_name,
            missing_document_ids[:20],
        )
        return hold_and_back_off()

    logger.info(
        "Pre-swap check passed: %d sampled documents present in index %s.",
        len(sampled_document_ids),
        new_search_settings.index_name,
    )
    return True


def _no_writer_left_in_flight(
    db_session: Session,
    ss_id: int,
    required_cc_pairs: list[ConnectorCredentialPair],
    required_user_ids: list[UUID],
) -> bool:
    cc_pair_ids = [cc_pair.id for cc_pair in required_cc_pairs]

    # Connector index attempts write into FUTURE for the whole reindex. A wedged
    # attempt cannot hold the swap forever, because the indexing watchdog fails any
    # attempt with no heartbeat for 30 minutes.
    if any_running_index_attempt_for_cc_pairs(db_session, ss_id, cc_pair_ids):
        logger.info(
            "Port swap held: an index attempt is mid-run against search settings %s.",
            ss_id,
        )
        return False

    # Waiting on this flag is safe because new files dual-write to FUTURE and the
    # reconciler supplies the content on a 404, so every pending flag eventually clears.
    # Connector documents pending for FUTURE do not hold the swap: the swap turns
    # their flag into a plain needs-sync (_clear_what_future_missed__no_commit).
    return not any_user_file_reconcile_pending_for_users(db_session, required_user_ids)


def _clear_what_future_missed__no_commit(
    db_session: Session,
    new_search_settings: SearchSettings,
    required_cc_pairs: list[ConnectorCredentialPair],
    *,
    skip_locked: bool,
) -> None:
    """Make the next poll on the new PRESENT re-index what FUTURE may lack.

    Clears the content hash of documents the old PRESENT wrote after FUTURE's
    last successful poll (the bound comes from onyx.db.reindex_clear) and of
    documents a FUTURE attempt failed on; a NULL hash never matches. Turns the
    deferred-sync flags into a plain needs-sync so the new index gets their
    permissions. Runs inside the flip's transaction with `skip_locked`, and
    once more after the commit for the rows that had to be skipped. Caller
    commits."""
    bounds = get_pair_clear_bounds(
        db_session, new_search_settings, [cc_pair.id for cc_pair in required_cc_pairs]
    )
    for cc_pair in required_cc_pairs:
        bound = bounds.get(cc_pair.id)
        if bound is None or bound.push_based:
            continue
        cleared = clear_content_hash_for_cc_pair_since__no_commit(
            db_session,
            cc_pair.connector_id,
            cc_pair.credential_id,
            bound.clear_from,
            skip_locked=skip_locked,
        )
        flipped = mark_secondary_pending_documents_needs_sync__no_commit(
            db_session,
            cc_pair.connector_id,
            cc_pair.credential_id,
            skip_locked=skip_locked,
        )
        if cleared or flipped:
            logger.info(
                "Swap clear: cc_pair=%s since=%s hashes_cleared=%s needs_sync=%s "
                "skip_locked=%s",
                cc_pair.id,
                bound.clear_from.isoformat(),
                cleared,
                flipped,
                skip_locked,
            )
    failed = clear_content_hash_for_failed_documents__no_commit(
        db_session, new_search_settings.id, skip_locked=skip_locked
    )
    if failed:
        logger.info(
            "Swap clear: hashes cleared for %s documents FUTURE attempts failed on "
            "(skip_locked=%s)",
            failed,
            skip_locked,
        )


def _port_swap_ready(
    db_session: Session,
    new_search_settings: SearchSettings,
    required_cc_pairs: list[ConnectorCredentialPair],
    required_user_ids: list[UUID],
) -> bool:
    """Port-flow swap gate.

    Returns True once every required cc_pair and user has a SUCCESS port and no active
    one, nothing is still writing into the new settings, a sample of ported
    documents is present in the new index, and the new index is warmed (AWS managed,
    single-tenant only; see pre_swap_warmup). Nothing waits for FUTURE to catch up
    with what PRESENT wrote during the port: the swap clears the content hash of
    those documents (_clear_what_future_missed__no_commit) and the next poll on
    the new PRESENT re-indexes them.
    """
    ss_id = new_search_settings.id
    cc_pair_scopes: list[PortedScope] = []
    for cc_pair in required_cc_pairs:
        if get_active_port_attempt(db_session, cc_pair.id, ss_id) is not None:
            return False
        # Only a SUCCESS clears the gate; PAUSED (awaiting operator Resume), FAILED, or a
        # missing latest all block. A paused unit thus holds the swap until it's resumed
        # and succeeds.
        latest_port = get_latest_port_attempt(db_session, cc_pair.id, ss_id)
        if latest_port is None or not latest_port.status.is_successful():
            return False
        cc_pair_scopes.append(
            PortedScope(
                connector_id=cc_pair.connector_id,
                credential_id=cc_pair.credential_id,
                up_to_doc_id=latest_port.up_to_doc_id,
            )
        )

    if not _no_writer_left_in_flight(
        db_session, ss_id, required_cc_pairs, required_user_ids
    ):
        return False

    if not all_user_scopes_ported(db_session, ss_id, required_user_ids):
        return False
    user_bounds = latest_port_bounds_by_user(db_session, ss_id, required_user_ids)
    user_scopes = [
        PortedUserScope(user_id=user_id, up_to_doc_id=user_bounds.get(user_id))
        for user_id in required_user_ids
    ]

    # Keep this after the Postgres checks so the OpenSearch call only runs once every
    # port has finished.
    if not _ported_documents_present_in_new_index(
        db_session, new_search_settings, cc_pair_scopes, user_scopes
    ):
        return False

    if not pre_swap_warmup_finished(new_search_settings):
        return False

    return _no_writer_left_in_flight(
        db_session, ss_id, required_cc_pairs, required_user_ids
    )


def check_and_perform_index_swap(db_session: Session) -> SearchSettings | None:
    """Get count of cc-pairs and count of successful index_attempts for the
    new model grouped by connector + credential, if it's the same, then assume
    new index is done building. If so, swap the indices and expire the old one.

    Returns None if search settings did not change, or the old search settings if they
    did change.
    """
    if DISABLE_VECTOR_DB:
        return None

    new_search_settings = get_secondary_search_settings(db_session)

    if not new_search_settings:
        return None

    all_cc_pairs = get_connector_credential_pairs(db_session, eager_load_connector=True)
    # User Library pairs are never indexed, so they never count as complete.
    swap_counted_cc_pairs = [
        cc_pair
        for cc_pair in all_cc_pairs
        if cc_pair.connector.source != DocumentSource.CRAFT_FILE
    ]
    cc_pair_count = max(len(swap_counted_cc_pairs) - 1, 0)

    switchover_type = new_search_settings.switchover_type

    # Port-flow FUTURE: swap on the port-aware criterion, not the legacy
    # successful-index count (a broken connector must not block the swap).
    if new_search_settings.use_port_flow:
        if switchover_type == SwitchoverType.INSTANT:
            # Swap now and let the port keep backfilling old data into the now-live
            # index in the background — no wait, and no wipe (the port populates it,
            # so cleanup_documents would destroy live data).
            return _perform_index_swap(
                db_session=db_session,
                new_search_settings=new_search_settings,
                all_cc_pairs=all_cc_pairs,
            )
        required_cc_pairs = _required_cc_pairs_for_switchover(
            db_session, all_cc_pairs, switchover_type
        )

        # Use the same users as check_for_port; users cannot be paused.
        required_user_ids = fetch_port_scope_user_ids(db_session)
        if _port_swap_ready(
            db_session, new_search_settings, required_cc_pairs, required_user_ids
        ):
            return _perform_index_swap(
                db_session=db_session,
                new_search_settings=new_search_settings,
                all_cc_pairs=all_cc_pairs,
                clear_for_cc_pairs=required_cc_pairs,
            )
        return None

    # INSTANT: Swap immediately without waiting
    if switchover_type == SwitchoverType.INSTANT:
        return _perform_index_swap(
            db_session=db_session,
            new_search_settings=new_search_settings,
            all_cc_pairs=all_cc_pairs,
            # clean up all DocumentByConnectorCredentialPair / Document rows, since we're
            # doing an instant swap.
            cleanup_documents=True,
        )

    elif switchover_type == SwitchoverType.REINDEX:
        unique_cc_indexings = count_unique_cc_pairs_with_successful_index_attempts(
            search_settings_id=new_search_settings.id, db_session=db_session
        )

        # Index Attempts are cleaned up as well when the cc-pair is deleted so the logic in this
        # function is correct. The unique_cc_indexings are specifically for the existing cc-pairs
        if unique_cc_indexings > cc_pair_count:
            logger.error("More unique indexings than cc pairs, should not occur")

        if cc_pair_count == 0 or cc_pair_count == unique_cc_indexings:
            return _perform_index_swap(
                db_session=db_session,
                new_search_settings=new_search_settings,
                all_cc_pairs=all_cc_pairs,
            )

        return None

    # ACTIVE_ONLY: Wait for only non-paused connectors to complete
    elif switchover_type == SwitchoverType.ACTIVE_ONLY:
        active_cc_pairs = [
            cc_pair
            for cc_pair in swap_counted_cc_pairs
            if cc_pair.status != ConnectorCredentialPairStatus.PAUSED
        ]
        active_cc_pair_count = max(len(active_cc_pairs) - 1, 0)

        unique_active_cc_indexings = (
            count_unique_active_cc_pairs_with_successful_index_attempts(
                search_settings_id=new_search_settings.id, db_session=db_session
            )
        )

        if unique_active_cc_indexings > active_cc_pair_count:
            logger.error(
                "More unique active indexings than active cc pairs, should not occur"
            )

        if (
            active_cc_pair_count == 0
            or active_cc_pair_count == unique_active_cc_indexings
        ):
            return _perform_index_swap(
                db_session=db_session,
                new_search_settings=new_search_settings,
                all_cc_pairs=all_cc_pairs,
            )

        return None

    logger.error("Unknown switchover_type: %s", switchover_type)
    return None
