import json
from datetime import datetime
from typing import cast

import pytz
import timeago
from slack_sdk.models.blocks import (
    ActionsBlock,
    Block,
    ButtonElement,
    ContextBlock,
    DividerBlock,
    HeaderBlock,
    Option,
    RadioButtonsElement,
    SectionBlock,
)
from slack_sdk.models.blocks.basic_components import MarkdownTextObject
from slack_sdk.models.blocks.block_elements import ImageElement

from onyx.chat.models import ChatBasicResponse, ChatFullResponse
from onyx.configs.app_configs import WEB_DOMAIN
from onyx.configs.constants import DocumentSource, SearchFeedbackType
from onyx.configs.onyxbot_configs import ONYX_BOT_NUM_DOCS_TO_DISPLAY
from onyx.context.search.models import SearchDoc
from onyx.db.chat import get_chat_session_by_message_id
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import ChannelConfig
from onyx.onyxbot.slack.constants import (
    CONTINUE_IN_WEB_UI_ACTION_ID,
    DISLIKE_BLOCK_ACTION_ID,
    FOLLOWUP_BUTTON_ACTION_ID,
    FOLLOWUP_BUTTON_RESOLVED_ACTION_ID,
    IMMEDIATE_RESOLVED_BUTTON_ACTION_ID,
    KEEP_TO_YOURSELF_ACTION_ID,
    LIKE_BLOCK_ACTION_ID,
    SHOW_EVERYONE_ACTION_ID,
    TOOL_APPROVE_FOR_CHAT_ACTION_ID,
    TOOL_APPROVE_ONCE_ACTION_ID,
    TOOL_DENY_ACTION_ID,
    TOOL_QUESTION_OPTION_ACTION_ID,
)
from onyx.onyxbot.slack.formatting import (
    escape_slack_specials,
    format_slack_link_url,
    format_slack_message,
)
from onyx.onyxbot.slack.icons import source_to_github_img_link
from onyx.onyxbot.slack.models import (
    ActionValuesEphemeralMessage,
    ActionValuesEphemeralMessageChannelConfig,
    ActionValuesEphemeralMessageMessageInfo,
    SlackMessageInfo,
)
from onyx.onyxbot.slack.utils import (
    build_continue_in_web_ui_id,
    build_feedback_id,
    build_publish_ephemeral_message_id,
    remove_slack_text_interactions,
)
from onyx.server.query_and_chat.streaming_models import (
    ToolApprovalRequest,
    ToolQuestionRequest,
)
from onyx.utils.datetime import datetime_to_utc
from onyx.utils.text_processing import decode_escapes

_MAX_BLURB_LEN = 45
_MAX_APPROVAL_ARGUMENTS_CHARS = 1500
WAITING_FOR_APPROVAL_TEXT = "_Waiting for your approval…_"
WAITING_FOR_ANSWER_TEXT = "_Waiting for your answer…_"
REPLY_TO_ANSWER_TEXT = "Reply in this thread to answer."
TAGGED_REPLY_TO_ANSWER_TEXT = "Reply in this thread and tag the bot to answer."


def _format_doc_updated_at(updated_at: datetime | None) -> str | None:
    """Convert document timestamps to a human friendly relative string."""
    if updated_at is None:
        return None

    return timeago.format(datetime_to_utc(updated_at), datetime.now(pytz.utc))


def get_feedback_reminder_blocks(thread_link: str, include_followup: bool) -> Block:
    thread_link = format_slack_link_url(thread_link)
    text = (
        f"Please provide feedback on <{thread_link}|this answer>. "
        "This is essential to help us to improve the quality of the answers. "
        "Please rate it by clicking the `Helpful` or `Not helpful` button. "
    )
    if include_followup:
        text += "\n\nIf you need more help, click the `I need more help from a human!` button. "

    text += "\n\nThanks!"

    return SectionBlock(text=text)


def _split_text(text: str, limit: int = 3000) -> list[str]:
    if len(text) <= limit:
        return [text]

    chunks = []
    while text:
        if len(text) <= limit:
            chunks.append(text)
            break

        # Find the nearest space before the limit to avoid splitting a word
        split_at = text.rfind(" ", 0, limit)
        if split_at == -1:  # No spaces found, force split
            split_at = limit

        chunk = text[:split_at]
        chunks.append(chunk)
        text = text[split_at:].lstrip()  # Remove leading spaces from the next chunk

    return chunks


def _clean_markdown_link_text(text: str) -> str:
    # Must emit no Slack link syntax: callers may nest the result in a <url|label>
    return format_slack_message(text, render_links=False).replace("\n", " ").strip()


def _build_qa_feedback_block(
    message_id: int, feedback_reminder_id: str | None = None
) -> Block:
    return ActionsBlock(
        block_id=build_feedback_id(message_id),
        elements=[
            ButtonElement(
                action_id=LIKE_BLOCK_ACTION_ID,
                text="👍 Helpful",
                value=feedback_reminder_id,
            ),
            ButtonElement(
                action_id=DISLIKE_BLOCK_ACTION_ID,
                text="👎 Not helpful",
                value=feedback_reminder_id,
            ),
        ],
    )


def _build_ephemeral_publication_block(
    channel_id: str,  # noqa: ARG001
    chat_message_id: int,
    message_info: SlackMessageInfo,
    original_question_ts: str,
    channel_conf: ChannelConfig,
    feedback_reminder_id: str | None = None,
) -> Block:
    if (
        message_info is not None
        and message_info.msg_to_respond is not None
        and message_info.thread_to_respond is not None
        and (message_info.msg_to_respond == message_info.thread_to_respond)
    ):
        respond_ts = None
    else:
        respond_ts = original_question_ts

    action_values_ephemeral_message_channel_config = (
        ActionValuesEphemeralMessageChannelConfig(
            channel_name=channel_conf.get("channel_name"),
            respond_tag_only=channel_conf.get("respond_tag_only"),
            respond_to_bots=channel_conf.get("respond_to_bots"),
            is_ephemeral=channel_conf.get("is_ephemeral", False),
            respond_member_group_list=channel_conf.get("respond_member_group_list"),
            answer_filters=channel_conf.get("answer_filters"),
            follow_up_tags=channel_conf.get("follow_up_tags"),
            show_continue_in_web_ui=channel_conf.get("show_continue_in_web_ui", False),
        )
    )

    action_values_ephemeral_message_message_info = (
        ActionValuesEphemeralMessageMessageInfo(
            bypass_filters=message_info.bypass_filters,
            channel_to_respond=message_info.channel_to_respond,
            msg_to_respond=message_info.msg_to_respond,
            email=message_info.email,
            sender_id=message_info.sender_id,
            thread_messages=[],
            is_slash_command=message_info.is_slash_command,
            is_bot_dm=message_info.is_bot_dm,
            thread_to_respond=respond_ts,
        )
    )

    action_values_ephemeral_message = ActionValuesEphemeralMessage(
        original_question_ts=original_question_ts,
        feedback_reminder_id=feedback_reminder_id,
        chat_message_id=chat_message_id,
        message_info=action_values_ephemeral_message_message_info,
        channel_conf=action_values_ephemeral_message_channel_config,
    )

    return ActionsBlock(
        block_id=build_publish_ephemeral_message_id(original_question_ts),
        elements=[
            ButtonElement(
                action_id=SHOW_EVERYONE_ACTION_ID,
                text="📢 Share with Everyone",
                value=action_values_ephemeral_message.model_dump_json(),
            ),
            ButtonElement(
                action_id=KEEP_TO_YOURSELF_ACTION_ID,
                text="🤫  Keep to Yourself",
                value=action_values_ephemeral_message.model_dump_json(),
            ),
        ],
    )


def get_document_feedback_blocks() -> Block:
    return SectionBlock(
        text=(
            "- 'Up-Boost' if this document is a good source of information and should be "
            "shown more often.\n"
            "- 'Down-boost' if this document is a poor source of information and should be "
            "shown less often.\n"
            "- 'Hide' if this document is deprecated and should never be shown anymore."
        ),
        accessory=RadioButtonsElement(
            options=[
                Option(
                    text=":thumbsup: Up-Boost",
                    value=SearchFeedbackType.ENDORSE.value,
                ),
                Option(
                    text=":thumbsdown: Down-Boost",
                    value=SearchFeedbackType.REJECT.value,
                ),
                Option(
                    text=":x: Hide",
                    value=SearchFeedbackType.HIDE.value,
                ),
            ]
        ),
    )


def get_restate_blocks(
    msg: str,
    is_slash_command: bool,
) -> list[Block]:
    # Only the slash command needs this context because the user doesn't see their own input
    if not is_slash_command:
        return []

    return [
        HeaderBlock(text="Responding to the Query"),
        SectionBlock(text=f"```{msg}```"),
    ]


def _build_sources_blocks(
    cited_documents: list[tuple[int, SearchDoc]],
    num_docs_to_display: int = ONYX_BOT_NUM_DOCS_TO_DISPLAY,
) -> list[Block]:
    if not cited_documents:
        return [
            SectionBlock(
                text="*Warning*: no sources were cited for this answer, so it may be unreliable 😔"
            )
        ]

    seen_docs_identifiers = set()
    section_blocks: list[Block] = [SectionBlock(text="*Sources:*")]
    included_docs = 0
    for citation_num, d in cited_documents:
        if d.document_id in seen_docs_identifiers:
            continue
        seen_docs_identifiers.add(d.document_id)

        doc_sem_id = d.semantic_identifier
        if d.source_type == DocumentSource.SLACK.value:
            # for legacy reasons, before the switch to how Slack semantic identifiers are constructed
            if "#" not in doc_sem_id:
                doc_sem_id = "#" + doc_sem_id

        # this is needed to try and prevent the line from overflowing
        # if it does overflow, the image gets placed above the title and it
        # looks bad
        doc_sem_id = (
            doc_sem_id[:_MAX_BLURB_LEN] + "..."
            if len(doc_sem_id) > _MAX_BLURB_LEN
            else doc_sem_id
        )

        owner_str = f"By {d.primary_owners[0]}" if d.primary_owners else None
        days_ago_str = _format_doc_updated_at(d.updated_at)
        # Sits outside the link, so it needs escaping rather than a markdown
        # pass that would reinterpret punctuation in an owner's name
        final_metadata_str = escape_slack_specials(
            " | ".join(
                ([owner_str] if owner_str else [])
                + ([days_ago_str] if days_ago_str else [])
            )
        )

        document_title = _clean_markdown_link_text(doc_sem_id)
        document_link = format_slack_link_url(d.link) if d.link else None
        img_link = source_to_github_img_link(d.source_type)

        # verbatim stops Slack auto-linking indexed document text, which would
        # otherwise absorb the surrounding * and > into a URL it detected
        section_blocks.append(
            ContextBlock(
                elements=[
                    ImageElement(
                        image_url=img_link,
                        alt_text=f"{d.source_type.value} logo",
                    ),
                    (
                        MarkdownTextObject(text=document_title, verbatim=True)
                        if document_link is None
                        else MarkdownTextObject(
                            text=f"*<{document_link}|[{citation_num}] {document_title}>*\n{final_metadata_str}",
                            verbatim=True,
                        )
                    ),
                ]
            )
        )

        if included_docs >= num_docs_to_display:
            break

    return section_blocks


def _build_citations_blocks(
    answer: ChatBasicResponse | ChatFullResponse,
) -> list[Block]:
    top_docs = answer.top_documents
    citations = answer.citation_info or []
    cited_docs: list[tuple[int, SearchDoc]] = []
    for citation_info in citations:
        matching_doc = next(
            (d for d in top_docs if d.document_id == citation_info.document_id),
            None,
        )
        if matching_doc:
            cited_docs.append((citation_info.citation_number, matching_doc))

    cited_docs.sort()
    citations_block = _build_sources_blocks(cited_documents=cited_docs)
    return citations_block


def _build_answer_text_blocks(answer: str) -> list[Block]:
    # replaces markdown links with slack format links
    formatted_answer = format_slack_message(answer)
    answer_processed = decode_escapes(remove_slack_text_interactions(formatted_answer))
    # Slack folds a long section behind "Show more" unless it is expanded.
    answer_blocks = [
        SectionBlock(text=text, expand=True) for text in _split_text(answer_processed)
    ]

    return cast(list[Block], answer_blocks)


def _build_continue_in_web_ui_block(
    message_id: int | None,
) -> Block:
    if message_id is None:
        raise ValueError("No message id provided to build continue in web ui block")
    with get_session_with_current_tenant() as db_session:
        chat_session = get_chat_session_by_message_id(
            db_session=db_session,
            message_id=message_id,
        )
        return ActionsBlock(
            block_id=build_continue_in_web_ui_id(message_id),
            elements=[
                ButtonElement(
                    action_id=CONTINUE_IN_WEB_UI_ACTION_ID,
                    text="Continue Chat in Onyx!",
                    style="primary",
                    url=f"{WEB_DOMAIN}/chat?slackChatId={chat_session.id}",
                ),
            ],
        )


def _build_follow_up_block(message_id: int | None) -> ActionsBlock:
    return ActionsBlock(
        block_id=build_feedback_id(message_id) if message_id is not None else None,
        elements=[
            ButtonElement(
                action_id=IMMEDIATE_RESOLVED_BUTTON_ACTION_ID,
                style="primary",
                text="I'm all set!",
            ),
            ButtonElement(
                action_id=FOLLOWUP_BUTTON_ACTION_ID,
                style="danger",
                text="I need more help from a human!",
            ),
        ],
    )


def build_follow_up_resolved_blocks(
    tag_ids: list[str], group_ids: list[str]
) -> list[Block]:
    tag_str = " ".join([f"<@{tag}>" for tag in tag_ids])
    if tag_str:
        tag_str += " "

    group_str = " ".join([f"<!subteam^{group_id}|>" for group_id in group_ids])
    if group_str:
        group_str += " "

    text = (
        tag_str
        + group_str
        + "Someone has requested more help.\n\n:point_down:Please mark this resolved after answering!"
    )
    text_block = SectionBlock(text=text)
    button_block = ActionsBlock(
        elements=[
            ButtonElement(
                action_id=FOLLOWUP_BUTTON_RESOLVED_ACTION_ID,
                style="primary",
                text="Mark Resolved",
            )
        ]
    )
    return [text_block, button_block]


def build_slack_response_blocks(
    answer: ChatBasicResponse | ChatFullResponse,
    message_info: SlackMessageInfo,
    channel_conf: ChannelConfig | None,
    feedback_reminder_id: str | None = None,
    skip_ai_feedback: bool = False,
    offer_ephemeral_publication: bool = False,
    skip_restated_question: bool = False,
) -> list[Block]:
    # If called with the OnyxBot slash command, the question is lost so we have to reshow it
    if not skip_restated_question:
        restate_question_block = get_restate_blocks(
            message_info.thread_messages[-1].message, message_info.is_slash_command
        )
    else:
        restate_question_block = []

    answer_blocks = _build_answer_text_blocks(answer.answer)

    web_follow_up_block = []
    if channel_conf and channel_conf.get("show_continue_in_web_ui"):
        web_follow_up_block.append(
            _build_continue_in_web_ui_block(
                message_id=answer.message_id,
            )
        )

    follow_up_block = []
    if (
        channel_conf
        and channel_conf.get("follow_up_tags") is not None
        and not channel_conf.get("is_ephemeral", False)
    ):
        follow_up_block.append(_build_follow_up_block(message_id=answer.message_id))

    publish_ephemeral_message_block = []

    if (
        offer_ephemeral_publication
        and answer.message_id is not None
        and message_info.msg_to_respond is not None
        and channel_conf is not None
    ):
        publish_ephemeral_message_block.append(
            _build_ephemeral_publication_block(
                channel_id=message_info.channel_to_respond,
                chat_message_id=answer.message_id,
                original_question_ts=message_info.msg_to_respond,
                message_info=message_info,
                channel_conf=channel_conf,
                feedback_reminder_id=feedback_reminder_id,
            )
        )

    ai_feedback_block: list[Block] = []

    if answer.message_id is not None and not skip_ai_feedback:
        ai_feedback_block.append(
            _build_qa_feedback_block(
                message_id=answer.message_id,
                feedback_reminder_id=feedback_reminder_id,
            )
        )

    citations_blocks = []
    if answer.citation_info:
        citations_blocks = _build_citations_blocks(answer)

    citations_divider = [DividerBlock()] if citations_blocks else []
    buttons_divider = [DividerBlock()] if web_follow_up_block or follow_up_block else []

    all_blocks = (
        restate_question_block
        + answer_blocks
        + publish_ephemeral_message_block
        + ai_feedback_block
        + citations_divider
        + citations_blocks
        + buttons_divider
        + web_follow_up_block
        + follow_up_block
    )

    return all_blocks


def build_tool_approval_blocks(
    request: ToolApprovalRequest, decided: str | None = None
) -> list[Block]:
    arguments = json.dumps(request.arguments, indent=2, ensure_ascii=False)
    if len(arguments) > _MAX_APPROVAL_ARGUMENTS_CHARS:
        arguments = arguments[:_MAX_APPROVAL_ARGUMENTS_CHARS] + "\n…"
    blocks: list[Block] = [
        SectionBlock(text=f"*{escape_slack_specials(request.display_name)}*"),
        # A fence inside the arguments would end the code block early.
        SectionBlock(text=f"```{arguments.replace('```', "'''")}```"),
    ]
    if decided is not None:
        blocks.append(ContextBlock(elements=[MarkdownTextObject(text=decided)]))
        return blocks
    buttons = [
        ButtonElement(
            action_id=TOOL_APPROVE_ONCE_ACTION_ID,
            text="Approve",
            style="primary",
            value=request.approval_id,
        )
    ]
    if request.can_approve_for_chat:
        buttons.append(
            ButtonElement(
                action_id=TOOL_APPROVE_FOR_CHAT_ACTION_ID,
                text="Approve for this chat",
                value=request.approval_id,
            )
        )
    buttons.append(
        ButtonElement(
            action_id=TOOL_DENY_ACTION_ID,
            text="Deny",
            style="danger",
            value=request.approval_id,
        )
    )
    blocks.append(ActionsBlock(elements=buttons))
    return blocks


def build_tool_question_blocks(
    request: ToolQuestionRequest,
    answered: str | None = None,
    reply_needs_tag: bool = False,
) -> list[Block]:
    """The questions of a request. A single choice gets a button per option;
    every other question is answered by a reply in the thread."""
    blocks: list[Block] = []
    if request.elicitation is not None:
        blocks.extend(
            SectionBlock(text=text, expand=True)
            for text in _split_text(
                f"*{escape_slack_specials(request.elicitation.server_name)}*\n"
                + format_slack_message(request.elicitation.message)
            )
        )
    buttons = (
        len(request.questions) == 1
        and not request.questions[0].multi_select
        and request.questions[0].input is None
    )
    for question in request.questions:
        lines = [
            f"*{escape_slack_specials(question.header)}*",
            escape_slack_specials(question.question),
        ]
        if question.multi_select:
            lines.append("_Pick one or more._")
        lines.extend(
            f"• *{escape_slack_specials(option.label)}*: "
            + escape_slack_specials(option.description)
            for option in question.options
        )
        blocks.extend(
            SectionBlock(text=text, expand=True)
            for text in _split_text("\n".join(lines))
        )
    if answered is not None:
        blocks.append(ContextBlock(elements=[MarkdownTextObject(text=answered)]))
        return blocks
    if buttons:
        blocks.append(
            ActionsBlock(
                elements=[
                    ButtonElement(
                        action_id=f"{TOOL_QUESTION_OPTION_ACTION_ID}:{index}",
                        text=option.label[:75],
                        value=f"{request.question_request_id}:{index}",
                    )
                    for index, option in enumerate(request.questions[0].options)
                ]
            )
        )
    blocks.append(
        ContextBlock(
            elements=[
                MarkdownTextObject(
                    text=TAGGED_REPLY_TO_ANSWER_TEXT
                    if reply_needs_tag
                    else REPLY_TO_ANSWER_TEXT
                )
            ]
        )
    )
    return blocks


def build_waiting_blocks(partial_answer: str, waiting_text: str) -> list[Block]:
    text_blocks: list[Block] = (
        _build_answer_text_blocks(partial_answer) if partial_answer else []
    )
    return text_blocks + [
        ContextBlock(elements=[MarkdownTextObject(text=waiting_text)])
    ]


def build_rejected_files_block(rejected_files: list[str]) -> Block:
    return ContextBlock(
        elements=[
            MarkdownTextObject(
                text="Onyx could not read: "
                + escape_slack_specials(", ".join(rejected_files))
            )
        ]
    )
