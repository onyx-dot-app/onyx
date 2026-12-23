from pathlib import Path

import yaml

REPO_ROOT: Path = Path(__file__).resolve().parents[2]
COMPOSE_PATHS: tuple[Path, ...] = (
    REPO_ROOT / "deployment/docker_compose/docker-compose.template.yml",
    REPO_ROOT / "deployment/docker_compose/docker-compose.yml",
    REPO_ROOT / "deployment/docker_compose/docker-compose.prod.yml",
    REPO_ROOT / "deployment/docker_compose/docker-compose.prod-no-letsencrypt.yml",
    REPO_ROOT
    / "cli/internal/deploy/deployfiles/embedded/docker_compose/docker-compose.yml",
    REPO_ROOT
    / "cli/internal/deploy/deployfiles/embedded/docker_compose/docker-compose.prod.yml",
)


def test_cache_persists_durable_state_with_aof_volume() -> None:
    for path in COMPOSE_PATHS:
        compose = yaml.safe_load(path.read_text())
        cache = compose["services"]["cache"]

        assert cache["command"] == (
            'redis-server --appendonly yes --appendfsync everysec --save ""'
        )
        assert cache["volumes"] == ["cache_data:/data"]
        assert "tmpfs" not in cache
        assert "cache_data" in compose["volumes"]
