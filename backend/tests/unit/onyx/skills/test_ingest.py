import hashlib
import io
import zipfile
from typing import cast
from unittest.mock import MagicMock

import pytest

from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import FileStore
from onyx.skills.bundle import (
    SKILL_MD_MAX_BYTES,
    SKILL_MD_NAME,
    build_single_file_bundle,
    build_skill_md,
    rewrite_custom_bundle_skill_md,
)
from onyx.skills.ingest import (
    IngestedBundle,
    ingest_skill_bundle,
    ingested_skill_bundle,
)
from onyx.skills.models import PluginVersionContent


def test_ingest_normalizes_wrapped_bundle_before_hashing_and_storage() -> None:
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "example/SKILL.md",
            "---\nname: example\ndescription: Wrapped skill\n---\n\nInstructions.",
        )
        zf.writestr("example/scripts/helper.py", "print('hello')\n")

    file_store = MagicMock(spec=FileStore)
    file_store.save_file.return_value = "stored-bundle"

    ingested = ingest_skill_bundle(
        source.getvalue(),
        "example.zip",
        file_store,
    )

    saved_stream = file_store.save_file.call_args.kwargs["content"]
    saved_bytes = saved_stream.getvalue()
    with zipfile.ZipFile(io.BytesIO(saved_bytes)) as zf:
        assert set(zf.namelist()) == {"SKILL.md", "scripts/helper.py"}
        assert zf.read("scripts/helper.py") == b"print('hello')\n"

    assert ingested.canonical_name == "example"
    assert ingested.description == "Wrapped skill"
    assert ingested.bundle_file_id == "stored-bundle"
    assert ingested.bundle_sha256 == hashlib.sha256(saved_bytes).hexdigest()
    assert ingested.bundle_sha256 != hashlib.sha256(source.getvalue()).hexdigest()


def test_ingest_standalone_skill_md_uses_frontmatter_name_and_stores_zip() -> None:
    skill_md = (
        b"---\nname: daily-summary\ndescription: Summarizes the day\n---\n\n"
        b"Summarize today's work.\n"
    )
    file_store = MagicMock(spec=FileStore)
    file_store.save_file.return_value = "stored-bundle"

    ingested = ingest_skill_bundle(skill_md, "SKILL.md", file_store)

    assert ingested.canonical_name == "daily-summary"
    assert ingested.description == "Summarizes the day"
    saved_stream = file_store.save_file.call_args.kwargs["content"]
    saved_bytes = saved_stream.getvalue()
    with zipfile.ZipFile(io.BytesIO(saved_bytes)) as zf:
        assert zf.namelist() == ["SKILL.md"]
        assert zf.read("SKILL.md") == skill_md
    assert file_store.save_file.call_args.kwargs["display_name"] == (
        "daily-summary.zip"
    )
    assert ingested.bundle_sha256 == hashlib.sha256(saved_bytes).hexdigest()


def test_ingest_rejects_noncanonical_frontmatter_name() -> None:
    skill_md = b"---\nname: Daily Summary\ndescription: Desc\n---\n\nBody\n"
    file_store = MagicMock(spec=FileStore)
    file_store.save_file.return_value = "stored-bundle"

    with pytest.raises(OnyxError, match="field 'name'"):
        ingest_skill_bundle(skill_md, "skill.MD", file_store)


def test_ingest_rejects_missing_frontmatter() -> None:
    file_store = MagicMock(spec=FileStore)

    with pytest.raises(OnyxError, match="must start with YAML frontmatter") as exc_info:
        ingest_skill_bundle(b"No frontmatter.\n", "SKILL.md", file_store)

    assert exc_info.value.status_code == 400
    file_store.save_file.assert_not_called()


def test_ingest_rejects_the_onyx_namespace_and_takes_a_built_in_name() -> None:
    file_store = MagicMock(spec=FileStore)
    file_store.save_file.return_value = "stored-bundle"

    with pytest.raises(OnyxError, match="The name 'onyx' is reserved"):
        ingest_skill_bundle(
            b"---\nname: onyx\ndescription: Desc\n---\n\nBody\n",
            "SKILL.md",
            file_store,
        )
    ingested = ingest_skill_bundle(
        b"---\nname: pptx\ndescription: Desc\n---\n\nBody\n", "SKILL.md", file_store
    )
    assert ingested.canonical_name == "pptx"


def test_ingest_replacement_rejects_changed_name() -> None:
    skill_md = b"---\nname: new-name\ndescription: Desc\n---\n\nBody\n"
    file_store = MagicMock(spec=FileStore)
    file_store.save_file.return_value = "stored-bundle"

    with pytest.raises(OnyxError, match="must remain 'existing-skill'"):
        ingest_skill_bundle(
            skill_md,
            "SKILL.md",
            file_store,
            expected_name="existing-skill",
        )


def test_ingest_replacement_with_public_name_checks_the_rewritten_size() -> None:
    """The stored SKILL.md takes the former name, which can make it too large."""
    expected_name = "e" * 60
    header = b"---\nname: a\ndescription: Desc\n---\n\n"
    body = b"x" * (SKILL_MD_MAX_BYTES - len(header) - 10)
    file_store = MagicMock(spec=FileStore)

    with pytest.raises(OnyxError, match="SKILL.md exceeds"):
        ingest_skill_bundle(
            header + body,
            "SKILL.md",
            file_store,
            expected_name=expected_name,
            public_name="a",
        )
    file_store.save_file.assert_not_called()


def test_ingest_replacement_with_public_name_changes_only_the_name() -> None:
    """A renamed skill's upload under its public name keeps the rest of
    SKILL.md, including an empty body and extra frontmatter."""
    skill_md = b"---\nname: zeta-2\ndescription: Desc\nlicense: MIT\n---\n"
    file_store = MagicMock(spec=FileStore)
    file_store.save_file.return_value = "stored-bundle"

    ingested = ingest_skill_bundle(
        skill_md,
        "SKILL.md",
        file_store,
        expected_name="zeta",
        public_name="zeta-2",
    )

    assert ingested.canonical_name == "zeta"
    stored_skill_md = ingested.content.skills[0].skill_md
    if stored_skill_md is None:
        raise AssertionError("stored SKILL.md is missing")
    assert "name: zeta\n" in stored_skill_md
    assert "license: MIT" in stored_skill_md
    assert stored_skill_md.rstrip().endswith("---")


def test_ingest_zip_uses_frontmatter_name_instead_of_filename() -> None:
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "SKILL.md",
            "---\nname: canonical-name\ndescription: Desc\n---\n\nBody.",
        )
    file_store = MagicMock(spec=FileStore)
    file_store.save_file.return_value = "stored-bundle"

    ingested = ingest_skill_bundle(source.getvalue(), "unrelated.zip", file_store)

    assert ingested.canonical_name == "canonical-name"


def test_ingest_rejects_wrapped_directory_name_mismatch() -> None:
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "wrapper/SKILL.md",
            "---\nname: canonical-name\ndescription: Desc\n---\n\nBody.",
        )
    file_store = MagicMock(spec=FileStore)

    with pytest.raises(OnyxError, match="must match its parent directory"):
        ingest_skill_bundle(source.getvalue(), "anything.zip", file_store)


def test_ingested_skill_bundle_deletes_new_blob_on_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file_store = cast(FileStore, object())
    delete_bundle_blob = MagicMock()
    monkeypatch.setattr(
        "onyx.skills.ingest.ingest_skill_bundle",
        lambda *_args, **_kwargs: IngestedBundle(
            canonical_name="helper-skill",
            bundle_file_id="new-bundle",
            bundle_sha256="0" * 64,
            description="Description",
            content=PluginVersionContent(
                bundle_file_id="new-bundle",
                bundle_sha256="0" * 64,
                is_valid=True,
                file_manifest=[],
                unpacked_size_bytes=0,
                file_count=0,
                skills=[],
            ),
        ),
    )
    monkeypatch.setattr(
        "onyx.skills.ingest.delete_bundle_blob",
        delete_bundle_blob,
    )

    with pytest.raises(RuntimeError):
        with ingested_skill_bundle(
            b"bundle",
            "helper-skill.zip",
            file_store,
        ):
            raise RuntimeError("db write failed")

    delete_bundle_blob.assert_called_once_with(file_store, "new-bundle")


def test_ingest_stores_editor_skill_md_with_lf_line_endings() -> None:
    """The browser sends the editor's instructions as a form field, which turns
    every LF into CRLF. A later JSON edit sends LF, so the first stored
    version must also use LF for the review diff to show one changed line."""
    created_skill_md = build_skill_md(
        name="line-endings",
        description="Line endings",
        instructions_markdown="First line.\r\nSecond line.\r\nThird line.",
    ).encode("utf-8")
    file_store = MagicMock(spec=FileStore)
    file_store.save_file.return_value = "stored-bundle"

    ingested = ingest_skill_bundle(
        build_single_file_bundle(SKILL_MD_NAME, created_skill_md),
        "line-endings.zip",
        file_store,
    )

    saved_bytes = file_store.save_file.call_args.kwargs["content"].getvalue()
    edited = rewrite_custom_bundle_skill_md(
        saved_bytes,
        canonical_name="line-endings",
        description="Line endings",
        instructions_markdown="First line.\nSecond line, edited.\nThird line.",
    )
    with (
        zipfile.ZipFile(io.BytesIO(saved_bytes)) as created_zip,
        zipfile.ZipFile(io.BytesIO(edited)) as edited_zip,
    ):
        created_lines = created_zip.read(SKILL_MD_NAME).decode().splitlines(True)
        edited_lines = edited_zip.read(SKILL_MD_NAME).decode().splitlines(True)

    assert ingested.content.skills[0].skill_md == "".join(created_lines)
    changed = [
        (before, after)
        for before, after in zip(created_lines, edited_lines, strict=True)
        if before != after
    ]
    assert changed == [("Second line.\n", "Second line, edited.\n")]
