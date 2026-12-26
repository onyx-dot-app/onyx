"""Check the sandbox prompt against the shared runtime image."""

import re
from pathlib import Path

from onyx.prompts.sandbox_tools import ENVIRONMENT_SECTION

_RUNTIME = Path(__file__).resolve().parents[5] / "deployment/craft-runtime"


def _section_line(label: str) -> str:
    match = re.search(rf"^- {label}: (.*)$", ENVIRONMENT_SECTION, re.MULTILINE)
    if match is None:
        raise AssertionError(f"no {label} line in the environment section")
    return match.group(1)


def _named_libraries() -> set[str]:
    has = re.match(r"has (.*?)\.", _section_line("Python"))
    if has is None:
        raise AssertionError("the Python line does not list the libraries")
    return {name.strip() for name in re.split(r", | and ", has.group(1))}


def test_the_named_python_libraries_are_in_the_image() -> None:
    requirements = _RUNTIME / "requirements.in"
    installed = {
        line.split("[")[0].strip().lower()
        for line in requirements.read_text().splitlines()
        if line.strip() and not line.startswith("#")
    }
    assert _named_libraries() <= installed


def test_the_image_has_no_cjk_fonts() -> None:
    dockerfile = _RUNTIME / "Dockerfile"
    assert "Chinese, Japanese or Korean" in _section_line("Fonts")
    assert "cjk" not in dockerfile.read_text().lower()
