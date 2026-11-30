"""The Python tool in the container harness sandbox, against real Docker
containers of the craft-runtime `container` image. The setup and the skip
rule are those of `test_docker_harness_sandbox.py`."""

import json
import posixpath
import threading
import time
from collections.abc import Iterator
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation, ToolProgress
from onyx.file_store.file_store import get_default_file_store
from onyx.llm.cancellation import AgentCancelled, CancellationSignal, cancellation_scope
from onyx.llm.models import ToolResult
from onyx.server.features.build.sandbox.container.harness_sandbox import (
    ContainerHarnessSandbox,
)
from onyx.server.features.build.sandbox.harness_base import (
    HarnessSandbox,
    collect_exec_result,
    session_tool_results,
)
from onyx.server.features.build.sandbox.models import HarnessSandboxRef
from onyx.tools.models import (
    ChatFile,
    LlmPythonExecutionResult,
    PythonExecutionDelta,
    ToolContext,
)
from onyx.tools.tool_implementations.python import sandbox_runner
from onyx.tools.tool_implementations.python.models import StagedFile
from onyx.tools.tool_implementations.python.python_tool import PythonTool
from onyx.tools.tool_implementations.python.sandbox_runner import (
    run_directory,
    run_python_in_sandbox,
)
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn
from tests.external_dependency_unit.sandbox_container.test_docker_harness_sandbox import (
    NewRef,
)
from tests.external_dependency_unit.sandbox_container.test_docker_harness_sandbox import (
    pytestmark as docker_and_image,
)

pytestmark = docker_and_image


class _Turn(SandboxTurn):
    """A turn on a given sandbox, without the Sandbox row."""

    def __init__(self, sandbox: HarnessSandbox, ref: HarnessSandboxRef) -> None:
        self._test_sandbox = sandbox
        self._test_ref = ref

    @property
    def sandbox(self) -> HarnessSandbox:
        return self._test_sandbox

    def start_call(self) -> HarnessSandboxRef:
        return self._test_ref


def _invocation(
    code: str,
    progress: list[str] | None = None,
    stderr_progress: list[str] | None = None,
) -> ToolInvocation:
    def update(event: ToolProgress) -> None:
        if not isinstance(event.details, PythonExecutionDelta):
            return
        if progress is not None:
            progress.append(event.details.stdout)
        if stderr_progress is not None:
            stderr_progress.append(event.details.stderr)

    return ToolInvocation(
        call_id="call-1",
        arguments={"code": code},
        cancellation=CancellationSignal(),
        update=update,
    )


def _file_id(link: str) -> str:
    return link.rstrip("/").split("/")[-1]


@pytest.fixture
def saved_outputs() -> Iterator[list[str]]:
    """The chat files that a test's runs save; deleted after the test."""
    file_ids: list[str] = []
    yield file_ids
    store = get_default_file_store()
    for file_id in file_ids:
        store.delete_file(file_id, error_on_missing=False)


def _run_tool(
    sandbox: ContainerHarnessSandbox,
    ref: HarnessSandboxRef,
    code: str,
    files: list[ChatFile] | None = None,
    saved: list[str] | None = None,
) -> LlmPythonExecutionResult:
    tool = PythonTool(tool_id=1, chat_session_id=ref.session_id)
    tool.use_sandbox(_Turn(sandbox, ref))
    outcome = tool.run(_invocation(code), ToolContext(chat_files=files or []))
    assert isinstance(outcome, ToolResult)
    assert isinstance(outcome.details, LlmPythonExecutionResult)
    if saved is not None:
        saved += [_file_id(f.file_link) for f in outcome.details.generated_files]
    return outcome.details


def test_runs_code_with_files_in_and_out(
    sandbox: ContainerHarnessSandbox,
    new_ref: NewRef,
    db_session: Session,  # noqa: ARG001 - saved chat files have Postgres rows.
    saved_outputs: list[str],
) -> None:
    ref = new_ref()
    code = (
        "import pandas as pd, scipy, sklearn, seaborn\n"
        "df = pd.read_csv('data.csv')\n"
        "df.assign(total=df.a + df.b).to_csv('out.csv', index=False)\n"
        "import matplotlib.pyplot as plt\n"
        "plt.plot(df.a); plt.savefig('chart.png')\n"
        "print('rows', len(df))\n"
        "int(df.a.sum())"
    )
    result = _run_tool(
        sandbox,
        ref,
        code,
        [ChatFile(filename="data.csv", content=b"a,b\n1,2\n3,4\n")],
        saved=saved_outputs,
    )

    assert result.exit_code == 0, result.stderr
    assert result.timed_out is False
    # The last bare expression prints its value, as in the Code Interpreter.
    assert result.stdout == "rows 2\n4\n"
    # The unchanged input does not come back; the new files do.
    names = sorted(f.filename for f in result.generated_files)
    assert names == ["chart.png", "out.csv"]
    out = next(f for f in result.generated_files if f.filename == "out.csv")
    saved = get_default_file_store().read_file(_file_id(out.file_link)).read()
    assert saved == b"a,b,total\n1,2,3\n3,4,7\n"
    # The run directory is gone.
    runs = posixpath.dirname(run_directory(ref.session_id, "x"))
    listing = collect_exec_result(sandbox.exec_command(ref, f"ls -A {runs}"))
    assert listing.exit_code == 0
    assert listing.head + listing.tail == ""


def test_error_goes_to_stderr(
    sandbox: ContainerHarnessSandbox, new_ref: NewRef
) -> None:
    result = _run_tool(sandbox, new_ref(), "print('before')\n1 / 0")

    assert result.exit_code == 1
    assert result.stdout == "before\n"
    assert "ZeroDivisionError" in result.stderr
    assert result.error == result.stderr
    assert result.generated_files == []


def test_timeout_ends_the_code(
    sandbox: ContainerHarnessSandbox, new_ref: NewRef
) -> None:
    ref = new_ref()
    progress: list[str] = []
    stderr_progress: list[str] = []
    run = run_python_in_sandbox(
        sandbox,
        ref,
        code="import time\nprint('start', flush=True)\ntime.sleep(60)",
        files=[],
        invocation=_invocation("", progress, stderr_progress),
        timeout_ms=2_000,
        max_output_chars=1_000,
    )

    assert run.timed_out is True
    assert run.stdout == "start\n"
    assert "".join(progress) == "start\n"
    assert "timed out after 2 seconds" in run.stderr
    # stderr streams once, after stdout, so the live view shows it.
    assert "".join(stderr_progress) == run.stderr


def test_a_stop_kills_the_python_process(
    sandbox: ContainerHarnessSandbox, new_ref: NewRef
) -> None:
    ref = new_ref()
    signal = CancellationSignal()
    stop = threading.Timer(3.0, signal.cancel)
    stop.start()
    with cancellation_scope(signal), pytest.raises(AgentCancelled):
        run_python_in_sandbox(
            sandbox,
            ref,
            code="import time\ntime.sleep(120)",
            files=[],
            invocation=_invocation(""),
            timeout_ms=120_000,
            max_output_chars=100,
        )
    stop.join()
    left = collect_exec_result(sandbox.exec_command(ref, "pgrep -f code.py"))
    # pgrep exits 1 when no process matches.
    assert left.exit_code == 1, left.head


def test_a_timeout_ends_the_processes_that_the_code_started(
    sandbox: ContainerHarnessSandbox, new_ref: NewRef
) -> None:
    ref = new_ref()
    # The sandbox starts first: its start time is not the run's.
    sandbox.ensure_running(ref)
    begun = time.monotonic()
    run = run_python_in_sandbox(
        sandbox,
        ref,
        code=(
            "import subprocess, time\n"
            "subprocess.Popen(['sleep', '300'])\n"
            "time.sleep(300)"
        ),
        files=[],
        invocation=_invocation(""),
        timeout_ms=2_000,
        max_output_chars=100,
    )

    assert run.timed_out
    assert time.monotonic() - begun < 30
    left = collect_exec_result(sandbox.exec_command(ref, "pgrep -x sleep"))
    assert left.exit_code == 1, left.head


def test_an_exit_code_of_124_is_not_a_timeout(
    sandbox: ContainerHarnessSandbox, new_ref: NewRef
) -> None:
    run = run_python_in_sandbox(
        sandbox,
        new_ref(),
        code="import sys\nsys.exit(124)",
        files=[],
        invocation=_invocation(""),
        timeout_ms=30_000,
        max_output_chars=100,
    )

    assert run.exit_code == 124
    assert not run.timed_out
    assert "timed out" not in run.stderr


def test_output_cap_keeps_head_and_tail(
    sandbox: ContainerHarnessSandbox, new_ref: NewRef
) -> None:
    ref = new_ref()
    progress: list[str] = []
    run = run_python_in_sandbox(
        sandbox,
        ref,
        code="print('HEAD' + 'x' * 5000 + 'TAIL')",
        files=[StagedFile(name="in.txt", content=b"same")],
        invocation=_invocation("", progress),
        timeout_ms=30_000,
        max_output_chars=100,
    )

    assert run.exit_code == 0
    assert run.stdout.startswith("HEAD")
    assert run.stdout.rstrip().endswith("TAIL")
    assert len(run.stdout) < 300
    # Live output stops at the cap.
    assert len("".join(progress)) == 100
    assert run.generated_files == []


def test_generated_file_cap(
    sandbox: ContainerHarnessSandbox,
    new_ref: NewRef,
    db_session: Session,  # noqa: ARG001 - saved chat files have Postgres rows.
    monkeypatch: pytest.MonkeyPatch,
    saved_outputs: list[str],
) -> None:
    monkeypatch.setattr(sandbox_runner, "MAX_GENERATED_FILES", 2)
    result = _run_tool(
        sandbox,
        new_ref(),
        "for i in range(4):\n    open(f'f{i}.txt', 'w').write(str(i))",
        saved=saved_outputs,
    )

    assert result.exit_code == 0
    assert len(result.generated_files) == 2
    assert result.staging_notice is not None
    assert "not returned" in result.staging_notice


def test_sandbox_failure_is_a_tool_error(
    sandbox: ContainerHarnessSandbox,
    new_ref: NewRef,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("sandbox is down")

    monkeypatch.setattr(sandbox, "write_file", fail)
    ref = new_ref()
    tool = PythonTool(tool_id=1, chat_session_id=UUID(int=0))
    tool.use_sandbox(_Turn(sandbox, ref))
    outcome = tool.run(_invocation("print(1)"), ToolContext())

    assert isinstance(outcome, ToolResult)
    assert outcome.is_error is True
    assert json.loads(outcome.content)["error"] == "sandbox is down"


def test_long_stderr_keeps_the_traceback(
    sandbox: ContainerHarnessSandbox, new_ref: NewRef
) -> None:
    run = run_python_in_sandbox(
        sandbox,
        new_ref(),
        code="import sys\nsys.stderr.write('E' * 100_000)\n1 / 0",
        files=[],
        invocation=_invocation(""),
        timeout_ms=30_000,
        max_output_chars=100,
    )

    assert run.exit_code == 1
    assert run.stderr.rstrip().endswith("ZeroDivisionError: division by zero")
    assert len(run.stderr) < 300


def test_stderr_is_capped_while_the_code_runs(
    sandbox: ContainerHarnessSandbox, new_ref: NewRef
) -> None:
    ref = new_ref()
    run = run_python_in_sandbox(
        sandbox,
        ref,
        code=(
            "import os, sys, glob\n"
            "sys.stderr.write('E' * 1_000_000)\n"
            "sys.stderr.flush()\n"
            f"paths = glob.glob('{session_tool_results(ref.session_id)}/python/*/stderr')\n"
            "print(max([os.path.getsize(p) for p in paths], default=0))"
        ),
        files=[],
        invocation=_invocation(""),
        timeout_ms=30_000,
        max_output_chars=100,
    )

    assert run.exit_code == 0, run.stderr
    # The stderr file never held the whole megabyte.
    assert int(run.stdout.strip()) <= 400


def test_staged_modules_import(
    sandbox: ContainerHarnessSandbox, new_ref: NewRef
) -> None:
    result = _run_tool(
        sandbox,
        new_ref(),
        "import helpers\nhelpers.answer()",
        [ChatFile(filename="helpers.py", content=b"def answer():\n    return 42\n")],
    )

    assert result.exit_code == 0, result.stderr
    assert result.stdout == "42\n"
    # The import writes no __pycache__ that would come back as an output.
    assert result.generated_files == []


def test_stdout_over_the_call_cap_keeps_its_end(
    sandbox: ContainerHarnessSandbox, new_ref: NewRef
) -> None:
    run = run_python_in_sandbox(
        sandbox,
        new_ref(),
        code="print('x' * (3 << 20))\nprint('THE END')",
        files=[],
        invocation=_invocation(""),
        timeout_ms=30_000,
        max_output_chars=1_000,
    )

    assert run.exit_code == 0
    assert run.stdout.rstrip().endswith("THE END")


def test_unreadable_file_skips_only_itself(
    sandbox: ContainerHarnessSandbox,
    new_ref: NewRef,
    db_session: Session,  # noqa: ARG001 - saved chat files have Postgres rows.
    saved_outputs: list[str],
) -> None:
    result = _run_tool(
        sandbox,
        new_ref(),
        "import os\n"
        "open('report.txt', 'w').write('ok')\n"
        "open('secret.txt', 'w').write('no')\n"
        "os.chmod('secret.txt', 0)",
        saved=saved_outputs,
    )

    assert result.exit_code == 0, result.stderr
    assert [f.filename for f in result.generated_files] == ["report.txt"]
    assert result.staging_notice is not None
    assert "could not be read" in result.staging_notice


def test_chat_file_copies_open_at_their_sandbox_path(
    sandbox: ContainerHarnessSandbox, new_ref: NewRef
) -> None:
    ref = new_ref()
    sandbox.write_file(ref, "attachments/search/abcd1234-notes.txt", b"from search")

    result = _run_tool(
        sandbox, ref, "print(open('attachments/search/abcd1234-notes.txt').read())"
    )

    assert result.exit_code == 0, result.stderr
    assert result.stdout == "from search\n"
    # The link is not a generated file.
    assert result.generated_files == []


def test_a_chat_file_named_attachments_keeps_the_link(
    sandbox: ContainerHarnessSandbox, new_ref: NewRef
) -> None:
    ref = new_ref()
    sandbox.write_file(ref, "attachments/a.txt", b"copy")

    result = _run_tool(
        sandbox,
        ref,
        "print(open('attachments/a.txt').read(), open('attachments_0').read())",
        [ChatFile(filename="attachments", content=b"upload")],
    )

    assert result.exit_code == 0, result.stderr
    assert result.stdout == "copy upload\n"


def test_code_classes_pickle(sandbox: ContainerHarnessSandbox, new_ref: NewRef) -> None:
    result = _run_tool(
        sandbox,
        new_ref(),
        "import pickle\n"
        "class Point:\n"
        "    def __init__(self, x):\n"
        "        self.x = x\n"
        "pickle.loads(pickle.dumps(Point(3))).x",
    )

    assert result.exit_code == 0, result.stderr
    assert result.stdout == "3\n"
