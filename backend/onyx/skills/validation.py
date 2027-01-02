"""Validation for custom skill bundles already stored in FileStore."""

from __future__ import annotations

import zipfile
from contextlib import closing

from pydantic import BaseModel, ConfigDict

from onyx.db.file_record import FileRecordNotFoundError
from onyx.db.seeding.catalog_bundles import BUNDLE_PREFIX, read_catalog_bundle
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import FileStore, get_default_file_store
from onyx.skills.bundle import (
    SKILL_BUNDLE_LAYOUT,
    SKILL_MD_NAME,
    STORED_ZIP_MAX_BYTES,
    NormalizedSkillBundle,
    normalize_stored_bundle,
    open_bundle_zip,
    read_bundle_file,
)
from onyx.skills.metadata import parse_skill_document
from onyx.skills.models import (
    BundleLayout,
)
from onyx.skills.naming import name_error


class SkillValidationResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    is_valid: bool | None
    normalized_bundle: bytes | None
    detail: str | None = None


def read_stored_bundle_bytes(
    bundle_file_id: str, file_store: FileStore | None
) -> bytes:
    if bundle_file_id.startswith(BUNDLE_PREFIX):
        return read_catalog_bundle(bundle_file_id)
    store = file_store or get_default_file_store()
    with closing(store.read_file(bundle_file_id)) as bundle_stream:
        return read_bundle_file(bundle_stream, max_bytes=STORED_ZIP_MAX_BYTES)


def load_stored_custom_skill_bundle(
    bundle_file_id: str,
    file_store: FileStore,
    layout: BundleLayout = SKILL_BUNDLE_LAYOUT,
) -> NormalizedSkillBundle:
    bundle_bytes = read_stored_bundle_bytes(bundle_file_id, file_store)
    # A read keeps the saved bytes: rewriting an older CRLF bundle on each
    # load costs a ZIP rebuild and changes nothing that runs.
    return normalize_stored_bundle(bundle_bytes, layout, skill_md_to_lf=False)


def _is_missing_file_error(exc: Exception) -> bool:
    if isinstance(exc, FileRecordNotFoundError):
        return True

    response = getattr(exc, "response", None)  # ods: ignore[getattr]
    if isinstance(response, dict):
        error = response.get("Error")
        if isinstance(error, dict) and str(error.get("Code")) in {
            "404",
            "NoSuchKey",
            "NoSuchObject",
            "NotFound",
        }:
            return True
    return getattr(exc, "code", None) == 404  # ods: ignore[getattr]


def validate_stored_custom_skill(
    name: str,
    bundle_file_id: str | None,
    file_store: FileStore,
) -> SkillValidationResult:
    """Validate the stored bundle of one plugin version. ``name`` is the
    skill's plugin name; the push writes it into the SKILL.md frontmatter."""
    if (error := name_error(name, f"stored skill name '{name}'")) is not None:
        return SkillValidationResult(
            is_valid=False, normalized_bundle=None, detail=error
        )
    if bundle_file_id is None:
        return SkillValidationResult(
            is_valid=False,
            normalized_bundle=None,
            detail="custom skill has no stored bundle",
        )

    try:
        normalized = load_stored_custom_skill_bundle(bundle_file_id, file_store)
    except Exception as exc:
        if _is_missing_file_error(exc):
            return SkillValidationResult(
                is_valid=False,
                normalized_bundle=None,
                detail="stored bundle does not exist",
            )
        # A later release can raise the size limits, so a skill over them stays unclassified.
        if (
            isinstance(exc, OnyxError)
            and exc.error_code == OnyxErrorCode.PAYLOAD_TOO_LARGE
        ):
            return SkillValidationResult(
                is_valid=None,
                normalized_bundle=None,
                detail=f"stored bundle is outside the configured limits: {exc.detail}",
            )
        if isinstance(exc, OnyxError):
            return SkillValidationResult(
                is_valid=False,
                normalized_bundle=None,
                detail=f"stored bundle is invalid: {exc.detail}",
            )
        return SkillValidationResult(
            is_valid=None,
            normalized_bundle=None,
            detail=f"stored bundle could not be read: {exc}",
        )

    try:
        with open_bundle_zip(normalized.content) as bundle_zip:
            raw_skill_md = bundle_zip.read(SKILL_MD_NAME)
        parse_skill_document(
            raw_skill_md,
            directory_name=normalized.source_directory,
        )
    except (OnyxError, KeyError, zipfile.BadZipFile) as exc:
        if (
            isinstance(exc, OnyxError)
            and exc.error_code == OnyxErrorCode.PAYLOAD_TOO_LARGE
        ):
            return SkillValidationResult(
                is_valid=None,
                normalized_bundle=None,
                detail=f"stored bundle is outside the configured limits: {exc.detail}",
            )
        detail = exc.detail if isinstance(exc, OnyxError) else str(exc)
        return SkillValidationResult(
            is_valid=False,
            normalized_bundle=None,
            detail=f"stored bundle is invalid: {detail}",
        )

    return SkillValidationResult(
        is_valid=True,
        normalized_bundle=normalized.content,
    )
