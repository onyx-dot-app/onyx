"""The request's document sets only narrow an agent's own knowledge
(`_build_index_filters`). The index ORs the knowledge elements, so the
request's sets must go into the AND clause, never into `document_set`."""

from types import SimpleNamespace
from typing import cast

import pytest

import onyx.context.search.pipeline as pipeline
from onyx.context.search.models import BaseFilters, IndexFilters, UserAccessFilters
from onyx.db.models import User

_ACL = UserAccessFilters(
    access_control_list=["user_email:test@example.com"], cc_pair_access=None
)


def _filters(
    requested: list[str] | None,
    *,
    persona_document_sets: list[str] | None = None,
    attached_document_ids: list[str] | None = None,
    persona_id_filter: int | None = None,
    forced_document_set: list[str] | None = None,
) -> IndexFilters:
    return pipeline._build_index_filters(
        user_provided_filters=BaseFilters(document_set=requested),
        user=cast(User, SimpleNamespace(is_anonymous=False)),
        project_id_filter=None,
        persona_id_filter=persona_id_filter,
        persona_document_sets=persona_document_sets,
        persona_time_cutoff=None,
        db_session=None,
        attached_document_ids=attached_document_ids,
        acl_filters=_ACL,
        forced_document_set=forced_document_set,
    )


def test_request_sets_narrow_an_agents_document_sets() -> None:
    filters = _filters(["Sales"], persona_document_sets=["Public"])
    assert filters.document_set == ["Public"]
    assert filters.forced_document_set == ["Sales"]


def test_empty_request_sets_keep_the_agents_document_sets() -> None:
    filters = _filters([], persona_document_sets=["Public"])
    assert filters.document_set == ["Public"]
    assert filters.forced_document_set is None


def test_request_sets_do_not_join_an_agents_attached_documents() -> None:
    filters = _filters(["Sales"], attached_document_ids=["doc-1"])
    assert not filters.document_set
    assert filters.attached_document_ids == ["doc-1"]
    assert filters.forced_document_set == ["Sales"]


def test_request_sets_do_not_join_an_agents_files() -> None:
    filters = _filters(["Sales"], persona_id_filter=5)
    assert not filters.document_set
    assert filters.forced_document_set == ["Sales"]


def test_request_sets_scope_an_agent_without_knowledge() -> None:
    filters = _filters(["Sales"])
    assert filters.document_set == ["Sales"]
    assert filters.forced_document_set is None


def test_request_sets_with_a_forced_scope_on_an_agent_is_a_bug() -> None:
    with pytest.raises(RuntimeError):
        _filters(
            ["Sales"],
            persona_document_sets=["Public"],
            forced_document_set=["HR"],
        )
