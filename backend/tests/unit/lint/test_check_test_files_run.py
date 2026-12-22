import re
import shutil
from pathlib import Path

import pytest
from lint.check_test_files_run import check

_CONFIG = """
runners = [{ files = 'suite/', ci = ".github/workflows/suite.yml", text = "pytest suite" }]
[not_run]
'manual/' = "Run by hand."
"""
_MANUAL = "manual/test_live.py"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    workflows = tmp_path / ".github/workflows"
    workflows.mkdir(parents=True)
    (workflows / "suite.yml").write_text("run: pytest suite\n")
    (workflows / "scripts.yml").write_text(
        "python3 -m unittest discover -s .github/scripts -p test_named.py -v\n"
    )
    (workflows / "pr-jest-tests.yml").write_text(
        "working-directory: ./web\n  run: bun run test -- --ci\n"
    )
    (tmp_path / ".pre-commit-config.yaml").write_text("")
    (tmp_path / "web").mkdir()
    (tmp_path / "web/jest.config.js").write_text(
        '        "**/src/lib/**/*.test.ts",\n        // "**/src/off/**/*.test.ts",\n'
        '        "x", // "**/src/trailing/**/*.test.ts",\n'
    )
    (tmp_path / "runners.toml").write_text(_CONFIG)
    return tmp_path


def _check(repo: Path, *files: str) -> list[str]:
    return check(repo, repo / "runners.toml", list(files))


def test_selected_and_excused_files_pass(repo: Path) -> None:
    assert not _check(
        repo,
        _MANUAL,
        "suite/deep/test_a.py",
        "web/src/lib/deep/a.test.ts",
        ".github/scripts/test_named.py",
        "backend/onyx/connection_test.py",
        "suite2/helpers.py",
    )


@pytest.mark.parametrize(
    "file",
    [
        "other/test_a.py",
        "web/src/lib/a.test.tsx",
        "web/src/off/a.test.ts",
        "web/src/trailing/a.test.ts",
        ".github/scripts/test_unnamed.py",
        ".github/scripts/test-unnamed.sh",
        "module/tests/module.tftest.hcl",
        "tool/main_test.go",
    ],
)
def test_unselected_file_fails(repo: Path, file: str) -> None:
    assert _check(repo, _MANUAL, file) == [f"{file}: no CI job runs this test file"]


def test_stale_excuse_fails(repo: Path) -> None:
    assert _check(repo) == ["Remove the stale not_run entry: manual/"]


@pytest.mark.parametrize(
    "step",
    ["run: pytest elsewhere\n", "# run: pytest suite\n", "run: true # pytest suite\n"],
)
def test_removed_ci_command_fails(repo: Path, step: str) -> None:
    (repo / ".github/workflows/suite.yml").write_text(step)
    assert _check(repo, _MANUAL) == [
        ".github/workflows/suite.yml no longer contains: pytest suite"
    ]


def test_web_tests_need_the_jest_step(repo: Path) -> None:
    (repo / ".github/workflows/pr-jest-tests.yml").write_text(
        "working-directory: ./web\n  run: bun run lint\n"
    )
    file = "web/src/lib/a.test.ts"
    assert _check(repo, _MANUAL, file) == [f"{file}: no CI job runs this test file"]


@pytest.mark.parametrize(
    ("workflow", "step"),
    [
        ("pr-database-tests.yml", "Run pytest-alembic tests"),
        ("pr-database-tests.yml", "Run Database Tests"),
        ("pr-python-connector-tests.yml", "Run HubSpot Connector Tests"),
        ("pr-python-connector-tests.yml", "Run Zoom Connector Tests"),
    ],
)
def test_ignore_arguments_do_not_stand_in_for_a_removed_step(
    tmp_path: Path, workflow: str, step: str
) -> None:
    root = Path(__file__).resolve().parents[4]
    shutil.copytree(root / ".github/workflows", tmp_path / ".github/workflows")
    (tmp_path / "web").mkdir()
    for name in ("web/jest.config.js", ".pre-commit-config.yaml"):
        shutil.copy(root / name, tmp_path / name)
    path = tmp_path / ".github/workflows" / workflow
    # The named step: its `- name:` line and all lines before the next step.
    text, removed = re.subn(
        rf"      - name: {step}\n(?:(?!      - ).*\n)*", "", path.read_text()
    )
    assert removed == 1
    path.write_text(text)

    errors = check(tmp_path, root / "backend/lint/test_runners.toml", [])
    assert [error for error in errors if "no longer contains" in error]
