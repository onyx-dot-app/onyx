"""The backend images must ship bytecode for each tree of Python code that they copy in."""

import re
from pathlib import Path

import pytest

_BACKEND_DIR = Path(__file__).resolve().parents[3]


def _instructions(dockerfile: str) -> list[str]:
    text = (_BACKEND_DIR / dockerfile).read_text()
    text = re.sub(r"^\s*#.*\n", "", text, flags=re.MULTILINE)
    return re.sub(r"\s*\\\n\s*", " ", text).splitlines()


@pytest.mark.parametrize(
    ("dockerfile", "code_written_by", "compiled_tree"),
    [
        (
            "Dockerfile",
            r"COPY --from=builder /usr/local/lib/python3\.13/site-packages ",
            "/usr/local/lib/python3.13",
        ),
        (
            "Dockerfile",
            r"COPY .* /app/(ee|onyx|shared_configs|alembic|alembic_tenants|scripts/\S+)$",
            "/app",
        ),
        (
            "Dockerfile.model_server",
            r"RUN .*uv pip install ",
            "/app/.venv/lib/python3.13/site-packages",
        ),
    ],
)
def test_bytecode_is_compiled_after_the_code_is_written(
    dockerfile: str, code_written_by: str, compiled_tree: str
) -> None:
    instructions = _instructions(dockerfile)
    writes = [
        i for i, line in enumerate(instructions) if re.match(code_written_by, line)
    ]
    compiles = [
        i
        for i, line in enumerate(instructions)
        if "-m compileall" in line and line.endswith(f" {compiled_tree}")
    ]

    assert writes
    assert len(compiles) == 1
    assert compiles[0] > max(writes)


def test_model_server_bytecode_is_equal_between_builds() -> None:
    (compile_step,) = [
        line
        for line in _instructions("Dockerfile.model_server")
        if "-m compileall" in line
    ]
    assert "PYTHONHASHSEED=0" in compile_step
    assert "--invalidation-mode checked-hash" in compile_step
    assert " -j" not in compile_step
