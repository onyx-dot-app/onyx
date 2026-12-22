"""Personal index check notices in the search tool result.

A notice tells the model that results of one connector were left out, why,
and what the user can do. It names no document: the source did not confirm
that the user may read them."""

from collections.abc import Sequence

from onyx.context.search.models import RecheckNotice, RecheckNoticeReason


def merge_recheck_notices(notices: Sequence[RecheckNotice]) -> list[RecheckNotice]:
    """One notice per (connector, reason) for a tool call that ran several
    queries. Each query counts its own documents, and the queries overlap, so
    the largest count is used, not the sum."""
    merged: dict[tuple[int, RecheckNoticeReason], RecheckNotice] = {}
    for notice in notices:
        key = (notice.connector_id, notice.reason)
        known = merged.get(key)
        if known is None or _more(notice.document_count, known.document_count):
            merged[key] = notice
    return list(merged.values())


def _more(count: int | None, known: int | None) -> bool:
    """A notice with no count wins: some query of the call must not show
    one."""
    if known is None:
        return False
    return count is None or count > known


def _results(count: int | None) -> str:
    if count is None:
        return "Some results"
    return "1 result" if count == 1 else f"{count} results"


def recheck_notice_text(notice: RecheckNotice) -> str:
    name = notice.connector_name
    count = notice.document_count
    match notice.reason:
        case RecheckNoticeReason.UNKNOWN:
            return (
                f"{_results(count)} from the user's {name} index were left out "
                "because Onyx could not confirm the user's access in time. "
                "Asking again may include them."
            )
        case RecheckNoticeReason.CREDENTIAL_ERROR:
            return (
                f"Results from the user's {name} index were left out because "
                f"the user's sign-in for {name} expired. The user must "
                f"reconnect {name} to search it."
            )
        case RecheckNoticeReason.REVOKED:
            return (
                f"{_results(count)} were left out because the user no longer "
                f"has access to them in {name}. Onyx is removing them from the "
                "user's index. Searching again can return other results."
            )
        case RecheckNoticeReason.FIRST_LISTING:
            return (
                f"Onyx is still reading the user's {name} files for the first "
                f"time, so some results from {name} may be missing. Searching "
                "again later may include them."
            )
        case RecheckNoticeReason.NOT_CONNECTED:
            return (
                f"{_results(count)} from {name} were left out because the user "
                f"has not connected {name}. The user can connect {name} to "
                "search them."
            )


def recheck_notices_note(notices: Sequence[RecheckNotice]) -> str:
    """The notices as one note for the model. "" when there are none."""
    return " ".join(recheck_notice_text(notice) for notice in notices)
