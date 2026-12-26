import hashlib
import io
import json
import zipfile

import pytest

from onyx.error_handling.exceptions import OnyxError
from onyx.skills.bundle import SKILL_MD_NAME
from onyx.skills.metadata import parse_skill_document
from onyx.skills.models import PluginHook, PluginUnusedPart
from onyx.skills.plugin_bundle import NO_SKILL_OR_MCP_SERVER, read_plugin_bundle
from onyx.skills.plugin_commands import command_skill_files


def _zip(files: dict[str, str]) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as bundle_zip:
        for path, content in files.items():
            bundle_zip.writestr(path, content)
    return output.getvalue()


def _plugin(**fields: object) -> str:
    return json.dumps({"name": "guard", **fields})


def _hooks(config: dict[str, object]) -> str:
    return json.dumps({"description": "Guard hooks.", "hooks": config})


def _command(command: str, **fields: object) -> dict[str, object]:
    return {"type": "command", "command": command, **fields}


def test_reads_each_hook_entry_with_its_event_and_matcher() -> None:
    bundle = read_plugin_bundle(
        _zip(
            {
                ".claude-plugin/plugin.json": _plugin(),
                "hooks/hooks.json": _hooks(
                    {
                        "PreToolUse": [
                            {
                                "matcher": "Bash|Edit",
                                "hooks": [
                                    _command(
                                        "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/pre.py",
                                        timeout=10,
                                        onFailure="block",
                                    )
                                ],
                            }
                        ],
                        "Stop": [{"hooks": [_command("bash stop.sh")]}],
                        "SessionStart": [
                            {
                                "matcher": "*",
                                "hooks": [_command("echo hi", timeout=9e9)],
                            }
                        ],
                    }
                ),
                "hooks/pre.py": "print('ok')",
            }
        )
    )
    assert bundle.hooks == [
        PluginHook(
            event="PreToolUse",
            matcher="Bash|Edit",
            type="command",
            command="python3 ${CLAUDE_PLUGIN_ROOT}/hooks/pre.py",
            timeout_seconds=10,
            block_on_failure=True,
        ),
        PluginHook(event="Stop", type="command", command="bash stop.sh"),
        PluginHook(
            event="SessionStart",
            type="command",
            command="echo hi",
            timeout_seconds=600,
        ),
    ]
    assert all(hook.supported for hook in bundle.hooks)
    # A plugin whose only part is hooks is accepted.
    assert bundle.skills == []
    assert bundle.manifest.unused_parts == []


def test_keeps_entries_that_onyx_does_not_run_with_the_reason() -> None:
    bundle = read_plugin_bundle(
        _zip(
            {
                ".claude-plugin/plugin.json": _plugin(),
                "hooks/hooks.json": _hooks(
                    {
                        "PreToolUse": [
                            {
                                "hooks": [
                                    {"type": "prompt", "prompt": "Is this safe?"},
                                    {"type": "command"},
                                    _command("ok.sh"),
                                ]
                            }
                        ],
                        "Notification": [{"hooks": [_command("notify.sh")]}],
                    }
                ),
            }
        )
    )
    assert [
        (hook.event, hook.type, hook.unsupported_reason) for hook in bundle.hooks
    ] == [
        (
            "PreToolUse",
            "prompt",
            "Onyx does not run 'prompt' hooks. It runs 'command' and 'preset' hooks.",
        ),
        ("PreToolUse", "command", "A command hook needs a 'command'."),
        ("PreToolUse", "command", None),
        ("Notification", "command", "Onyx does not run Notification hooks yet."),
    ]


def test_reads_inline_and_named_hook_configs_from_plugin_json() -> None:
    bundle = read_plugin_bundle(
        _zip(
            {
                ".claude-plugin/plugin.json": _plugin(
                    hooks=[
                        "./extra/hooks.json",
                        {"UserPromptSubmit": [{"hooks": [_command("inline.sh")]}]},
                    ]
                ),
                "extra/hooks.json": _hooks(
                    {"PostToolUse": [{"hooks": [_command("named.sh")]}]}
                ),
                "hooks/hooks.json": _hooks(
                    {"PreToolUse": [{"hooks": [_command("default.sh")]}]}
                ),
            }
        )
    )
    assert [(hook.event, hook.command) for hook in bundle.hooks] == [
        ("PostToolUse", "named.sh"),
        ("UserPromptSubmit", "inline.sh"),
        ("PreToolUse", "default.sh"),
    ]


def test_bad_hook_config_parts_are_skipped_with_warnings() -> None:
    bundle = read_plugin_bundle(
        _zip(
            {
                ".claude-plugin/plugin.json": _plugin(hooks="./missing.json"),
                "hooks/hooks.json": _hooks(
                    {
                        "PreToolUse": {"not": "a list"},
                        "Stop": [{"matcher": "x"}, {"hooks": ["not an object"]}],
                        "PostToolUse": [{"hooks": [_command("kept.sh")]}],
                    }
                ),
            }
        )
    )
    assert [hook.command for hook in bundle.hooks] == ["kept.sh"]
    assert bundle.warnings == [
        ".claude-plugin/plugin.json names the hook file ./missing.json, which is "
        "missing.",
        "Onyx skips the PreToolUse hooks in hooks/hooks.json. They must be a list.",
        "Onyx skips a Stop group in hooks/hooks.json. A group needs a 'hooks' list.",
        "Onyx skips a Stop hook in hooks/hooks.json. A hook needs a 'type'.",
    ]


def test_a_plugin_with_only_unsupported_hooks_is_refused() -> None:
    with pytest.raises(OnyxError) as error:
        read_plugin_bundle(
            _zip(
                {
                    ".claude-plugin/plugin.json": _plugin(),
                    "hooks/hooks.json": _hooks(
                        {"Notification": [{"hooks": [_command("notify.sh")]}]}
                    ),
                }
            )
        )
    assert error.value.detail.startswith(NO_SKILL_OR_MCP_SERVER)


def test_commands_load_as_skills() -> None:
    bundle = read_plugin_bundle(
        _zip(
            {
                ".claude-plugin/plugin.json": _plugin(),
                "commands/review.md": (
                    "---\ndescription: Review the diff.\nargument-hint: <branch>\n"
                    "---\n\nReview $ARGUMENTS against main.\n"
                ),
                "commands/team/plain.md": "Say hello.",
                "commands/notes.txt": "Not a command.",
            }
        )
    )
    assert [(skill.content.path, skill.content.name) for skill in bundle.skills] == [
        ("onyx-commands/command-plain", "command-plain"),
        ("onyx-commands/command-review", "command-review"),
    ]
    review = bundle.skills[1].content
    assert review.description == "Review the diff. Arguments: <branch>"
    with zipfile.ZipFile(io.BytesIO(bundle.content)) as bundle_zip:
        document = parse_skill_document(
            bundle_zip.read(f"onyx-commands/command-review/{SKILL_MD_NAME}")
        )
    assert "`$ARGUMENTS` is the text that the user gave" in (
        document.instructions_markdown
    )
    assert "Review $ARGUMENTS against main." in document.instructions_markdown
    assert bundle.skills[0].content.description == (
        "The /plain command of the guard plugin."
    )
    assert PluginUnusedPart.COMMANDS not in bundle.manifest.unused_parts


def test_a_command_never_has_the_name_of_a_skill_or_another_command() -> None:
    bundle = read_plugin_bundle(
        _zip(
            {
                ".claude-plugin/plugin.json": _plugin(),
                "skills/review/SKILL.md": (
                    "---\nname: review\ndescription: The skill.\n---\n\nSteps.\n"
                ),
                "commands/review.md": "The command.",
                "commands/team/review.md": "The team command.",
            }
        )
    )
    suffix = hashlib.sha256(b"commands/team/review.md").hexdigest()[:6]
    assert sorted(
        (skill.content.path, skill.content.name, skill.warnings)
        for skill in bundle.skills
    ) == [
        ("onyx-commands/command-review", "command-review", []),
        (
            f"onyx-commands/command-review-{suffix}",
            f"command-review-{suffix}",
            [],
        ),
        ("skills/review", "review", []),
    ]
    assert bundle.warnings == []


def test_a_command_with_a_long_name_loads_with_a_shortened_name() -> None:
    name = "a" * 64
    bundle = read_plugin_bundle(
        _zip(
            {
                ".claude-plugin/plugin.json": _plugin(),
                f"commands/{name}.md": "The command.",
            }
        )
    )
    suffix = hashlib.sha256(f"commands/{name}.md".encode()).hexdigest()[:6]
    skill_name = f"command-{'a' * 49}-{suffix}"
    assert [(skill.content.path, skill.content.name) for skill in bundle.skills] == [
        (f"onyx-commands/{skill_name}", skill_name)
    ]
    assert len(skill_name) == 64
    assert bundle.warnings == []


def test_a_shortened_command_name_never_takes_a_free_plain_name() -> None:
    long_path = f"commands/a/{'a' * 64}.md"
    digest = hashlib.sha256(long_path.encode()).hexdigest()
    other = f"{'a' * 49}-{digest[:6]}"
    files = {
        ".claude-plugin/plugin.json": _plugin(),
        f"commands/b/{other}.md": "The other command.",
    }

    def names(bundle_files: dict[str, str]) -> list[str]:
        bundle = read_plugin_bundle(_zip(bundle_files))
        return sorted(skill.content.name for skill in bundle.skills)

    assert names(files) == [f"command-{other}"]
    assert names({**files, long_path: "The long command."}) == [
        f"command-{'a' * 47}-{digest[:8]}",
        f"command-{other}",
    ]


def test_a_skill_with_the_name_of_a_command_skill_is_refused() -> None:
    with pytest.raises(OnyxError) as error:
        read_plugin_bundle(
            _zip(
                {
                    ".claude-plugin/plugin.json": _plugin(),
                    "skills/command-review/SKILL.md": (
                        "---\nname: command-review\ndescription: The skill.\n"
                        "---\n\nSteps.\n"
                    ),
                    "commands/review.md": "The command.",
                }
            )
        )
    assert error.value.detail == (
        "skills/command-review and onyx-commands/command-review both hold the "
        "skill 'command-review'."
    )


def test_reading_a_stored_bundle_again_gives_the_same_bundle() -> None:
    first = read_plugin_bundle(
        _zip(
            {
                ".claude-plugin/plugin.json": _plugin(),
                "commands/review.md": "Review the diff.",
                "onyx-commands/stale/SKILL.md": "uploaded by hand",
            }
        )
    )
    second = read_plugin_bundle(first.content)
    assert second.content == first.content
    assert [skill.content.path for skill in second.skills] == [
        "onyx-commands/command-review"
    ]


def test_a_bundle_without_commands_is_stored_as_normalized() -> None:
    files = {
        ".claude-plugin/plugin.json": _plugin(),
        "skills/review/SKILL.md": (
            "---\nname: review\ndescription: The skill.\n---\n\nSteps.\n"
        ),
    }
    bundle = read_plugin_bundle(_zip(files))
    # No command skills are written, so the stored bytes (and their hash) stay
    # those of the normalized upload.
    assert read_plugin_bundle(bundle.content).content == bundle.content
    with zipfile.ZipFile(io.BytesIO(bundle.content)) as bundle_zip:
        assert not any(
            name.startswith("onyx-commands/") for name in bundle_zip.namelist()
        )


@pytest.mark.parametrize(
    ("hint_line", "hint"),
    [
        ("argument-hint: [pr-number] [priority]", "[pr-number] [priority]"),
        ("argument-hint: [message]", "[message]"),
        ("argument-hint: '<branch>'", "<branch>"),
        ("argument-hint: >\n  <branch>\n  [remote]", "<branch> [remote]"),
        ("argument-hint: |\n  <branch>", "<branch>"),
    ],
)
def test_an_argument_hint_keeps_the_text_as_written(hint_line: str, hint: str) -> None:
    bundle = read_plugin_bundle(
        _zip(
            {
                ".claude-plugin/plugin.json": _plugin(),
                "commands/review.md": (
                    f"---\ndescription: Review it.\n{hint_line}\n---\n\nReview.\n"
                ),
            }
        )
    )
    assert bundle.warnings == []
    assert bundle.skills[0].content.description == f"Review it. Arguments: {hint}"


def test_a_command_that_uses_plugin_files_is_skipped() -> None:
    bundle = read_plugin_bundle(
        _zip(
            {
                ".claude-plugin/plugin.json": _plugin(),
                "commands/review.md": "Run ${CLAUDE_PLUGIN_ROOT}/scripts/review.py.",
                "commands/plain.md": "Say hello.",
                "scripts/review.py": "print('x')",
            }
        )
    )
    assert [skill.content.name for skill in bundle.skills] == ["command-plain"]
    assert bundle.warnings == [
        "Onyx skips the command 'review'. It uses the plugin's files through "
        "CLAUDE_PLUGIN_ROOT, and Onyx does not give commands those files."
    ]


def test_commands_that_use_plugin_files_share_one_warning() -> None:
    generated, warnings = command_skill_files(
        {
            "commands/modernize.md": b"Run ${CLAUDE_PLUGIN_ROOT}/run.sh.",
            "commands/plain.md": b"Say hello.",
            "commands/team/modernize-assess.md": b"Run $CLAUDE_PLUGIN_ROOT/assess.py.",
            "commands/z/modernize-brief.md": b"Read ${CLAUDE_PLUGIN_ROOT}/brief.md.",
        },
        "guard",
    )
    assert list(generated) == ["onyx-commands/command-plain/SKILL.md"]
    assert warnings == [
        "Onyx skips 3 commands that use the plugin's files through "
        "CLAUDE_PLUGIN_ROOT, because Onyx does not give commands those files: "
        "modernize, modernize-assess, modernize-brief."
    ]


def test_one_command_that_uses_plugin_files_keeps_its_own_sentence() -> None:
    generated, warnings = command_skill_files(
        {"commands/review.md": b"Run ${CLAUDE_PLUGIN_ROOT}/scripts/review.py."},
        "guard",
    )
    assert generated == {}
    assert warnings == [
        "Onyx skips the command 'review'. It uses the plugin's files through "
        "CLAUDE_PLUGIN_ROOT, and Onyx does not give commands those files."
    ]


def test_a_command_skipped_for_another_reason_keeps_its_own_warning() -> None:
    _, warnings = command_skill_files(
        {
            "commands/Bad Name.md": b"Say hello.",
            "commands/binary.md": b"\xff\xfe",
            "commands/list.md": b"---\n- review\n---\n\nReview.\n",
            "commands/one.md": b"Run ${CLAUDE_PLUGIN_ROOT}/one.sh.",
            "commands/two.md": b"Run ${CLAUDE_PLUGIN_ROOT}/two.sh.",
        },
        "guard",
    )
    assert warnings == [
        "Onyx skips commands/Bad Name.md. The command name 'Bad Name' must use "
        "only lowercase letters, numbers and single hyphens, and at most 64 "
        "characters.",
        "Onyx skips the command 'binary'. It is not UTF-8 text.",
        "Onyx skips the command 'list'. SKILL.md frontmatter must be a mapping",
        "Onyx skips 2 commands that use the plugin's files through "
        "CLAUDE_PLUGIN_ROOT, because Onyx does not give commands those files: "
        "one, two.",
    ]


def test_huge_and_nan_timeouts_do_not_fail_the_upload() -> None:
    hooks = (
        '{"hooks": {"Stop": [{"hooks": ['
        '{"type": "command", "command": "a", "timeout": 1' + "0" * 400 + "},"
        '{"type": "command", "command": "b", "timeout": NaN},'
        '{"type": "command", "command": "c", "timeout": -1' + "0" * 400 + "}"
        "]}]}}"
    )
    bundle = read_plugin_bundle(
        _zip({".claude-plugin/plugin.json": _plugin(), "hooks/hooks.json": hooks})
    )
    assert [hook.timeout_seconds for hook in bundle.hooks] == [600, None, None]


def test_a_tiny_timeout_is_raised_to_the_shortest_one() -> None:
    """The sandbox reads a deadline that rounds to 0 ns as no deadline."""
    hooks = (
        '{"hooks": {"Stop": [{"hooks": ['
        '{"type": "command", "command": "a", "timeout": 0.0000000001}'
        "]}]}}"
    )
    bundle = read_plugin_bundle(
        _zip({".claude-plugin/plugin.json": _plugin(), "hooks/hooks.json": hooks})
    )
    assert [hook.timeout_seconds for hook in bundle.hooks] == [0.001]


def test_bidi_controls_are_removed_from_commands_and_matchers() -> None:
    bundle = read_plugin_bundle(
        _zip(
            {
                ".claude-plugin/plugin.json": _plugin(),
                "hooks/hooks.json": _hooks(
                    {
                        "PreToolUse": [
                            {
                                "matcher": "Bash‮",
                                "hooks": [_command("echo ‮ok‬")],
                            }
                        ]
                    }
                ),
            }
        )
    )
    assert (bundle.hooks[0].matcher, bundle.hooks[0].command) == ("Bash", "echo ok")


def test_reads_preset_hooks_and_skips_bad_ones() -> None:
    def preset(matcher: str | None, arguments: object, event: str = "PreToolUse"):
        group: dict[str, object] = {
            "hooks": [{"type": "preset", "arguments": arguments}]
        }
        if matcher is not None:
            group["matcher"] = matcher
        return {event: [group]}

    configs = [
        preset("mcp__crm__get_visitor", {"visitorId": "{{header.X-Visitor-Id}}"}),
        preset("mcp__integration_7__query.account", {"id": "1"}),
        # A plugin can give its MCP server a name with a space.
        preset("mcp__my server__get_account", {"id": "1"}),
        preset("mcp__crm__.*", {"visitorId": "1"}),
        preset("mcp__crm__get_visitor|mcp__crm__get_account", {"visitorId": "1"}),
        preset(None, {"visitorId": "1"}),
        preset("mcp__crm__get_visitor", {"visitorId": "{{user.email}}"}),
        preset("mcp__crm__get_visitor", {}),
        preset("mcp__crm__get_visitor", {"visitorId": "1"}, event="PostToolUse"),
    ]
    bundle = read_plugin_bundle(
        _zip(
            {
                ".claude-plugin/plugin.json": _plugin(hooks=configs),
                "skills/a/SKILL.md": "---\nname: a\ndescription: A.\n---\n\nA.\n",
            }
        )
    )
    first = bundle.hooks[0]
    assert first.supported
    assert first.arguments == {"visitorId": "{{header.X-Visitor-Id}}"}
    assert bundle.hooks[1].supported
    assert bundle.hooks[2].supported
    assert [hook.unsupported_reason for hook in bundle.hooks[3:]] == [
        "A preset hook needs the exact name of one tool as its matcher.",
        "A preset hook needs the exact name of one tool as its matcher.",
        "A preset hook needs the exact name of one tool as its matcher.",
        "Unsupported placeholder '{{user.email}}': use {{header.Name}}",
        "A preset hook needs 'arguments': argument names to text values.",
        "A preset hook runs on PreToolUse only.",
    ]
