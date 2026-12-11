"""The environment section's Python and font lines stay true for both sandbox
images: the craft-runtime image and the pod sandbox image."""

import re
from pathlib import Path

import pytest

from onyx.prompts.sandbox_tools import ENVIRONMENT_SECTION

_REPO_ROOT = Path(__file__).resolve().parents[5]
_IMAGES = {
    "craft-runtime": (
        _REPO_ROOT / "deployment/craft-runtime/requirements.in",
        _REPO_ROOT / "deployment/craft-runtime/Dockerfile",
    ),
    "pod sandbox": (
        _REPO_ROOT
        / "backend/onyx/server/features/sandbox/image/initial-requirements.in",
        _REPO_ROOT / "backend/onyx/server/features/sandbox/image/Dockerfile",
    ),
}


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


@pytest.mark.parametrize("image", list(_IMAGES))
def test_the_named_python_libraries_are_in_the_image(image: str) -> None:
    requirements, _ = _IMAGES[image]
    installed = {
        line.split("[")[0].strip().lower()
        for line in requirements.read_text().splitlines()
        if line.strip() and not line.startswith("#")
    }
    assert _named_libraries() <= installed


@pytest.mark.parametrize("image", list(_IMAGES))
def test_the_image_has_no_cjk_fonts(image: str) -> None:
    _, dockerfile = _IMAGES[image]
    assert "Chinese, Japanese or Korean" in _section_line("Fonts")
    assert "cjk" not in dockerfile.read_text().lower()
