"""The user's skills: the names `run_skill` takes, and the custom skills and
the guide to Onyx served through the MCP Skills extension (SEP-2640) for the client to run."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from uuid import UUID

import httpx
from cachetools import LRUCache
from fastmcp.exceptions import ResourceError
from fastmcp.resources import Resource
from fastmcp.server.auth.auth import AccessToken
from fastmcp.skills import Skill, SkillFile, SkillManifest
from fastmcp.skills.provider import (
    SkillFileResource,
    SkillManifestProvider,
    SkillsDirectoryProvider,
)
from fastmcp.utilities.components import FastMCPComponent
from fastmcp.utilities.versions import VersionSpec

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.mcp_server.api import mcp_server
from onyx.mcp_server.utils import (
    ChatSkillEntry,
    get_accessible_skills,
    get_chat_skill_files,
    get_chat_skills,
    require_access_token,
)
from onyx.skills.bundle import SKILL_MD_NAME
from onyx.skills.metadata import with_skill_md_name
from onyx.skills.naming import skill_name_from_path, skill_name_path
from onyx.utils.logger import setup_logger

logger = setup_logger()

# A version's files never change, so its manifest is kept by version and the
# name it is served under. None marks a skill the extension cannot serve.
_manifests: LRUCache[tuple[UUID, str, str], SkillManifest | None] = LRUCache(
    maxsize=1024
)


@mcp_server.resource(
    "resource://skills",
    name="skills",
    description=(
        "Enumerate the Onyx skills that `run_skill` can run for the current "
        "user, built-ins included. Pass a returned `name` as its `skill` "
        "argument."
    ),
    mime_type="application/json",
)
async def skills_resource() -> str:
    """Return the skills the user can run."""

    access_token = require_access_token()

    skills = await get_accessible_skills(access_token)

    logger.info(
        "Onyx MCP Server: skills resource returning %s entries",
        len(skills),
    )

    return json.dumps([entry.model_dump(mode="json") for entry in skills])


class UserSkills(SkillManifestProvider):
    """The user's custom skills at `skill://<name path>/`. Built-ins are
    written for Onyx's own agent, so they run only through `run_skill`."""

    async def get_tasks(self) -> Sequence[FastMCPComponent]:
        # The server lists task components at startup, where no user token
        # exists to load skills with. A skill file has no background task.
        return []

    async def _get_resource(
        self, uri: str, version: VersionSpec | None = None
    ) -> Resource | None:
        # Every resource read asks every provider, and only a skill URI needs
        # the user's skills.
        if not uri.startswith("skill://"):
            return None
        return await super()._get_resource(uri, version)

    async def load_manifests(self) -> dict[str, SkillManifest]:
        access_token = require_access_token()
        skills = {
            skill_name_path(skill.name): skill
            for skill in await get_chat_skills(access_token)
            if skill.built_in_skill_id is None
        }
        manifests = await asyncio.gather(
            *(_manifest(path, skill, access_token) for path, skill in skills.items())
        )
        served = {
            path: manifest
            for path, manifest in zip(skills, manifests, strict=True)
            if manifest is not None
        }
        # FastMCP refuses the whole list when one skill path is inside another.
        return {
            path: manifest
            for path, manifest in served.items()
            if not any(path.startswith(f"{other}/") for other in served)
        }

    async def read_file(self, resource: SkillFileResource) -> bytes:
        _, files = await get_chat_skill_files(
            require_access_token(),
            skill_name_from_path(resource.skill_path),
            resource.file_path,
        )
        content = _served_files(files, resource.skill_path).get(resource.file_path)
        if content is None or resource.file != SkillFile(
            digest=f"sha256:{hashlib.sha256(content).hexdigest()}", size=len(content)
        ):
            raise ResourceError(
                f"Skill {resource.skill_path} changed. List the skills again."
            )
        return content


async def _served_skill(access_token: AccessToken, path: str) -> tuple[UUID, Skill]:
    version_id, files = await get_chat_skill_files(
        access_token, skill_name_from_path(path)
    )
    return version_id, Skill.from_files(_served_files(files, path))


def _served_files(files: dict[str, bytes], path: str) -> dict[str, bytes]:
    """The files with the SKILL.md name set to the last segment of the
    skill's path, as the extension requires."""
    skill_md = files.get(SKILL_MD_NAME)
    if skill_md is None:
        return files
    return {
        **files,
        SKILL_MD_NAME: with_skill_md_name(
            skill_md.decode("utf-8"), path.rsplit("/", 1)[-1]
        ).encode("utf-8"),
    }


async def _manifest(
    path: str, skill: ChatSkillEntry, access_token: AccessToken
) -> SkillManifest | None:
    key = (skill.version_id, skill.path, skill.name)
    if key in _manifests:
        return _manifests[key]
    manifest: SkillManifest | None
    try:
        version_id, served = await _served_skill(access_token, path)
    except httpx.HTTPStatusError as err:
        if err.response.status_code != OnyxErrorCode.PAYLOAD_TOO_LARGE.status_code:
            logger.warning("Onyx MCP Server: skill %s not served: %s", skill.name, err)
            return None
        logger.info("Onyx MCP Server: skill %s is too large to serve", skill.name)
        manifest = None
    except (ValueError, OnyxError) as err:
        logger.info("Onyx MCP Server: skill %s cannot be served: %s", skill.name, err)
        manifest = None
    else:
        # The user moved to another version after the listing. The next
        # request lists that version.
        if version_id != skill.version_id:
            return None
        manifest = served.manifest
    _manifests[key] = manifest
    return manifest


# Skills for the client's model, the same for every user. Their paths start with
# `onyx/`, a namespace that no custom skill can use.
mcp_server.add_provider(
    SkillsDirectoryProvider(Path(__file__).parent.parent / "skills")
)
mcp_server.add_provider(UserSkills())
