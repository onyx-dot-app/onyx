import json
from collections.abc import Mapping
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest

from onyx.db.enums import PluginHooksPolicy, PluginInstallationPolicy
from onyx.server.features.sandbox.harness_base import HarnessSandbox
from onyx.server.features.sandbox.models import HarnessSandboxRef, HookCommandResult
from onyx.server.settings.models import Settings
from onyx.skills import hook_runtime
from onyx.skills.hook_runtime import hook_matches, run_plugin_hooks
from onyx.skills.models import ActivePluginHook, HookRun, PluginHook

_REF = HarnessSandboxRef(tenant_id="public", sandbox_id=uuid4(), session_id=uuid4())


def _active(
    event: str = "PreToolUse",
    matcher: str | None = None,
    command: str = "check.sh",
    *,
    plugin_id: UUID | None = None,
    plugin_name: str = "guard",
    block_on_failure: bool = False,
) -> ActivePluginHook:
    return ActivePluginHook(
        plugin_id=plugin_id or uuid4(),
        plugin_name=plugin_name,
        version_id=uuid4(),
        bundle_file_id="bundle",
        hook=PluginHook(
            event=event,
            matcher=matcher,
            type="command",
            command=command,
            block_on_failure=block_on_failure,
        ),
    )


@pytest.mark.parametrize(
    "matcher, value, expected",
    [
        (None, "Bash", True),
        ("", "Bash", True),
        ("*", "Bash", True),
        ("*", "startup", True),
        ("Bash", None, True),
        ("Bash", "Bash", True),
        ("Bash", "BashOutput", False),
        ("Bash", "bash", False),
        ("Edit|Write|MultiEdit|NotebookEdit", "Write", True),
        ("Edit|Write", "NotebookEdit", False),
        ("Edit, Write", "Write", True),
        ("mcp__linear__.*", "mcp__linear__create_issue", True),
        ("Edit.*", "NotebookEdit", True),
        ("^Edit$", "NotebookEdit", False),
        ("^claude-security:review$", "claude-security:review", True),
        ("[unclosed", "[unclosed", True),
        ("[unclosed", "Bash", False),
    ],
)
def test_matcher_follows_claude_code(
    matcher: str | None, value: str | None, expected: bool
) -> None:
    hook = PluginHook(event="PreToolUse", matcher=matcher, type="command", command="x")
    assert hook_matches(hook, value) is expected


@pytest.mark.parametrize(
    "exit_code, error, block_on_failure, blocks",
    [
        (0, None, False, False),
        (2, None, False, True),
        (1, None, False, False),
        (1, None, True, True),
        (None, "The hook ran past its timeout.", False, False),
        (None, "The hook ran past its timeout.", True, True),
    ],
)
def test_exit_code_two_blocks_and_errors_block_only_on_request(
    exit_code: int | None, error: str | None, block_on_failure: bool, blocks: bool
) -> None:
    run = HookRun(
        hook=_active(block_on_failure=block_on_failure),
        exit_code=exit_code,
        stderr="Not here.",
        error=error,
    )
    assert run.blocks is blocks


def test_stdout_is_json_output_or_context() -> None:
    hook = _active()
    as_json = HookRun(hook=hook, exit_code=0, stdout='{"decision": "block"}')
    assert as_json.output == {"decision": "block"}
    assert as_json.context is None
    as_text = HookRun(hook=hook, exit_code=0, stdout="Remember the style guide.\n")
    assert as_text.output is None
    assert as_text.context == "Remember the style guide."
    failed = HookRun(hook=hook, exit_code=1, stdout='{"decision": "block"}')
    assert failed.output is None and failed.context is None


class _FakeSandbox:
    def __init__(self, results: Mapping[str, HookCommandResult]) -> None:
        self.results = results
        self.installs: list[tuple[str, str]] = []
        self.calls: list[dict[str, Any]] = []

    def install_skill(
        self, ref: HarnessSandboxRef, name: str, version: str, files: Any
    ) -> bool:
        assert ref == _REF and files is not None
        self.installs.append((name, version))
        return True

    def run_hook_command(
        self, ref: HarnessSandboxRef, command: str, **kwargs: Any
    ) -> HookCommandResult:
        assert ref == _REF
        self.calls.append({"command": command, **kwargs})
        return self.results[command]


def _result(exit_code: int, stdout: str = "", stderr: str = "") -> HookCommandResult:
    return HookCommandResult(
        completion="exited",
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        truncated=False,
    )


def test_runs_each_matching_hook_with_the_event_on_stdin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hook_runtime, "load_stored_custom_skill_bundle", MagicMock())
    monkeypatch.setattr(hook_runtime, "open_bundle_zip", MagicMock())
    plugin_id = uuid4()
    hooks = [
        _active(matcher="Bash", command="a.sh", plugin_id=plugin_id),
        _active(matcher="Edit", command="skipped.sh"),
        _active(command="b.sh", plugin_id=plugin_id),
        _active(event="Stop", command="stop.sh"),
    ]
    sandbox = _FakeSandbox(
        {"a.sh": _result(0, stdout="ok"), "b.sh": _result(2, stderr="No.")}
    )
    runs = run_plugin_hooks(
        cast(HarnessSandbox, sandbox),
        _REF,
        hooks,
        "PreToolUse",
        {"tool_name": "Bash", "tool_input": {"command": "ls"}},
        match="Bash",
    )

    assert [(run.hook.hook.command, run.exit_code) for run in runs] == [
        ("a.sh", 0),
        ("b.sh", 2),
    ]
    assert runs[1].blocks and runs[1].block_reason == "No."
    # One install per plugin, keyed by the version.
    folder = f"plugin.{plugin_id.hex}.{hooks[0].version_id.hex}"
    assert sandbox.installs == [(folder, str(hooks[0].version_id))]
    stdin = json.loads(sandbox.calls[0]["stdin"])
    assert stdin == {
        "session_id": str(_REF.session_id),
        "cwd": f"/home/onyx/workspaces/{_REF.session_id}",
        "hook_event_name": "PreToolUse",
        "permission_mode": "default",
        "tool_name": "Bash",
        "tool_input": {"command": "ls"},
    }
    assert sandbox.calls[0]["env"] == {
        "CLAUDE_PLUGIN_ROOT": f"/var/lib/onyx/skills/{folder}",
        "CLAUDE_PROJECT_DIR": f"/home/onyx/workspaces/{_REF.session_id}",
    }
    assert sandbox.calls[0]["timeout_seconds"] == 60


def test_a_hook_that_cannot_run_is_an_error_not_a_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hook_runtime, "load_stored_custom_skill_bundle", MagicMock())
    monkeypatch.setattr(hook_runtime, "open_bundle_zip", MagicMock())
    sandbox = MagicMock()
    sandbox.run_hook_command.side_effect = RuntimeError("sandbox is gone")
    (run,) = run_plugin_hooks(sandbox, _REF, [_active()], "PreToolUse", {})
    assert run.exit_code is None
    assert run.error == "The hook could not run: sandbox is gone"
    assert not run.blocks


def test_a_plugin_that_cannot_install_runs_no_hook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        hook_runtime,
        "load_stored_custom_skill_bundle",
        MagicMock(side_effect=RuntimeError("file store is down")),
    )
    sandbox = MagicMock()
    (run,) = run_plugin_hooks(
        sandbox, _REF, [_active(block_on_failure=True)], "PreToolUse", {}
    )
    sandbox.run_hook_command.assert_not_called()
    assert run.error == "Onyx could not put the plugin's files in the sandbox."
    assert run.blocks


def test_cut_json_output_is_an_error_not_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hook_runtime, "load_stored_custom_skill_bundle", MagicMock())
    monkeypatch.setattr(hook_runtime, "open_bundle_zip", MagicMock())
    cut = HookCommandResult(
        completion="exited",
        exit_code=0,
        stdout='{"additionalContext": "abc',
        stderr="",
        truncated=True,
    )
    sandbox = _FakeSandbox({"check.sh": cut})
    (run,) = run_plugin_hooks(
        cast(HarnessSandbox, sandbox), _REF, [_active()], "PreToolUse", {}
    )
    assert run.error == "The hook's output was longer than 64 KiB."
    assert run.output is None and run.context is None


def test_json_output_counts_when_only_stderr_was_cut(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hook_runtime, "load_stored_custom_skill_bundle", MagicMock())
    monkeypatch.setattr(hook_runtime, "open_bundle_zip", MagicMock())
    decision = '{"decision": "block", "reason": "No."}'
    long_logs = HookCommandResult(
        completion="exited",
        exit_code=0,
        stdout=decision,
        stderr="log line\n" * 10_000,
        truncated=True,
    )
    sandbox = _FakeSandbox({"check.sh": long_logs})
    (run,) = run_plugin_hooks(
        cast(HarnessSandbox, sandbox), _REF, [_active()], "PreToolUse", {}
    )
    assert run.error is None
    assert run.output == json.loads(decision)


def test_deeply_nested_json_is_an_error_not_a_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hook_runtime, "load_stored_custom_skill_bundle", MagicMock())
    monkeypatch.setattr(hook_runtime, "open_bundle_zip", MagicMock())
    deep = '{"a":' * 20_000 + "1" + "}" * 20_000
    sandbox = _FakeSandbox({"check.sh": _result(0, stdout=deep)})
    (run,) = run_plugin_hooks(
        cast(HarnessSandbox, sandbox), _REF, [_active()], "PreToolUse", {}
    )
    assert run.error == "The hook's JSON output is nested too deeply."
    assert run.output is None and run.context is None
    # Reading a run built elsewhere does not raise either.
    assert run.model_copy(update={"error": None}).output is None


def _state(*, published: bool, policy: PluginInstallationPolicy) -> Any:
    return MagicMock(
        enabled=True,
        can_run=True,
        bundle_file_id="bundle",
        published=published,
        installation_policy=policy,
        plugin_name=f"{policy.value}-{published}",
        plugin_id=uuid4(),
        version_id=uuid4(),
    )


@pytest.mark.parametrize(
    "policy, expected",
    [
        ("ALL", ["AVAILABLE-False", "DEFAULT-True", "REQUIRED-True"]),
        ("ORG_INSTALLED", ["DEFAULT-True", "REQUIRED-True"]),
        ("OFF", []),
    ],
)
def test_the_admin_setting_picks_the_plugins_whose_hooks_run(
    monkeypatch: pytest.MonkeyPatch, policy: str, expected: list[str]
) -> None:
    states = [
        _state(published=False, policy=PluginInstallationPolicy.AVAILABLE),
        _state(published=True, policy=PluginInstallationPolicy.DEFAULT),
        _state(published=True, policy=PluginInstallationPolicy.REQUIRED),
    ]
    monkeypatch.setattr(
        hook_runtime,
        "load_settings",
        lambda raise_on_error=False: Settings(  # noqa: ARG005
            plugin_hooks=PluginHooksPolicy(policy)
        ),
    )
    monkeypatch.setattr(
        hook_runtime,
        "load_user_plugin_states",
        lambda *args, **kwargs: states,  # noqa: ARG005
    )
    monkeypatch.setattr(
        hook_runtime,
        "get_versions_hooks",
        lambda ids, db_session: {  # noqa: ARG005
            version: [
                PluginHook(event="Stop", type="command", command="x"),
            ]
            for version in ids
        },
    )
    # The published plugins run their published version.
    monkeypatch.setattr(
        hook_runtime,
        "get_published_version_ids",
        lambda ids, db_session: {  # noqa: ARG005
            state.plugin_id: state.version_id for state in states if state.published
        },
    )
    hooks = hook_runtime.active_plugin_hooks(uuid4(), MagicMock())
    assert sorted(hook.plugin_name for hook in hooks) == expected


def test_only_organization_plugins_skips_a_version_that_waits_for_review(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _state(published=True, policy=PluginInstallationPolicy.REQUIRED)
    monkeypatch.setattr(
        hook_runtime,
        "load_settings",
        lambda raise_on_error=False: Settings(  # noqa: ARG005
            plugin_hooks=PluginHooksPolicy.ORG_INSTALLED
        ),
    )
    monkeypatch.setattr(
        hook_runtime,
        "load_user_plugin_states",
        lambda *args, **kwargs: [state],  # noqa: ARG005
    )
    # The author runs a newer upload than the published version.
    monkeypatch.setattr(
        hook_runtime,
        "get_published_version_ids",
        lambda ids, db_session: {state.plugin_id: uuid4()},  # noqa: ARG005
    )
    monkeypatch.setattr(
        hook_runtime,
        "get_versions_hooks",
        lambda ids, db_session: {  # noqa: ARG005
            version: [PluginHook(event="Stop", type="command", command="x")]
            for version in ids
        },
    )
    assert hook_runtime.active_plugin_hooks(uuid4(), MagicMock()) == []


def test_a_setting_that_cannot_be_read_runs_no_hook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unreadable(raise_on_error: bool = False) -> Settings:
        raise RuntimeError(f"kv down ({raise_on_error})")

    monkeypatch.setattr(hook_runtime, "load_settings", unreadable)
    assert hook_runtime.active_plugin_hooks(uuid4(), MagicMock()) == []
