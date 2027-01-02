from enum import Enum
from typing import Literal, overload

import httplib2
from google.oauth2.credentials import Credentials as OAuthCredentials
from google.oauth2.service_account import Credentials as ServiceAccountCredentials
from google_auth_httplib2 import AuthorizedHttp
from googleapiclient.discovery import Resource, build

from onyx.utils.logger import setup_logger

logger = setup_logger()


class GoogleDriveService(Resource):
    pass


class GoogleDocsService(Resource):
    pass


class AdminService(Resource):
    pass


class GmailService(Resource):
    pass


class GroupsSettingsService(Resource):
    pass


class GoogleService(Enum):
    DOCS = ("docs", "v1")
    DRIVE = ("drive", "v3")
    ADMIN = ("admin", "directory_v1")
    GMAIL = ("gmail", "v1")
    GROUPS_SETTINGS = ("groupssettings", "v1")


@overload
def get_google_service(
    service: Literal[GoogleService.DOCS],
    creds: ServiceAccountCredentials | OAuthCredentials,
    user_email: str | None = None,
) -> GoogleDocsService: ...


@overload
def get_google_service(
    service: Literal[GoogleService.DRIVE],
    creds: ServiceAccountCredentials | OAuthCredentials,
    user_email: str | None = None,
) -> GoogleDriveService: ...


@overload
def get_google_service(
    service: Literal[GoogleService.ADMIN],
    creds: ServiceAccountCredentials | OAuthCredentials,
    user_email: str | None = None,
) -> AdminService: ...


@overload
def get_google_service(
    service: Literal[GoogleService.GMAIL],
    creds: ServiceAccountCredentials | OAuthCredentials,
    user_email: str | None = None,
) -> GmailService: ...


@overload
def get_google_service(
    service: Literal[GoogleService.GROUPS_SETTINGS],
    creds: ServiceAccountCredentials | OAuthCredentials,
    user_email: str | None = None,
) -> GroupsSettingsService: ...


def get_google_service(
    service: GoogleService,
    creds: ServiceAccountCredentials | OAuthCredentials,
    user_email: str | None = None,
) -> (
    GoogleDriveService
    | GoogleDocsService
    | AdminService
    | GmailService
    | GroupsSettingsService
):
    return build_google_service(service, get_impersonated_creds(creds, user_email))


def build_google_service(
    service: GoogleService,
    creds: ServiceAccountCredentials | OAuthCredentials,
    timeout_seconds: float | None = None,
) -> (
    GoogleDriveService
    | GoogleDocsService
    | AdminService
    | GmailService
    | GroupsSettingsService
):
    """A client that uses `creds` as given: impersonate before calling this.
    With `timeout_seconds`, each socket operation of the client (and of its
    batch requests) waits at most that long."""
    service_name, service_version = service.value
    if timeout_seconds is None:
        resource: Resource = build(service_name, service_version, credentials=creds)
    else:
        resource = build(
            service_name,
            service_version,
            http=AuthorizedHttp(creds, http=httplib2.Http(timeout=timeout_seconds)),
        )
    return resource  # ty: ignore[invalid-return-type]


def get_impersonated_creds(
    creds: ServiceAccountCredentials | OAuthCredentials,
    user_email: str | None = None,
) -> ServiceAccountCredentials | OAuthCredentials:
    """Service-account creds impersonating `user_email` (domain-wide delegation);
    OAuth creds are returned unchanged."""
    if isinstance(creds, ServiceAccountCredentials):
        # https://developers.google.com/identity/protocols/oauth2/service-account#error-codes
        return creds.with_subject(user_email)
    return creds
