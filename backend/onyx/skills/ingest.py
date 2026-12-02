import io
from collections.abc import Iterator
from contextlib import contextmanager
from typing import NamedTuple

from onyx.configs.constants import FileOrigin
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import FileStore
from onyx.skills.built_in import BUILT_IN_SKILLS
from onyx.skills.bundle import (
    SKILL_MD_NAME,
    NormalizedSkillBundle,
    build_single_file_bundle,
    check_skill_md_size,
    compute_bundle_manifest,
    compute_bundle_sha256,
    normalize_custom_bundle,
    normalize_stored_bundle,
    open_bundle_zip,
    rename_bundle_skill_md,
)
from onyx.skills.metadata import frontmatter_for_jsonb, parse_skill_document
from onyx.skills.models import (
    PluginBundle,
    PluginManifest,
    PluginNeed,
    PluginSkillContent,
    PluginVersionContent,
    SkillDocument,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()


class IngestedBundle(NamedTuple):
    canonical_name: str
    bundle_file_id: str
    bundle_sha256: str
    description: str
    # What a plugin version made from this bundle stores.
    content: PluginVersionContent


def save_skill_bundle_bytes(
    bundle_bytes: bytes,
    *,
    display_name: str,
    file_store: FileStore,
) -> str:
    return file_store.save_file(
        content=io.BytesIO(bundle_bytes),
        display_name=display_name,
        file_origin=FileOrigin.SKILL_BUNDLE,
        file_type="application/zip",
    )


class CheckedSkillBundle(NamedTuple):
    bundle: NormalizedSkillBundle
    raw_skill_md: bytes
    document: SkillDocument


def check_skill_bundle(
    bundle_bytes: bytes, filename: str | None, *, upload_limits: bool = True
) -> CheckedSkillBundle:
    """The checks of ``ingest_skill_bundle`` that store nothing: the files,
    the size of ``SKILL.md``, its frontmatter and a name that no built-in
    skill holds. A standalone ``SKILL.md``
    becomes a one-file bundle."""
    if filename is not None and filename.lower() == "skill.md":
        bundle_bytes = build_single_file_bundle(SKILL_MD_NAME, bundle_bytes)
    normalized = (
        normalize_custom_bundle(bundle_bytes)
        if upload_limits
        else normalize_stored_bundle(bundle_bytes)
    )
    with open_bundle_zip(normalized.content) as bundle_zip:
        raw_skill_md = bundle_zip.read(SKILL_MD_NAME)
    check_skill_md_size(raw_skill_md)
    document = parse_skill_document(
        raw_skill_md, directory_name=normalized.source_directory
    )
    if document.metadata.name in BUILT_IN_SKILLS:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"skill name '{document.metadata.name}' is reserved",
        )
    return CheckedSkillBundle(normalized, raw_skill_md, document)


def ingest_skill_bundle(
    bundle_bytes: bytes,
    filename: str | None,
    file_store: FileStore,
    *,
    expected_name: str | None = None,
    public_name: str | None = None,
    upload_limits: bool = True,
) -> IngestedBundle:
    """Validate, parse, hash, and store a custom skill bundle.

    Accepts either a ZIP bundle or a standalone ``SKILL.md``. Standalone files
    use their frontmatter ``name`` as canonical identity and are stored as ZIPs.

    Pass ``expected_name`` to keep an existing row's identity when replacing a
    bundle. A renamed skill passes its new ``public_name`` too: an upload
    with that name is stored under ``expected_name``. On creation, both ZIPs and standalone files use the validated
    frontmatter name; the upload filename is not an identity source.

    Prefer ``ingested_skill_bundle`` when the stored blob should be cleaned up
    automatically if the caller's transaction fails. Pass ``upload_limits=False``
    for an edit of a saved bundle whose producer already applied the limits
    that fit the edit.
    """
    normalized, raw_skill_md, document = check_skill_bundle(
        bundle_bytes, filename, upload_limits=upload_limits
    )
    name = document.metadata.name
    description = document.metadata.description
    bundle_content = normalized.content
    if expected_name is not None and name != expected_name:
        if name != public_name:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "Replacement SKILL.md frontmatter field 'name' must remain "
                f"'{public_name or expected_name}'",
            )
        bundle_content = rename_bundle_skill_md(bundle_content, expected_name)
        with open_bundle_zip(bundle_content) as bundle_zip:
            raw_skill_md = bundle_zip.read(SKILL_MD_NAME)
        check_skill_md_size(raw_skill_md)
        document = parse_skill_document(raw_skill_md)
        name = expected_name
    content = store_version_content(
        bundle_content,
        display_name=f"{name}.zip",
        skills=[
            PluginSkillContent(
                path="",
                skill_md=raw_skill_md.decode("utf-8"),
                frontmatter=frontmatter_for_jsonb(document),
            )
        ],
        file_store=file_store,
    )
    return IngestedBundle(
        canonical_name=name,
        bundle_file_id=content.bundle_file_id,
        bundle_sha256=compute_bundle_sha256(bundle_content),
        description=description,
        content=content,
    )


def store_version_content(
    normalized_bundle: bytes,
    *,
    display_name: str,
    skills: list[PluginSkillContent],
    file_store: FileStore,
    manifest: PluginManifest | None = None,
    needs: list[PluginNeed] | None = None,
) -> PluginVersionContent:
    bundle_file_id = save_skill_bundle_bytes(
        normalized_bundle, display_name=display_name, file_store=file_store
    )
    try:
        file_manifest = compute_bundle_manifest(normalized_bundle)
        return PluginVersionContent(
            bundle_file_id=bundle_file_id,
            bundle_sha256=compute_bundle_sha256(normalized_bundle),
            is_valid=True,
            file_manifest=file_manifest,
            unpacked_size_bytes=sum(entry.size for entry in file_manifest),
            file_count=len(file_manifest),
            skills=skills,
            manifest=manifest,
            needs=needs,
        )
    except Exception:
        delete_bundle_blob(file_store, bundle_file_id)
        raise


@contextmanager
def stored_plugin_bundle(
    bundle: PluginBundle, file_store: FileStore
) -> Iterator[PluginVersionContent]:
    content = store_version_content(
        bundle.content,
        display_name=f"{bundle.manifest.name}.zip",
        skills=[skill.content for skill in bundle.skills],
        file_store=file_store,
        manifest=bundle.manifest,
        needs=bundle.needs,
    )
    try:
        yield content
    except Exception:
        delete_bundle_blob(file_store, content.bundle_file_id)
        raise


@contextmanager
def ingested_skill_bundle(
    bundle_bytes: bytes,
    filename: str | None,
    file_store: FileStore,
    *,
    expected_name: str | None = None,
    public_name: str | None = None,
    upload_limits: bool = True,
) -> Iterator[IngestedBundle]:
    ingested = ingest_skill_bundle(
        bundle_bytes,
        filename,
        file_store,
        expected_name=expected_name,
        public_name=public_name,
        upload_limits=upload_limits,
    )
    try:
        yield ingested
    except Exception:
        delete_bundle_blob(file_store, ingested.bundle_file_id)
        raise


def delete_bundle_blob(file_store: FileStore, file_id: str) -> None:
    """Best-effort cleanup of a stored bundle blob we no longer reference."""
    try:
        file_store.delete_file(file_id, error_on_missing=False)
    except Exception:
        logger.warning("Failed to delete bundle blob %s", file_id, exc_info=True)
