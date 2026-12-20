import json
import subprocess
import sys
import textwrap
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[4]

# The first LiteLLM import must happen in a new interpreter.
_RACE = textwrap.dedent(
    """
    import json
    import sys
    import threading

    if sys.argv[1] == "preload":
        from onyx.llm.litellm_preload import preload_litellm

        preload_litellm()

    imports = [
        "from litellm import CustomStreamWrapper",
        "import litellm",
        "import litellm.exceptions",
        "from litellm.llms.vertex_ai.gemini import transformation",
        "import litellm.litellm_core_utils.litellm_logging",
        "from litellm.utils import get_model_info",
        "import litellm.main",
        "from litellm.llms.gemini.realtime import transformation",
    ]
    errors = []
    barrier = threading.Barrier(len(imports))

    def run(statement):
        barrier.wait()
        try:
            exec(statement, {})
        except BaseException as e:
            errors.append(f"{statement}: {type(e).__name__}: {e}")

    threads = [threading.Thread(target=run, args=(s,)) for s in imports]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    print(json.dumps(errors))
    """
)


def _concurrent_import_errors(mode: str) -> list[str]:
    result = subprocess.run(
        [sys.executable, "-c", _RACE, mode],
        cwd=BACKEND_DIR,
        capture_output=True,
        text=True,
        timeout=300,
        check=True,
    )
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_preloaded_litellm_survives_concurrent_imports() -> None:
    assert _concurrent_import_errors("preload") == []
