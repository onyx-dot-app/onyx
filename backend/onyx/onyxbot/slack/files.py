import asyncio
import contextvars
import io
import threading

import requests
from fastapi import BackgroundTasks, UploadFile
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
from starlette.datastructures import Headers

from onyx.configs.app_configs import REQUEST_TIMEOUT_SECONDS
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import User
from onyx.file_store.file_store import get_default_file_store
from onyx.file_store.models import FileDescriptor
from onyx.onyxbot.slack.models import SlackFile
from onyx.server.features.projects.upload import (
    upload_files_to_user_files_with_indexing,
)
from onyx.server.query_and_chat.chat_utils import mime_type_to_chat_file_type
from onyx.server.settings.store import load_settings
from onyx.utils.logger import setup_logger

logger = setup_logger()


def _download(url: str, bot_token: str, max_bytes: int) -> bytes | None:
    with requests.get(
        url,
        headers={"Authorization": f"Bearer {bot_token}"},
        timeout=REQUEST_TIMEOUT_SECONDS,
        stream=True,
    ) as response:
        response.raise_for_status()
        content = bytearray()
        for chunk in response.iter_content(chunk_size=64 * 1024):
            content.extend(chunk)
            if len(content) > max_bytes:
                return None
        return bytes(content)


def store_message_files(
    files: list[SlackFile], client: WebClient, owner: User
) -> tuple[list[FileDescriptor], list[str]]:
    if not files:
        return [], []
    if client.token is None:
        raise RuntimeError("Bug: the bot's Slack client has no token")
    bot_token = client.token
    max_mb = load_settings().user_file_max_upload_size_mb
    if max_mb is None:
        raise RuntimeError("load_settings always sets the upload size limit")
    max_bytes = max_mb * 1024 * 1024
    too_large = f"larger than {max_mb} MB"
    uploads: list[UploadFile] = []
    rejected: list[str] = []
    for file in files:
        name = file.name or file.id
        if file.url_private_download is None:
            rejected.append(f"{name} (not available to the bot)")
            continue
        if file.size > max_bytes:
            rejected.append(f"{name} ({too_large})")
            continue
        try:
            content = _download(file.url_private_download, bot_token, max_bytes)
        except requests.RequestException:
            logger.exception("Could not download Slack file %s", file.id)
            rejected.append(f"{name} (download failed)")
            continue
        if content is None:
            rejected.append(f"{name} ({too_large})")
            continue
        uploads.append(
            UploadFile(
                file=io.BytesIO(content),
                filename=name,
                size=len(content),
                headers=Headers(
                    {"content-type": file.mimetype or "application/octet-stream"}
                ),
            )
        )
    if not uploads:
        return [], rejected

    # Without a vector DB (Onyx Lite) there is no Celery worker, so the upload
    # queues in-process work, which runs on its own thread as for a web upload.
    in_process_work = BackgroundTasks()
    with get_session_with_current_tenant() as db_session:
        result = upload_files_to_user_files_with_indexing(
            files=uploads,
            project_id=None,
            user=owner,
            temp_id_map=None,
            db_session=db_session,
            background_tasks=in_process_work,
        )
        descriptors = [
            FileDescriptor(
                id=user_file.file_id,
                type=mime_type_to_chat_file_type(user_file.content_type),
                name=user_file.name,
                user_file_id=str(user_file.id),
            )
            for user_file in result.user_files
        ]
    if in_process_work.tasks:
        # A copy of this context keeps the tenant for the work's sessions.
        threading.Thread(
            target=contextvars.copy_context().run,
            args=(asyncio.run, in_process_work()),
            daemon=True,
        ).start()
    rejected.extend(
        f"{rejected_file.filename} ({rejected_file.reason})"
        for rejected_file in result.rejected_files
    )
    return descriptors, rejected


def upload_generated_files(
    client: WebClient, channel: str, thread_ts: str | None, file_ids: list[str]
) -> None:
    if not file_ids:
        return
    file_store = get_default_file_store()
    uploads = []
    # The answer is already posted: a file that cannot be read is left out,
    # and the turn still counts as delivered.
    for file_id in file_ids:
        try:
            record = file_store.read_file_record(file_id)
            content = file_store.read_file(file_id, mode="b").read()
        except Exception:
            logger.exception("Could not read the answer's file %s", file_id)
            continue
        uploads.append({"file": content, "filename": record.display_name or file_id})
    if not uploads:
        return
    try:
        client.files_upload_v2(
            file_uploads=uploads, channel=channel, thread_ts=thread_ts
        )
    except SlackApiError as e:
        logger.warning(
            "Could not post the answer's files to Slack: %s", e.response.get("error")
        )
