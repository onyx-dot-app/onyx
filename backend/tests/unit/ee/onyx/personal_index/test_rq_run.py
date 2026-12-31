"""run_personal_index_recheck outcomes with the database, cache and source
replaced: cache, access keys, batch size, time budget, credential errors,
notices, and that the rollout flag never skips the check."""

import threading
import time
from collections.abc import Generator, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from ee.onyx.personal_index.check_target import CheckKind, CheckTarget
from ee.onyx.personal_index.recheck.run import (
    SourceAnswer,
    recheck_document_ids,
    report_rejected_targets,
    run_personal_index_recheck,
    run_source_checks,
)
from ee.onyx.personal_index.recheck.selection import CheckSelection
from ee.onyx.personal_index.revocation import recheck_document_cache_key
from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import CredentialExpiredError
from onyx.connectors.interfaces import PermissionRecheckConnector
from onyx.connectors.personal_index.models import (
    AccessResult,
    DocumentAccessCheck,
    RecheckAnswers,
)
from onyx.connectors.personal_index.token_source import (
    IntegrationTokenSource,
    RejectedTokenKind,
    TokenRefreshPendingError,
)
from onyx.context.search.models import (
    InferenceChunk,
    RecheckNotice,
    RecheckNoticeReason,
)
from onyx.db.enums import IntegrationConnectionStatus
from tests.unit.fakes import FakeCache

_MODULE = "ee.onyx.personal_index.recheck.run"
_TARGET = CheckTarget(
    kind=CheckKind.USER_PAIR,
    connector_id=1,
    integration_id=7,
    cc_pair_id=10,
    credential_id=110,
)


def _chunk(
    doc_id: str,
    chunk_id: int = 0,
    source: DocumentSource = DocumentSource.MOCK_CONNECTOR,
    is_federated: bool = False,
) -> InferenceChunk:
    return InferenceChunk(
        document_id=doc_id,
        chunk_id=chunk_id,
        is_federated=is_federated,
        content=f"{doc_id} content",
        source_type=source,
        semantic_identifier=doc_id,
        title=doc_id,
        boost=1,
        score=1.0,
        hidden=False,
        metadata={},
        match_highlights=[],
        doc_summary="",
        chunk_context="",
        updated_at=None,
        image_file_id=None,
        source_links={},
        section_continuation=False,
        blurb=doc_id,
    )


class _Source(PermissionRecheckConnector):
    answers: ClassVar[dict[str, AccessResult]] = {}
    calls: ClassVar[list[list[str]]] = []
    deadlines: ClassVar[list[float | None]] = []
    raise_error: ClassVar[Exception | None] = None
    delay_s: ClassVar[float] = 0.0
    recheck_batch_size: ClassVar[int] = 100

    def load_credentials(self, credentials: dict[str, Any]) -> None:  # noqa: ARG002
        raise RuntimeError("not used")

    def set_integration_token_source(
        self, token_source: IntegrationTokenSource
    ) -> None:
        pass

    def check_document_access(
        self,
        checks: Sequence[DocumentAccessCheck],
        *,
        deadline_monotonic: float | None = None,
    ) -> dict[str, AccessResult]:
        type(self).calls.append([check.document_id for check in checks])
        type(self).deadlines.append(deadline_monotonic)
        if self.delay_s:
            time.sleep(self.delay_s)  # test-flakes: allow a slow source
        if self.raise_error is not None:
            raise self.raise_error
        return {
            check.document_id: self.answers[check.document_id]
            for check in checks
            if check.document_id in self.answers
        }

    def check_hierarchy_node_access(
        self,
        raw_node_ids: Sequence[str],
        *,
        deadline_monotonic: float | None = None,  # noqa: ARG002
    ) -> dict[str, AccessResult]:
        raise NotImplementedError


@dataclass
class Env:
    cache: FakeCache
    select: MagicMock
    handle_revoked: MagicMock
    user: MagicMock
    get_window: MagicMock
    get_connection: MagicMock
    report_rejected: MagicMock

    def selection(
        self,
        *doc_ids: str,
        kind: CheckKind = CheckKind.USER_PAIR,
        unlinked: frozenset[str] = frozenset(),
        ungranted: frozenset[str] = frozenset(),
    ) -> None:
        target = _TARGET.model_copy(update={"kind": kind})
        self.select.return_value = CheckSelection(
            unlinked=set(unlinked),
            ungranted=set(ungranted),
            targets=dict.fromkeys(doc_ids, target),
            checks={
                doc_id: DocumentAccessCheck(document_id=doc_id) for doc_id in doc_ids
            },
        )


@pytest.fixture
def env() -> Generator[Env, None, None]:
    _Source.answers = {}
    _Source.calls = []
    _Source.deadlines = []
    _Source.raise_error = None
    _Source.delay_s = 0.0
    connector_row = MagicMock()
    connector_row.name = "Team Drive"
    connector_row.source = DocumentSource.MOCK_CONNECTOR
    connector_row.integration_id = 7
    cache = FakeCache()
    user = MagicMock()
    user.id = uuid4()
    user.is_anonymous = False
    with (
        patch(f"{_MODULE}.get_session_with_current_tenant"),
        patch(f"{_MODULE}.get_current_tenant_id", return_value="public"),
        patch(f"{_MODULE}.personal_index_recheck_needed", return_value=True),
        patch(f"{_MODULE}.select_check_targets") as select,
        patch(f"{_MODULE}.get_connectors_for_recheck", return_value={1: connector_row}),
        patch(
            f"{_MODULE}.build_recheck_connector",
            side_effect=lambda _connector, _token: _Source(),
        ),
        patch(f"{_MODULE}.get_cache_backend", return_value=cache),
        patch(f"{_MODULE}.handle_revoked") as handle_revoked,
        patch(f"{_MODULE}.get_window_content_pair_ids", return_value={}) as get_window,
        patch(f"{_MODULE}.get_connection") as get_connection,
        patch(f"{_MODULE}.credential_connection_id", return_value=55),
        patch(f"{_MODULE}.user_connection_id", return_value=56),
        patch(f"{_MODULE}.report_rejected_token") as report_rejected,
    ):
        get_connection.return_value.status = IntegrationConnectionStatus.CONNECTED
        yield Env(
            cache=cache,
            select=select,
            handle_revoked=handle_revoked,
            user=user,
            get_window=get_window,
            get_connection=get_connection,
            report_rejected=report_rejected,
        )


def _notice(reason: RecheckNoticeReason, count: int | None) -> RecheckNotice:
    return RecheckNotice(
        source=DocumentSource.MOCK_CONNECTOR,
        connector_id=1,
        connector_name="Team Drive",
        integration_id=7,
        reason=reason,
        document_count=count,
    )


def test_no_target_keeps_everything(env: Env) -> None:
    env.selection()
    chunks = [_chunk("a"), _chunk("b")]

    assert run_personal_index_recheck(chunks, env.user, []) == chunks
    assert _Source.calls == []


def test_outcomes_keep_order_and_add_notices(env: Env) -> None:
    env.selection("granted", "revoked", "unknown")
    _Source.answers = {
        "granted": AccessResult.GRANTED,
        "revoked": AccessResult.REVOKED,
    }
    chunks = [
        _chunk("public"),
        _chunk("revoked"),
        _chunk("granted", 1),
        _chunk("unknown"),
        _chunk("granted", 0),
    ]
    notices: list[RecheckNotice] = []

    result = run_personal_index_recheck(chunks, env.user, notices)

    assert result == [chunks[0], chunks[2], chunks[4]]
    assert sorted(notices, key=lambda n: n.reason) == sorted(
        [
            _notice(RecheckNoticeReason.REVOKED, 1),
            _notice(RecheckNoticeReason.UNKNOWN, 1),
        ],
        key=lambda n: n.reason,
    )
    env.handle_revoked.assert_called_once_with(
        "public", env.user.id, [(_TARGET, "revoked")]
    )
    # Only GRANTED and REVOKED are cached.
    key = lambda doc_id: recheck_document_cache_key(1, env.user.id, doc_id)  # noqa: E731
    assert env.cache.get(key("granted")) == b"GRANTED"
    assert env.cache.get(key("revoked")) == b"REVOKED"
    assert env.cache.get(key("unknown")) is None


def test_cached_answers_need_no_call_and_hand_revoked_to_the_handler(
    env: Env,
) -> None:
    """A cached REVOKED goes to handle_revoked again: its pending key stops a
    second task, and a send that failed is tried again."""
    env.selection("granted", "revoked")
    _Source.answers = {
        "granted": AccessResult.GRANTED,
        "revoked": AccessResult.REVOKED,
    }
    run_personal_index_recheck([_chunk("granted"), _chunk("revoked")], env.user, [])
    env.handle_revoked.reset_mock()
    _Source.calls = []
    _Source.deadlines = []
    notices: list[RecheckNotice] = []

    result = run_personal_index_recheck(
        [_chunk("granted"), _chunk("revoked")], env.user, notices
    )

    assert [chunk.document_id for chunk in result] == ["granted"]
    assert _Source.calls == []
    assert notices == [_notice(RecheckNoticeReason.REVOKED, 1)]
    env.handle_revoked.assert_called_once_with(
        "public", env.user.id, [(_TARGET, "revoked")]
    )


def test_credential_error_drops_every_document_of_the_target(env: Env) -> None:
    env.selection("cached", "new")
    env.cache.set(recheck_document_cache_key(1, env.user.id, "cached"), "GRANTED")
    _Source.raise_error = CredentialExpiredError("expired")
    notices: list[RecheckNotice] = []

    result = run_personal_index_recheck(
        [_chunk("cached"), _chunk("new")], env.user, notices
    )

    assert result == []
    assert notices == [_notice(RecheckNoticeReason.CREDENTIAL_ERROR, 2)]
    env.handle_revoked.assert_called_once_with("public", env.user.id, [])


def test_a_refused_token_is_reported_once_for_its_connection(env: Env) -> None:
    """A credential error from the source hands the user's connection to
    report_rejected_token, so a revoked grant shows Reconnect."""
    env.selection("a", "b")
    _Source.raise_error = CredentialExpiredError("expired")

    run_personal_index_recheck([_chunk("a"), _chunk("b")], env.user, [])

    env.report_rejected.assert_called_once_with(
        "public", RejectedTokenKind.EXPIRED, connection_id=55
    )


def test_a_refresh_that_did_not_complete_is_not_reported(env: Env) -> None:
    env.selection("a")
    _Source.raise_error = TokenRefreshPendingError("pending")

    run_personal_index_recheck([_chunk("a")], env.user, [])

    env.report_rejected.assert_not_called()


class _PartlyExpiredSource(_Source):
    """One document per batch; the batch of "expired" fails on the token."""

    recheck_batch_size: ClassVar[int] = 1

    def check_document_access(
        self,
        checks: Sequence[DocumentAccessCheck],
        *,
        deadline_monotonic: float | None = None,
    ) -> dict[str, AccessResult]:
        if any(check.document_id == "expired" for check in checks):
            raise CredentialExpiredError("expired")
        return super().check_document_access(
            checks, deadline_monotonic=deadline_monotonic
        )


def test_a_revoked_answer_beside_a_credential_error_still_goes_to_the_handler(
    env: Env,
) -> None:
    env.selection("revoked", "expired")
    _Source.answers = {"revoked": AccessResult.REVOKED}

    with patch(
        f"{_MODULE}.build_recheck_connector",
        side_effect=lambda _connector, _token: _PartlyExpiredSource(),
    ):
        result = run_personal_index_recheck(
            [_chunk("revoked"), _chunk("expired")], env.user, []
        )

    assert result == []
    env.handle_revoked.assert_called_once_with(
        "public", env.user.id, [(_TARGET, "revoked")]
    )


def test_a_credential_error_leaves_no_granted_answer_of_the_target_cached(
    env: Env,
) -> None:
    """The target's documents drop from this request. A GRANTED answer, from
    before or from a sibling batch, must not keep one in the next request."""
    env.selection("cached", "granted", "expired")
    cached_key = recheck_document_cache_key(1, env.user.id, "cached")
    env.cache.set(cached_key, "GRANTED")
    _Source.answers = {"granted": AccessResult.GRANTED}

    with patch(
        f"{_MODULE}.build_recheck_connector",
        side_effect=lambda _connector, _token: _PartlyExpiredSource(),
    ):
        run_personal_index_recheck(
            [_chunk("cached"), _chunk("granted"), _chunk("expired")], env.user, []
        )

    assert env.cache.get(cached_key) is None
    assert env.cache.get(recheck_document_cache_key(1, env.user.id, "granted")) is None


def test_other_source_error_is_unknown(env: Env) -> None:
    env.selection("a")
    _Source.raise_error = RuntimeError("500")
    notices: list[RecheckNotice] = []

    assert run_personal_index_recheck([_chunk("a")], env.user, notices) == []
    assert notices == [_notice(RecheckNoticeReason.UNKNOWN, 1)]


def test_past_the_budget_is_unknown(env: Env) -> None:
    env.selection("slow")
    _Source.answers = {"slow": AccessResult.GRANTED}
    _Source.delay_s = 1.0
    notices: list[RecheckNotice] = []

    with patch(f"{_MODULE}.RECHECK_BUDGET_S", 0.1):
        start = time.monotonic()
        result = run_personal_index_recheck([_chunk("slow")], env.user, notices)
        elapsed = time.monotonic() - start

    assert result == []
    assert elapsed < 0.9
    assert notices == [_notice(RecheckNoticeReason.UNKNOWN, 1)]
    # A late answer is not cached.
    assert env.cache.get(recheck_document_cache_key(1, env.user.id, "slow")) is None


def test_the_check_gets_the_budget_deadline(env: Env) -> None:
    """A source with one request per document returns its answers before
    the framework abandons the call."""
    env.selection("a")
    _Source.answers = {"a": AccessResult.GRANTED}

    with patch(f"{_MODULE}.RECHECK_BUDGET_S", 3.0):
        before = time.monotonic()
        run_personal_index_recheck([_chunk("a")], env.user, [])
        after = time.monotonic()

    [deadline] = _Source.deadlines
    assert deadline is not None
    assert before + 3.0 <= deadline <= after + 3.0


def test_hidden_drops_with_no_call_and_no_notice(env: Env) -> None:
    env.selection("hidden", kind=CheckKind.HIDDEN)
    notices: list[RecheckNotice] = []

    assert run_personal_index_recheck([_chunk("hidden")], env.user, notices) == []
    assert _Source.calls == []
    assert notices == []


@pytest.mark.parametrize("kind", [CheckKind.USER_PAIR, CheckKind.HIDDEN])
def test_a_connector_deleted_after_the_selection_drops_its_documents(
    env: Env, kind: CheckKind
) -> None:
    env.selection("gone", kind=kind)
    notices: list[RecheckNotice] = []

    with patch(f"{_MODULE}.get_connectors_for_recheck", return_value={}):
        kept = run_personal_index_recheck(
            [_chunk("gone"), _chunk("other")], env.user, notices
        )

    assert kept == [_chunk("other")]
    assert _Source.calls == []
    assert notices == []


def test_anonymous_user_drops_every_document_with_a_target(env: Env) -> None:
    env.selection("a")
    env.user.is_anonymous = True

    assert run_personal_index_recheck([_chunk("a"), _chunk("b")], env.user, []) == [
        _chunk("b")
    ]
    assert _Source.calls == []


def test_batches_split_at_the_connector_batch_size(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_Source, "recheck_batch_size", 2)
    env.selection("a", "b", "c")
    _Source.answers = dict.fromkeys(("a", "b", "c"), AccessResult.GRANTED)

    run_personal_index_recheck([_chunk("a"), _chunk("b"), _chunk("c")], env.user, [])

    assert sorted(len(batch) for batch in _Source.calls) == [1, 2]


def test_none_collector_still_checks(env: Env) -> None:
    env.selection("revoked")
    _Source.answers = {"revoked": AccessResult.REVOKED}

    assert run_personal_index_recheck([_chunk("revoked")], env.user, None) == []


def test_the_rollout_flag_never_skips_the_check(env: Env) -> None:
    """Fail closed: the flag gates creating user pairs, not the check of
    existing ones. A flag provider that says off, or that fails, changes
    nothing here."""
    env.selection("revoked")
    _Source.answers = {"revoked": AccessResult.REVOKED}
    provider = MagicMock()
    provider.feature_enabled_for_user_tenant.side_effect = RuntimeError("posthog")
    provider.feature_enabled.return_value = False
    with (
        patch(
            "onyx.feature_flags.factory.get_default_feature_flag_provider",
            return_value=provider,
        ),
        # Also where a module that imported the name would read it.
        patch(
            f"{_MODULE}.get_default_feature_flag_provider",
            return_value=provider,
            create=True,
        ),
    ):
        assert run_personal_index_recheck([_chunk("revoked")], env.user, []) == []


def test_a_document_that_no_pair_holds_drops(env: Env) -> None:
    """Fail closed: a cleanup that ran out of retries, or the end of a
    connector deletion, can leave chunks whose document has no pair row."""
    env.selection(unlinked=frozenset({"orphan"}))
    notices: list[RecheckNotice] = []

    result = run_personal_index_recheck(
        [_chunk("orphan"), _chunk("kept")], env.user, notices
    )

    assert result == [_chunk("kept")]
    assert notices == []
    assert _Source.calls == []


def test_documents_without_pairs_by_design_are_not_selected_or_dropped(
    env: Env,
) -> None:
    by_design = [
        _chunk("user-file", source=DocumentSource.USER_FILE),
        _chunk("artifact", source=DocumentSource.CHAT_ARTIFACT),
        _chunk("slack-live", source=DocumentSource.SLACK, is_federated=True),
    ]
    env.selection(unlinked=frozenset({"connector-orphan"}))

    result = run_personal_index_recheck(
        [*by_design, _chunk("connector-orphan")], env.user, []
    )

    assert result == by_design
    assert env.select.call_args.args[2] == ["connector-orphan"]


def test_only_documents_without_pairs_by_design_need_no_query(env: Env) -> None:
    chunks = [_chunk("user-file", source=DocumentSource.USER_FILE)]

    assert run_personal_index_recheck(chunks, env.user, []) == chunks
    env.select.assert_not_called()


def test_recheck_document_ids_returns_the_kept_ids(env: Env) -> None:
    env.selection("granted", "revoked", "unknown", unlinked=frozenset({"orphan"}))
    _Source.answers = {
        "granted": AccessResult.GRANTED,
        "revoked": AccessResult.REVOKED,
    }
    notices: list[RecheckNotice] = []

    kept = recheck_document_ids(
        env.user,
        ["granted", "revoked", "unknown", "orphan", "unchecked", "granted"],
        notices,
    )

    assert kept == {"granted", "unchecked"}
    assert env.select.call_args.args[2] == [
        "granted",
        "revoked",
        "unknown",
        "orphan",
        "unchecked",
    ]
    assert sorted(notice.reason for notice in notices) == sorted(
        [RecheckNoticeReason.REVOKED, RecheckNoticeReason.UNKNOWN]
    )
    env.handle_revoked.assert_called_once_with(
        "public", env.user.id, [(_TARGET, "revoked")]
    )


def test_recheck_document_ids_selects_on_the_callers_session(env: Env) -> None:
    """A caller that holds a session passes it, so the request needs one
    pooled connection, not two."""
    env.selection("granted")
    _Source.answers = {"granted": AccessResult.GRANTED}
    caller_session = MagicMock()

    with patch(f"{_MODULE}.get_session_with_current_tenant") as opened:
        kept = recheck_document_ids(
            env.user, ["granted"], [], db_session=caller_session
        )

    assert kept == {"granted"}
    opened.assert_not_called()
    assert env.select.call_args.args[0] is caller_session


def test_recheck_document_ids_with_no_ids_runs_no_query(env: Env) -> None:
    assert recheck_document_ids(env.user, [], []) == set()
    env.select.assert_not_called()


class _ChangingSource(_Source):
    """Answers REVOKED on the first call and GRANTED after it, as a file
    that a 404 then a 200 answers."""

    def check_document_access(
        self,
        checks: Sequence[DocumentAccessCheck],
        *,
        deadline_monotonic: float | None = None,
    ) -> dict[str, AccessResult]:
        first = not type(self).calls
        super().check_document_access(checks, deadline_monotonic=deadline_monotonic)
        result = AccessResult.REVOKED if first else AccessResult.GRANTED
        return {check.document_id: result for check in checks}


def test_parallel_queries_of_a_request_share_one_answer(env: Env) -> None:
    """The queries of one search request run in parallel on a cold cache.
    The source is asked once per document, and every query keeps or drops
    the document, with its notice, from that one answer."""
    env.selection("a")
    _Source.delay_s = 0.3
    answers = RecheckAnswers()
    results: list[tuple[list[str], list[RecheckNotice]]] = []
    lock = threading.Lock()

    def query() -> None:
        notices: list[RecheckNotice] = []
        kept = run_personal_index_recheck([_chunk("a")], env.user, notices, answers)
        with lock:
            results.append(([chunk.document_id for chunk in kept], notices))

    with patch(
        f"{_MODULE}.build_recheck_connector",
        side_effect=lambda _connector, _token: _ChangingSource(),
    ):
        threads = [threading.Thread(target=query) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

    assert _Source.calls == [["a"]]
    assert results == [([], [_notice(RecheckNoticeReason.REVOKED, 1)])] * 4


def test_answers_settle_unknown_for_a_key_with_no_answer() -> None:
    answers = RecheckAnswers()
    owned, others = answers.claim(["k1", "k2"])
    assert owned == ["k1", "k2"] and others == {}

    answers.settle(owned, {"k1": AccessResult.GRANTED})

    owned, others = answers.claim(["k1", "k2", "k3"])
    assert owned == ["k3"]
    assert {key: future.result() for key, future in others.items()} == {
        "k1": AccessResult.GRANTED,
        "k2": AccessResult.UNKNOWN,
    }


def _search(env: Env, *doc_ids: str) -> list[RecheckNotice]:
    notices: list[RecheckNotice] = []
    run_personal_index_recheck(
        [_chunk(doc_id) for doc_id in doc_ids], env.user, notices
    )
    return notices


def test_window_notices_do_not_depend_on_the_results(env: Env) -> None:
    """Stack B: in the window every content-pair document that matches the
    query is a candidate. A notice that depends on the window documents of
    the results (their count, or that there are any) tells the user that
    documents they cannot read match the query. The notices come from the
    user's window state only."""
    env.get_window.return_value = {1: 5}

    env.selection()
    no_results = _search(env)
    only_granted = _search(env, "public")

    env.selection("a", "b", "c", kind=CheckKind.CONTENT_WINDOW)
    _Source.answers = {"a": AccessResult.REVOKED, "b": AccessResult.GRANTED}
    one_revoked = _search(env, "a", "b", "c")

    env.selection("d", "e", kind=CheckKind.CONTENT_WINDOW)
    _Source.answers = {"d": AccessResult.REVOKED, "e": AccessResult.REVOKED}
    two_revoked = _search(env, "d", "e")

    expected = [_notice(RecheckNoticeReason.FIRST_LISTING, None)]
    assert no_results == only_granted == one_revoked == two_revoked == expected


def test_window_notices_skip_a_template_deleted_between_the_reads(env: Env) -> None:
    env.get_window.return_value = {1: 5, 2: 6}
    env.selection()

    # Template 2 is in the window read, but gone in the connector read.
    assert _search(env) == [_notice(RecheckNoticeReason.FIRST_LISTING, None)]


@pytest.mark.parametrize("status", [None, IntegrationConnectionStatus.NEEDS_RECONNECT])
def test_window_credential_error_comes_from_the_connection(
    env: Env, status: IntegrationConnectionStatus | None
) -> None:
    env.get_window.return_value = {1: 5}
    if status is None:
        env.get_connection.return_value = None
    else:
        env.get_connection.return_value.status = status

    env.selection()
    no_results = _search(env)
    env.selection("a", "b", kind=CheckKind.CONTENT_WINDOW)
    _Source.raise_error = CredentialExpiredError("expired")
    window_results = _search(env, "a", "b")

    assert (
        no_results
        == window_results
        == [
            _notice(RecheckNoticeReason.FIRST_LISTING, None),
            _notice(RecheckNoticeReason.CREDENTIAL_ERROR, None),
        ]
    )


def test_no_window_notice_without_a_collector_or_for_the_anonymous_user(
    env: Env,
) -> None:
    env.get_window.return_value = {1: 5}
    env.selection()
    run_personal_index_recheck([], env.user, None)
    env.user.is_anonymous = True
    assert _search(env) == []
    env.get_window.assert_not_called()


def test_an_ungranted_document_drops_with_no_call(env: Env) -> None:
    env.selection(ungranted=frozenset({"stale"}))
    notices: list[RecheckNotice] = []

    result = run_personal_index_recheck(
        [_chunk("kept"), _chunk("stale")], env.user, notices
    )

    assert [chunk.document_id for chunk in result] == ["kept"]
    assert notices == []
    assert _Source.calls == []


def test_source_calls_in_flight_are_bounded() -> None:
    """A cold hierarchy load can plan a thousand batches. Only a few run at
    a time, and the ones left at the budget are not run."""
    lock = threading.Lock()
    # Set when the bound is reached, so the first calls overlap.
    full = threading.Event()
    active = 0
    peak = 0

    def _call() -> dict[str, AccessResult]:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            if active == 3:
                full.set()
        full.wait(timeout=5)
        with lock:
            active -= 1
        return {}

    with (
        patch(f"{_MODULE}.RECHECK_MAX_PARALLEL_CALLS", 3),
        patch(f"{_MODULE}.RECHECK_BUDGET_S", 5.0),
    ):
        answers = run_source_checks([(_call, 1) for _ in range(12)])

    assert len(answers) == 12
    assert peak == 3


def test_a_slow_rejected_token_report_does_not_hold_the_request(env: Env) -> None:
    """The report can wait for a token request to the provider. The request
    waits for it only until the re-check deadline."""
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def slow_report(*_args: object, **_kwargs: object) -> None:
        started.set()
        release.wait(timeout=30)
        finished.set()

    env.report_rejected.side_effect = slow_report
    try:
        report_rejected_targets(
            [(_TARGET, SourceAnswer(rejected=RejectedTokenKind.EXPIRED))],
            env.user.id,
            deadline_monotonic=time.monotonic(),
        )
        returned_before_the_report_ended = not finished.is_set()
    finally:
        release.set()
    assert finished.wait(timeout=30)
    assert started.is_set()
    assert returned_before_the_report_ended
