import base64
import smtplib
import threading
from collections.abc import Sequence
from datetime import UTC, datetime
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
    WEB_DOMAIN,
)
from onyx.configs.constants import ONYX_DEFAULT_APPLICATION_NAME, ONYX_DISCORD_URL
from onyx.db.models import User
from onyx.server.features.email_layout.branding import workspace_name_and_custom_logo
from onyx.server.runtime.onyx_runtime import OnyxRuntime
from onyx.utils.logger import setup_logger
from onyx.utils.url import add_url_params
from shared_configs.configs import MULTI_TENANT

logger = setup_logger()

# A mail server that stops answering must not hold the caller forever.
_EMAIL_SEND_TIMEOUT_SECONDS = 30

# No sesv2 type stubs are installed.
_ses_client: Any = None
_ses_client_lock = threading.Lock()

HTML_EMAIL_TEMPLATE = """\
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width" />
  <title>{title}</title>
  <style>
    body, table, td, a {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      text-size-adjust: 100%;
      margin: 0;
      padding: 0;
      -webkit-font-smoothing: antialiased;
      -webkit-text-size-adjust: none;
    }}
    body {{
      background-color: #f7f7f7;
      color: #333;
    }}
    .body-content {{
      color: #333;
    }}
    .email-container {{
      width: 100%;
      max-width: 600px;
      margin: 0 auto;
      background-color: #ffffff;
      border-radius: 6px;
      overflow: hidden;
      border: 1px solid #eaeaea;
    }}
    .header {{
      background-color: #000000;
      padding: 20px;
      text-align: center;
    }}
    .header img {{
      max-width: 140px;
      width: 140px;
      height: auto;
      filter: brightness(1.1) contrast(1.2);
      border-radius: 8px;
      padding: 5px;
    }}
    .body-content {{
      padding: 20px 30px;
    }}
    .title {{
      font-size: 20px;
      font-weight: bold;
      margin: 0 0 10px;
    }}
    .message {{
      font-size: 16px;
      line-height: 1.5;
      margin: 0 0 20px;
    }}
    .cta-button {{
      display: inline-block;
      padding: 14px 24px;
      background-color: #0055FF;
      color: #ffffff !important;
      text-decoration: none;
      border-radius: 4px;
      font-weight: 600;
      font-size: 16px;
      margin-top: 10px;
      box-shadow: 0 2px 4px rgba(0, 0, 0, 0.1);
      text-align: center;
    }}
    .footer {{
      font-size: 13px;
      color: #6A7280;
      text-align: center;
      padding: 20px;
    }}
    .footer a {{
      color: #6b7280;
      text-decoration: underline;
    }}
  </style>
</head>
<body>
  <table role="presentation" class="email-container" cellpadding="0" cellspacing="0">
    <tr>
      <td class="header">
        <img
          style="background-color: #ffffff; border-radius: 8px;"
          src="cid:logo.png"
          alt="{application_name} Logo"
        >
      </td>
    </tr>
    <tr>
      <td class="body-content">
        <h1 class="title">{heading}</h1>
        <div class="message">
          {message}
        </div>
        {cta_block}
      </td>
    </tr>
    <tr>
      <td class="footer">
        © {year} {application_name}. All rights reserved.
        {community_link_fragment}
      </td>
    </tr>
  </table>
</body>
</html>
"""


def _load_application_name() -> str:
    """The name the admin gave the deployment, or the default when there is none."""
    return workspace_name_and_custom_logo()[0]


def build_cta_button(text: str, link: str) -> str:
    """A call-to-action button in the layout of ``HTML_EMAIL_TEMPLATE``."""
    return f'<a class="cta-button" href="{link}">{text}</a>'


def build_html_email(
    application_name: str | None,
    heading: str,
    message: str,
    cta_text: str | None = None,
    cta_link: str | None = None,
) -> str:
    community_link_fragment = ""
    if application_name == ONYX_DEFAULT_APPLICATION_NAME:
        community_link_fragment = f'<br>Have questions? Join our Discord community <a href="{ONYX_DISCORD_URL}">here</a>.'

    if cta_text and cta_link:
        cta_block = build_cta_button(cta_text, cta_link)
    else:
        cta_block = ""
    return HTML_EMAIL_TEMPLATE.format(
        application_name=application_name,
        title=heading,
        heading=heading,
        message=message,
        cta_block=cta_block,
        community_link_fragment=community_link_fragment,
        year=datetime.now(UTC).astimezone().year,
    )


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
) -> None:
    """``inline_images`` are (content ID, PNG bytes) pairs the HTML shows.
    ``archive=False`` keeps the email out of the archive copies. Use it for
    an email whose content is a credential, such as a sign-in link.
    ``reply_to`` sends replies to that address instead of the sender, and
    defaults to ``EMAIL_REPLY_TO``."""
    if not EMAIL_CONFIGURED:
        raise ValueError("Email is not configured.")
    reply_to = reply_to or EMAIL_REPLY_TO or None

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
    )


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
) -> MIMEMultipart:
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["To"] = user_email
    msg["From"] = mail_from
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="onyx.app")
    if reply_to:
        msg["Reply-To"] = reply_to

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
    )

    with smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=_EMAIL_SEND_TIMEOUT_SECONDS) as s:
        if SMTP_STARTTLS:
            s.starttls()
        if SMTP_USER and SMTP_PASS:
            s.login(SMTP_USER, SMTP_PASS)
        s.send_message(msg, to_addrs=[user_email, *archive_bcc_addresses])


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


def send_subscription_cancellation_email(user_email: str) -> None:
    """This is templated but isn't meaningful for whitelabeling."""

    application_name = _load_application_name()

    onyx_file = OnyxRuntime.get_emailable_logo()

    subject = f"Your {application_name} Subscription Has Been Canceled"
    heading = "Subscription Canceled"
    message = (
        "<p>We're sorry to see you go.</p>"
        "<p>Your subscription has been canceled and will end on your next billing date.</p>"
        "<p>If you change your mind, you can always come back!</p>"
    )
    cta_text = "Renew Subscription"
    cta_link = "https://www.onyx.app/pricing"
    html_content = build_html_email(
        application_name,
        heading,
        message,
        cta_text,
        cta_link,
    )
    text_content = (
        "We're sorry to see you go.\n"
        "Your subscription has been canceled and will end on your next billing date.\n"
        "If you change your mind, visit https://www.onyx.app/pricing"
    )
    send_email(
        user_email,
        subject,
        html_content,
        text_content,
        inline_images=[("logo.png", onyx_file.data)],
    )


def build_user_email_invite(
    from_email: str, to_email: str, application_name: str
) -> tuple[str, str]:
    heading = "You've Been Invited!"

    message = f"<p>You have been invited by {from_email} to join an organization on {application_name}.</p>"
    if MULTI_TENANT:
        message += (
            "<p>To join the organization, please click the button below to set a password "
            "or login with Google and complete your registration.</p>"
        )
    else:
        message += "<p>To join the organization, please click the button below to set a password and complete your registration.</p>"

    cta_text = "Join Organization"
    cta_link = f"{WEB_DOMAIN}/auth/signup?email={to_email}"

    html_content = build_html_email(
        application_name,
        heading,
        message,
        cta_text,
        cta_link,
    )

    # Plain-text fallback for clients that don't render HTML.
    text_content = (
        f"You have been invited by {from_email} to join an organization on {application_name}.\n"
        "To join the organization, please visit the following link:\n"
        f"{WEB_DOMAIN}/auth/signup?email={to_email}\n"
    )
    if MULTI_TENANT:
        text_content += "You'll be asked to set a password or login with Google to complete your registration."

    return text_content, html_content


def send_user_email_invite(user_email: str, current_user: User) -> None:
    application_name = _load_application_name()

    onyx_file = OnyxRuntime.get_emailable_logo()

    subject = f"Invitation to Join {application_name} Organization"

    text_content, html_content = build_user_email_invite(
        current_user.email, user_email, application_name
    )

    send_email(
        user_email,
        subject,
        html_content,
        text_content,
        inline_images=[("logo.png", onyx_file.data)],
    )


def send_forgot_password_email(
    user_email: str,
    token: str,
    tenant_id: str,
    mail_from: str = EMAIL_FROM,
) -> None:
    # Builds a forgot password email with or without fancy HTML
    application_name = _load_application_name()

    onyx_file = OnyxRuntime.get_emailable_logo()

    subject = f"Reset Your {application_name} Password"
    heading = "Reset Your Password"
    tenant_param = f"&tenant={tenant_id}" if tenant_id and MULTI_TENANT else ""
    message = "<p>Please click the button below to reset your password. This link will expire in 24 hours.</p>"
    cta_text = "Reset Password"
    cta_link = f"{WEB_DOMAIN}/auth/reset-password?token={token}{tenant_param}"
    html_content = build_html_email(
        application_name,
        heading,
        message,
        cta_text,
        cta_link,
    )
    text_content = (
        f"Please click the following link to reset your password. This link will expire in 24 hours.\n"
        f"{WEB_DOMAIN}/auth/reset-password?token={token}{tenant_param}"
    )
    send_email(
        user_email,
        subject,
        html_content,
        text_content,
        mail_from,
        inline_images=[("logo.png", onyx_file.data)],
    )


def send_user_verification_email(
    user_email: str,
    token: str,
    new_organization: bool = False,
    mail_from: str = EMAIL_FROM,
) -> None:
    application_name = _load_application_name()

    onyx_file = OnyxRuntime.get_emailable_logo()

    subject = f"{application_name} Email Verification"
    link = f"{WEB_DOMAIN}/auth/verify-email?token={token}"
    if new_organization:
        link = add_url_params(link, {"first_user": "true"})
    message = (
        f"<p>Click the following link to verify your email address:</p><p>{link}</p>"
    )
    html_content = build_html_email(
        application_name,
        "Verify Your Email",
        message,
    )
    text_content = f"Click the following link to verify your email address: {link}"
    send_email(
        user_email,
        subject,
        html_content,
        text_content,
        mail_from,
        inline_images=[("logo.png", onyx_file.data)],
    )


def build_magic_link_email(
    application_name: str, link: str, minutes_valid: int
) -> tuple[str, str]:
    """Plain-text and HTML bodies of the sign-in link email."""
    heading = f"Sign in to {application_name}"
    message = (
        f"<p>Click the button below to sign in to {application_name}. "
        f"The link works once and expires in {minutes_valid} minutes.</p>"
        "<p>If you did not ask for this email, you can ignore it. "
        "Nothing happens until the link is clicked.</p>"
    )
    html_content = build_html_email(
        application_name,
        heading,
        message,
        "Sign in",
        link,
    )
    text_content = (
        f"Sign in to {application_name} with this link. "
        f"It works once and expires in {minutes_valid} minutes.\n"
        f"{link}\n"
        "If you did not ask for this email, you can ignore it. "
        "Nothing happens until the link is clicked.\n"
    )
    return text_content, html_content


def load_email_branding() -> tuple[str, bytes]:
    """The application name and logo for an email that may go to a person with
    no workspace. On multi-tenant a signed-out request cannot read a workspace,
    so the deployment's own name and logo apply."""
    if MULTI_TENANT:
        return (
            ONYX_DEFAULT_APPLICATION_NAME,
            OnyxRuntime.get_emailable_logo(workspace_branding=False).data,
        )
    return _load_application_name(), OnyxRuntime.get_emailable_logo().data


def send_magic_link_email(
    user_email: str, link: str, mail_from: str = EMAIL_FROM
) -> None:
    application_name, logo = load_email_branding()
    minutes_valid = max(1, MAGIC_LINK_TTL_SECONDS // 60)

    text_content, html_content = build_magic_link_email(
        application_name, link, minutes_valid
    )
    send_email(
        user_email,
        f"Sign in to {application_name}",
        html_content,
        text_content,
        mail_from,
        inline_images=[("logo.png", logo)],
        # The link signs the recipient in. An archive copy would let anyone
        # who reads the archive do the same.
        archive=False,
    )
