"""Models of the Python tool's sandbox run (sandbox_runner.py)."""

from pydantic import BaseModel

from onyx.tools.models import PythonExecutionFile


class StagedFile(BaseModel):
    name: str
    content: bytes


class SandboxManifestEntry(BaseModel):
    path: str
    size: int
    sha256: str


class SandboxManifest(BaseModel):
    entries: list[SandboxManifestEntry]
    truncated: bool
    # Files that the scan could not read.
    skipped: int = 0


class SandboxPythonRun(BaseModel):
    stdout: str
    stderr: str
    exit_code: int | None
    timed_out: bool
    generated_files: list[PythonExecutionFile]
    # LLM-facing note about generated files that did not come back.
    notice: str | None
