"""Sends an email through the configured mail provider: Amazon SES, SendGrid
or an SMTP server."""

import base64
import smtplib
import threading
from collections.abc import Callable, Iterable, Sequence
from email import encoders
from email.mime.base import MIMEBase
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate, make_msgid, parseaddr
from typing import Any

import sendgrid
from email_validator import EmailNotValidError, validate_email
from sendgrid.helpers.mail import (
    Attachment,
    Cc,
    Content,
    ContentId,
    Disposition,
    Email,
    FileContent,
    FileName,
    FileType,
    Header,
    Mail,
    ReplyTo,
    To,
)

from onyx.configs.app_configs import (
    EMAIL_ARCHIVE_BCC_ADDRESSES,
    EMAIL_CONFIGURED,
    EMAIL_FROM,
    EMAIL_PROVIDER,
    EMAIL_PROVIDER_SES,
    EMAIL_REPLY_TO,
    SENDGRID_API_KEY,
    SES_CONFIGURATION_SET,
    SES_REGION,
    SMTP_PASS,
    SMTP_PORT,
    SMTP_SERVER,
    SMTP_STARTTLS,
    SMTP_USER,
)
from onyx.email.layout.models import RenderedEmail
from onyx.email.models import EmailAttachment, OutgoingEmail
from onyx.utils.logger import setup_logger

logger = setup_logger()

# A mail server that stops answering must not hold the caller forever.
_EMAIL_SEND_TIMEOUT_SECONDS = 30

# No sesv2 type stubs are installed.
_ses_client: Any = None
_ses_client_lock = threading.Lock()


def send_email(
    user_email: str,
    subject: str,
    html_body: str,
    text_body: str,
    mail_from: str = EMAIL_FROM,
    inline_images: Sequence[tuple[str, bytes]] = (),
    *,
    archive: bool = True,
    reply_to: str | None = None,
    unsubscribe_url: str | None = None,
    cc: Sequence[str] = (),
    attachments: Sequence[EmailAttachment] = (),
) -> None:
    """``inline_images`` are (content ID, PNG bytes) pairs the HTML shows.
    ``archive=False`` keeps the email out of the archive copies. Use it for
    an email whose content is a credential, such as a sign-in link.
    ``reply_to`` sends replies to that address instead of the sender, and
    defaults to ``EMAIL_REPLY_TO``. ``unsubscribe_url`` adds the one-click
    unsubscribe headers that mail providers show as a button, and keeps the
    email out of the archive copies, which would carry the person's link.
    ``cc`` addresses see the email too; one equal to the recipient is left out."""
    if not EMAIL_CONFIGURED:
        raise ValueError("Email is not configured.")
    cc_addresses = _distinct(cc, exclude=(user_email,))
    archive = archive and not unsubscribe_url
    email = OutgoingEmail(
        recipient=user_email,
        cc=cc_addresses,
        bcc=(
            _distinct(EMAIL_ARCHIVE_BCC_ADDRESSES, exclude=(user_email, *cc_addresses))
            if archive
            else ()
        ),
        mail_from=mail_from,
        reply_to=reply_to or EMAIL_REPLY_TO or None,
        subject=subject,
        html=html_body,
        text=text_body,
        inline_images=tuple(inline_images),
        attachments=tuple(attachments),
        unsubscribe_url=unsubscribe_url,
    )
    _SEND(email)


def send_rendered_email(
    user_email: str,
    rendered: RenderedEmail,
    mail_from: str = EMAIL_FROM,
    *,
    archive: bool = True,
    reply_to: str | None = None,
    cc: Sequence[str] = (),
    attachments: Sequence[EmailAttachment] = (),
) -> None:
    """Sends an email built by the email layout, with its images and, for an
    email the person can stop, the unsubscribe headers."""
    send_email(
        user_email,
        rendered.subject,
        rendered.html,
        rendered.text,
        mail_from,
        inline_images=rendered.images,
        archive=archive,
        reply_to=reply_to,
        unsubscribe_url=rendered.unsubscribe_url,
        cc=cc,
        attachments=attachments,
    )


def _distinct(addresses: Iterable[str], exclude: Iterable[str]) -> tuple[str, ...]:
    """``addresses`` in order, without repeats or the ``exclude`` ones, compared
    without case or surrounding spaces. SendGrid refuses an address that
    appears twice across To, Cc and Bcc. Each is compared in its Punycode form,
    so bücher.de and xn--bcher-kva.de match; lower(), not casefold(), keeps
    faß.de and fass.de apart."""
    seen = {_address_key(address) for address in exclude}
    distinct: list[str] = []
    for address in addresses:
        key = _address_key(address)
        if key and key not in seen:
            seen.add(key)
            distinct.append(address)
    return tuple(distinct)


def _address_key(address: str) -> str:
    return _ascii_address(address.strip()).lower()


def _unsubscribe_headers(unsubscribe_url: str | None) -> list[tuple[str, str]]:
    """The RFC 8058 headers. A mail provider posts to the URL when the person
    presses its unsubscribe button."""
    if not unsubscribe_url:
        return []
    return [
        ("List-Unsubscribe", f"<{unsubscribe_url}>"),
        ("List-Unsubscribe-Post", "List-Unsubscribe=One-Click"),
    ]


def send_with_sendgrid(email: OutgoingEmail) -> None:
    mail = Mail(
        from_email=Email(email.mail_from or "noreply@onyx.app"),
        to_emails=To(email.recipient),
        subject=email.subject,
        plain_text_content=Content("text/plain", email.text),
    )
    for address in email.cc:
        mail.add_cc(Cc(address))
    for address in email.bcc:
        mail.add_bcc(address)
    if email.reply_to:
        mail.reply_to = ReplyTo(email.reply_to)

    mail.add_content(Content("text/html", email.html))
    for name, value in _unsubscribe_headers(email.unsubscribe_url):
        mail.add_header(Header(name, value))

    for image_name, image_data in email.inline_images:
        image = _sendgrid_attachment(image_name, image_data, "image/png", "inline")
        image.content_id = ContentId(image_name)
        mail.add_attachment(image)
    for file in email.attachments:
        mail.add_attachment(
            _sendgrid_attachment(
                file.filename, file.content, file.content_type, "attachment"
            )
        )

    sg = sendgrid.SendGridAPIClient(api_key=SENDGRID_API_KEY)
    sg.client.timeout = _EMAIL_SEND_TIMEOUT_SECONDS
    response = sg.client.mail.send.post(request_body=mail.get())  # can raise
    if response.status_code != 202:
        logger.warning("Unexpected status code %s", response.status_code)


def _sendgrid_attachment(
    filename: str, content: bytes, content_type: str, disposition: str
) -> Attachment:
    attachment = Attachment()
    attachment.file_content = FileContent(base64.b64encode(content).decode())
    attachment.file_name = FileName(filename)
    attachment.file_type = FileType(content_type)
    attachment.disposition = Disposition(disposition)
    return attachment


def _build_mime_message(email: OutgoingEmail) -> MIMEMultipart:
    """The text and HTML parts, the HTML with its inline images, then each
    attached file. The Bcc addresses get no header."""
    msg = MIMEMultipart("alternative")
    # Add text part first (lowest priority)
    msg.attach(MIMEText(email.text, "plain"))
    if email.inline_images:
        related = MIMEMultipart("related")
        related.attach(MIMEText(email.html, "html"))
        for image_name, image_data in email.inline_images:
            img = MIMEImage(image_data, _subtype="png")
            img.add_header("Content-ID", f"<{image_name}>")
            img.add_header("Content-Disposition", "inline", filename=image_name)
            related.attach(img)
        msg.attach(related)
    else:
        msg.attach(MIMEText(email.html, "html"))

    if email.attachments:
        mixed = MIMEMultipart("mixed")
        mixed.attach(msg)
        for file in email.attachments:
            mixed.attach(_mime_attachment(file))
        msg = mixed

    msg["Subject"] = email.subject
    msg["To"] = email.recipient
    if email.cc:
        msg["Cc"] = ", ".join(email.cc)
    msg["From"] = email.mail_from
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="onyx.app")
    if email.reply_to:
        msg["Reply-To"] = email.reply_to
    for name, value in _unsubscribe_headers(email.unsubscribe_url):
        msg[name] = value
    return msg


def _mime_attachment(file: EmailAttachment) -> MIMEBase:
    maintype, _, subtype = file.content_type.partition("/")
    part = MIMEBase(maintype, subtype or "octet-stream")
    part.set_payload(file.content)
    encoders.encode_base64(part)
    part.add_header("Content-Disposition", "attachment", filename=file.filename)
    return part


def _ascii_address(address: str) -> str:
    """The address with a non-ASCII domain in Punycode, which SES needs and an
    SMTP server without SMTPUTF8 needs. The stored address keeps its Unicode
    form. email_validator uses IDNA2008, as for the stored address; the
    IDNA2003 stdlib codec maps a domain such as faß.de to fass.de."""
    name, addr = parseaddr(address)
    if addr.isascii():
        return address
    try:
        ascii_addr = validate_email(addr, check_deliverability=False).ascii_email
    except EmailNotValidError:
        return address
    if ascii_addr is None:
        return address
    return formataddr((name, ascii_addr)) if name else ascii_addr


def _with_ascii_domains(email: OutgoingEmail) -> OutgoingEmail:
    """Every address in Punycode, for the envelope and the headers alike."""
    return email.model_copy(
        update={
            "recipient": _ascii_address(email.recipient),
            "cc": tuple(_ascii_address(address) for address in email.cc),
            "bcc": tuple(_ascii_address(address) for address in email.bcc),
            "mail_from": _ascii_address(email.mail_from),
            "reply_to": _ascii_address(email.reply_to) if email.reply_to else None,
        }
    )


def send_with_smtp(email: OutgoingEmail) -> None:
    """Fails only when the server refuses the recipient's own address. A
    refused Cc or archive copy is a warning; SendGrid and SES instead refuse
    the whole email."""
    if not email.mail_from:
        raise ValueError("EMAIL_FROM must be set when SMTP_USER is not provided")
    email = _with_ascii_domains(email)
    msg = _build_mime_message(email)

    refused: dict[str, tuple[int, bytes]] | None = None
    try:
        with smtplib.SMTP(
            SMTP_SERVER, SMTP_PORT, timeout=_EMAIL_SEND_TIMEOUT_SECONDS
        ) as s:
            if SMTP_STARTTLS:
                s.starttls()
            if SMTP_USER and SMTP_PASS:
                s.login(SMTP_USER, SMTP_PASS)
            refused = s.send_message(
                msg, to_addrs=[email.recipient, *email.cc, *email.bcc]
            )
    except OSError:
        # SMTP errors are OSErrors too. Closing the connection can raise after
        # the server has already accepted the email.
        if refused is None:
            raise
        logger.warning("The SMTP server accepted the email, then failed to close")
    # The server refuses only some addresses without raising.
    if email.recipient in refused:
        raise smtplib.SMTPRecipientsRefused({email.recipient: refused[email.recipient]})
    if refused:
        logger.warning("The SMTP server refused %d of the copies", len(refused))


def _get_ses_client() -> Any:
    global _ses_client
    with _ses_client_lock:
        if _ses_client is None:
            import boto3
            from botocore.config import Config

            _ses_client = boto3.client(
                "sesv2",
                region_name=SES_REGION,
                config=Config(
                    connect_timeout=10,
                    read_timeout=_EMAIL_SEND_TIMEOUT_SECONDS,
                    retries={"max_attempts": 3, "mode": "standard"},
                ),
            )
        return _ses_client


def send_with_ses(email: OutgoingEmail) -> None:
    """Send through Amazon SES. Credentials come from the default AWS chain.
    A raw MIME message keeps the inline images and the attached files."""
    if not email.mail_from:
        raise ValueError("EMAIL_FROM must be set to send email through SES")
    email = _with_ascii_domains(email)
    destination: dict[str, Any] = {"ToAddresses": [email.recipient]}
    if email.cc:
        destination["CcAddresses"] = list(email.cc)
    if email.bcc:
        destination["BccAddresses"] = list(email.bcc)
    request: dict[str, Any] = {
        "FromEmailAddress": email.mail_from,
        "Destination": destination,
        "Content": {"Raw": {"Data": _build_mime_message(email).as_bytes()}},
    }
    if SES_CONFIGURATION_SET:
        request["ConfigurationSetName"] = SES_CONFIGURATION_SET
    try:
        _get_ses_client().send_email(**request)
    except Exception:
        logger.exception("Failed to send email through SES")
        raise


def _provider_for(
    provider: str | None, sendgrid_api_key: str
) -> Callable[[OutgoingEmail], None]:
    if provider == EMAIL_PROVIDER_SES:
        return send_with_ses
    if sendgrid_api_key:
        return send_with_sendgrid
    return send_with_smtp


# The configured mail provider, chosen once at startup.
_SEND = _provider_for(EMAIL_PROVIDER, SENDGRID_API_KEY)
