import os
import threading
from datetime import datetime
from io import BytesIO
from typing import Any, NamedTuple, cast

from cachetools import LRUCache
from fastapi import UploadFile
from PIL import Image

from ee.onyx.server.enterprise_settings.models import (
    APPEARANCE_FIELD_MAX_LENGTHS,
    AnalyticsScriptUpload,
    EnterpriseSettings,
)
from onyx.configs.constants import (
    KV_CUSTOM_ANALYTICS_SCRIPT_KEY,
    KV_ENTERPRISE_SETTINGS_KEY,
    ONYX_DEFAULT_APPLICATION_NAME,
    FileOrigin,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.file_record import get_filerecord_by_file_id_optional
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import FileStore, get_default_file_store
from onyx.key_value_store.factory import get_kv_store
from onyx.key_value_store.interface import KvKeyNotFoundError
from onyx.utils.file import (
    MAX_UPLOAD_IMAGE_PIXELS,
    FileWithMimeType,
    read_upload_within_limit,
    sniff_mime_type,
)
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

_LOGO_FILENAME = "__logo__"
_LOGOTYPE_FILENAME = "__logotype__"

# The logo is served unauthenticated from the app origin, so only inert raster
# types are stored. An SVG or HTML body would otherwise run as script there.
ALLOWED_LOGO_MIME_TYPES: frozenset[str] = frozenset({"image/png", "image/jpeg"})

# Branding art is small. The body is held in memory here and again by the file
# store, so cap it rather than buffer whatever the caller sends.
MAX_LOGO_SIZE_BYTES = 5 * 1024 * 1024


class _CachedLogo(NamedTuple):
    saved_at: datetime
    file: FileWithMimeType


class _LogoRead(NamedTuple):
    """The lock is for one version, so a new logo does not wait for the old one."""

    saved_at: datetime
    lock: threading.Lock


_LOGO_CACHE_BYTES = 4 * MAX_LOGO_SIZE_BYTES
_logo_cache: LRUCache[tuple[str, str], _CachedLogo] = LRUCache(
    maxsize=_LOGO_CACHE_BYTES, getsizeof=lambda logo: len(logo.file.data)
)
_logo_cache_lock = threading.Lock()
_logo_reads: dict[tuple[str, str], _LogoRead] = {}
_LOGO_READ_WAIT_SECONDS = 5


def _clamp_appearance_fields(stored: dict[str, Any]) -> dict[str, Any]:
    """Trims stored appearance strings to their caps.

    The caps are `max_length` on the model, so they validate on the way in as
    well as on the way out. A blob written before a cap existed, or under a
    larger one, would otherwise raise on load — and `ee_fetch_settings` is
    unauthenticated, so that is a 500 to every caller and an admin page that
    cannot open to repair the value. Trimming keeps the settings readable and
    leaves the admin looking at what is now stored, rather than at nothing.
    """
    clamped = dict(stored)
    for field, limit in APPEARANCE_FIELD_MAX_LENGTHS.items():
        value = clamped.get(field)
        if isinstance(value, str) and len(value) > limit:
            logger.warning(
                "Enterprise setting %s was %d characters, over its %d limit; "
                "trimming it to load. Re-save the theme settings to keep the "
                "shortened value.",
                field,
                len(value),
                limit,
            )
            clamped[field] = value[:limit]
    return clamped


def load_settings() -> EnterpriseSettings:
    """Loads settings data directly from DB. This should be used primarily
    for checking what is actually in the DB, aka for editing and saving back settings.

    Runtime settings actually used by the application should be checked with
    load_runtime_settings as defaults may be applied at runtime.
    """

    dynamic_config_store = get_kv_store()
    try:
        settings = EnterpriseSettings(
            **_clamp_appearance_fields(
                cast(dict, dynamic_config_store.load(KV_ENTERPRISE_SETTINGS_KEY))
            )
        )
    except KvKeyNotFoundError:
        settings = EnterpriseSettings()
        dynamic_config_store.store(KV_ENTERPRISE_SETTINGS_KEY, settings.model_dump())

    return settings


def store_settings(settings: EnterpriseSettings) -> None:
    """Stores settings directly to the kv store / db."""

    get_kv_store().store(KV_ENTERPRISE_SETTINGS_KEY, settings.model_dump())


def load_runtime_settings() -> EnterpriseSettings:
    """Loads settings from DB and applies any defaults or transformations for use
    at runtime.

    Should not be stored back to the DB.
    """
    enterprise_settings = load_settings()
    if not enterprise_settings.application_name:
        enterprise_settings.application_name = ONYX_DEFAULT_APPLICATION_NAME

    return enterprise_settings


_CUSTOM_ANALYTICS_SECRET_KEY = os.environ.get("CUSTOM_ANALYTICS_SECRET_KEY")


def load_analytics_script() -> str | None:
    dynamic_config_store = get_kv_store()
    try:
        return cast(str, dynamic_config_store.load(KV_CUSTOM_ANALYTICS_SCRIPT_KEY))
    except KvKeyNotFoundError:
        return None


def store_analytics_script(analytics_script_upload: AnalyticsScriptUpload) -> None:
    if (
        not _CUSTOM_ANALYTICS_SECRET_KEY
        or analytics_script_upload.secret_key != _CUSTOM_ANALYTICS_SECRET_KEY
    ):
        raise ValueError("Invalid secret key")

    get_kv_store().store(KV_CUSTOM_ANALYTICS_SCRIPT_KEY, analytics_script_upload.script)


def is_valid_file_type(filename: str) -> bool:
    valid_extensions = (".png", ".jpg", ".jpeg")
    return filename.endswith(valid_extensions)


def sniff_logo_mime_type(data: bytes) -> str | None:
    """The allowed raster type of these bytes, or None if they are not one.

    The filename suffix says nothing about the body, and the file store sniffs
    the served MIME type back out of the bytes, so the content decides. Magic
    bytes alone are not enough: `OnyxRuntime.get_emailable_logo` decodes the
    stored logo with Pillow, so a body that only looks like a PNG would raise
    there every time an email is sent.
    """
    mime_type = sniff_mime_type(data, ALLOWED_LOGO_MIME_TYPES)
    if mime_type is None:
        return None

    try:
        with Image.open(BytesIO(data)) as image:
            # size comes from the header, so the bound is applied before any
            # raster is decoded. The byte cap alone does not give one: a small
            # highly compressed file can still decode to gigapixels, and
            # get_emailable_logo() thumbnails it while an email is being sent.
            width, height = image.size
            if width * height > MAX_UPLOAD_IMAGE_PIXELS:
                logger.warning("Logo is %dx%d, over the pixel cap", width, height)
                return None
            # verify() consumes the handle, so this image is not reused
            # afterwards. It reports a broken raster with whatever the decoder
            # raises, which includes SyntaxError, so the catch has to be broad.
            image.verify()
    except Exception:
        logger.warning("Logo has a %s header but does not decode", mime_type)
        return None

    return mime_type


def upload_logo(file: UploadFile | str, is_logotype: bool = False) -> bool:
    if isinstance(file, str):
        logger.notice("Uploading logo from local path %s", file)
        if not os.path.isfile(file) or not is_valid_file_type(file):
            logger.error(
                "Invalid file type- only .png, .jpg, and .jpeg files are allowed"
            )
            return False

        with open(file, "rb") as file_handle:
            file_content = file_handle.read()
        display_name = file

    else:
        logger.notice("Uploading logo from uploaded file")
        if not file.filename or not is_valid_file_type(file.filename):
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "Invalid file type- only .png, .jpg, and .jpeg files are allowed",
            )
        file_content = read_upload_within_limit(file, MAX_LOGO_SIZE_BYTES, "Logo")
        display_name = file.filename

    file_type = sniff_logo_mime_type(file_content)
    if file_type is None:
        if isinstance(file, str):
            logger.error("Logo at %s is not a valid PNG or JPEG image", file)
            return False
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Invalid file contents- only PNG and JPEG images are allowed",
        )

    file_store = get_default_file_store()
    file_store.save_file(
        content=BytesIO(file_content),
        display_name=display_name,
        file_origin=FileOrigin.OTHER,
        file_type=file_type,
        file_id=_LOGOTYPE_FILENAME if is_logotype else _LOGO_FILENAME,
    )
    return True


def _get_cached_logo(
    key: tuple[str, str], saved_at: datetime
) -> FileWithMimeType | None:
    with _logo_cache_lock:
        cached = _logo_cache.get(key)
    return cached.file if cached and cached.saved_at == saved_at else None


def read_logo(file_id: str) -> FileWithMimeType | None:
    """The stored logo, from the memory of this process when it holds the version
    that the file record names. Every upload changes ``updated_at``, so a new
    logo shows at once in all processes.

    Each page load needs the logo. One thread at a time reads it from the file
    storage, so the other threads stay free when the storage hangs.
    """
    with get_session_with_current_tenant() as db_session:
        record = get_filerecord_by_file_id_optional(file_id, db_session)
        if record is None:
            return None
        saved_at = record.updated_at

    key = (get_current_tenant_id(), file_id)
    if cached := _get_cached_logo(key, saved_at):
        return cached

    with _logo_cache_lock:
        read = _logo_reads.get(key)
        if read is None or read.saved_at < saved_at:
            read = _logo_reads[key] = _LogoRead(saved_at, threading.Lock())
    if not read.lock.acquire(timeout=_LOGO_READ_WAIT_SECONDS):
        return None
    try:
        if cached := _get_cached_logo(key, saved_at):
            return cached
        logo = get_default_file_store().get_file_with_mime_type(file_id)
        # Logos stored before the upload limit existed can be too large to keep.
        if logo and len(logo.data) <= _LOGO_CACHE_BYTES:
            with _logo_cache_lock:
                newest = _logo_cache.get(key)
                if newest is None or newest.saved_at < saved_at:
                    _logo_cache[key] = _CachedLogo(saved_at, logo)
        return logo
    finally:
        read.lock.release()


def reset_settings() -> None:
    """Back to stock branding: default settings, no analytics script, no logos."""
    store_settings(EnterpriseSettings())
    try:
        get_kv_store().delete(KV_CUSTOM_ANALYTICS_SCRIPT_KEY)
    except KvKeyNotFoundError:
        logger.debug("No custom analytics script to remove")
    file_store: FileStore = get_default_file_store()
    for file_id in (_LOGO_FILENAME, _LOGOTYPE_FILENAME):
        file_store.delete_file(file_id, error_on_missing=False)


def get_logo_filename() -> str:
    return _LOGO_FILENAME


def get_logotype_filename() -> str:
    return _LOGOTYPE_FILENAME
