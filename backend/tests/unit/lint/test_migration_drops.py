"""Exercise the release gate against real Git trees without executing a migration."""

import subprocess
from pathlib import Path

import pytest
from lint import migration_drops as drops

_TAG = "v6.1.0-cloud.4"
_SOURCE = """revision = "abc"
down_revision = None

def upgrade():
    op.drop_column("token_rate_limit", "model_configuration_id")

def downgrade():
    pass
"""
_PENDING = Path("backend/alembic/pending/abc_drop_model.py")
_ACTIVE = _PENDING.parents[1] / "versions" / _PENDING.name


def _git(*args: str) -> None:
    subprocess.run(["git", *args], check=True)


def _commit() -> None:
    _git("add", ".")
    _git("commit", "-qm", "migration")


@pytest.fixture(autouse=True)
def repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(drops, "_ROOT", tmp_path)
    _git("init", "-q")
    _git("config", "user.email", "test@example.com")
    _git("config", "user.name", "Test")
    _git("config", "commit.gpgsign", "false")
    _ACTIVE.parent.mkdir(parents=True)
    _PENDING.parent.mkdir()
    (_ACTIVE.parent / "root.py").write_text('revision = "root"\ndown_revision = None\n')
    _commit()
    monkeypatch.setattr(drops, "release_tags", lambda: (_TAG, "v6.1.0"))


def test_direct_drop_fails_even_if_queued_in_same_pr() -> None:
    _ACTIVE.write_text(_SOURCE.replace("None", '"root"'))
    _PENDING.write_text(_SOURCE)
    _commit()
    assert "pending" in next(drops.check("HEAD^"))


def test_only_promote_unchanged_cleanup_from_live_tag() -> None:
    _PENDING.write_text(_SOURCE)
    _commit()
    _git("tag", _TAG)
    _git("switch", "-c", "release/v6.1")
    Path("release-fix").touch()
    _commit()
    _git("tag", "v6.1.0")
    _git("switch", "-")
    later = _PENDING.with_name("def_second.py")
    later.write_text(_SOURCE.replace("abc", "def"))
    (_ACTIVE.parent / "next.py").write_text(
        'revision = "next"\ndown_revision = "root"\n'
    )
    _commit()

    assert drops.promote() == f"{_TAG} and v6.1.0"
    assert _ACTIVE.read_text() == _SOURCE.replace("None", '"next"')
    assert later.exists() and not _PENDING.exists()
    assert drops.promote() is None
    _git("add", ".")
    assert not list(drops.check("HEAD", require_live=True))

    _ACTIVE.write_text(_ACTIVE.read_text().replace("model_configuration_id", "other"))
    assert list(drops.check("HEAD", require_live=True))


def test_edited_cleanup_must_ship_again() -> None:
    _PENDING.write_text(_SOURCE)
    _commit()
    _git("tag", _TAG)
    _git("tag", "v6.1.0")
    _PENDING.write_text(_SOURCE.replace("model_configuration_id", "other"))
    _commit()
    assert drops.promote() is None
    _ACTIVE.write_text(_PENDING.read_text().replace("None", '"root"'))
    _PENDING.unlink()
    _git("add", ".")
    assert list(drops.check("HEAD", require_live=True))


def test_release_on_another_branch_cannot_authorize_a_drop() -> None:
    _PENDING.write_text(_SOURCE)
    _commit()
    _git("switch", "-c", "other")
    Path("other").touch()
    _commit()
    _git("tag", _TAG)
    _git("tag", "v6.1.0")
    _git("switch", "-")
    with pytest.raises(subprocess.CalledProcessError):
        drops.promote()
    assert _PENDING.exists() and not _ACTIVE.exists()


def test_batch_chains_each_cleanup_to_its_own_head() -> None:
    catalog = Path("backend/alembic_tenants")
    (catalog / "pending").mkdir(parents=True)
    (catalog / "versions").mkdir()
    (catalog / "versions/root.py").write_text(
        'revision = "catalog"\ndown_revision = None\n'
    )
    (catalog / "pending/ghi.py").write_text(_SOURCE.replace("abc", "ghi"))
    _PENDING.write_text(_SOURCE)
    _PENDING.with_name("def.py").write_text(_SOURCE.replace("abc", "def"))
    _commit()
    _git("tag", _TAG)
    _git("tag", "v6.1.0")
    assert drops.promote() == f"{_TAG} and v6.1.0"
    assert 'down_revision = "catalog"' in (catalog / "versions/ghi.py").read_text()
    assert 'down_revision = "abc"' in _ACTIVE.with_name("def.py").read_text()
    _git("add", ".")
    assert not list(drops.check("HEAD", require_live=True))


def test_cloud_and_beta_alone_do_not_unlock_a_drop() -> None:
    _git("tag", "v6.1.0")
    _PENDING.write_text(_SOURCE)
    _commit()
    _git("tag", _TAG)
    _git("tag", "v6.2.0-beta.1")
    assert drops.promote() is None
    _ACTIVE.write_text(_SOURCE.replace("None", '"root"'))
    _PENDING.unlink()
    _git("add", ".")
    assert "v6.1.0" in next(drops.check("HEAD", require_live=True))


def test_changed_paths_preserve_git_filenames() -> None:
    path = _ACTIVE.with_name("abc_café.py")
    path.write_text(_SOURCE.replace("None", '"root"'))
    _git("add", ".")
    assert drops.changed_paths("HEAD") == {path.resolve()}
