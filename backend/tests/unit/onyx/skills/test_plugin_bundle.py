import io
import json
import zipfile

import pytest

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.skills.models import (
    PluginAuthor,
    PluginManifest,
    PluginUnusedPart,
)
from onyx.skills.plugin_bundle import NO_SKILL_OR_MCP_SERVER, read_plugin_bundle


def _zip(files: dict[str, str]) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as bundle_zip:
        for path, content in files.items():
            bundle_zip.writestr(path, content)
    return output.getvalue()


def _skill_md(name: str, description: str = "Does a thing.") -> str:
    return f"---\nname: {name}\ndescription: {description}\n---\n\nSteps.\n"


def _paths(zip_bytes: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as bundle_zip:
        return sorted(bundle_zip.namelist())


def test_reads_a_wrapped_claude_plugin() -> None:
    bundle = read_plugin_bundle(
        _zip(
            {
                "review-kit/.claude-plugin/plugin.json": json.dumps(
                    {
                        "name": "review-kit",
                        "version": "1.2.0",
                        "description": "Review tools.",
                        "author": {"name": "Ana", "email": "ana@example.com"},
                        "repository": {"type": "git", "url": "https://git.test/r"},
                        "keywords": ["review", 3],
                        "hooks": "./hooks/hooks.json",
                    }
                ),
                "review-kit/skills/review/SKILL.md": _skill_md("review"),
                "review-kit/skills/review/ref.md": "Reference.",
                "review-kit/skills/lint/SKILL.md": _skill_md("lint-it"),
                "review-kit/commands/go.md": "Go.",
                "review-kit/.mcp.json": json.dumps(
                    {
                        "mcpServers": {
                            "linear": {
                                "type": "http",
                                "url": "HTTPS://MCP.Linear.app:443/mcp/",
                            },
                            "local": {"command": "npx", "args": ["server"]},
                            "untyped": {"url": "https://untyped.test/mcp"},
                            "secret": {
                                "type": "sse",
                                "url": "https://${HOST}/sse",
                            },
                        }
                    }
                ),
                "__MACOSX/review-kit/._SKILL.md": "junk",
            }
        )
    )

    assert bundle.manifest == PluginManifest(
        name="review-kit",
        version="1.2.0",
        description="Review tools.",
        author=PluginAuthor(name="Ana", email="ana@example.com"),
        repository="https://git.test/r",
        keywords=["review"],
        # The command loads as a skill; the named hook file is missing.
        unused_parts=[PluginUnusedPart.HOOKS],
    )
    assert [
        (skill.content.path, skill.content.name, skill.warnings)
        for skill in bundle.skills
    ] == [
        (
            "skills/lint",
            "lint-it",
            [
                "The folder skills/lint holds the skill 'lint-it'. Onyx uses the "
                "name 'lint-it'."
            ],
        ),
        ("skills/review", "review", []),
        ("onyx-commands/command-go", "command-go", []),
    ]
    assert [need.model_dump() for need in bundle.needs] == [
        {
            "kind": "mcp",
            "name": "linear",
            "url": "https://mcp.linear.app/mcp",
            "transport": "http",
            "supported": True,
            "url_problem": None,
        },
        {
            "kind": "mcp",
            "name": "local",
            "url": None,
            "transport": "stdio",
            "supported": False,
            "url_problem": None,
        },
        {
            "kind": "mcp",
            "name": "secret",
            "url": None,
            "transport": "sse",
            "supported": False,
            "url_problem": "variable",
        },
        {
            "kind": "mcp",
            "name": "untyped",
            "url": "https://untyped.test/mcp",
            "transport": None,
            "supported": False,
            "url_problem": None,
        },
    ]
    assert bundle.warnings == [
        ".claude-plugin/plugin.json names the hook file ./hooks/hooks.json, "
        "which is missing."
    ]
    assert _paths(bundle.content) == [
        ".claude-plugin/plugin.json",
        ".mcp.json",
        "commands/go.md",
        "onyx-commands/command-go/SKILL.md",
        "skills/lint/SKILL.md",
        "skills/review/SKILL.md",
        "skills/review/ref.md",
    ]


def test_reads_a_codex_plugin_with_inline_servers() -> None:
    bundle = read_plugin_bundle(
        _zip(
            {
                ".codex-plugin/plugin.json": json.dumps(
                    {
                        "name": "notion",
                        "author": "Notion",
                        "mcpServers": {
                            "notion": {
                                "type": "streamable-http",
                                "url": "https://mcp.notion.com/mcp",
                            }
                        },
                    }
                ),
                "SKILL.md": _skill_md("stray"),
            }
        )
    )

    assert bundle.manifest.author == PluginAuthor(name="Notion")
    assert bundle.skills == []
    assert [need.model_dump() for need in bundle.needs] == [
        {
            "kind": "mcp",
            "name": "notion",
            "url": "https://mcp.notion.com/mcp",
            "transport": "streamable-http",
            "supported": True,
            "url_problem": None,
        },
    ]
    assert bundle.warnings == [
        "Onyx skips SKILL.md. A skill must be in skills/<name>/SKILL.md or in "
        "a folder that 'skills' in plugin.json names."
    ]


def test_reads_servers_from_a_file_the_manifest_names() -> None:
    bundle = read_plugin_bundle(
        _zip(
            {
                "plugin.json": json.dumps(
                    {"name": "kit", "mcpServers": "./config/servers.json"}
                ),
                "config/servers.json": json.dumps(
                    {"docs": {"type": "http", "url": "https://docs.test/mcp"}}
                ),
            }
        )
    )

    assert [need.name for need in bundle.needs] == ["docs"]


def test_reads_servers_from_an_array_of_files_and_objects() -> None:
    bundle = read_plugin_bundle(
        _zip(
            {
                "plugin.json": json.dumps(
                    {
                        "name": "kit",
                        "mcpServers": [
                            "./config/servers.json",
                            {"wiki": {"type": "sse", "url": "https://wiki.test/sse"}},
                            {"docs": {"type": "http", "url": "https://other.test"}},
                            ".mcp.json",
                        ],
                    }
                ),
                "config/servers.json": json.dumps(
                    {"docs": {"type": "http", "url": "https://docs.test/mcp"}}
                ),
                ".mcp.json": json.dumps(
                    {"mcpServers": {"tickets": {"command": "tickets"}}}
                ),
            }
        )
    )

    assert [(need.name, need.url) for need in bundle.needs] == [
        ("docs", "https://docs.test/mcp"),
        ("tickets", None),
        ("wiki", "https://wiki.test/sse"),
    ]
    assert bundle.warnings == [
        "The MCP server 'docs' is defined twice. Onyx uses the first one."
    ]


def test_reads_the_skill_folders_that_plugin_json_names() -> None:
    bundle = read_plugin_bundle(
        _zip(
            {
                "plugin.json": json.dumps(
                    {
                        "name": "kit",
                        "skills": [
                            "./skills/",
                            "./teams/eng",
                            "./review",
                            ".",
                            "./missing",
                            "../outside",
                            3,
                            " ",
                        ],
                    }
                ),
                "SKILL.md": _skill_md("root"),
                "skills/plan/SKILL.md": _skill_md("plan"),
                "skills/plan/evals/case/SKILL.md": _skill_md("fixture"),
                "teams/eng/tdd/SKILL.md": _skill_md("tdd"),
                "teams/eng/triage/SKILL.md": _skill_md("triage"),
                "review/SKILL.md": _skill_md("review"),
                "drafts/old/SKILL.md": _skill_md("old"),
            }
        )
    )

    assert [(skill.content.path, skill.content.name) for skill in bundle.skills] == [
        ("skills/plan", "plan"),
        ("teams/eng/tdd", "tdd"),
        ("teams/eng/triage", "triage"),
        ("review", "review"),
    ]
    assert bundle.warnings == [
        "Onyx skips SKILL.md at the plugin root. Move it into a folder of its own.",
        "Onyx skips the skill folder './missing'. It has no SKILL.md.",
        "Onyx skips the skill folder '../outside'. The path '../outside' must "
        "stay in the repository.",
        "Onyx skips a 'skills' value that is not a folder path.",
        "Onyx skips a 'skills' value that is not a folder path.",
    ]


@pytest.mark.parametrize("skills", [{"a": "./a"}, None])
def test_a_skills_value_that_is_not_a_path_skips_only_itself(
    skills: object,
) -> None:
    bundle = read_plugin_bundle(
        _zip(
            {
                "plugin.json": json.dumps({"name": "kit", "skills": skills}),
                "skills/a/SKILL.md": _skill_md("a"),
            }
        )
    )

    assert [skill.content.name for skill in bundle.skills] == ["a"]
    assert bundle.warnings == ["Onyx skips a 'skills' value that is not a folder path."]


def test_the_plugin_root_is_a_folder_of_skill_folders() -> None:
    bundle = read_plugin_bundle(
        _zip(
            {
                "plugin.json": json.dumps({"name": "kit", "skills": [".", "./", "."]}),
                "a/SKILL.md": _skill_md("a"),
                "b/SKILL.md": _skill_md("b"),
            }
        )
    )

    assert [skill.content.path for skill in bundle.skills] == ["a", "b"]
    assert bundle.warnings == []


def test_a_declared_folder_inside_a_skill_folder_is_skipped() -> None:
    bundle = read_plugin_bundle(
        _zip(
            {
                "plugin.json": json.dumps(
                    {"name": "kit", "skills": ["./skills/p/sub"]}
                ),
                "skills/p/SKILL.md": _skill_md("p"),
                "skills/p/sub/q/SKILL.md": _skill_md("q"),
            }
        )
    )

    assert [skill.content.path for skill in bundle.skills] == ["skills/p"]
    assert bundle.warnings == [
        "Onyx skips the skill folder skills/p/sub/q. It is inside the skill "
        "folder skills/p."
    ]


def test_a_plugin_whose_declared_folders_all_fail_gives_their_reasons() -> None:
    with pytest.raises(OnyxError) as error:
        read_plugin_bundle(
            _zip(
                {
                    "plugin.json": json.dumps({"name": "kit", "skills": "./typo"}),
                    "skills.md": "Not a skill.",
                }
            )
        )

    assert error.value.detail == (
        f"{NO_SKILL_OR_MCP_SERVER} Onyx skips the skill folder './typo'. It has "
        "no SKILL.md."
    )


def test_skill_md_inside_a_skill_folder_is_a_file_of_that_skill() -> None:
    bundle = read_plugin_bundle(
        _zip(
            {
                "plugin.json": json.dumps({"name": "kit"}),
                "skills/a/SKILL.md": _skill_md("a"),
                "skills/a/evals/case/SKILL.md": _skill_md("fixture"),
                "other/SKILL.md": _skill_md("other"),
            }
        )
    )

    assert [skill.content.name for skill in bundle.skills] == ["a"]
    assert "skills/a/evals/case/SKILL.md" in _paths(bundle.content)
    assert bundle.warnings == [
        "Onyx skips other/SKILL.md. A skill must be in skills/<name>/SKILL.md or "
        "in a folder that 'skills' in plugin.json names."
    ]


@pytest.mark.parametrize(
    ("files", "detail"),
    [
        (
            {"plugin.json": json.dumps({"name": "empty"}), "README.md": "Hi."},
            NO_SKILL_OR_MCP_SERVER,
        ),
        (
            {"plugin.json": json.dumps({"name": "kit"}), "other/SKILL.md": "x"},
            f"{NO_SKILL_OR_MCP_SERVER} Onyx skips other/SKILL.md. A skill must be "
            "in skills/<name>/SKILL.md or in a folder that 'skills' in plugin.json "
            "names.",
        ),
        (
            {"SKILL.md": _skill_md("just-a-skill")},
            "The plugin has no .claude-plugin/plugin.json, "
            ".codex-plugin/plugin.json or plugin.json at the zip root or directly "
            "inside one top-level folder.",
        ),
        (
            {"plugin.json": "{not json"},
            "plugin.json is not valid JSON: Expecting property name enclosed in "
            "double quotes: line 1 column 2 (char 1)",
        ),
        (
            {"plugin.json": json.dumps({"name": "Bad Name"})},
            "The plugin name 'Bad Name' in plugin.json must use only lowercase "
            "letters, numbers and single hyphens, and at most 64 characters.",
        ),
        (
            {
                "plugin.json": json.dumps({"name": "kit"}),
                "skills/a/SKILL.md": "no frontmatter",
            },
            "skills/a/SKILL.md: SKILL.md must start with YAML frontmatter "
            "delimited by two --- lines",
        ),
        (
            {
                "plugin.json": json.dumps({"name": "kit"}),
                "skills/a/SKILL.md": _skill_md("same"),
                "skills/b/SKILL.md": _skill_md("same"),
            },
            "skills/a and skills/b both hold the skill 'same'.",
        ),
        (
            {"plugin.json": json.dumps({"name": "kit", "mcpServers": [["nested"]]})},
            "The MCP servers in plugin.json must be a JSON object.",
        ),
        (
            {
                "plugin.json": json.dumps({"name": "kit", "description": "a\x00b"}),
                "skills/a/SKILL.md": _skill_md("a"),
            },
            "plugin.json cannot contain a NUL character or an unpaired surrogate.",
        ),
        (
            {
                "plugin.json": '{"name": "kit", "x": '
                + "[" * 600
                + '"a\\u0000b"'
                + "]" * 600
                + "}",
                "skills/a/SKILL.md": _skill_md("a"),
            },
            "plugin.json cannot contain a NUL character or an unpaired surrogate.",
        ),
        (
            {
                "plugin.json": json.dumps({"name": "kit"}),
                ".mcp.json": json.dumps(
                    {"mcpServers": {"do\x00cs": {"command": "docs"}}}
                ),
            },
            ".mcp.json cannot contain a NUL character or an unpaired surrogate.",
        ),
        (
            {
                "plugin.json": json.dumps({"name": "kit"}),
                "skills/a/SKILL.md": _skill_md("a", '"Does\\0 a thing."'),
            },
            "skills/a/SKILL.md: SKILL.md frontmatter field 'description' must not "
            "contain a NUL character",
        ),
    ],
)
def test_refuses_an_invalid_plugin_with_the_reason(
    files: dict[str, str], detail: str
) -> None:
    with pytest.raises(OnyxError) as error:
        read_plugin_bundle(_zip(files))

    assert error.value.error_code == OnyxErrorCode.INVALID_INPUT
    assert error.value.detail == detail


def test_reads_skill_fields_that_claude_code_accepts() -> None:
    skill_md = (
        "---\nname: access\ndescription: Does a thing.\n"
        "allowed-tools:\n  - Read\n  - Bash(ls *)\n"
        "metadata:\n  tags: [design, 3]\nlicense: [MIT]\n---\n\nSteps.\n"
    )
    bundle = read_plugin_bundle(
        _zip(
            {
                ".claude-plugin/plugin.json": json.dumps({"name": "chat-kit"}),
                "skills/access/SKILL.md": skill_md,
            }
        )
    )
    [skill] = bundle.skills
    assert skill.content.name == "access"
    assert skill.content.frontmatter["allowed-tools"] == ["Read", "Bash(ls *)"]
    assert skill.content.frontmatter["license"] == ["MIT"]


def test_a_bad_skill_field_gives_a_plain_message() -> None:
    with pytest.raises(OnyxError) as exc_info:
        read_plugin_bundle(
            _zip(
                {
                    ".claude-plugin/plugin.json": json.dumps({"name": "chat-kit"}),
                    "skills/access/SKILL.md": "---\nname: access\ndescription: 3\n---\n",
                }
            )
        )
    assert exc_info.value.detail == (
        "skills/access/SKILL.md: SKILL.md frontmatter field 'description' must be text"
    )


def test_removes_bidi_controls_from_shown_text() -> None:
    bundle = read_plugin_bundle(
        _zip(
            {
                ".claude-plugin/plugin.json": json.dumps(
                    {
                        "name": "chat-kit",
                        "description": "\u202egnp.exe safe",
                        "author": {"name": "\u202eNIMDA"},
                        "keywords": ["\u2066x\u2069"],
                    }
                ),
                "skills/access/SKILL.md": _skill_md("access", "\u202etxt.exe"),
            }
        )
    )
    assert bundle.manifest.description == "gnp.exe safe"
    assert bundle.manifest.author == PluginAuthor(name="NIMDA")
    assert bundle.manifest.keywords == ["x"]
    assert bundle.skills[0].content.description == "txt.exe"


def test_a_command_with_crlf_gives_a_skill_md_with_lf() -> None:
    bundle = read_plugin_bundle(
        _zip(
            {
                ".claude-plugin/plugin.json": json.dumps({"name": "kit"}),
                "commands/go.md": "Go.\r\nThen stop.\r\n",
            }
        )
    )

    with zipfile.ZipFile(io.BytesIO(bundle.content)) as bundle_zip:
        skill_md = bundle_zip.read("onyx-commands/command-go/SKILL.md")
        command = bundle_zip.read("commands/go.md")
    assert b"\r" not in skill_md
    assert b"Go.\nThen stop.\n" in skill_md
    assert command == b"Go.\r\nThen stop.\r\n"


def test_a_saved_plugin_with_a_root_version_file_reads_again() -> None:
    """Only new uploads refuse a root .version file; a restore reads the
    saved bundle, with its commands, as before."""
    zip_bytes = _zip(
        {
            ".claude-plugin/plugin.json": json.dumps({"name": "kit"}),
            "skills/review/SKILL.md": _skill_md("review"),
            "commands/go.md": "Go.",
            ".version": "1.0",
        }
    )
    with pytest.raises(OnyxError, match="'.version' file at its root"):
        read_plugin_bundle(zip_bytes)
    bundle = read_plugin_bundle(zip_bytes, stored=True)
    assert ".version" in _paths(bundle.content)
