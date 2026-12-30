from pydantic import BaseModel


class JsmServiceDeskPage(BaseModel):
    """One page of a servicedeskapi service desk listing
    (``GET /rest/servicedeskapi/servicedesk``). ``is_last_page`` says whether
    this page ended the listing."""

    desks: list[dict]
    is_last_page: bool


class JsmCommentPage(BaseModel):
    """One page of a request's comments
    (``GET /rest/servicedeskapi/request/{issueIdOrKey}/comment``)."""

    comments: list[dict]
    is_last_page: bool


class JsmAttachmentPage(BaseModel):
    """One page of a request's attachments
    (``GET /rest/servicedeskapi/request/{issueIdOrKey}/attachment``)."""

    attachments: list[dict]
    is_last_page: bool
