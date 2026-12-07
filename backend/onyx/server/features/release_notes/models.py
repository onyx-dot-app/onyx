"""Pydantic models for release notes."""

from pydantic import BaseModel


class ReleaseNoteEntry(BaseModel):
    """A single version's release note entry."""

    version: str
    date: str
    title: str
