"""Text helpers for Jira Service Management request fields and comments."""

from datetime import datetime, timezone
from typing import Any

from onyx.connectors.jira_service_management.models import (
    JsmComment,
    JsmDate,
    JsmRequest,
    JsmRequestFieldValue,
    JsmUser,
)
from onyx.connectors.models import BasicExpertInfo


def extract_text_from_adf(adf: dict[str, Any] | None) -> str:
    texts: list[str] = []

    def _extract(node: dict[str, Any]) -> None:
        if node.get("type") == "text":
            text = node.get("text", "")
            if text:
                texts.append(str(text))
        for child in node.get("content", []):
            if isinstance(child, dict):
                _extract(child)

    if adf is not None:
        _extract(adf)
    return " ".join(texts)


def rich_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return extract_text_from_adf(value if isinstance(value, dict) else None)


def utc_from_jsm_date(value: JsmDate | None) -> datetime | None:
    if value is None:
        return None
    if value.epoch_millis is not None:
        return datetime.fromtimestamp(value.epoch_millis / 1000, tz=timezone.utc)
    if value.iso8601:
        text = value.iso8601
        if len(text) >= 5 and text[-5] in "+-" and text[-3] != ":":
            text = f"{text[:-2]}:{text[-2:]}"
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    return None


def expert_from_user(user: JsmUser | None) -> BasicExpertInfo | None:
    if user is None:
        return None
    if not user.display_name and not user.email_address:
        return None
    return BasicExpertInfo(display_name=user.display_name, email=user.email_address)


def field_value_text(field: JsmRequestFieldValue) -> str:
    if isinstance(field.value, str) and field.value.strip():
        return field.value
    rendered = field.rendered_value
    if isinstance(rendered, dict):
        html = rendered.get("html")
        if isinstance(html, str) and html.strip():
            return html
    if isinstance(field.value, dict):
        return rich_text(field.value)
    if field.value is None:
        return ""
    if isinstance(field.value, list):
        parts = [str(item) for item in field.value if item is not None]
        return ", ".join(parts)
    return str(field.value)


def request_description(request: JsmRequest) -> str:
    for field in request.request_field_values:
        if field.field_id == "description":
            return field_value_text(field)
    return ""


def request_summary(request: JsmRequest) -> str:
    if request.summary:
        return request.summary
    for field in request.request_field_values:
        if field.field_id == "summary":
            text = field_value_text(field)
            if text:
                return text
    return request.issue_key


def comment_text(comment: JsmComment) -> str:
    if isinstance(comment.body, str):
        return comment.body
    if isinstance(comment.body, dict):
        return extract_text_from_adf(comment.body)
    return ""


def request_updated_at(
    request: JsmRequest, comments: list[JsmComment]
) -> datetime | None:
    stamps: list[datetime] = []
    created = utc_from_jsm_date(request.created_date)
    if created is not None:
        stamps.append(created)
    if request.current_status is not None:
        status_at = utc_from_jsm_date(request.current_status.status_date)
        if status_at is not None:
            stamps.append(status_at)
    for comment in comments:
        comment_at = utc_from_jsm_date(comment.created)
        if comment_at is not None:
            stamps.append(comment_at)
    return max(stamps) if stamps else None
