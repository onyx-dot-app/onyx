import re
import shutil
from pathlib import Path

import pytest
from lint.check_test_files_run import check

_CONFIG = """
runners = [{ files = 'suite/', ci = ".github/workflows/suite.yml", text = ["pytest suite"] }]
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
        'bash ".github/scripts/test-quoted.sh"\n'
    )
    (tmp_path / ".pre-commit-config.yaml").write_text("")
    (tmp_path / "runners.toml").write_text(_CONFIG)
    return tmp_path


def _check(repo: Path, *files: str) -> list[str]:
    return check(repo, repo / "runners.toml", list(files))


def test_selected_and_excused_files_pass(repo: Path) -> None:
    assert not _check(
        repo,
        _MANUAL,
        "suite/deep/test_a.py",
        ".github/scripts/test_named.py",
        ".github/scripts/test-quoted.sh",
        "backend/onyx/connection_test.py",
        "suite2/helpers.py",
    )


@pytest.mark.parametrize(
    "file",
    [
        "other/test_a.py",
        "other/a.test.tsx",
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


@pytest.mark.parametrize(
    ("workflow", "step"),
    [
        ("pr-database-tests.yml", "Run pytest-alembic tests"),
        ("pr-database-tests.yml", "Run Database Tests"),
        ("pr-python-connector-tests.yml", "Run HubSpot Connector Tests"),
        ("pr-python-connector-tests.yml", "Run Zoom Connector Tests"),
        ("pr-external-dependency-unit-tests.yml", "Run Tests for .*"),
        ("pr-integration-tests.yml", "Run Integration Tests for .*"),
        ("pr-integration-tests.yml", "Run Multi-Tenant Integration Tests"),
        ("pr-integration-tests.yml", "Run Playground Integration Tests"),
        ("pr-golang-tests.yml", "Test"),
        ("pr-terraform-module-tests.yml", "Run terraform test in each module"),
    ],
)
def test_removed_ci_step_fails(tmp_path: Path, workflow: str, step: str) -> None:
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


def test_terraform_suite_outside_the_searched_modules_fails() -> None:
    root = Path(__file__).resolve().parents[4]
    file = "deployment/terraform/tests/orphan.tftest.hcl"
    errors = check(root, root / "backend/lint/test_runners.toml", [file])
    assert f"{file}: no CI job runs this test file" in errors
