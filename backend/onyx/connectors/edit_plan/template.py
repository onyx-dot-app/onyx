"""Edits of a personal index template: plan, then apply.

A template is one connector row that all its user pairs share, so an edit
writes the connector once and requests the follow-up work (restart,
re-index, prune, backfills) on every live user pair. The planner is the one
pair edits use. A template has no admin credential and a fixed access type,
so the planner sees a state whose credential and access never change.

Validation runs with the users' own credentials: on up to
TEMPLATE_VALIDATION_SAMPLE_SIZE user pairs while the admin waits, and as
background capability check runs on the other pairs after apply. Only a
validation that fails on every sampled pair blocks the edit, so one user's
expired sign-in does not block the admin.
"""

from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from onyx.access.access import source_should_fetch_permissions_during_indexing
from onyx.access.cc_pair_access import get_cc_pair_access_mode
from onyx.connectors.capability_checks.models import ProposedPairingValidation
from onyx.connectors.edit_plan.apply import (
    ensure_no_full_run_during_reindex,
    request_follow_up_work__no_commit,
    safe_retire_applied_plan,
)
from onyx.connectors.edit_plan.models import (
    AppliedTemplateEdit,
    CurrentPairState,
    EditPlanChoices,
    EditPlanInputs,
    ProposedPairState,
    ProposedTemplateState,
    StoredTemplateEditPlan,
    TemplateChildValidation,
)
from onyx.connectors.edit_plan.overrides import resolve_edit_steps
from onyx.connectors.edit_plan.planner import (
    compute_edit_plan,
    ensure_edit_is_plannable,
)
from onyx.connectors.edit_plan.store import (
    claim_edit_plan_for_apply,
    compute_base_state_hash,
    delete_template_edit_plan,
    ensure_base_state_matches,
    load_template_edit_plan,
    release_edit_plan_claim,
    save_template_edit_plan,
)
from onyx.connectors.exceptions import ConnectorValidationError, ValidationError
from onyx.connectors.factory import (
    credential_bound_fields_changed,
    source_prune_honors_indexing_start,
    source_supports_windowed_runs,
    validate_and_record_pairing,
    validate_connector_config,
    validate_proposed_pairing,
)
from onyx.connectors.personal_index.build import check_template_config
from onyx.context.search.models import CCPairAccessMode
from onyx.db.connector import (
    connector_by_name_source_exists,
    fetch_live_template_pairs,
    fetch_template,
    rename_template_user_pairs__no_commit,
    write_template_settings__no_commit,
)
from onyx.db.connector_edit_requests import (
    has_restartable_attempt,
    has_scoped_backfill_outstanding,
    lock_cc_pair_for_edit__no_commit,
    reactivate_invalid_cc_pair__no_commit,
)
from onyx.db.document import get_document_counts_for_cc_pairs
from onyx.db.enums import (
    AccessType,
    CapabilityCheckTrigger,
    ConnectorCredentialPairStatus,
)
from onyx.db.models import Connector, ConnectorCredentialPair, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.documents.models import ConnectorCredentialPairIdentifier

TEMPLATE_VALIDATION_SAMPLE_SIZE = 3

_PLAN_NOT_FOUND_MESSAGE = "The edit plan does not exist or has expired."
# The planner compares the credential of the two states. A template has no
# admin credential (each user pair has its own), and both states carry this
# same value, so the planner never plans a credential step. It is never
# stored on a pair or read as a credential ID.
_NO_TEMPLATE_CREDENTIAL = 0


def _template_or_error(db_session: Session, connector_id: int) -> Connector:
    template = fetch_template(db_session, connector_id)
    if template is None:
        raise OnyxError(
            OnyxErrorCode.CONNECTOR_NOT_FOUND,
            f"Personal index template {connector_id} does not exist.",
        )
    if template.deleting_at is not None:
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            f"Personal index template {connector_id} is being deleted.",
        )
    return template


def _current_state(template: Connector) -> CurrentPairState:
    """The template in the shape the planner reads (see
    ``_NO_TEMPLATE_CREDENTIAL``). Its cc_pair_id is the connector ID, for the
    planner's messages only."""
    return CurrentPairState(
        cc_pair_id=template.id,
        connector_id=template.id,
        status=ConnectorCredentialPairStatus.ACTIVE,
        source=template.source,
        input_type=template.input_type,
        connector_specific_config=template.connector_specific_config,
        access_type=AccessType.PERSONAL,
        credential_id=_NO_TEMPLATE_CREDENTIAL,
        indexing_start=template.indexing_start,
        name=template.name,
        refresh_freq=template.refresh_freq,
        prune_freq=template.prune_freq,
        check_freq=template.check_freq,
    )


def _proposed_state(
    current: CurrentPairState, proposed: ProposedTemplateState
) -> ProposedPairState:
    return ProposedPairState(
        source=current.source,
        input_type=current.input_type,
        connector_specific_config=proposed.connector_specific_config,
        access_type=AccessType.PERSONAL,
        credential_id=_NO_TEMPLATE_CREDENTIAL,
        indexing_start=proposed.indexing_start,
        name=proposed.name,
        refresh_freq=proposed.refresh_freq,
        prune_freq=proposed.prune_freq,
        check_freq=proposed.check_freq,
    )


def _sample(
    pairs: list[ConnectorCredentialPair],
) -> list[ConnectorCredentialPair]:
    """``pairs`` comes healthy first (``fetch_live_template_pairs``)."""
    return pairs[:TEMPLATE_VALIDATION_SAMPLE_SIZE]


def _validate_on_sample(
    db_session: Session,
    *,
    current: CurrentPairState,
    proposed: ProposedPairState,
    sample: list[ConnectorCredentialPair],
    user_id: UUID,
) -> list[TemplateChildValidation]:
    """Each call commits ``db_session`` before it calls the source."""
    sample_ids = [(pair.id, pair.credential) for pair in sample]
    return [
        TemplateChildValidation(
            cc_pair_id=cc_pair_id,
            validation=validate_proposed_pairing(
                db_session,
                connector_id=current.connector_id,
                cc_pair_id=cc_pair_id,
                source=current.source,
                input_type=current.input_type,
                connector_specific_config=proposed.connector_specific_config,
                credential=credential,
                access_type=AccessType.PERSONAL,
                user_id=user_id,
            ),
        )
        for cc_pair_id, credential in sample_ids
    ]


def _plan_validation(
    child_validations: list[TemplateChildValidation],
) -> ProposedPairingValidation | None:
    """The validation the plan shows: a passing one when any sampled pair
    passes, else the first failure."""
    for child in child_validations:
        if not child.validation.blocks_pairing:
            return child.validation
    return child_validations[0].validation if child_validations else None


def _refuse_credential_bound_change(
    current: CurrentPairState, proposed: ProposedPairState, has_live_pairs: bool
) -> None:
    """Each user pair holds its user's own credential. A change to a
    credential-bound value (a tenant, a site URL) would send every user's
    token to a new place, so it needs a new template."""
    if not has_live_pairs:
        return
    changed = credential_bound_fields_changed(
        current.source,
        current.connector_specific_config,
        proposed.connector_specific_config,
    )
    if changed:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "These settings cannot change on a template that users have "
            f"connected: {', '.join(changed)}. Create a new template.",
        )


def plan_template_edit(
    db_session: Session,
    *,
    connector_id: int,
    proposed: ProposedTemplateState,
    user: User,
) -> StoredTemplateEditPlan:
    """Computes and stores the plan for moving the template to ``proposed``.
    The caller authorizes the user (full admins only).

    Raises:
        OnyxError: The template does not exist or is being deleted, the edit
            cannot be planned, the config does not match the source's
            config model, or the connector refuses the config with the
            template's integration (``check_template_config``).
    """
    template = _template_or_error(db_session, connector_id)
    current = _current_state(template)
    proposed_pair = _proposed_state(current, proposed)
    ensure_edit_is_plannable(current, proposed_pair)
    config_changed = (
        proposed_pair.connector_specific_config != current.connector_specific_config
    )
    pairs = fetch_live_template_pairs(db_session, connector_id)
    if config_changed:
        _refuse_credential_bound_change(current, proposed_pair, bool(pairs))
        try:
            validate_connector_config(
                current.source, proposed_pair.connector_specific_config
            )
            if template.integration_id is None:
                raise RuntimeError(f"Bug: template {connector_id} has no integration.")
            check_template_config(
                current.source,
                current.input_type,
                proposed_pair.connector_specific_config,
                template.integration_id,
            )
        except (ValueError, ConnectorValidationError) as e:
            # pydantic.ValidationError is a ValueError.
            raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(e)) from e

    pair_ids = [pair.id for pair in pairs]
    identifiers = [
        ConnectorCredentialPairIdentifier(
            connector_id=connector_id, credential_id=pair.credential_id
        )
        for pair in pairs
    ]
    child_validations = (
        _validate_on_sample(
            db_session,
            current=current,
            proposed=proposed_pair,
            sample=_sample(pairs),
            user_id=user.id,
        )
        if config_changed
        else []
    )
    now = datetime.now(timezone.utc)
    inputs = EditPlanInputs(
        supports_windowed_runs=source_supports_windowed_runs(current.source),
        prune_honors_indexing_start=source_prune_honors_indexing_start(current.source),
        fetches_permissions_during_indexing=(
            source_should_fetch_permissions_during_indexing(current.source)
        ),
        access_filter_enforced=(
            get_cc_pair_access_mode(db_session) == CCPairAccessMode.ENFORCE
        ),
        attempt_running=any(
            has_restartable_attempt(db_session, cc_pair_id) for cc_pair_id in pair_ids
        ),
        scoped_backfill_outstanding=any(
            has_scoped_backfill_outstanding(db_session, cc_pair_id)
            for cc_pair_id in pair_ids
        ),
        indexed_document_count=sum(
            count
            for _, _, count in get_document_counts_for_cc_pairs(db_session, identifiers)
        ),
        now=now,
        validation=_plan_validation(child_validations),
    )
    stored = StoredTemplateEditPlan(
        plan_id=uuid4(),
        connector_id=connector_id,
        user_id=user.id,
        base_state_hash=compute_base_state_hash(current),
        proposed=proposed,
        plan=compute_edit_plan(current, proposed_pair, inputs),
        child_validations=child_validations,
        created_at=now,
    )
    save_template_edit_plan(stored)
    return stored


def load_template_plan_for_user(
    plan_id: UUID, connector_id: int, user: User
) -> StoredTemplateEditPlan:
    """Raises ``OnyxError`` (NOT_FOUND) when the plan expired, belongs to
    another template, or was computed by another user."""
    stored = load_template_edit_plan(plan_id, connector_id)
    if stored is None or stored.user_id != user.id:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, _PLAN_NOT_FOUND_MESSAGE)
    return stored


def _validate_before_apply(
    db_session: Session,
    *,
    current: CurrentPairState,
    proposed: ProposedPairState,
    sample: list[ConnectorCredentialPair],
    user_id: UUID,
) -> list[int]:
    """Validates the proposed config on the sampled pairs and records each
    outcome as that pair's report. Returns the IDs of the pairs that passed.

    Raises:
        OnyxError: INVALID_INPUT when every sampled pair fails.
    """
    passed: list[int] = []
    errors: list[str] = []
    for cc_pair_id, credential in [(pair.id, pair.credential) for pair in sample]:
        try:
            if validate_and_record_pairing(
                db_session,
                connector_id=current.connector_id,
                cc_pair_id=cc_pair_id,
                source=current.source,
                input_type=current.input_type,
                connector_specific_config=proposed.connector_specific_config,
                credential=credential,
                access_type=AccessType.PERSONAL,
                enforce_creation=False,
                trigger=CapabilityCheckTrigger.CONNECTOR_CONFIG_UPDATE,
                user_id=user_id,
            ):
                passed.append(cc_pair_id)
            else:
                errors.append(f"user pair {cc_pair_id}: a required check failed")
        except ValidationError as e:
            errors.append(f"user pair {cc_pair_id}: {e}")
    if sample and not passed:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Connector validation failed on every sampled user pair: "
            + "; ".join(errors),
        )
    return passed


def apply_template_edit(
    db_session: Session,
    *,
    stored: StoredTemplateEditPlan,
    choices: EditPlanChoices,
    user: User,
) -> AppliedTemplateEdit:
    """Applies ``stored`` with the admin's ``choices`` and commits. Single
    use, as ``apply_connector_edit``. The caller does the work that must follow
    the commit: revoke the restarted attempts, wake the indexing beat, and
    start the background checks of ``background_check_cc_pair_ids``.

    Raises:
        OnyxError: EDIT_PLAN_STALE when the template changed after planning;
            INVALID_INPUT for invalid choices or settings, or a validation
            that fails on every sampled pair; NOT_FOUND when another apply
            used the plan; CONFLICT while another apply of the plan runs, or
            for a template being deleted. Nothing is written then.
    """
    if not claim_edit_plan_for_apply(stored.plan_id):
        raise OnyxError(OnyxErrorCode.CONFLICT, "This edit plan is being applied.")
    try:
        applied = _apply_claimed_template_plan(
            db_session, stored=stored, choices=choices, user=user
        )
    except Exception:
        release_edit_plan_claim(stored.plan_id)
        raise
    safe_retire_applied_plan(stored.plan_id, delete_template_edit_plan)
    return applied


def _apply_claimed_template_plan(
    db_session: Session,
    *,
    stored: StoredTemplateEditPlan,
    choices: EditPlanChoices,
    user: User,
) -> AppliedTemplateEdit:
    connector_id = stored.connector_id
    current = _current_state(_template_or_error(db_session, connector_id))
    proposed = _proposed_state(current, stored.proposed)
    ensure_edit_is_plannable(current, proposed)
    ensure_base_state_matches(stored.base_state_hash, current)
    steps = resolve_edit_steps(stored.plan, choices)
    ensure_no_full_run_during_reindex(db_session, steps)
    config_changed = (
        proposed.connector_specific_config != current.connector_specific_config
    )
    sample_ids: list[int] = []
    passed_ids: list[int] = []
    if config_changed:
        live_pairs = fetch_live_template_pairs(db_session, connector_id)
        _refuse_credential_bound_change(current, proposed, bool(live_pairs))
        sample = _sample(live_pairs)
        sample_ids = [pair.id for pair in sample]
        passed_ids = _validate_before_apply(
            db_session,
            current=current,
            proposed=proposed,
            sample=sample,
            user_id=user.id,
        )

    try:
        # Lock order: the template row, then its pairs by ID. A connect takes
        # the template row first too.
        template = fetch_template(db_session, connector_id, for_update=True)
        if template is None or template.deleting_at is not None:
            raise OnyxError(
                OnyxErrorCode.CONFLICT,
                f"Personal index template {connector_id} is being deleted.",
            )
        if load_template_edit_plan(stored.plan_id, connector_id) is None:
            raise OnyxError(OnyxErrorCode.NOT_FOUND, _PLAN_NOT_FOUND_MESSAGE)
        current = _current_state(template)
        ensure_base_state_matches(stored.base_state_hash, current)
        cc_pair_ids = sorted(
            pair.id for pair in fetch_live_template_pairs(db_session, connector_id)
        )
        # A user may have connected since the check above.
        if config_changed:
            _refuse_credential_bound_change(current, proposed, bool(cc_pair_ids))
        # Each lock expires the session, so take them all before any write.
        for cc_pair_id in cc_pair_ids:
            lock_cc_pair_for_edit__no_commit(db_session, cc_pair_id)
        template = fetch_template(db_session, connector_id)
        if template is None:
            raise RuntimeError(f"Bug: locked template {connector_id} is gone.")
        if proposed.name != current.name and connector_by_name_source_exists(
            proposed.name, template.source, db_session
        ):
            raise OnyxError(
                OnyxErrorCode.CONFLICT,
                f"A {template.source.value} connector named {proposed.name!r} exists.",
            )
        try:
            write_template_settings__no_commit(
                template,
                connector_specific_config=proposed.connector_specific_config,
                indexing_start=proposed.indexing_start,
                name=proposed.name,
                refresh_freq=proposed.refresh_freq,
                prune_freq=proposed.prune_freq,
                check_freq=proposed.check_freq,
            )
        except ValueError as e:
            raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(e)) from e
        if proposed.name != current.name:
            rename_template_user_pairs__no_commit(
                db_session, connector_id, proposed.name
            )
        db_session.flush()

        task_ids: list[str] = []
        for cc_pair_id in cc_pair_ids:
            task_ids.extend(
                request_follow_up_work__no_commit(
                    db_session,
                    cc_pair_id,
                    current=current,
                    proposed=proposed,
                    field_changes=stored.plan.field_changes,
                    steps=steps,
                )
            )
        reactivated = [
            cc_pair_id
            for cc_pair_id in passed_ids
            if cc_pair_id in cc_pair_ids
            and reactivate_invalid_cc_pair__no_commit(db_session, cc_pair_id)
        ]
        db_session.commit()
    except Exception:
        db_session.rollback()
        raise

    return AppliedTemplateEdit(
        steps=steps,
        cc_pair_ids=cc_pair_ids,
        restarted_task_ids=task_ids,
        background_check_cc_pair_ids=(
            [cc_pair_id for cc_pair_id in cc_pair_ids if cc_pair_id not in sample_ids]
            if config_changed
            else []
        ),
        reactivated_cc_pair_ids=reactivated,
    )
