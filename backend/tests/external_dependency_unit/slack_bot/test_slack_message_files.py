import io
import threading
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch

from slack_sdk import WebClient
from sqlalchemy.orm import Session

from onyx.chat.models import AnswerStreamPart
from onyx.configs.constants import FileOrigin
from onyx.db.models import UserFile
from onyx.file_store.file_store import get_default_file_store
from onyx.onyxbot.slack.files import store_message_files, upload_generated_files
from onyx.onyxbot.slack.handlers.handle_regular_answer import handle_regular_answer
from onyx.onyxbot.slack.models import SlackFile, SlackMessageInfo, ThreadMessage
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.unit.onyx.onyxbot.slack_turn_fakes import chat_outcome, turn_parts

_HANDLE_REGULAR_ANSWER = "onyx.onyxbot.slack.handlers.handle_regular_answer"
_CHAT_TURN = "onyx.onyxbot.slack.thread_turn.handle_stream_message_objects"
_FILE_URL = "https://files.slack.test/files-pri/T1-F1/download/notes.txt"


def _download(url: str, **kwargs: Any) -> MagicMock:
    assert url == _FILE_URL
    assert kwargs["headers"] == {"Authorization": "Bearer xoxb-test"}
    assert kwargs["timeout"] > 0
    response = MagicMock()
    response.__enter__.return_value = response
    response.iter_content.return_value = [b"The launch code is ", b"blue-42."]
    return response


def test_message_file_reaches_the_turn(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    owner = make_test_user("slack_files_owner")
    turn_requests: list[Any] = []

    def _turn(**kwargs: Any) -> Iterator[AnswerStreamPart]:
        turn_requests.append(kwargs["new_msg_req"])
        kwargs["response_future"].set_result(chat_outcome("It is blue-42."))
        yield from turn_parts("It is blue-42.")

    config = MagicMock()
    config.persona_id = None
    config.channel_config = {"channel_name": None}
    client = MagicMock(spec=WebClient)
    client.token = "xoxb-test"
    with (
        patch(f"{_HANDLE_REGULAR_ANSWER}.check_token_rate_limits"),
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.get_channel_name_from_id",
            return_value=(None, True),
        ),
        patch("onyx.onyxbot.slack.files.requests.get", side_effect=_download),
        patch("onyx.server.features.projects.upload.client_app"),
        patch(_CHAT_TURN, side_effect=_turn),
    ):
        failed = handle_regular_answer(
            message_info=SlackMessageInfo(
                thread_messages=[ThreadMessage(message="What is the code?")],
                channel_to_respond="D0FILES",
                msg_to_respond="1700000000.000100",
                thread_to_respond="1700000000.000100",
                sender_id="U0OWNER",
                email=owner.email,
                bypass_filters=True,
                is_slash_command=False,
                is_bot_dm=True,
                files=[
                    SlackFile(
                        id="F1",
                        name="notes.txt",
                        mimetype="text/plain",
                        size=26,
                        url_private_download=_FILE_URL,
                    ),
                    SlackFile(id="F2", name="hidden.pdf"),
                ],
            ),
            slack_channel_config=config,
            receiver_ids=None,
            client=client,
            channel="D0FILES",
            logger=MagicMock(),
        )

    assert failed is False
    [descriptor] = turn_requests[0].file_descriptors
    user_file = db_session.get(UserFile, descriptor["user_file_id"])
    assert user_file is not None
    assert user_file.user_id == owner.id
    assert user_file.name == "notes.txt"
    assert descriptor["id"] == user_file.file_id
    posted = str(
        [
            block.to_dict()
            for block in client.chat_postMessage.call_args.kwargs["blocks"]
        ]
    )
    assert "hidden.pdf (not available to the bot)" in posted


def test_generated_file_goes_to_the_thread() -> None:
    file_store = get_default_file_store()
    file_id = file_store.save_file(
        content=io.BytesIO(b"\x89PNG fake image"),
        display_name="chart.png",
        file_origin=FileOrigin.CHAT_IMAGE_GEN,
        file_type="image/png",
    )
    client = MagicMock(spec=WebClient)
    try:
        upload_generated_files(client, "C0FILES", "1700000000.000100", [file_id])
    finally:
        file_store.delete_file(file_id)

    upload = client.files_upload_v2.call_args.kwargs
    assert upload["channel"] == "C0FILES"
    assert upload["thread_ts"] == "1700000000.000100"
    assert upload["file_uploads"] == [
        {"file": b"\x89PNG fake image", "filename": "chart.png"}
    ]


def test_without_a_vector_db_message_files_process_in_process(
    make_test_user: MakeTestUser,
) -> None:
    owner = make_test_user("slack_files_lite")
    drained = threading.Event()
    client = MagicMock(spec=WebClient)
    client.token = "xoxb-test"
    with (
        patch("onyx.onyxbot.slack.files.requests.get", side_effect=_download),
        patch("onyx.server.features.projects.upload.DISABLE_VECTOR_DB", True),
        patch(
            "onyx.server.features.projects.upload.drain_processing_loop",
            side_effect=lambda _tenant_id: drained.set(),
        ),
        patch("onyx.server.features.projects.upload.client_app") as celery,
    ):
        descriptors, rejected = store_message_files(
            [
                SlackFile(
                    id="F1",
                    name="notes.txt",
                    mimetype="text/plain",
                    size=26,
                    url_private_download=_FILE_URL,
                )
            ],
            client,
            owner,
        )
        assert drained.wait(timeout=10)

    assert len(descriptors) == 1
    assert rejected == []
    celery.send_task.assert_not_called()
