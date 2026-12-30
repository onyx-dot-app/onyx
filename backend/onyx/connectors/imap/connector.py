import calendar
import copy
import email
import hashlib
import imaplib
import json
import os
import re
import ssl
from datetime import date, datetime, timedelta, timezone
from email.message import Message
from email.utils import getaddresses
from typing import Any, cast

import bs4
from pydantic import BaseModel

from onyx.access.models import ExternalAccess
from onyx.configs.constants import DocumentSource
from onyx.connectors.imap.config import DEFAULT_IMAP_PORT_NUMBER
from onyx.connectors.imap.models import EmailHeaders, message_document_id
from onyx.connectors.interfaces import (
    CheckpointedConnectorWithPermSync,
    CheckpointOutput,
    CredentialsConnector,
    CredentialsProviderInterface,
    SecondsSinceUnixEpoch,
)
from onyx.connectors.models import (
    BasicExpertInfo,
    ConnectorCheckpoint,
    ConnectorFailure,
    Document,
    DocumentFailure,
    TextSection,
)
from onyx.connectors.outbound_http import SILENT_SOURCE_TIMEOUT_SECONDS
from onyx.utils.logger import setup_logger

logger = setup_logger()


_IMAP_OKAY_STATUS = "OK"
_PAGE_SIZE = 100
_USERNAME_KEY = "imap_username"
_PASSWORD_KEY = "imap_password"
_INTERNALDATE_FETCH_BATCH_SIZE = 500
# The stdlib's RFC 3501 INTERNALDATE regex and month table; typeshed omits them.
_IMAP_INTERNALDATE_RE = imaplib.InternalDate  # ty: ignore[unresolved-attribute]
_IMAP_MON2NUM: dict[bytes, int] = imaplib.Mon2num  # ty: ignore[unresolved-attribute]
# A LIST response line: `(<attributes>) <delimiter> <name>` (RFC 3501 7.2.2).
_IMAP_LIST_RE = re.compile(
    r'\((?P<attributes>[^)]*)\)\s+(?:"(?:[^"\\]|\\.)*"|NIL)\s+"?(?P<name>.+?)"?$'
)
_UNSELECTABLE_MAILBOX_ATTRIBUTES = frozenset({"\\noselect", "\\nonexistent"})
_WHOLE_MESSAGE_WITHOUT_SEEN = "(BODY.PEEK[])"


class CurrentMailbox(BaseModel):
    mailbox: str
    todo_email_ids: list[str]


# An email has a list of mailboxes.
# Each mailbox has a list of email-ids inside of it.
#
# Usage:
# To use this checkpointer, first fetch all the mailboxes.
# Then, pop a mailbox and fetch all of its email-ids.
# Then, pop each email-id and fetch its content (and parse it, etc..).
# When you have popped all email-ids for this mailbox, pop the next mailbox and repeat the above process until you're done.
#
# For initial checkpointing, set both fields to `None`.
class ImapCheckpoint(ConnectorCheckpoint):
    todo_mailboxes: list[str] | None = None
    current_mailbox: CurrentMailbox | None = None


class ImapConnector(
    CredentialsConnector,
    CheckpointedConnectorWithPermSync[ImapCheckpoint],
):
    def __init__(
        self,
        host: str,
        port: int = DEFAULT_IMAP_PORT_NUMBER,
        mailboxes: list[str] | None = None,
    ) -> None:
        self._host = host
        self._port = port
        # Blank entries name no mailbox, so a list of only those means all.
        self._mailboxes = [
            mailbox for mailbox in mailboxes or [] if mailbox.strip()
        ] or None
        self._credentials: dict[str, Any] | None = None

    @property
    def credentials(self) -> dict[str, Any]:
        if not self._credentials:
            raise RuntimeError(
                "Credentials have not been initialized; call `set_credentials_provider` first"
            )
        return self._credentials

    def _get_mail_client(self) -> imaplib.IMAP4_SSL:
        """
        Returns a new `imaplib.IMAP4_SSL` instance.

        The `imaplib.IMAP4_SSL` object is supposed to be an "ephemeral" object; it's not something that you can login,
        logout, then log back into again. I.e., the following will fail:

        ```py
        mail_client.login(..)
        mail_client.logout();
        mail_client.login(..)
        ```

        Therefore, you need a fresh, new instance in order to operate with IMAP. This function gives one to you.

        # Notes
        This function will throw an error if the credentials have not yet been set.
        """

        def get_or_raise(name: str) -> str:
            value = self.credentials.get(name)
            if not value:
                raise RuntimeError(f"Credential item {name=} was not found")
            if not isinstance(value, str):
                raise RuntimeError(
                    f"Credential item {name=} must be of type str, instead received {type(name)=}"
                )
            return value

        username = get_or_raise(_USERNAME_KEY)
        password = get_or_raise(_PASSWORD_KEY)

        # imaplib defaults to an unverified context; pass an explicit one so the
        # certificate and hostname are checked before credentials are sent.
        mail_client = imaplib.IMAP4_SSL(
            host=self._host,
            port=self._port,
            ssl_context=ssl.create_default_context(),
            timeout=SILENT_SOURCE_TIMEOUT_SECONDS,
        )
        status, _data = mail_client.login(user=username, password=password)

        if status != _IMAP_OKAY_STATUS:
            raise RuntimeError(f"Failed to log into imap server; {status=}")

        return mail_client

    def _load_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: ImapCheckpoint,
        include_perm_sync: bool,
    ) -> CheckpointOutput[ImapCheckpoint]:
        checkpoint = copy.deepcopy(checkpoint)
        checkpoint.has_more = True

        mail_client = self._get_mail_client()

        if checkpoint.todo_mailboxes is None:
            # This is the dummy checkpoint.
            # Fill it with mailboxes first.
            if self._mailboxes:
                checkpoint.todo_mailboxes = _sanitize_mailbox_names(self._mailboxes)
            else:
                fetched_mailboxes = _fetch_all_mailboxes_for_email_account(
                    mail_client=mail_client
                )
                if not fetched_mailboxes:
                    raise RuntimeError(
                        "Failed to find any mailboxes for this email account"
                    )
                checkpoint.todo_mailboxes = _sanitize_mailbox_names(fetched_mailboxes)

            return checkpoint

        if (
            not checkpoint.current_mailbox
            or not checkpoint.current_mailbox.todo_email_ids
        ):
            if not checkpoint.todo_mailboxes:
                checkpoint.has_more = False
                return checkpoint

            mailbox = checkpoint.todo_mailboxes.pop()
            email_ids = _fetch_email_ids_in_mailbox(
                mail_client=mail_client,
                mailbox=mailbox,
                start=start,
                end=end,
            )
            checkpoint.current_mailbox = CurrentMailbox(
                mailbox=mailbox,
                todo_email_ids=email_ids,
            )

        _select_mailbox(
            mail_client=mail_client, mailbox=checkpoint.current_mailbox.mailbox
        )
        current_todos = cast(
            list, copy.deepcopy(checkpoint.current_mailbox.todo_email_ids[:_PAGE_SIZE])
        )
        checkpoint.current_mailbox.todo_email_ids = (
            checkpoint.current_mailbox.todo_email_ids[_PAGE_SIZE:]
        )

        for email_id in current_todos:
            email_msg = _fetch_email(mail_client=mail_client, email_id=email_id)
            if not email_msg:
                logger.warning(
                    "Failed to fetch message email_id=%r; skipping", email_id
                )
                continue

            document_id = _build_document_id(
                host=self._host,
                port=self._port,
                username=self.credentials[_USERNAME_KEY],
                message_id=message_document_id(email_msg),
            )
            try:
                email_headers = EmailHeaders.from_email_msg(email_msg=email_msg)
                document = _convert_email_headers_and_body_into_document(
                    email_msg=email_msg,
                    email_headers=email_headers,
                    document_id=document_id,
                    include_perm_sync=include_perm_sync,
                )
            except Exception as e:
                logger.exception("Failed to convert email_id=%r", email_id)
                yield ConnectorFailure(
                    failed_document=DocumentFailure(document_id=document_id),
                    failure_message=f"Failed to convert email: {e}",
                    exception=e,
                )
                continue

            yield document

        return checkpoint

    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        raise NotImplementedError("Use `set_credentials_provider` instead")

    def validate_connector_settings(self) -> None:
        self._get_mail_client()

    def set_credentials_provider(
        self, credentials_provider: CredentialsProviderInterface
    ) -> None:
        self._credentials = credentials_provider.get_credentials()

    def load_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: ImapCheckpoint,
    ) -> CheckpointOutput[ImapCheckpoint]:
        return self._load_from_checkpoint(
            start=start, end=end, checkpoint=checkpoint, include_perm_sync=False
        )

    def build_dummy_checkpoint(self) -> ImapCheckpoint:
        return ImapCheckpoint(has_more=True)

    def validate_checkpoint_json(self, checkpoint_json: str) -> ImapCheckpoint:
        return ImapCheckpoint.model_validate_json(json_data=checkpoint_json)

    def load_from_checkpoint_with_perm_sync(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: ImapCheckpoint,
    ) -> CheckpointOutput[ImapCheckpoint]:
        return self._load_from_checkpoint(
            start=start, end=end, checkpoint=checkpoint, include_perm_sync=True
        )


def _fetch_all_mailboxes_for_email_account(mail_client: imaplib.IMAP4_SSL) -> list[str]:
    status, mailboxes_data = mail_client.list()
    if status != _IMAP_OKAY_STATUS:
        raise RuntimeError(f"Failed to fetch mailboxes; {status=}")

    mailboxes = []

    for mailboxes_raw in mailboxes_data:
        if isinstance(mailboxes_raw, bytes):
            mailboxes_str = mailboxes_raw.decode()
        elif isinstance(mailboxes_raw, str):
            mailboxes_str = mailboxes_raw
        else:
            logger.warning(
                "Expected the mailbox data to be of type str, instead got type(mailboxes_raw)=%r %s; skipping",
                type(mailboxes_raw),
                mailboxes_raw,
            )
            continue

        # The mailbox LIST response output can be found here:
        # https://www.rfc-editor.org/rfc/rfc3501.html#section-7.2.2
        #
        # The general format is:
        # `(<name-attributes>) <hierarchy-delimiter> <mailbox-name>`
        #
        # The delimiter is a quoted string, or NIL for a flat namespace.
        match = _IMAP_LIST_RE.match(mailboxes_str)
        if not match:
            logger.warning(
                "Invalid mailbox-data formatting structure: mailboxes_str=%r; skipping",
                mailboxes_str,
            )
            continue

        # A name that only holds other mailboxes, such as Gmail's "[Gmail]",
        # cannot be selected, so a SELECT of it would fail the run.
        attributes = {attribute.lower() for attribute in match["attributes"].split()}
        if attributes & _UNSELECTABLE_MAILBOX_ATTRIBUTES:
            continue

        mailboxes.append(match["name"])

    return mailboxes


def _select_mailbox(mail_client: imaplib.IMAP4_SSL, mailbox: str) -> None:
    status, _ids = mail_client.select(mailbox=mailbox, readonly=True)
    if status != _IMAP_OKAY_STATUS:
        raise RuntimeError(f"Failed to select {mailbox=}")


def _fetch_email_ids_in_mailbox(
    mail_client: imaplib.IMAP4_SSL,
    mailbox: str,
    start: SecondsSinceUnixEpoch,
    end: SecondsSinceUnixEpoch,
) -> list[str]:
    """Return the ids of messages whose INTERNALDATE is in `[start, end)`.

    SEARCH compares only the calendar date of INTERNALDATE, in the server's own
    timezone. So search a day wider on each side, then filter on exact time.
    """
    _select_mailbox(mail_client=mail_client, mailbox=mailbox)

    since_day = datetime.fromtimestamp(start, tz=timezone.utc).date() - timedelta(
        days=1
    )
    before_day = datetime.fromtimestamp(end, tz=timezone.utc).date() + timedelta(days=2)
    search_criteria = (
        f'(SINCE "{_format_imap_date(since_day)}" '
        f'BEFORE "{_format_imap_date(before_day)}")'
    )

    status, email_ids_byte_array = mail_client.search(None, search_criteria)

    if status != _IMAP_OKAY_STATUS or not email_ids_byte_array:
        raise RuntimeError(f"Failed to fetch email ids; {status=}")

    # A server that sends no SEARCH response for a mailbox with no match gives
    # `[None]` through imaplib. That mailbox has no mail in the window.
    email_ids: bytes | None = email_ids_byte_array[0]
    if not email_ids:
        return []
    candidate_ids = [email_id.decode() for email_id in email_ids.split()]

    internal_dates = _fetch_internal_dates(
        mail_client=mail_client, email_ids=candidate_ids
    )
    # Keep a message whose INTERNALDATE is unknown; the document id dedups it.
    return [
        email_id
        for email_id in candidate_ids
        if (internal_date := internal_dates.get(email_id)) is None
        or start <= internal_date < end
    ]


def _format_imap_date(day: date) -> str:
    # Time2Internaldate gives '"dd-Mon-yyyy HH:MM:SS +zzzz"'; SEARCH takes the date.
    midnight = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    return imaplib.Time2Internaldate(midnight).strip('"').split(" ")[0]


def _fetch_internal_dates(
    mail_client: imaplib.IMAP4_SSL, email_ids: list[str]
) -> dict[str, float]:
    internal_dates: dict[str, float] = {}
    for i in range(0, len(email_ids), _INTERNALDATE_FETCH_BATCH_SIZE):
        message_set = ",".join(email_ids[i : i + _INTERNALDATE_FETCH_BATCH_SIZE])
        status, fetch_data = mail_client.fetch(
            message_set=message_set, message_parts="(INTERNALDATE)"
        )
        if status != _IMAP_OKAY_STATUS:
            raise RuntimeError(f"Failed to fetch INTERNALDATE; {status=}")

        for item in fetch_data:
            line = item[0] if isinstance(item, tuple) else item
            if not isinstance(line, bytes):
                continue
            parsed = _parse_internaldate_line(line)
            if parsed:
                internal_dates[parsed[0]] = parsed[1]
    return internal_dates


def _parse_internaldate_line(line: bytes) -> tuple[str, float] | None:
    """Return the sequence number and epoch of a FETCH INTERNALDATE line.

    `Internaldate2tuple` rolls an out-of-range day or zone over to a wrong time,
    so reject those first. The caller then keeps the message.
    """
    match = _IMAP_INTERNALDATE_RE.match(line)
    if not match or match["mon"] not in _IMAP_MON2NUM:
        return None
    _, days_in_month = calendar.monthrange(
        int(match["year"]), _IMAP_MON2NUM[match["mon"]]
    )
    if (
        not 1 <= int(match["day"]) <= days_in_month
        or int(match["zoneh"]) >= 24
        or int(match["zonem"]) >= 60
    ):
        return None

    local_time = imaplib.Internaldate2tuple(line)
    if local_time is None or local_time.tm_gmtoff is None:
        return None
    seq = line.split(b" ", 1)[0].decode()
    # Local struct_time back to an epoch without a mktime round trip.
    return seq, float(calendar.timegm(local_time) - local_time.tm_gmtoff)


def _fetch_email(mail_client: imaplib.IMAP4_SSL, email_id: str) -> Message | None:
    # BODY.PEEK[] returns the whole message, as RFC822 does, and never sets the
    # \Seen flag. RFC822 relies on the read-only SELECT alone to leave it unset.
    status, msg_data = mail_client.fetch(
        message_set=email_id, message_parts=_WHOLE_MESSAGE_WITHOUT_SEEN
    )
    if status != _IMAP_OKAY_STATUS or not msg_data:
        return None

    data = msg_data[0]
    # Not a tuple when the message was expunged after the search.
    if not isinstance(data, tuple):
        return None

    _metadata, raw_email = data
    return email.message_from_bytes(raw_email)


def _build_document_id(host: str, port: int, username: str, message_id: str) -> str:
    """The sender writes Message-ID, so hash it with the account. Otherwise a
    sender could pick the id of another connector's or account's document."""
    key = json.dumps([host, port, username, message_id])
    return f"{DocumentSource.IMAP.value}:{hashlib.sha256(key.encode()).hexdigest()}"


def _convert_email_headers_and_body_into_document(
    email_msg: Message,
    email_headers: EmailHeaders,
    document_id: str,
    include_perm_sync: bool,
) -> Document:
    sender_parsed = (
        _parse_singular_addr(raw_header=email_headers.sender)
        if email_headers.sender
        else None
    )
    parsed_recipients = (
        _parse_addrs(raw_header=email_headers.recipients)
        if email_headers.recipients
        else []
    )

    expert_info_map = {
        recipient_addr: BasicExpertInfo(
            display_name=recipient_name, email=recipient_addr
        )
        for recipient_name, recipient_addr in parsed_recipients
    }
    if sender_parsed is None:
        logger.warning(
            "Unable to parse sender header for email %s; indexing without sender attribution. raw_header=%r",
            email_headers.id,
            email_headers.sender,
        )
    else:
        sender_name, sender_addr = sender_parsed
        if sender_addr not in expert_info_map:
            expert_info_map[sender_addr] = BasicExpertInfo(
                display_name=sender_name, email=sender_addr
            )

    email_body = _parse_email_body(email_msg=email_msg, email_headers=email_headers)
    primary_owners = list(expert_info_map.values())
    external_access = (
        ExternalAccess(
            external_user_emails=set(expert_info_map.keys()),
            external_user_group_ids=set(),
            is_public=False,
        )
        if include_perm_sync
        else None
    )

    return Document(
        id=document_id,
        title=email_headers.subject,
        semantic_identifier=email_headers.subject,
        metadata={},
        source=DocumentSource.IMAP,
        sections=[TextSection(text=email_body)],
        primary_owners=primary_owners,
        external_access=external_access,
    )


def _parse_email_body(
    email_msg: Message,
    email_headers: EmailHeaders,
) -> str:
    body = None
    for part in email_msg.walk():
        if part.is_multipart():
            # Multipart parts are *containers* for other parts, not the actual content itself.
            # Therefore, we skip until we find the individual parts instead.
            continue

        charset = part.get_content_charset() or "utf-8"

        try:
            raw_payload = part.get_payload(decode=True)
            if not isinstance(raw_payload, bytes):
                logger.warning(
                    "Payload section from email was expected to be an array of bytes, instead got type(raw_payload)=%r, raw_payload=%r",
                    type(raw_payload),
                    raw_payload,
                )
                continue
            body = raw_payload.decode(charset)
            break
        except (UnicodeDecodeError, LookupError) as e:
            logger.warning("Could not decode part with charset %s: %s", charset, e)
            continue

    if not body:
        logger.warning(
            "Email with email_headers.id=%r has an empty body; returning an empty string",
            email_headers.id,
        )
        return ""

    soup = bs4.BeautifulSoup(markup=body, features="html.parser")

    return " ".join(str_section for str_section in soup.stripped_strings)


def _sanitize_mailbox_names(mailboxes: list[str]) -> list[str]:
    """
    Mailboxes with special characters in them must be enclosed by double-quotes, as per the IMAP protocol.
    Just to be safe, we wrap *all* mailboxes with double-quotes.
    """
    return [f'"{mailbox}"' for mailbox in mailboxes if mailbox]


def _parse_addrs(raw_header: str) -> list[tuple[str, str]]:
    # getaddresses honors RFC 5322 quoting, so a comma in a quoted name is kept.
    return [(name, addr) for name, addr in getaddresses([raw_header]) if addr]


def _parse_singular_addr(raw_header: str) -> tuple[str, str] | None:
    """Parse a header expected to carry a single email address.

    Returns ``None`` when no address can be recovered — callers skip
    attribution rather than aborting the whole indexing run (#7620).
    If multiple addresses are present (RFC 5322 §3.6.2 permits mailbox-list
    in ``From`` when a ``Sender`` header disambiguates), returns the first
    and logs a warning; dropping the email entirely would cost otherwise-
    valid content.
    """
    addrs = _parse_addrs(raw_header=raw_header)
    if not addrs:
        return None
    if len(addrs) >= 2:
        logger.warning(
            "Expected a singular address header but found %d; using the first. raw_header=%r",
            len(addrs),
            raw_header,
        )
    return addrs[0]


if __name__ == "__main__":
    import time

    from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
    from onyx.connectors.load_all import load_all_from_connector

    host = os.environ.get("IMAP_HOST")
    mailboxes_str = os.environ.get("IMAP_MAILBOXES")
    username = os.environ.get("IMAP_USERNAME")
    password = os.environ.get("IMAP_PASSWORD")

    mailboxes = (
        [mailbox.strip() for mailbox in mailboxes_str.split(",")]
        if mailboxes_str
        else []
    )

    if not host:
        raise RuntimeError("`IMAP_HOST` must be set")

    imap_connector = ImapConnector(
        host=host,
        mailboxes=mailboxes,
    )

    imap_connector.set_credentials_provider(
        OnyxStaticCredentialsProvider(
            tenant_id=None,
            connector_name=DocumentSource.IMAP,
            credential_json={
                _USERNAME_KEY: username,
                _PASSWORD_KEY: password,
            },
        )
    )

    for doc in load_all_from_connector(
        connector=imap_connector,
        start=0,
        end=time.time(),
    ).documents:
        print(doc)
