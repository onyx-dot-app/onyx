"""The large layers of the model server image must be equal between two releases with
equal inputs. If not, every customer downloads about 4 GB again for each release."""

import re
from pathlib import Path

_DOCKERFILE = Path(__file__).resolve().parents[3] / "Dockerfile.model_server"
_LAYER_STAGES = ["torch", "embedding-models", "deps"]


def _stages() -> dict[str, list[str]]:
    text = re.sub(r"^\s*#.*\n", "", _DOCKERFILE.read_text(), flags=re.MULTILINE)
    stages: dict[str, list[str]] = {}
    for line in re.sub(r"\s*\\\n\s*", " ", text).splitlines():
        if match := re.match(r"FROM .* AS (\S+)$", line):
            stages[match.group(1)] = []
        elif stages and line:
            stages[list(stages)[-1]].append(line)
    return stages


def test_large_layers_come_first_and_do_not_depend_on_the_layers_below() -> None:
    writes = [
        line
        for line in _stages()["final"]
        if re.match(r"(COPY|ADD|RUN|WORKDIR) ", line)
    ]
    sources = [re.match(r"COPY --link --from=(\S+) ", line) for line in writes[:3]]
    assert [match and match.group(1) for match in sources] == _LAYER_STAGES


def test_large_layers_hold_no_build_time() -> None:
    stages = _stages()
    assert any("PYTHONDONTWRITEBYTECODE=1" in line for line in stages["builder"])
    file_times = set()
    for stage in _LAYER_STAGES:
        (folder,) = (
            match.group(1)
            for line in stages["final"]
            if (match := re.match(rf"COPY --link --from={stage} (\S+) /app$", line))
        )
        last_run = [line for line in stages[stage] if line.startswith("RUN ")][-1]
        match = re.search(
            rf"find {folder} -exec touch -h -d (\d{{4}}-\d\d-\d\dT[\d:]+Z) \{{\}} \+$",
            last_run,
        )
        assert match, stage
        file_times.add(match.group(1))
    # A folder that is in two layers, such as /app, must not change between them.
    assert len(file_times) == 1


def test_the_two_install_stages_split_the_requirements() -> None:
    stages = _stages()
    (torch_keeps,), (deps_keeps,) = (
        re.findall(r"keep = \((.*?)\) \}", " ".join(stages[stage]))
        for stage in ("torch", "deps")
    )
    assert torch_keeps.startswith("$0 ~ ")
    assert deps_keeps == torch_keeps.replace("$0 ~ ", "$0 !~ ")
