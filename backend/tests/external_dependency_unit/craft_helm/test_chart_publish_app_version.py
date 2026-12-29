"""The published chart's appVersion (helm-chart-releases.yml): the newest
stable Onyx tag, or the release tag of a release chart. A default install of
that chart (empty global.version) runs the Onyx and Firecracker images of that
release, with no global.version pin."""

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.external_dependency_unit.craft_helm.rendering import (
    CHART_DIR,
    helm_template_command,
)
from tests.utils.skip_or_fail import skip_or_fail

_SCRIPTS = CHART_DIR.parents[3] / ".github" / "scripts"
_SCRIPT = _SCRIPTS / "chart-app-version.sh"
_RELEASE_VERSION_SCRIPT = _SCRIPTS / "chart-release-version.sh"
_IMAGES_PUBLISHED_SCRIPT = _SCRIPTS / "onyx-images-published.sh"
_REGISTRATION = [
    "--set",
    "auth.sandboxNodeRegistration.enabled=true",
    "--set-string",
    "auth.sandboxNodeRegistration.values.sandbox_node_registration_secret="
    "reg-test-0123456789abcdef0123456789",
]


def _run_app_version(
    tmp_path: Path,
    tags: list[str],
    args: list[str] | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    git("init", "-q")
    git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "--allow-empty",
        "-qm",
        "fixture",
    )
    for tag in tags:
        git("tag", tag)
    return subprocess.run(
        ["bash", str(_SCRIPT), *(args or [])],
        cwd=repo,
        capture_output=True,
        text=True,
        env=env,
    )


def _app_version(tmp_path: Path, tags: list[str]) -> str:
    result = _run_app_version(tmp_path, tags)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _env_with_images(tmp_path: Path, published: list[str]) -> dict[str, str]:
    """PATH with a fake docker whose registry has images only for `published`."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    allowed = " ".join(published)
    docker.write_text(
        "#!/usr/bin/env bash\n"
        "# usage: docker manifest inspect <repo>:<tag>\n"
        'tag="${3##*:}"\n'
        f'for t in {allowed}; do [ "$t" = "$tag" ] && exit 0; done\n'
        "exit 1\n"
    )
    docker.chmod(0o755)
    return {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}


def _render_published(
    tmp_path: Path, app_version: str, args: list[str]
) -> subprocess.CompletedProcess[str]:
    """Package the chart like the publish workflow, then render the tarball."""
    helm = shutil.which("helm")
    if helm is None:
        skip_or_fail("helm binary not available")
    out = tmp_path / "pkg"
    package = subprocess.run(
        [
            helm,
            "package",
            str(CHART_DIR),
            "--app-version",
            app_version,
            "--destination",
            str(out),
        ],
        capture_output=True,
        text=True,
    )
    if package.returncode != 0:
        if "missing in charts/" in package.stderr:
            skip_or_fail(f"chart dependencies not built: {package.stderr.strip()}")
        pytest.fail(f"helm package failed: {package.stderr.strip()}")
    command = helm_template_command(args)
    command[command.index(str(CHART_DIR))] = str(next(out.glob("onyx-*.tgz")))
    return subprocess.run(command, capture_output=True, text=True)


def _docs(result: subprocess.CompletedProcess[str]) -> list[dict[str, Any]]:
    assert result.returncode == 0, result.stderr
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def _find(docs: list[dict[str, Any]], kind: str, name: str) -> dict[str, Any] | None:
    return next(
        (d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name),
        None,
    )


def _onyx_images(node: Any) -> list[str]:
    """Every onyxdotapp/onyx-* image in the rendered manifests."""
    if isinstance(node, dict):
        found = []
        for key, value in node.items():
            if (
                key == "image"
                and isinstance(value, str)
                and value.startswith("onyxdotapp/onyx-")
            ):
                found.append(value)
            else:
                found.extend(_onyx_images(value))
        return found
    if isinstance(node, list):
        return [image for item in node for image in _onyx_images(item)]
    return []


def _configmap(docs: list[dict[str, Any]]) -> dict[str, str]:
    cm = _find(docs, "ConfigMap", "env-configmap")
    assert cm is not None
    return cm["data"]


def test_app_version_is_the_newest_stable_tag(tmp_path: Path) -> None:
    tags = [
        "v5.9.0",
        "v6.0.0",
        "v5.10.3",
        "v6.1.0-beta.1",
        "v6.0.1-cloud.2",
        "nightly-latest-20261126",
        "helm/onyx-0.10.0",
        "v06.2.0",
    ]
    assert _app_version(tmp_path, tags) == "v6.0.0"


def test_app_version_is_latest_without_a_stable_tag(tmp_path: Path) -> None:
    assert _app_version(tmp_path, ["v6.0.0-beta.1"]) == "latest"


def test_require_images_skips_a_tag_without_images(tmp_path: Path) -> None:
    """A tag exists before its image build ends: main's publish must not stamp
    an appVersion whose images a default install cannot pull."""
    result = _run_app_version(
        tmp_path,
        ["v5.2.9", "v6.0.0"],
        ["--require-images"],
        _env_with_images(tmp_path, ["v5.2.9"]),
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "v5.2.9"
    assert "skipping v6.0.0" in result.stderr


def test_require_images_fails_when_no_tag_has_images(tmp_path: Path) -> None:
    result = _run_app_version(
        tmp_path,
        ["v5.2.9", "v6.0.0"],
        ["--require-images"],
        _env_with_images(tmp_path, []),
    )
    assert result.returncode != 0
    assert result.stdout == ""


def test_published_v6_chart_takes_the_release_images(tmp_path: Path) -> None:
    docs = _docs(_render_published(tmp_path, "v6.0.0", _REGISTRATION))
    agent = _find(docs, "DaemonSet", "onyx-craft-fc-host-agent")
    assert agent is not None
    spec = agent["spec"]["template"]["spec"]
    assert spec["containers"][0]["image"] == "onyxdotapp/craft-fc-host-agent:v6.0.0"
    assert spec["initContainers"][0]["image"] == (
        "onyxdotapp/craft-fc-artifacts:rootfs-v6.0.0"
    )
    data = _configmap(docs)
    assert data["SANDBOX_FC_TEMPLATE"] == "v6.0.0"
    assert data["SANDBOX_RUNTIME"] == "auto"


@pytest.mark.parametrize("version", ["latest", "latest-dev"])
def test_published_pre_v6_chart_keeps_pod_sandboxes(
    tmp_path: Path, version: str
) -> None:
    """The floating images of a v5 chart do not know "auto", and v5 has no
    Firecracker images: "auto" acts as "pod" and the tags stay unpinned."""
    docs = _docs(
        _render_published(
            tmp_path,
            "v5.2.0",
            [*_REGISTRATION, "--set-string", f"global.version={version}"],
        )
    )
    assert _find(docs, "DaemonSet", "onyx-craft-fc-host-agent") is None
    assert _configmap(docs)["SANDBOX_RUNTIME"] == "pod"

    firecracker = _render_published(
        tmp_path / "fc",
        "v5.2.0",
        [*_REGISTRATION, "--set", "craft.sandboxRuntime=firecracker"],
    )
    assert firecracker.returncode != 0
    assert "pinned" in firecracker.stderr


def test_explicit_v6_backend_tags_win_over_a_pre_v6_app_version(
    tmp_path: Path,
) -> None:
    """The appVersion describes only the images without a tag of their own."""
    v6_tags = [
        *_REGISTRATION,
        "--set-string",
        "api.image.tag=v6.0.0",
        "--set-string",
        "celery_shared.image.tag=v6.0.0",
    ]
    docs = _docs(_render_published(tmp_path, "v5.2.0", v6_tags))
    assert _configmap(docs)["SANDBOX_RUNTIME"] == "auto"

    one_tag = [*_REGISTRATION, "--set-string", "api.image.tag=v6.0.0"]
    docs = _docs(_render_published(tmp_path / "one", "v5.2.0", one_tag))
    assert _configmap(docs)["SANDBOX_RUNTIME"] == "pod"


@pytest.mark.parametrize("tag", ["latest", "latest-dev"])
def test_explicit_latest_backend_tags_take_the_app_version(
    tmp_path: Path, tag: str
) -> None:
    latest_tags = [
        *_REGISTRATION,
        "--set-string",
        f"api.image.tag={tag}",
        "--set-string",
        f"celery_shared.image.tag={tag}",
    ]
    docs = _docs(_render_published(tmp_path, "v5.2.0", latest_tags))
    assert _configmap(docs)["SANDBOX_RUNTIME"] == "pod"

    pinned = [*latest_tags, "--set-string", "global.version=v6.0.0"]
    docs = _docs(_render_published(tmp_path / "pinned", "v5.2.0", pinned))
    assert _configmap(docs)["SANDBOX_RUNTIME"] == "pod"


@pytest.mark.parametrize(
    ("app_version", "runtime"), [("v5.2.0", "pod"), ("v6.0.0", "auto")]
)
def test_an_unset_global_version_uses_the_app_version(
    tmp_path: Path, app_version: str, runtime: str
) -> None:
    docs = _docs(
        _render_published(
            tmp_path, app_version, [*_REGISTRATION, "--set", "global.version=null"]
        )
    )
    assert _configmap(docs)["SANDBOX_RUNTIME"] == runtime
    agent = _find(docs, "DaemonSet", "onyx-craft-fc-host-agent")
    assert (agent is not None) == (runtime == "auto")


def test_pinned_global_version_wins_over_app_version(tmp_path: Path) -> None:
    docs = _docs(
        _render_published(
            tmp_path,
            "v6.0.0",
            [*_REGISTRATION, "--set-string", "global.version=v6.1.0"],
        )
    )
    agent = _find(docs, "DaemonSet", "onyx-craft-fc-host-agent")
    assert agent is not None
    assert agent["spec"]["template"]["spec"]["containers"][0]["image"].endswith(
        ":v6.1.0"
    )


@pytest.mark.parametrize("version", ["edge", "beta"])
def test_app_version_says_nothing_about_edge_or_beta(
    tmp_path: Path, version: str
) -> None:
    """The appVersion is the release behind "latest" only. "edge" and "beta"
    keep "auto", and they take the Firecracker tags only from explicit values."""
    floating = [*_REGISTRATION, "--set-string", f"global.version={version}"]
    docs = _docs(_render_published(tmp_path / "v5", "v5.2.0", floating))
    assert _configmap(docs)["SANDBOX_RUNTIME"] == "auto"
    assert _find(docs, "DaemonSet", "onyx-craft-fc-host-agent") is None

    explicit = [
        *floating,
        "--set-string",
        "craft.hostAgent.image.tag=v6.0.0",
        "--set-string",
        "craft.hostAgent.rootfs.version=v6.0.0",
    ]
    docs = _docs(_render_published(tmp_path / "v5-tags", "v5.2.0", explicit))
    assert _find(docs, "DaemonSet", "onyx-craft-fc-host-agent") is not None

    docs = _docs(_render_published(tmp_path / "v6", "v6.0.0", floating))
    assert _find(docs, "DaemonSet", "onyx-craft-fc-host-agent") is None


def test_default_install_runs_the_chart_release_images(tmp_path: Path) -> None:
    """A published chart with default values runs its appVersion, not the moving
    "latest" tag that a new Onyx release would change under it."""
    images = _onyx_images(_docs(_render_published(tmp_path, "v5.2.9", [])))
    assert images
    assert {image.rsplit(":", 1)[1] for image in images} == {"v5.2.9"}


@pytest.mark.parametrize("version", ["latest", "v5.2.9-dev"])
def test_explicit_global_version_sets_the_onyx_images(
    tmp_path: Path, version: str
) -> None:
    images = _onyx_images(
        _docs(
            _render_published(
                tmp_path, "v5.2.9", ["--set-string", f"global.version={version}"]
            )
        )
    )
    assert {image.rsplit(":", 1)[1] for image in images} == {version}


@pytest.mark.parametrize(
    ("tag", "chart_version"),
    [
        ("v6.0.0", "6.0.0"),
        ("v6.1.12", "6.1.12"),
        ("v5.2.9", ""),
        ("v6.0.0-cloud.4", ""),
        ("v6.1.0-beta.1", ""),
        ("nightly-latest-20261218", ""),
        ("v06.0.0", ""),
    ],
)
def test_release_tag_chart_version(tag: str, chart_version: str) -> None:
    """Stable tags from v6.0.0 publish chart X.Y.Z; other tags publish none."""
    result = subprocess.run(
        ["bash", str(_RELEASE_VERSION_SCRIPT), tag],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == chart_version


@pytest.mark.parametrize(("tag", "published"), [("v6.0.1", True), ("v6.0.2", False)])
def test_images_published_gates_a_release_chart(
    tmp_path: Path, tag: str, published: bool
) -> None:
    """A dispatched release_tag publishes only when its images exist."""
    result = subprocess.run(
        ["bash", str(_IMAGES_PUBLISHED_SCRIPT), tag],
        capture_output=True,
        text=True,
        env=_env_with_images(tmp_path, ["v6.0.1"]),
    )
    assert (result.returncode == 0) == published
