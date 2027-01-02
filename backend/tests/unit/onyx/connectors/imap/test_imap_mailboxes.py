from unittest.mock import MagicMock, patch

from onyx.connectors.imap.connector import (
    ImapCheckpoint,
    ImapConnector,
    _fetch_all_mailboxes_for_email_account,
    _fetch_email,
)


def _first_checkpoint(connector: ImapConnector, client: MagicMock) -> ImapCheckpoint:
    with patch.object(ImapConnector, "_get_mail_client", return_value=client):
        run = connector.load_from_checkpoint(
            start=0, end=1, checkpoint=connector.build_dummy_checkpoint()
        )
        try:
            while True:
                next(run)
        except StopIteration as stop:
            return stop.value


def test_listing_skips_mailboxes_that_cannot_be_selected() -> None:
    client = MagicMock()
    client.list.return_value = (
        "OK",
        [
            b'(\\HasNoChildren) "/" "INBOX"',
            b'(\\HasChildren \\Noselect) "/" "[Gmail]"',
            b'(\\HasNoChildren \\Sent) "/" "[Gmail]/Sent Mail"',
            b"(\\HasNoChildren) NIL Archive",
        ],
    )

    mailboxes = _fetch_all_mailboxes_for_email_account(mail_client=client)

    assert mailboxes == ["INBOX", "[Gmail]/Sent Mail", "Archive"]
    client.list.assert_called_once_with()


def test_no_mailboxes_given_indexes_every_selectable_mailbox() -> None:
    client = MagicMock()
    client.list.return_value = (
        "OK",
        [
            b'(\\HasChildren \\Noselect) "/" "[Gmail]"',
            b'(\\HasNoChildren) "/" "INBOX"',
        ],
    )

    checkpoint = _first_checkpoint(ImapConnector(host="imap.example.com"), client)

    assert checkpoint.todo_mailboxes == ['"INBOX"']


def test_blank_mailbox_entries_mean_every_mailbox() -> None:
    client = MagicMock()
    client.list.return_value = ("OK", [b'(\\HasNoChildren) "/" "INBOX"'])
    connector = ImapConnector(host="imap.example.com", mailboxes=["", "  "])

    checkpoint = _first_checkpoint(connector, client)

    assert checkpoint.todo_mailboxes == ['"INBOX"']
    client.list.assert_called_once_with()


def test_fetch_does_not_mark_the_message_as_read() -> None:
    raw = b"Subject: s\r\n\r\nbody\r\n"
    client = MagicMock()
    client.fetch.return_value = ("OK", [(b"1 (BODY[] {20}", raw), b")"])

    message = _fetch_email(mail_client=client, email_id="1")

    assert message is not None
    assert message["Subject"] == "s"
    # RFC 3501: BODY.PEEK[] does not set the \Seen flag.
    client.fetch.assert_called_once_with(message_set="1", message_parts="(BODY.PEEK[])")
