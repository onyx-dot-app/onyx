import asyncio
from collections.abc import AsyncGenerator, AsyncIterable, Iterable
from datetime import datetime, timezone
from typing import Any, cast

from aiohttp import ClientConnectionError
from discord import Client
from discord.channel import TextChannel, Thread
from discord.enums import MessageType
from discord.errors import DiscordServerError, HTTPException, LoginFailure
from discord.flags import Intents
from discord.http import Route
from discord.message import Message as DiscordMessage

from onyx.configs.app_configs import INDEX_BATCH_SIZE
from onyx.configs.constants import DocumentSource
from onyx.connectors.cross_connector_utils.server_wait import bound_server_wait
from onyx.connectors.exceptions import (
    CredentialInvalidError,
    RateLimitedValidationError,
    UnexpectedValidationError,
    UnreachableValidationError,
)
from onyx.connectors.interfaces import (
    GenerateDocumentsOutput,
    LoadConnector,
    PollConnector,
    SecondsSinceUnixEpoch,
)
from onyx.connectors.models import (
    ConnectorMissingCredentialError,
    Document,
    HierarchyNode,
    ImageSection,
    TextSection,
)
from onyx.utils.logger import setup_logger
from onyx.utils.retry_after import parse_retry_after_seconds

logger = setup_logger()


_DISCORD_DOC_ID_PREFIX = "DISCORD_"
_SNIPPET_LENGTH = 30
_SERVICE_UNAVAILABLE_STATUS = 503
_SERVICE_UNAVAILABLE_TRIES = 5


def _retry_service_unavailable(discord_client: Client) -> None:
    """Makes the client repeat a request that Discord answers with 503. The
    library itself repeats only 500, 502, 504 and 524. The connector only
    reads, so a repeat is safe."""
    send = discord_client.http.request

    async def request(route: Route, **kwargs: Any) -> Any:
        for attempt in range(1, _SERVICE_UNAVAILABLE_TRIES):
            try:
                return await send(route, **kwargs)
            except DiscordServerError as e:
                if e.status != _SERVICE_UNAVAILABLE_STATUS:
                    raise
                retry_after = parse_retry_after_seconds(
                    e.response.headers.get("Retry-After")
                )
                delay = (
                    bound_server_wait(retry_after, "discord")
                    if retry_after is not None
                    else 2 ** (attempt - 1)
                )
                logger.warning(
                    "Discord answered 503, retrying in %s seconds: path=%s attempt=%s",
                    delay,
                    route.path,
                    attempt,
                )
                await asyncio.sleep(delay)
        return await send(route, **kwargs)

    discord_client.http.request = request  # ty: ignore[invalid-assignment]


def _convert_message_to_document(
    message: DiscordMessage,
    sections: list[TextSection],
) -> Document:
    """
    Convert a discord message to a document
    Sections are collected before calling this function because it relies on async
        calls to fetch the thread history if there is one
    """

    metadata: dict[str, str | list[str]] = {}
    semantic_substring = ""

    # Only messages from TextChannels will make it here but we have to check for it anyways
    if isinstance(message.channel, TextChannel) and (
        channel_name := message.channel.name
    ):
        metadata["Channel"] = channel_name
        semantic_substring += f" in Channel: #{channel_name}"

    title = ""

    if isinstance(message.channel, Thread):
        title = message.channel.name

        metadata["Thread"] = title

        semantic_substring += f" in Thread: {title}"

    snippet: str = (
        message.content[:_SNIPPET_LENGTH].rstrip() + "..."
        if len(message.content) > _SNIPPET_LENGTH
        else message.content
    )

    semantic_identifier = f"{message.author.name} said{semantic_substring}: {snippet}"

    return Document(
        id=f"{_DISCORD_DOC_ID_PREFIX}{message.id}",
        source=DocumentSource.DISCORD,
        semantic_identifier=semantic_identifier,
        doc_updated_at=message.edited_at,
        doc_created_at=message.created_at,
        title=title,
        sections=(cast(list[TextSection | ImageSection], sections)),
        metadata=metadata,
    )


async def _fetch_filtered_channels(
    discord_client: Client,
    server_ids: list[int] | None,
    channel_names: list[str] | None,
) -> list[TextChannel]:
    filtered_channels: list[TextChannel] = []

    for channel in discord_client.get_all_channels():
        if not channel.permissions_for(channel.guild.me).read_message_history:
            continue
        if not isinstance(channel, TextChannel):
            continue
        if server_ids and len(server_ids) > 0 and channel.guild.id not in server_ids:
            continue
        if channel_names and channel.name not in channel_names:
            continue
        filtered_channels.append(channel)

    logger.info("Found %s channels for the authenticated user", len(filtered_channels))
    return filtered_channels


async def _fetch_documents_from_channel(
    channel: TextChannel,
    start_time: datetime | None,
    end_time: datetime | None,
) -> AsyncIterable[Document]:
    discord_epoch = datetime(2015, 1, 1, tzinfo=timezone.utc)
    if start_time and start_time < discord_epoch:
        start_time = discord_epoch

    # NOTE: limit=None is the correct way to fetch all messages and threads with pagination
    # The discord package erroneously uses limit for both pagination AND number of results
    # This causes the history and archived_threads methods to return 100 results even if there are more results within the filters
    # Pagination is handled automatically (100 results at a time) when limit=None

    async for channel_message in channel.history(
        limit=None,
        after=start_time,
        before=end_time,
    ):
        if channel_message.type != MessageType.default:
            continue

        sections: list[TextSection] = [
            TextSection(
                text=channel_message.content,
                link=channel_message.jump_url,
            )
        ]

        yield _convert_message_to_document(channel_message, sections)

    for active_thread in channel.threads:
        async for thread_message in active_thread.history(
            limit=None,
            after=start_time,
            before=end_time,
        ):
            if thread_message.type != MessageType.default:
                continue

            sections = [
                TextSection(
                    text=thread_message.content,
                    link=thread_message.jump_url,
                )
            ]

            yield _convert_message_to_document(thread_message, sections)

    async for archived_thread in channel.archived_threads(
        limit=None,
    ):
        async for thread_message in archived_thread.history(
            limit=None,
            after=start_time,
            before=end_time,
        ):
            if thread_message.type != MessageType.default:
                continue

            sections = [
                TextSection(
                    text=thread_message.content,
                    link=thread_message.jump_url,
                )
            ]

            yield _convert_message_to_document(thread_message, sections)


def _manage_async_retrieval(
    token: str,
    requested_start_date_string: str,
    channel_names: list[str],
    server_ids: list[int],
    start: datetime | None = None,
    end: datetime | None = None,
) -> Iterable[Document]:
    pull_date: datetime | None = (
        datetime.strptime(requested_start_date_string, "%Y-%m-%d").replace(
            tzinfo=timezone.utc
        )
        if requested_start_date_string
        else None
    )

    start_time = max(filter(None, [start, pull_date])) if start or pull_date else None

    end_time: datetime | None = end

    async def _async_fetch() -> AsyncGenerator[Document, None]:
        intents = Intents.default()
        intents.message_content = True
        async with Client(intents=intents) as discord_client:
            _retry_service_unavailable(discord_client)
            start_task = asyncio.create_task(discord_client.start(token))
            ready_task = asyncio.create_task(discord_client.wait_until_ready())

            done, _ = await asyncio.wait(
                {start_task, ready_task},
                return_when=asyncio.FIRST_COMPLETED,
            )

            # start() runs indefinitely once connected, so it only lands
            # in `done` when login/connection failed — propagate the error.
            if start_task in done:
                ready_task.cancel()
                start_task.result()

            filtered_channels: list[TextChannel] = await _fetch_filtered_channels(
                discord_client=discord_client,
                server_ids=server_ids,
                channel_names=channel_names,
            )

            for channel in filtered_channels:
                async for doc in _fetch_documents_from_channel(
                    channel=channel,
                    start_time=start_time,
                    end_time=end_time,
                ):
                    yield doc

    def run_and_yield() -> Iterable[Document]:
        loop = asyncio.new_event_loop()
        async_gen = _async_fetch()
        try:
            while True:
                try:
                    doc = loop.run_until_complete(anext(async_gen))
                    yield doc
                except StopAsyncIteration:
                    break
        finally:
            # Must close the async generator before the loop so the Discord
            # client's `async with` block can await its shutdown coroutine.
            # The nested try/finally ensures the loop always closes even if
            # aclose() raises (same pattern as cursor.close() before conn.close()).
            try:
                loop.run_until_complete(async_gen.aclose())
            finally:
                loop.close()

    return run_and_yield()


class DiscordConnector(PollConnector, LoadConnector):
    def __init__(
        self,
        server_ids: list[str] | None = None,
        channel_names: list[str] | None = None,
        start_date: str | None = None,
        batch_size: int = INDEX_BATCH_SIZE,
    ):
        if channel_names is None:
            channel_names = []
        if server_ids is None:
            server_ids = []
        self.batch_size = batch_size
        self.channel_names: list[str] = channel_names or []
        self.server_ids: list[int] = (
            [int(server_id) for server_id in server_ids] if server_ids else []
        )
        self._discord_bot_token: str | None = None
        self.requested_start_date_string: str = start_date or ""

    @property
    def discord_bot_token(self) -> str:
        if self._discord_bot_token is None:
            raise ConnectorMissingCredentialError("Discord")
        return self._discord_bot_token

    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        self._discord_bot_token = credentials["discord_bot_token"]
        return None

    def validate_connector_settings(self) -> None:
        loop = asyncio.new_event_loop()
        try:
            client = Client(intents=Intents.default())
            try:
                loop.run_until_complete(client.login(self.discord_bot_token))
            except LoginFailure as e:
                raise CredentialInvalidError(f"Invalid Discord bot token: {e}")
            except ClientConnectionError as e:
                raise UnreachableValidationError(
                    f"Onyx cannot reach Discord: {e}"
                ) from e
            except HTTPException as e:
                if e.status == 429:
                    raise RateLimitedValidationError(
                        f"Discord rate limited the login: {e}"
                    ) from e
                if e.status >= 500:
                    raise UnexpectedValidationError(f"Discord server error: {e}") from e
                raise
            finally:
                loop.run_until_complete(client.close())
        finally:
            loop.close()

    def _manage_doc_batching(
        self,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> GenerateDocumentsOutput:
        doc_batch: list[Document | HierarchyNode] = []
        for doc in _manage_async_retrieval(
            token=self.discord_bot_token,
            requested_start_date_string=self.requested_start_date_string,
            channel_names=self.channel_names,
            server_ids=self.server_ids,
            start=start,
            end=end,
        ):
            doc_batch.append(doc)
            if len(doc_batch) >= self.batch_size:
                yield doc_batch
                doc_batch = []

        if doc_batch:
            yield doc_batch

    def poll_source(
        self, start: SecondsSinceUnixEpoch, end: SecondsSinceUnixEpoch
    ) -> GenerateDocumentsOutput:
        return self._manage_doc_batching(
            datetime.fromtimestamp(start, tz=timezone.utc),
            datetime.fromtimestamp(end, tz=timezone.utc),
        )

    def load_from_state(self) -> GenerateDocumentsOutput:
        return self._manage_doc_batching(None, None)


if __name__ == "__main__":
    import os
    import time

    end = time.time()
    start = end - 24 * 60 * 60 * 1
    server_ids: str | None = os.environ.get("server_ids", None)
    channel_names: str | None = os.environ.get("channel_names", None)

    connector = DiscordConnector(
        server_ids=server_ids.split(",") if server_ids else [],
        channel_names=channel_names.split(",") if channel_names else [],
        start_date=os.environ.get("start_date", None),
    )
    connector.load_credentials(
        {"discord_bot_token": os.environ.get("discord_bot_token")}
    )

    for doc_batch in connector.poll_source(start, end):
        for doc in doc_batch:
            print(doc)
