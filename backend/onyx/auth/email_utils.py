import base64
import smtplib
import threading
from collections.abc import Sequence
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate, make_msgid, parseaddr
from typing import Any

import sendgrid
from email_validator import EmailNotValidError, validate_email
from sendgrid.helpers.mail import (
    Attachment,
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
    MAGIC_LINK_TTL_SECONDS,
    SENDGRID_API_KEY,
    SES_CONFIGURATION_SET,
    SES_REGION,
    SMTP_PASS,
    SMTP_PORT,
    SMTP_SERVER,
    SMTP_STARTTLS,
    SMTP_USER,
)
from onyx.db.models import User
from onyx.server.features.email_layout.blocks import Button, Note, Paragraph, literal
from onyx.server.features.email_layout.branding import load_branding
from onyx.server.features.email_layout.layout import render_email
from onyx.server.features.email_layout.models import Branding, Footer, RenderedEmail
from onyx.utils.logger import setup_logger
from shared_configs.configs import MULTI_TENANT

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
) -> None:
    """``inline_images`` are (content ID, PNG bytes) pairs the HTML shows.
    ``archive=False`` keeps the email out of the archive copies. Use it for
    an email whose content is a credential, such as a sign-in link.
    ``reply_to`` sends replies to that address instead of the sender, and
    defaults to ``EMAIL_REPLY_TO``. ``unsubscribe_url`` adds the one-click
    unsubscribe headers that mail providers show as a button, and keeps the
    email out of the archive copies, which would carry the person's link."""
    if not EMAIL_CONFIGURED:
        raise ValueError("Email is not configured.")
    reply_to = reply_to or EMAIL_REPLY_TO or None
    archive = archive and not unsubscribe_url

    if EMAIL_PROVIDER == EMAIL_PROVIDER_SES:
        send_email_with_ses(
            user_email,
            subject,
            html_body,
            text_body,
            mail_from,
            inline_images,
            archive=archive,
            reply_to=reply_to,
            unsubscribe_url=unsubscribe_url,
        )
        return

    if SENDGRID_API_KEY:
        send_email_with_sendgrid(
            user_email,
            subject,
            html_body,
            text_body,
            mail_from,
            inline_images,
            archive=archive,
            reply_to=reply_to,
            unsubscribe_url=unsubscribe_url,
        )
        return

    send_email_with_smtplib(
        user_email,
        subject,
        html_body,
        text_body,
        mail_from,
        inline_images,
        archive=archive,
        reply_to=reply_to,
        unsubscribe_url=unsubscribe_url,
    )


def _unsubscribe_headers(unsubscribe_url: str | None) -> list[tuple[str, str]]:
    """The RFC 8058 headers. A mail provider posts to the URL when the person
    presses its unsubscribe button."""
    if not unsubscribe_url:
        return []
    return [
        ("List-Unsubscribe", f"<{unsubscribe_url}>"),
        ("List-Unsubscribe-Post", "List-Unsubscribe=One-Click"),
    ]


def _get_archive_bcc_addresses(
    user_email: str, archive: bool = True
) -> tuple[str, ...]:
    if not archive:
        return ()
    seen_addresses = {user_email.casefold()}
    archive_bcc_addresses: list[str] = []

    for bcc_address in EMAIL_ARCHIVE_BCC_ADDRESSES:
        normalized_bcc_address = bcc_address.casefold()
        if normalized_bcc_address in seen_addresses:
            continue

        seen_addresses.add(normalized_bcc_address)
        archive_bcc_addresses.append(bcc_address)

    return tuple(archive_bcc_addresses)


def send_email_with_sendgrid(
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
) -> None:
    from_email = Email(mail_from) if mail_from else Email("noreply@onyx.app")
    to_email = To(user_email)

    mail = Mail(
        from_email=from_email,
        to_emails=to_email,
        subject=subject,
        plain_text_content=Content("text/plain", text_body),
    )

    for bcc_address in _get_archive_bcc_addresses(user_email, archive):
        mail.add_bcc(bcc_address)
    if reply_to:
        mail.reply_to = ReplyTo(reply_to)

    mail.add_content(Content("text/html", html_body))
    for name, value in _unsubscribe_headers(unsubscribe_url):
        mail.add_header(Header(name, value))

    for image_name, image_data in inline_images:
        encoded_image = base64.b64encode(image_data).decode()
        attachment = Attachment()
        attachment.file_content = FileContent(encoded_image)
        attachment.file_name = FileName(image_name)
        attachment.file_type = FileType("image/png")
        attachment.disposition = Disposition("inline")
        attachment.content_id = ContentId(image_name)

        mail.add_attachment(attachment)

    mail_json = mail.get()

    sg = sendgrid.SendGridAPIClient(api_key=SENDGRID_API_KEY)
    sg.client.timeout = _EMAIL_SEND_TIMEOUT_SECONDS
    response = sg.client.mail.send.post(request_body=mail_json)  # can raise
    if response.status_code != 202:
        logger.warning("Unexpected status code %s", response.status_code)


def _build_mime_message(
    user_email: str,
    subject: str,
    html_body: str,
    text_body: str,
    mail_from: str,
    inline_images: Sequence[tuple[str, bytes]],
    reply_to: str | None,
    unsubscribe_url: str | None,
) -> MIMEMultipart:
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["To"] = user_email
    msg["From"] = mail_from
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="onyx.app")
    if reply_to:
        msg["Reply-To"] = reply_to
    for name, value in _unsubscribe_headers(unsubscribe_url):
        msg[name] = value

    # Add text part first (lowest priority)
    text_part = MIMEText(text_body, "plain")
    msg.attach(text_part)

    if inline_images:
        related = MIMEMultipart("related")

        html_part = MIMEText(html_body, "html")
        related.attach(html_part)

        for image_name, image_data in inline_images:
            img = MIMEImage(image_data, _subtype="png")
            img.add_header("Content-ID", f"<{image_name}>")
            img.add_header("Content-Disposition", "inline", filename=image_name)
            related.attach(img)

        msg.attach(related)
    else:
        html_part = MIMEText(html_body, "html")
        msg.attach(html_part)
    return msg


def send_email_with_smtplib(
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
) -> None:
    archive_bcc_addresses = _get_archive_bcc_addresses(user_email, archive)
    if not mail_from:
        raise ValueError("EMAIL_FROM must be set when SMTP_USER is not provided")
    msg = _build_mime_message(
        user_email,
        subject,
        html_body,
        text_body,
        mail_from,
        inline_images,
        reply_to,
        unsubscribe_url,
    )

    refused: dict[str, tuple[int, bytes]] | None = None
    try:
        with smtplib.SMTP(
            SMTP_SERVER, SMTP_PORT, timeout=_EMAIL_SEND_TIMEOUT_SECONDS
        ) as s:
            if SMTP_STARTTLS:
                s.starttls()
            if SMTP_USER and SMTP_PASS:
                s.login(SMTP_USER, SMTP_PASS)
            refused = s.send_message(msg, to_addrs=[user_email, *archive_bcc_addresses])
    except smtplib.SMTPResponseException:
        # Closing the connection raises when the server answers QUIT with an
        # error, after it has already accepted the email.
        if refused is None:
            raise
        logger.warning("The SMTP server accepted the email, then failed to close")
    # The server refuses only some recipients without raising.
    if user_email in refused:
        raise smtplib.SMTPRecipientsRefused({user_email: refused[user_email]})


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


def _to_ses_address(address: str) -> str:
    """SES needs Punycode for a non-ASCII domain. The stored address keeps
    its Unicode form. email_validator uses IDNA2008, as for the stored address;
    the IDNA2003 stdlib codec maps a domain such as faß.de to fass.de."""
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


def send_email_with_ses(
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
) -> None:
    """Send through Amazon SES. Credentials come from the default AWS chain.
    A raw MIME message keeps the inline images that the HTML references."""
    if not mail_from:
        raise ValueError("EMAIL_FROM must be set to send email through SES")
    archive_bcc_addresses = _get_archive_bcc_addresses(user_email, archive)
    to_address = _to_ses_address(user_email)
    from_address = _to_ses_address(mail_from)
    msg = _build_mime_message(
        to_address,
        subject,
        html_body,
        text_body,
        from_address,
        inline_images,
        _to_ses_address(reply_to) if reply_to else None,
        unsubscribe_url,
    )
    destination: dict[str, Any] = {"ToAddresses": [to_address]}
    if archive_bcc_addresses:
        destination["BccAddresses"] = [
            _to_ses_address(address) for address in archive_bcc_addresses
        ]
    request: dict[str, Any] = {
        "FromEmailAddress": from_address,
        "Destination": destination,
        "Content": {"Raw": {"Data": msg.as_bytes()}},
    }
    if SES_CONFIGURATION_SET:
        request["ConfigurationSetName"] = SES_CONFIGURATION_SET
    try:
        _get_ses_client().send_email(**request)
    except Exception:
        logger.exception("Failed to send email through SES")
        raise


def send_rendered_email(
    user_email: str,
    rendered: RenderedEmail,
    mail_from: str = EMAIL_FROM,
    *,
    archive: bool = True,
    reply_to: str | None = None,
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
    )


def build_subscription_cancellation_email(
    branding: Branding, user_email: str
) -> RenderedEmail:
    return render_email(
        branding,
        subject="Your {app} subscription has been canceled",
        heading="Subscription canceled",
        blocks=[
            Paragraph(text="We're sorry to see you go."),
            Paragraph(
                text="Your subscription has been canceled and will end on your "
                "next billing date. If you change your mind, you can always come back."
            ),
            Button(label="Renew subscription", path="https://www.onyx.app/pricing"),
        ],
        fields={},
        footer=Footer(
            recipient=user_email,
            reason="Sent to {recipient} because the subscription for this address "
            "was canceled.",
        ),
    )


def send_subscription_cancellation_email(user_email: str) -> None:
    rendered = build_subscription_cancellation_email(load_branding(), user_email)
    send_rendered_email(user_email, rendered)


def build_user_email_invite(
    branding: Branding, user_email: str, inviter_email: str
) -> RenderedEmail:
    how = "set a password or sign in with Google" if MULTI_TENANT else "set a password"
    return render_email(
        branding,
        subject="Invitation to join {app}",
        heading="You've been invited",
        blocks=[
            Paragraph(text="{inviter} invited you to join an organization on {app}."),
            Paragraph(text=f"Click the button below to {how} and finish signing up."),
            Button(label="Join organization", path="/auth/signup?email={email}"),
        ],
        fields={"inviter": inviter_email, "email": user_email},
        footer=Footer(
            recipient=user_email,
            reason="Sent to {recipient} because someone invited this address.",
        ),
    )


def send_user_email_invite(user_email: str, current_user: User) -> None:
    rendered = build_user_email_invite(load_branding(), user_email, current_user.email)
    send_rendered_email(user_email, rendered)


def build_forgot_password_email(
    branding: Branding, user_email: str, token: str
) -> RenderedEmail:
    return render_email(
        branding,
        subject="Reset your {app} password",
        heading="Reset your password",
        blocks=[
            Paragraph(
                text="Click the button below to reset your password. "
                "The link expires in 24 hours."
            ),
            Button(label="Reset password", path="/auth/reset-password?token={token}"),
        ],
        fields={"token": token},
        footer=Footer(
            recipient=user_email,
            reason="Sent to {recipient} because a password reset was requested "
            "for this address.",
        ),
    )


def send_forgot_password_email(
    user_email: str,
    token: str,
    mail_from: str = EMAIL_FROM,
) -> None:
    rendered = build_forgot_password_email(load_branding(), user_email, token)
    # The link resets the password, so it stays out of the archive copies.
    send_rendered_email(user_email, rendered, mail_from, archive=False)


def build_user_verification_email(
    branding: Branding, user_email: str, token: str, new_organization: bool
) -> RenderedEmail:
    path = "/auth/verify-email?token={token}"
    if new_organization:
        path += "&first_user=true"
    return render_email(
        branding,
        subject="{app} email verification",
        heading="Verify your email",
        blocks=[
            Paragraph(text="Click the button below to verify your email address."),
            Button(label="Verify email", path=path, show_url=True),
        ],
        fields={"token": token},
        footer=Footer(
            recipient=user_email,
            reason="Sent to {recipient} because this address was used to sign up.",
        ),
    )


def send_user_verification_email(
    user_email: str,
    token: str,
    new_organization: bool = False,
    mail_from: str = EMAIL_FROM,
) -> None:
    rendered = build_user_verification_email(
        load_branding(), user_email, token, new_organization
    )
    send_rendered_email(user_email, rendered, mail_from)


def build_magic_link_email(
    branding: Branding, user_email: str, link: str, minutes_valid: int
) -> RenderedEmail:
    """The sign-in link email."""
    return render_email(
        branding,
        subject="Sign in to {app}",
        heading="Sign in to {app}",
        blocks=[
            Paragraph(
                text="Click the button below to sign in to {app}. "
                "The link works once and expires in {minutes} minutes."
            ),
            Button(label="Sign in", path=literal(link)),
            Note(
                text="If you did not ask for this email, you can ignore it. "
                "Nothing happens until the link is clicked."
            ),
        ],
        fields={"minutes": str(minutes_valid)},
        footer=Footer(
            recipient=user_email,
            reason="Sent to {recipient} because a sign-in link was requested for "
            "this address.",
        ),
    )


def send_magic_link_email(
    user_email: str, link: str, mail_from: str = EMAIL_FROM
) -> None:
    branding = load_branding(signed_out=True)
    minutes_valid = max(1, MAGIC_LINK_TTL_SECONDS // 60)
    rendered = build_magic_link_email(branding, user_email, link, minutes_valid)
    # The link signs the recipient in. An archive copy would let anyone who
    # reads the archive do the same.
    send_rendered_email(user_email, rendered, mail_from, archive=False)
