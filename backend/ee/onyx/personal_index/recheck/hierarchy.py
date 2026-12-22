"""The personal index re-check for hierarchy nodes and node document lists.

Hierarchy browsing and the agent folder picker read nodes from Postgres, not
chunks, so the retrieval re-check does not see them. A node whose only grant
to the user is the user's own user pair is shown only when the source
answers GRANTED with the user's token. It uses the retrieval re-check's
cache (the recheck_node key), time budget and outcomes. Every other outcome
hides the node (fail closed). A REVOKED answer goes to the node revoke task,
which removes the pair's claim off the request path.

A folder in an agent's knowledge only narrows a search: it is an AND clause
next to the access filter and grants nothing. So this check only decides what
the user sees in the hierarchy API."""

import time
from collections import defaultdict
from collections.abc import Sequence
from functools import partial
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from ee.onyx.db.hierarchy import (
    UserPairNodeClaim,
    get_fail_closed_node_ids,
    get_outright_granted_node_ids,
    get_pair_ids_claiming_node,
    get_sync_check_node_claims,
    get_user_pair_node_claims,
)
from ee.onyx.db.personal_index_recheck import get_connectors_for_recheck
from ee.onyx.personal_index.check_target import CheckKind, CheckTarget
from ee.onyx.personal_index.recheck.cache import (
    cache_after_credential_errors,
    get_cached_results,
)
from ee.onyx.personal_index.recheck.filters import (
    get_excluded_document_ids_for_search,
)
from ee.onyx.personal_index.recheck.notices import (
    DroppedDocument,
    NoticeConnector,
    build_recheck_notices,
)
from ee.onyx.personal_index.recheck.run import (
    SourceAnswer,
    recheck_deadline,
    recheck_document_ids,
    report_rejected_targets,
    run_source_checks,
    target_token_source,
)
from ee.onyx.personal_index.recheck.selection import (
    connection_target,
    select_check_targets,
)
from ee.onyx.personal_index.revocation import (
    handle_revoked_hierarchy_nodes,
    recheck_node_cache_key,
)
from onyx.access.hierarchy_access import get_user_external_group_ids
from onyx.access.personal_index_gate import personal_index_recheck_needed
from onyx.cache.factory import get_cache_backend
from onyx.connectors.interfaces import PermissionRecheckConnector
from onyx.connectors.personal_index.build import build_recheck_connector
from onyx.connectors.personal_index.models import AccessResult
from onyx.context.search.models import RecheckNotice, RecheckNoticeReason
from onyx.db.enums import HierarchyNodeType
from onyx.db.hierarchy import get_hierarchy_node_by_id
from onyx.db.integration_connection import get_connection
from onyx.db.models import Connector, HierarchyNode, User
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()


class _NodeBatch(BaseModel):
    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    target: CheckTarget
    connector: PermissionRecheckConnector
    raw_node_ids: list[str]


def _target(claim: UserPairNodeClaim, kind: CheckKind) -> CheckTarget:
    if claim.integration_id is None:
        # ck_connector_per_user_integration: a template has an integration.
        raise RuntimeError(
            f"Bug: user pair {claim.cc_pair_id} is on connector {claim.connector_id}, which has no integration"
        )
    return CheckTarget(
        kind=kind,
        connector_id=claim.connector_id,
        integration_id=claim.integration_id,
        cc_pair_id=claim.cc_pair_id,
        credential_id=claim.credential_id,
    )


def _node_targets(
    claims: Sequence[UserPairNodeClaim],
) -> dict[int, tuple[CheckTarget, str]]:
    """node id -> (target, raw node id). The first claim that is not hidden
    from chat wins. A node that only hidden pairs claim is HIDDEN: it drops
    with no source call, as a hidden pair's chunks do."""
    claims_by_node: dict[int, list[UserPairNodeClaim]] = defaultdict(list)
    for claim in claims:
        claims_by_node[claim.hierarchy_node_id].append(claim)
    targets: dict[int, tuple[CheckTarget, str]] = {}
    for node_id, node_claims in claims_by_node.items():
        visible = [claim for claim in node_claims if not claim.hidden_from_chat]
        if visible:
            targets[node_id] = (
                _target(visible[0], CheckKind.USER_PAIR),
                visible[0].raw_node_id,
            )
        else:
            targets[node_id] = (
                _target(node_claims[0], CheckKind.HIDDEN),
                node_claims[0].raw_node_id,
            )
    return targets


class _NodeDecisions(BaseModel):
    hidden_node_ids: set[int] = Field(default_factory=set)
    dropped: list[DroppedDocument] = Field(default_factory=list)
    revoked_by_pair: dict[int, list[int]] = Field(default_factory=dict)

    def hide(
        self, node_id: int, target: CheckTarget, reason: RecheckNoticeReason | None
    ) -> None:
        self.hidden_node_ids.add(node_id)
        if reason is not None:
            # A node notice counts nodes; the node id stands in the document
            # id field.
            self.dropped.append(
                DroppedDocument(target=target, reason=reason, document_id=str(node_id))
            )


def _targets_to_check(
    db_session: Session, user: User, nodes: list[HierarchyNode]
) -> tuple[dict[int, tuple[CheckTarget, str]], set[int]]:
    """The nodes that the re-check decides (``get_fail_closed_node_ids``) and
    that nothing grants the user outright, as for documents:

    - node id -> (target, raw node id) when a grant needs the source: the
      user's own user pair claims the node (USER_PAIR, or HIDDEN), or only a
      synced node ACL through connectors with a search-time check grants it
      (SYNC_CHECK; HIDDEN for the anonymous user);
    - the ids of the other such nodes: no pair grants them to the user now
      (for example a stale ACL, or the user's own pair is DELETING). The
      caller hides them with no call (fail closed, as
      ``CheckSelection.ungranted``).

    A node in neither keeps the access that the hierarchy filter gave it."""
    # Most users have no user pair and most deployments no search-time
    # check: this query is then the only cost.
    decided = get_fail_closed_node_ids(db_session, {node.id for node in nodes}, user.id)
    if not decided:
        return {}, set()
    external_group_ids = get_user_external_group_ids(db_session, user)
    outright_node_ids = get_outright_granted_node_ids(
        db_session, decided, user.id, user.email, external_group_ids
    )
    targets = _node_targets(
        [
            claim
            for claim in get_user_pair_node_claims(db_session, decided, user.id)
            if claim.hierarchy_node_id not in outright_node_ids
        ]
    )
    rest = decided - outright_node_ids - targets.keys()
    kind = CheckKind.HIDDEN if user.is_anonymous else CheckKind.SYNC_CHECK
    for sync_claim in get_sync_check_node_claims(
        db_session, rest, user.id, user.email, external_group_ids
    ):
        if sync_claim.hierarchy_node_id in targets:
            continue
        targets[sync_claim.hierarchy_node_id] = (
            connection_target(kind, sync_claim.connector_id, sync_claim.integration_id),
            sync_claim.raw_node_id,
        )
    return targets, rest - targets.keys()


def _build_node_connectors(
    db_session: Session,
    connectors: dict[int, Connector],
    targets: set[CheckTarget],
    user_id: UUID,
    tenant_id: str,
) -> tuple[dict[CheckTarget, PermissionRecheckConnector], set[CheckTarget]]:
    """One re-check connector per checked target, and the SYNC_CHECK targets
    whose integration the user has no connection on. A target whose
    connector cannot be built is left out: its nodes are UNKNOWN."""
    built: dict[CheckTarget, PermissionRecheckConnector] = {}
    not_connected: set[CheckTarget] = set()
    for target in targets:
        if target.kind == CheckKind.HIDDEN or target.connector_id not in connectors:
            continue
        if target.kind == CheckKind.SYNC_CHECK and (
            get_connection(db_session, target.integration_id, user_id) is None
        ):
            not_connected.add(target)
            continue
        try:
            built[target] = build_recheck_connector(
                connectors[target.connector_id],
                target_token_source(target, user_id, tenant_id),
            )
        except Exception:
            logger.exception(
                "Personal index node re-check: could not build the re-check connector for connector %s",
                target.connector_id,
            )
    return built, not_connected


def _plan_batches(
    checked: dict[CheckTarget, dict[int, tuple[str, str]]],
    known: dict[str, AccessResult],
    recheck_connectors: dict[CheckTarget, PermissionRecheckConnector],
) -> list[_NodeBatch]:
    batches: list[_NodeBatch] = []
    for target, keys in checked.items():
        connector = recheck_connectors[target]
        pending = list(
            dict.fromkeys(raw for key, raw in keys.values() if key not in known)
        )
        size = max(type(connector).recheck_batch_size, 1)
        batches.extend(
            _NodeBatch(
                target=target, connector=connector, raw_node_ids=pending[i : i + size]
            )
            for i in range(0, len(pending), size)
        )
    return batches


def _read_answers(
    batches: Sequence[_NodeBatch],
    answers: Sequence[SourceAnswer | None],
    user_id: UUID,
) -> tuple[dict[str, AccessResult], set[CheckTarget]]:
    """The fresh answer per cache key, and the targets with a credential
    error."""
    credential_error_targets: set[CheckTarget] = set()
    fresh: dict[str, AccessResult] = {}
    for batch, answer in zip(batches, answers, strict=True):
        if answer is not None and answer.credential_error:
            credential_error_targets.add(batch.target)
            continue
        results = answer.results if answer is not None else {}
        for raw_node_id in batch.raw_node_ids:
            key = recheck_node_cache_key(
                batch.target.connector_id, user_id, raw_node_id
            )
            fresh[key] = results.get(raw_node_id, AccessResult.UNKNOWN)
    return fresh, credential_error_targets


def _decide_checked(
    decisions: _NodeDecisions,
    checked: dict[CheckTarget, dict[int, tuple[str, str]]],
    fresh: dict[str, AccessResult],
    known: dict[str, AccessResult],
    credential_error_targets: set[CheckTarget],
) -> None:
    for target, keys in checked.items():
        for node_id, (key, _raw) in keys.items():
            if target in credential_error_targets:
                decisions.hide(node_id, target, RecheckNoticeReason.CREDENTIAL_ERROR)
                # Another batch of the target can have answered REVOKED.
                if fresh.get(key) == AccessResult.REVOKED and target.cc_pair_id:
                    decisions.revoked_by_pair.setdefault(target.cc_pair_id, []).append(
                        node_id
                    )
                continue
            result = fresh.get(key) or known.get(key, AccessResult.UNKNOWN)
            if result == AccessResult.GRANTED:
                continue
            if result == AccessResult.REVOKED:
                decisions.hide(node_id, target, RecheckNoticeReason.REVOKED)
                # Also a cached answer: its pending key stops a second task,
                # and a send that failed is tried again.
                if target.cc_pair_id is not None:
                    decisions.revoked_by_pair.setdefault(target.cc_pair_id, []).append(
                        node_id
                    )
                continue
            decisions.hide(node_id, target, RecheckNoticeReason.UNKNOWN)


def recheck_hierarchy_nodes(
    db_session: Session, user: User, nodes: list[HierarchyNode]
) -> tuple[list[HierarchyNode], list[RecheckNotice]]:
    """Nodes whose only grant is the user's user pair are checked with
    check_hierarchy_node_access, with the retrieval re-check's cache
    (recheck_node key), budget and outcomes:

    - GRANTED: keep, cache.
    - REVOKED: hide, cache, handle_revoked_hierarchy_nodes (also for a
      cached answer: the pending key stops a second task), REVOKED notice.
    - UNKNOWN, missing from the answer, other error, past the budget, or no
      re-check connector: hide, UNKNOWN notice. Not cached.
    - Credential error: hide every node of that pair, also cached ones,
      CREDENTIAL_ERROR notice.
    - Only the user's hidden pairs claim the node: hide, no call, no notice.
    - A synced node ACL that only connectors with a search-time check grant
      (SYNC_CHECK) is checked the same way, with the user's own connection;
      no connection hides it with a NOT_CONNECTED notice.
    - The user's own user pair, a content pair or a pair of a connector with
      a search-time check claims the node, and no pair grants it to the user
      now: hide, no call, no notice.

    Other nodes are kept. Keeps the input order. A notice counts nodes, not
    documents.

    The personal-index flag does not gate this, as it does not gate the
    retrieval re-check."""
    if not nodes or not personal_index_recheck_needed(db_session):
        return nodes, []
    node_targets, ungranted = _targets_to_check(db_session, user, nodes)
    if not node_targets and not ungranted:
        return nodes, []
    tenant_id = get_current_tenant_id()
    targets = {target for target, _ in node_targets.values()}
    connectors = get_connectors_for_recheck(
        db_session, {target.connector_id for target in targets}
    )
    recheck_connectors, not_connected = _build_node_connectors(
        db_session, connectors, targets, user.id, tenant_id
    )

    decisions = _NodeDecisions(hidden_node_ids=set(ungranted))
    # target -> node id -> (cache key, raw node id)
    checked: dict[CheckTarget, dict[int, tuple[str, str]]] = defaultdict(dict)
    for node_id, (target, raw_node_id) in node_targets.items():
        if target.kind == CheckKind.HIDDEN or target.connector_id not in connectors:
            # A connector deleted during the request has no name for a notice.
            decisions.hide(node_id, target, None)
        elif target in not_connected:
            decisions.hide(node_id, target, RecheckNoticeReason.NOT_CONNECTED)
        elif target not in recheck_connectors:
            decisions.hide(node_id, target, RecheckNoticeReason.UNKNOWN)
        else:
            checked[target][node_id] = (
                recheck_node_cache_key(target.connector_id, user.id, raw_node_id),
                raw_node_id,
            )

    cache = get_cache_backend()
    known = get_cached_results(
        cache, {key for keys in checked.values() for key, _ in keys.values()}
    )
    batches = _plan_batches(checked, known, recheck_connectors)
    start = time.monotonic()
    deadline = recheck_deadline()
    answers = run_source_checks(
        [
            (
                partial(
                    batch.connector.check_hierarchy_node_access,
                    batch.raw_node_ids,
                    deadline_monotonic=deadline,
                ),
                len(batch.raw_node_ids),
            )
            for batch in batches
        ]
    )
    elapsed = time.monotonic() - start
    fresh, credential_error_targets = _read_answers(batches, answers, user.id)
    report_rejected_targets(
        (
            (batch.target, answer)
            for batch, answer in zip(batches, answers, strict=True)
        ),
        user.id,
        deadline,
    )
    cache_after_credential_errors(
        cache,
        fresh,
        known,
        {
            key
            for target in credential_error_targets
            for key, _raw in checked[target].values()
        },
    )
    _decide_checked(decisions, checked, fresh, known, credential_error_targets)

    # Logs its errors and never raises: the nodes are hidden either way.
    for cc_pair_id, revoked_node_ids in decisions.revoked_by_pair.items():
        handle_revoked_hierarchy_nodes(tenant_id, user.id, cc_pair_id, revoked_node_ids)

    if batches or known:
        logger.info(
            "Personal index node re-check: %d nodes, %d cache hits, %d source checks in %d batches, %d hidden, %.2fs",
            len(node_targets),
            len(known),
            sum(len(batch.raw_node_ids) for batch in batches),
            len(batches),
            len(decisions.hidden_node_ids),
            elapsed,
        )
    kept = [node for node in nodes if node.id not in decisions.hidden_node_ids]
    notice_connectors = {
        connector_id: NoticeConnector(name=connector.name, source=connector.source)
        for connector_id, connector in connectors.items()
    }
    return kept, build_recheck_notices(decisions.dropped, notice_connectors)


def hidden_node_document_ids(
    db_session: Session,
    user: User,
    hierarchy_node_id: int,
    document_ids: list[str],
    notices: list[RecheckNotice],
) -> set[str]:
    """The documents of a node document list that the user must not see:

    - the user's exclusion set (the source said REVOKED in the last
      EXCLUSION_TTL_S);
    - documents whose pair rows grant the user nothing now, or that no pair
      holds any more (the ``ungranted`` and ``unlinked`` documents that the
      retrieval re-check drops: a stale document ACL can still match the
      user, and a cleanup can unlink a document after the route read the
      page);
    - documents whose only link to the user is the user's own user pair that
      is hidden from chat or grants nothing now (the HIDDEN target of the
      retrieval re-check);
    - documents whose only grant is the user's user pair when that pair does
      not claim the node (not for the SOURCE root). A shared document stores the parent that one reader
      saw (Drive lists only the parents a reader can see), so the stored
      parent can be a folder this user cannot read. Listing the document
      under it would show the user that folder;
    - documents that still need the source's answer (a user-pair-only
      document inside a folder the source confirmed, or a synced grant of a
      connector with a search-time check) and that the retrieval re-check
      does not keep. Appends its notices to ``notices``."""
    if not document_ids or not personal_index_recheck_needed(db_session):
        return set()
    excluded = set(get_excluded_document_ids_for_search(user) or []).intersection(
        document_ids
    )
    remaining = [
        document_id for document_id in document_ids if document_id not in excluded
    ]
    selection = select_check_targets(db_session, user, remaining)
    node = get_hierarchy_node_by_id(db_session, hierarchy_node_id)
    # The SOURCE root is not a folder: a document listed under it shows the
    # user no folder.
    needs_claim = node is None or node.node_type != HierarchyNodeType.SOURCE
    claiming_pair_ids = get_pair_ids_claiming_node(
        db_session,
        hierarchy_node_id,
        {
            target.cc_pair_id
            for target in selection.targets.values()
            if target.kind == CheckKind.USER_PAIR and target.cc_pair_id is not None
        },
    )
    hidden = (
        excluded
        | selection.unlinked
        | selection.ungranted
        | {
            document_id
            for document_id, target in selection.targets.items()
            if target.kind == CheckKind.HIDDEN
            or (
                target.kind == CheckKind.USER_PAIR
                and needs_claim
                and target.cc_pair_id not in claiming_pair_ids
            )
        }
    )
    to_check = [
        document_id for document_id in selection.targets if document_id not in hidden
    ]
    if not to_check:
        return hidden
    # The caller holds no row locks: the re-check can wait up to the budget.
    kept = recheck_document_ids(user, to_check, notices, db_session=db_session)
    return hidden | {document_id for document_id in to_check if document_id not in kept}
