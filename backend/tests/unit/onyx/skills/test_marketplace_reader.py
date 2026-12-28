import gc
import json
import weakref
from collections.abc import Sequence
from time import monotonic
from uuid import uuid4

import pytest
from pydantic import JsonValue

from onyx.skills.bundle import DEFAULT_PER_FILE_MAX_BYTES, open_bundle_zip
from onyx.skills.ingest_from_github import RepositoryArchive
from onyx.skills.marketplace.models import (
    BlockedPlugin,
    CompleteMarketplace,
    CurrentSyncedPlugin,
    FailedMarketplace,
    GitHubRepoSource,
    LocalPlugin,
    MarketplaceReasonCode,
    ReadBudget,
    ReadyEntry,
    ReadyPlugin,
    RemotePlugin,
    UnsupportedPlugin,
)
from onyx.skills.marketplace.reader import (
    LOCAL_COMPARE_BATCH,
    build_entries,
    build_entry_bundle,
    read_marketplace,
)
from onyx.skills.models import PluginUnusedPart
from onyx.skills.plugin_bundle import NO_SKILL_OR_MCP_SERVER
from tests.unit.onyx.skills.marketplace_fixtures import (
    CLAUDE,
    CODEX,
    catalog,
    plugin_json,
    skill_md,
)

Built = ReadyPlugin | BlockedPlugin | UnsupportedPlugin | RemotePlugin


def _complete(
    files: dict[str, bytes],
    folder: str | None = None,
    links: dict[str, str] | None = None,
) -> list[Built]:
    """The entries with each local one built, as ``build_entries`` builds
    them."""
    repository = RepositoryArchive(files=files, links=links or {})
    result = read_marketplace(repository, folder)
    assert isinstance(result, CompleteMarketplace), result
    return [
        build_entry_bundle(
            repository,
            entry.root,
            entry.entry,
            entry.entry_key,
            listed_skills_only=entry.listed_skills_only,
        )
        if isinstance(entry, LocalPlugin)
        else entry
        for entry in result.entries
    ]


def _ready(entries: list[Built], key: str) -> ReadyPlugin:
    entry = next(entry for entry in entries if entry.entry_key == key)
    assert isinstance(entry, ReadyPlugin), entry
    return entry


def _bundle_paths(entry: ReadyPlugin) -> list[str]:
    with open_bundle_zip(entry.bundle.content) as bundle_zip:
        return sorted(bundle_zip.namelist())


def _bundle_manifest(entry: ReadyPlugin) -> dict[str, object]:
    with open_bundle_zip(entry.bundle.content) as bundle_zip:
        return json.loads(bundle_zip.read(".claude-plugin/plugin.json"))


def test_local_entry_merges_plugin_json_over_entry_fields() -> None:
    files = {
        CLAUDE: catalog(
            {
                "name": "formatter",
                "source": "./plugins/formatter",
                "description": "From the entry",
                "version": "1.0.0",
            }
        ),
        "plugins/formatter/.claude-plugin/plugin.json": plugin_json(
            "formatter", description="From plugin.json"
        ),
        "plugins/formatter/skills/format/SKILL.md": skill_md("format"),
    }
    read = read_marketplace(RepositoryArchive(files=files), None)
    assert isinstance(read, CompleteMarketplace)
    assert read.name == "test"
    entry = _ready(_complete(files), "formatter")
    assert entry.path == "plugins/formatter"
    assert entry.bundle.manifest.description == "From plugin.json"
    assert entry.bundle.manifest.version == "1.0.0"
    assert [skill.content.name for skill in entry.bundle.skills] == ["format"]
    assert _bundle_paths(entry) == [
        ".claude-plugin/plugin.json",
        "skills/format/SKILL.md",
    ]
    assert [item.path for item in entry.file_manifest] == _bundle_paths(entry)


def test_entry_without_plugin_json_writes_one_from_the_entry() -> None:
    files = {
        CLAUDE: catalog(
            {
                "name": "notes",
                "source": "./notes",
                "description": "Take notes",
                "strict": False,
            }
        ),
        "notes/skills/write/SKILL.md": skill_md("write"),
    }
    entry = _ready(_complete(files), "notes")
    assert _bundle_manifest(entry) == {"name": "notes", "description": "Take notes"}


def test_skills_list_entry_takes_only_the_listed_folders() -> None:
    files = {
        CLAUDE: catalog(
            {
                "name": "document-skills",
                "source": "./",
                "strict": False,
                "skills": ["./skills/xlsx", "./skills/docx"],
            },
            {
                "name": "example-skills",
                "source": "./",
                "strict": False,
                "skills": ["./examples"],
            },
        ),
        "skills/xlsx/SKILL.md": skill_md("xlsx"),
        "skills/xlsx/scripts/run.py": b"print(1)\n",
        "skills/docx/SKILL.md": skill_md("docx"),
        "skills/pdf/SKILL.md": skill_md("pdf"),
        "examples/art/SKILL.md": skill_md("art"),
        "examples/brand/SKILL.md": skill_md("brand"),
        "README.md": b"# Skills\n",
    }
    result = _complete(files)
    documents = _ready(result, "document-skills")
    assert documents.path == ""
    assert _bundle_paths(documents) == [
        ".claude-plugin/plugin.json",
        "skills/docx/SKILL.md",
        "skills/xlsx/SKILL.md",
        "skills/xlsx/scripts/run.py",
    ]
    assert _bundle_manifest(documents)["skills"] == ["./skills/xlsx", "./skills/docx"]
    examples = _ready(result, "example-skills")
    assert sorted(skill.content.name for skill in examples.bundle.skills) == [
        "art",
        "brand",
    ]


def test_skills_list_entry_adds_to_the_folders_that_plugin_json_names() -> None:
    files = {
        CLAUDE: catalog(
            {"name": "kit", "source": "./", "skills": ["./extra", "./missing"]}
        ),
        ".claude-plugin/plugin.json": plugin_json("kit", skills="./base"),
        "base/SKILL.md": skill_md("base"),
        "extra/SKILL.md": skill_md("extra"),
        "extra/evals/case/SKILL.md": skill_md("fixture"),
        "other/SKILL.md": skill_md("other"),
    }
    entry = _ready(_complete(files), "kit")
    assert _bundle_paths(entry) == [
        ".claude-plugin/plugin.json",
        "base/SKILL.md",
        "extra/SKILL.md",
        "extra/evals/case/SKILL.md",
    ]
    assert _bundle_manifest(entry)["skills"] == ["./base", "./extra"]
    assert [skill.content.name for skill in entry.bundle.skills] == ["base", "extra"]
    assert entry.bundle.warnings == [
        "Onyx skips the skill folder './missing'. It has no SKILL.md."
    ]


def test_skills_list_entry_keeps_folder_paths_and_skips_nested_folders() -> None:
    files = {
        CLAUDE: catalog(
            {
                "name": "kit",
                "source": "./kit",
                "skills": [
                    "./team-a/review",
                    "./team-b/review",
                    "./team-a/review/evals/case",
                ],
            }
        ),
        "kit/team-a/review/SKILL.md": skill_md("review-a"),
        "kit/team-a/review/evals/case/SKILL.md": skill_md("fixture"),
        "kit/team-b/review/SKILL.md": skill_md("review-b"),
    }
    entry = _ready(_complete(files), "kit")
    assert [
        (skill.content.path, skill.content.name) for skill in entry.bundle.skills
    ] == [("team-a/review", "review-a"), ("team-b/review", "review-b")]
    assert entry.bundle.warnings == [
        "Onyx skips the skill folder team-a/review/evals/case. It is inside the "
        "skill folder team-a/review."
    ]


def test_skills_list_entry_in_its_own_folder_adds_to_skills_dir() -> None:
    files = {
        CLAUDE: catalog({"name": "kit", "source": "./kit", "skills": ["./extra"]}),
        "kit/skills/base/SKILL.md": skill_md("base"),
        "kit/extra/SKILL.md": skill_md("extra"),
        "kit/README.md": b"# Kit\n",
    }
    entry = _ready(_complete(files), "kit")
    assert [skill.content.path for skill in entry.bundle.skills] == [
        "skills/base",
        "extra",
    ]
    assert "README.md" in _bundle_paths(entry)


def test_skills_list_entry_with_no_folder_found_is_blocked_with_the_reason() -> None:
    files = {
        CLAUDE: catalog({"name": "kit", "source": "./kit", "skills": ["./typo"]}),
        "kit/agents/go.md": b"Go.",
    }
    entry = next(entry for entry in _complete(files))
    assert entry == BlockedPlugin(
        entry_key="kit",
        path="kit",
        reason=f"{NO_SKILL_OR_MCP_SERVER} Onyx skips the skill folder './typo'. "
        "It has no SKILL.md.",
    )


def test_root_entry_with_null_skills_loads_no_skill_folder() -> None:
    files = {
        CLAUDE: catalog({"name": "kit", "source": "./", "skills": None}),
        "skills/xlsx/SKILL.md": skill_md("xlsx"),
    }
    (entry,) = _complete(files)
    assert entry == BlockedPlugin(
        entry_key="kit",
        path="",
        reason=f"{NO_SKILL_OR_MCP_SERVER} Onyx skips a 'skills' value that is "
        "not a folder path.",
    )


def test_skills_list_entry_keeps_the_mcp_file_that_the_entry_names() -> None:
    files = {
        CLAUDE: catalog(
            {
                "name": "tools",
                "source": "./",
                "strict": False,
                "skills": ["./skills/xlsx"],
                "mcpServers": "./config/mcp.json",
            }
        ),
        "skills/xlsx/SKILL.md": skill_md("xlsx"),
        "config/mcp.json": json.dumps(
            {"mcpServers": {"main": {"type": "http", "url": "https://mcp.test/mcp"}}}
        ).encode(),
    }
    entry = _ready(_complete(files), "tools")
    assert "config/mcp.json" in _bundle_paths(entry)
    assert [need.name for need in entry.bundle.needs] == ["main"]


def test_mcp_entry_imports_with_a_need() -> None:
    files = {
        CLAUDE: catalog(
            {
                "name": "linear",
                "source": "./linear",
                "mcpServers": {
                    "linear": {"type": "http", "url": "https://mcp.linear.app/mcp"}
                },
            }
        ),
        "linear/README.md": b"Linear\n",
    }
    entry = _ready(_complete(files), "linear")
    assert entry.bundle.skills == []
    assert [(need.name, need.supported) for need in entry.bundle.needs] == [
        ("linear", True)
    ]


def test_remote_sources() -> None:
    files = {
        CLAUDE: catalog(
            {"name": "remote", "source": {"source": "github", "repo": "acme/remote"}},
            {
                "name": "subdir",
                "source": {
                    "source": "git-subdir",
                    "url": "https://github.com/acme/mono.git",
                    "path": "./plugins/subdir",
                    "ref": "main",
                },
            },
            {
                "name": "gitlab",
                "source": {
                    "source": "git-subdir",
                    "url": "https://gitlab.com/acme/mono.git",
                    "path": "plugins/x",
                },
            },
            {"name": "npm", "source": {"source": "npm", "package": "@acme/x"}},
            {"name": "url", "source": {"source": "url", "url": "https://x.test/y.git"}},
            {
                "name": "github-url",
                "source": {
                    "source": "url",
                    "url": "https://github.com/acme/url-plugin.git",
                    "sha": "a" * 40,
                },
            },
        )
    }
    entries = {entry.entry_key: entry for entry in _complete(files)}
    remote = entries["remote"]
    assert isinstance(remote, RemotePlugin)
    assert remote.source == GitHubRepoSource(owner="acme", repo="remote")
    subdir = entries["subdir"]
    assert isinstance(subdir, RemotePlugin)
    assert subdir.source == GitHubRepoSource(
        owner="acme", repo="mono", ref="main", path="plugins/subdir"
    )
    github_url = entries["github-url"]
    assert isinstance(github_url, RemotePlugin)
    assert github_url.source == GitHubRepoSource(
        owner="acme", repo="url-plugin", sha="a" * 40
    )
    assert entries["gitlab"] == UnsupportedPlugin(
        entry_key="gitlab",
        reason="Onyx gets plugins only from github.com, not from gitlab.com.",
    )
    assert entries["url"] == UnsupportedPlugin(
        entry_key="url",
        reason="Onyx gets plugins only from github.com, not from x.test.",
    )
    assert entries["npm"] == UnsupportedPlugin(
        entry_key="npm", reason="Onyx cannot install a plugin from a 'npm' source."
    )


def test_links_block_only_the_plugin_that_keeps_them() -> None:
    files = {
        CLAUDE: catalog(
            {"name": "alpha", "source": "./plugins/alpha"},
            {"name": "beta", "source": "./plugins/beta"},
            {"name": "gamma", "source": "./plugins/gamma"},
        ),
        "plugins/alpha/skills/alpha/SKILL.md": skill_md("alpha"),
        "plugins/beta/skills/beta/SKILL.md": skill_md("beta"),
        "shared/CLAUDE.md": b"Shared rules.",
        "shared/skills/helper/SKILL.md": skill_md("helper"),
    }
    links = {
        "plugins/alpha/CLAUDE.md": "../../shared/CLAUDE.md",
        "plugins/alpha/skills/helper": "../../../shared/skills/helper",
        "plugins/beta/escape.md": "../../../outside.md",
        "plugins/gamma": "../shared",
        "docs/broken.md": "/etc/passwd",
    }
    entries = {entry.entry_key: entry for entry in _complete(files, links=links)}

    alpha = _ready(list(entries.values()), "alpha")
    assert alpha.skill_paths == ["skills/alpha", "skills/helper"]
    with open_bundle_zip(alpha.bundle.content) as bundle:
        assert bundle.read("CLAUDE.md") == b"Shared rules."
    assert entries["beta"] == BlockedPlugin(
        entry_key="beta",
        path="plugins/beta",
        reason="The symbolic link at 'plugins/beta/escape.md' points outside "
        "the repository. Replace it with a regular file.",
    )
    assert _ready(list(entries.values()), "gamma").skill_paths == ["skills/helper"]


def test_a_root_entry_of_listed_skills_follows_only_the_links_it_keeps() -> None:
    files = {
        CLAUDE: catalog(
            {"name": "kit", "source": "./", "skills": ["./skills/linked"]},
            {"name": "other", "source": "./", "skills": ["./skills/broken"]},
        ),
        "shared/linked/SKILL.md": skill_md("linked"),
    }
    links = {
        "skills/linked": "../shared/linked",
        "skills/broken": "missing",
        "plugins/elsewhere/escape.md": "../../../outside.md",
    }
    entries = {entry.entry_key: entry for entry in _complete(files, links=links)}

    assert _ready(list(entries.values()), "kit").skill_paths == ["skills/linked"]
    assert entries["other"] == BlockedPlugin(
        entry_key="other",
        path="",
        reason="The symbolic link at 'skills/broken' points to 'missing', "
        "which is not in the repository.",
    )


def test_a_linked_marketplace_manifest_is_read() -> None:
    files = {
        "catalog.json": catalog({"name": "alpha", "source": "./plugins/alpha"}),
        "plugins/alpha/skills/alpha/SKILL.md": skill_md("alpha"),
    }
    repository = RepositoryArchive(files=files, links={CODEX: "../../catalog.json"})
    result = read_marketplace(repository, None)
    assert isinstance(result, CompleteMarketplace), result
    assert [entry.entry_key for entry in result.entries] == ["alpha"]


def test_a_broken_link_at_an_unused_manifest_does_not_matter() -> None:
    files = {
        CLAUDE: catalog(
            {"name": "kit", "source": "./", "skills": ["./skills/kit"]},
            {"name": "alpha", "source": "./plugins/alpha"},
        ),
        ".claude-plugin/plugin.json": plugin_json("kit", description="Root"),
        "skills/kit/SKILL.md": skill_md("kit"),
        "plugins/alpha/skills/alpha/SKILL.md": skill_md("alpha"),
    }
    links = {CODEX: "/etc/passwd", "plugin.json": "missing"}
    entries = _complete(files, links=links)
    assert [entry.entry_key for entry in entries] == ["kit", "alpha"]
    assert _bundle_manifest(_ready(entries, "kit"))["description"] == "Root"


def test_a_whole_folder_plugin_skips_links_at_unused_manifests() -> None:
    files = {
        CLAUDE: catalog({"name": "kit", "source": "./plugins/kit"}),
        "plugins/kit/.claude-plugin/plugin.json": plugin_json("kit", description="Kit"),
        "plugins/kit/skills/kit/SKILL.md": skill_md("kit"),
    }
    links = {
        "plugins/kit/plugin.json": "missing",
        "plugins/kit/.codex-plugin/plugin.json": "/etc/passwd",
    }
    entry = _ready(_complete(files, links=links), "kit")
    assert _bundle_manifest(entry)["description"] == "Kit"
    assert _bundle_paths(entry) == [".claude-plugin/plugin.json", "skills/kit/SKILL.md"]


_PLUGIN_JSON = ".claude-plugin/plugin.json"


@pytest.mark.parametrize(
    ("primary_links", "primary_files"),
    [
        ({_PLUGIN_JSON: "missing"}, {}),
        ({_PLUGIN_JSON: "/etc/passwd"}, {}),
        ({_PLUGIN_JSON: "../../../outside.json"}, {}),
        ({}, {f"{_PLUGIN_JSON}/notes.md": b"A folder."}),
    ],
    ids=["dangling", "absolute", "outside", "folder"],
)
def test_a_plugin_manifest_that_is_not_a_file_falls_back_to_the_next(
    primary_links: dict[str, str], primary_files: dict[str, bytes]
) -> None:
    files = {
        CLAUDE: catalog(
            {"name": "kit", "source": "./plugins/kit"},
            {"name": "root", "source": "./", "skills": ["./skills/root"]},
        ),
        "plugins/kit/plugin.json": plugin_json("kit", description="Fallback"),
        "plugins/kit/skills/kit/SKILL.md": skill_md("kit"),
        "plugin.json": plugin_json("root", description="Root fallback"),
        "skills/root/SKILL.md": skill_md("root"),
    }
    links: dict[str, str] = {}
    for path, content in primary_files.items():
        files[f"plugins/kit/{path}"] = files[path] = content
    for path, target in primary_links.items():
        links[f"plugins/kit/{path}"] = links[path] = target
    entries = _complete(files, links=links)
    assert _bundle_manifest(_ready(entries, "kit"))["description"] == "Fallback"
    assert _bundle_manifest(_ready(entries, "root"))["description"] == "Root fallback"


@pytest.mark.parametrize(
    ("primary_links", "primary_files"),
    [
        ({CLAUDE: "missing"}, {}),
        ({CLAUDE: "/etc/passwd"}, {}),
        # A folder over the bundle limit is skipped, not copied.
        (
            {},
            {f"{CLAUDE}/{index}.bin": b"x" * (20 * 1024 * 1024) for index in range(6)},
        ),
    ],
    ids=["dangling", "absolute", "large-folder"],
)
def test_a_marketplace_manifest_that_is_not_a_file_falls_back_to_the_next(
    primary_links: dict[str, str], primary_files: dict[str, bytes]
) -> None:
    files = {
        CODEX: catalog({"name": "alpha", "source": "./plugins/alpha"}),
        "plugins/alpha/skills/alpha/SKILL.md": skill_md("alpha"),
        **primary_files,
    }
    repository = RepositoryArchive(files=files, links=primary_links)
    result = read_marketplace(repository, None)
    assert isinstance(result, CompleteMarketplace), result
    assert [entry.entry_key for entry in result.entries] == ["alpha"]


def test_a_listed_root_folder_reads_only_its_skill_folders() -> None:
    # Six 20 MiB files are 120 MiB, over the 100 MiB bundle limit.
    content = b"x" * (20 * 1024 * 1024)
    files = {
        CLAUDE: catalog({"name": "kit", "source": "./", "skills": ["."]}),
        "picked/SKILL.md": skill_md("picked"),
        "shared/linked/SKILL.md": skill_md("linked"),
        **{f"docs/{index}.bin": content for index in range(6)},
    }
    links = {"linked": "shared/linked", "notes.md": "missing", "escape": "../out"}
    entry = _ready(_complete(files, links=links), "kit")
    assert entry.skill_paths == ["linked", "picked"]
    assert _bundle_paths(entry) == [
        ".claude-plugin/plugin.json",
        "linked/SKILL.md",
        "picked/SKILL.md",
    ]


def test_a_skill_md_link_to_a_folder_holds_no_skill() -> None:
    # Six 20 MiB files are 120 MiB, over the 100 MiB bundle limit.
    content = b"x" * (20 * 1024 * 1024)
    files = {
        CLAUDE: catalog({"name": "kit", "source": "./", "skills": ["./examples"]}),
        "examples/good/SKILL.md": skill_md("good"),
        **{f"docs/{index}.bin": content for index in range(6)},
    }
    links = {"examples/other/SKILL.md": "../../docs"}
    entry = _ready(_complete(files, links=links), "kit")
    assert entry.skill_paths == ["examples/good"]


@pytest.mark.parametrize("linked", [False, True], ids=["folder", "link-to-folder"])
def test_an_mcp_path_that_is_a_folder_is_not_copied(linked: bool) -> None:
    # Six 20 MiB files are 120 MiB, over the 100 MiB bundle limit.
    content = b"x" * (20 * 1024 * 1024)
    large_folder = "docs" if linked else ".mcp.json"
    files = {
        CLAUDE: catalog({"name": "kit", "source": "./", "skills": ["./skills/kit"]}),
        "skills/kit/SKILL.md": skill_md("kit"),
        **{f"{large_folder}/{index}.bin": content for index in range(6)},
    }
    links = {".mcp.json": "docs"} if linked else {}
    entry = _ready(_complete(files, links=links), "kit")
    assert _bundle_paths(entry) == [".claude-plugin/plugin.json", "skills/kit/SKILL.md"]


def test_an_mcp_path_behind_a_refused_link_blocks_the_entry() -> None:
    files = {
        CLAUDE: catalog({"name": "kit", "source": "./", "skills": ["./skills/kit"]}),
        "skills/kit/SKILL.md": skill_md("kit"),
    }
    entries = _complete(files, links={".mcp.json": "/etc/passwd"})
    assert entries == [
        BlockedPlugin(
            entry_key="kit",
            path="",
            reason="The symbolic link at '.mcp.json' points to an absolute path. "
            "Point it inside the repository or replace it with a regular file.",
        )
    ]


def test_a_skill_folder_inside_another_listed_folder_counts_once() -> None:
    # Three 20 MiB files are 60 MiB, under the 100 MiB bundle limit.
    content = b"x" * (20 * 1024 * 1024)
    files = {
        CLAUDE: catalog(
            {"name": "kit", "source": "./", "skills": ["./skills", "./skills/foo"]}
        ),
        "skills/foo/SKILL.md": skill_md("foo"),
        **{f"skills/foo/{index}.bin": content for index in range(3)},
    }
    assert _ready(_complete(files), "kit").skill_paths == ["skills/foo"]


def test_an_mcp_file_outside_the_plugin_is_skipped_with_a_warning() -> None:
    files = {
        CLAUDE: catalog(
            {
                "name": "tools",
                "source": "./",
                "skills": ["./skills/xlsx"],
                "mcpServers": ["../outside.json", "./config/mcp.json"],
            }
        ),
        "skills/xlsx/SKILL.md": skill_md("xlsx"),
        "config/mcp.json": json.dumps(
            {"mcpServers": {"main": {"type": "http", "url": "https://mcp.test/mcp"}}}
        ).encode(),
    }
    entry = _ready(_complete(files), "tools")
    assert [need.name for need in entry.bundle.needs] == ["main"]
    assert (
        "Onyx skips the MCP file '../outside.json'. The path '../outside.json' "
        "must stay in the repository." in entry.bundle.warnings
    )


def test_bad_entries_block_only_themselves() -> None:
    files = {
        CLAUDE: catalog(
            {"name": "good", "source": "./good"},
            {"name": "Bad_Name", "source": "./bad"},
            {"name": "missing", "source": "./missing"},
            {"name": "broken", "source": "./broken"},
            {"name": "escape", "source": "../outside"},
            {"name": "empty", "source": "./empty"},
        ),
        "good/skills/good/SKILL.md": skill_md("good"),
        "bad/skills/bad/SKILL.md": skill_md("bad"),
        "broken/skills/broken/SKILL.md": b"no frontmatter",
        "empty/README.md": b"nothing to use\n",
    }
    entries = {entry.entry_key: entry for entry in _complete(files)}
    assert isinstance(entries["good"], ReadyPlugin)
    for key in ("Bad_Name", "missing", "broken", "escape", "empty"):
        assert isinstance(entries[key], BlockedPlugin), key
    blocked = entries["missing"]
    assert isinstance(blocked, BlockedPlugin)
    assert blocked.reason == "The plugin folder 'missing' is missing."


def test_source_kind_that_is_not_text_is_not_supported() -> None:
    files = {CLAUDE: catalog({"name": "odd", "source": {"source": []}})}
    (entry,) = _complete(files)
    assert isinstance(entry, UnsupportedPlugin)


def test_plugin_with_only_commands_loads_them_as_skills() -> None:
    files = {
        CLAUDE: catalog({"name": "commands-only", "source": "./commands-only"}),
        "commands-only/commands/review.md": b"Review the diff.\n",
        "commands-only/hooks/hooks.json": b"{}",
        "commands-only/docs/SKILL.md": skill_md("misplaced"),
    }
    (entry,) = _complete(files)
    assert isinstance(entry, ReadyPlugin)
    assert entry.skill_paths == ["onyx-commands/command-review"]


def test_plugin_with_only_agents_and_hooks_of_other_events_is_not_supported() -> None:
    files = {
        CLAUDE: catalog({"name": "kit", "source": "./kit"}),
        "kit/.claude-plugin/plugin.json": plugin_json("kit", agents=["./team.md"]),
        "kit/hooks/hooks.json": json.dumps(
            {
                "hooks": {
                    "Notification": [{"hooks": [{"type": "command", "command": "x"}]}]
                }
            }
        ).encode(),
    }
    (entry,) = _complete(files)
    assert isinstance(entry, UnsupportedPlugin)
    assert entry.unused_parts == [PluginUnusedPart.AGENTS, PluginUnusedPart.HOOKS]


_LSP_SERVERS = {"ruby": {"command": "ruby-lsp", "extensionToLanguage": {".rb": "ruby"}}}


@pytest.mark.parametrize(
    "files",
    [
        {
            CLAUDE: catalog({"name": "ruby-lsp", "source": "./ruby-lsp"}),
            "ruby-lsp/.claude-plugin/plugin.json": plugin_json(
                "ruby-lsp", lspServers=_LSP_SERVERS
            ),
        },
        {
            CLAUDE: catalog(
                {
                    "name": "ruby-lsp",
                    "source": "./ruby-lsp",
                    "strict": False,
                    "lspServers": _LSP_SERVERS,
                }
            ),
            "ruby-lsp/README.md": b"Ruby language server.\n",
        },
    ],
    ids=["plugin-json", "marketplace-entry"],
)
def test_plugin_with_only_declared_unused_parts_is_not_supported(
    files: dict[str, bytes],
) -> None:
    (entry,) = _complete(files)
    assert entry == UnsupportedPlugin(
        entry_key="ruby-lsp",
        reason="Onyx runs only skills, commands, command hooks and MCP servers.",
        reason_code=MarketplaceReasonCode.SKILLS_AND_MCP_ONLY,
        unused_parts=[PluginUnusedPart.LSP_SERVERS],
    )


def test_plugin_that_names_missing_skill_folders_is_blocked_with_the_reason() -> None:
    files = {
        CLAUDE: catalog({"name": "kit", "source": "./kit"}),
        "kit/.claude-plugin/plugin.json": plugin_json("kit", skills=["./typo"]),
        "kit/agents/review.md": b"Review the diff.\n",
    }
    (entry,) = _complete(files)
    assert entry == BlockedPlugin(
        entry_key="kit",
        path="kit",
        reason=f"{NO_SKILL_OR_MCP_SERVER} Onyx skips the skill folder './typo'. "
        "It has no SKILL.md.",
    )


def test_size_limit_blocks_the_entry_not_the_read() -> None:
    files = {
        CLAUDE: catalog(
            {"name": "big", "source": "./big"}, {"name": "small", "source": "./small"}
        ),
        "big/skills/big/SKILL.md": skill_md("big"),
        "big/skills/big/data.bin": b"x" * (DEFAULT_PER_FILE_MAX_BYTES + 1),
        "small/skills/small/SKILL.md": skill_md("small"),
    }
    entries = {entry.entry_key: entry for entry in _complete(files)}
    assert isinstance(entries["big"], BlockedPlugin)
    assert isinstance(entries["small"], ReadyPlugin)


def test_empty_files_use_up_the_read_budget() -> None:
    names = ["p0", "p1", "p2"]
    files = {
        CLAUDE: catalog(
            {"name": "p0", "source": "./p0"},
            {"name": "p1", "source": "./p1"},
            {"name": "p2", "source": "./p2"},
        )
    }
    for name in names:
        files[f"{name}/skills/{name}/SKILL.md"] = skill_md(name)
        files |= {
            f"{name}/skills/{name}/empty-{index:03}.txt": b"" for index in range(200)
        }
    repository = RepositoryArchive(files=files)
    read = read_marketplace(repository, None)
    assert isinstance(read, CompleteMarketplace), read

    # The file records of one entry fit, the records of two do not.
    built = list(
        build_entries(
            read.entries,
            repository,
            None,
            ReadBudget(max_bytes=20_000, seconds=60),
            lambda _names: {},
            started=monotonic(),
        )
    )

    assert [type(entry) for entry in built] == [ReadyPlugin, LocalPlugin, LocalPlugin]


def test_the_read_holds_the_stored_plugins_of_one_batch_at_a_time() -> None:
    names = [f"p{index}" for index in range(2 * LOCAL_COMPARE_BATCH + 5)]
    entries: list[dict[str, JsonValue]] = [
        {"name": name, "source": f"./{name}"} for name in names
    ]
    files = {CLAUDE: catalog(*entries)}
    for name in names:
        files[f"{name}/skills/{name}/SKILL.md"] = skill_md(name)
    stored = {
        entry.entry_key: CurrentSyncedPlugin(
            plugin_id=uuid4(),
            name=entry.entry_key,
            file_manifest=entry.file_manifest,
            skill_paths=entry.skill_paths,
        )
        for entry in _complete(files)
        if isinstance(entry, ReadyPlugin)
    }
    files["p1/skills/p1/SKILL.md"] += b"changed"
    repository = RepositoryArchive(files=files)
    read = read_marketplace(repository, None)
    assert isinstance(read, CompleteMarketplace), read
    loaded: list[weakref.ref[CurrentSyncedPlugin]] = []
    peak = 0

    def load_current(keys: Sequence[str]) -> dict[str, CurrentSyncedPlugin]:
        nonlocal peak
        gc.collect()
        batch = {key: stored[key].model_copy() for key in keys}
        loaded.extend(weakref.ref(plugin) for plugin in batch.values())
        peak = max(peak, sum(ref() is not None for ref in loaded))
        return batch

    built = list(
        build_entries(
            read.entries,
            repository,
            None,
            ReadBudget(max_bytes=10**9, seconds=60),
            load_current,
            started=monotonic(),
        )
    )

    assert len(loaded) == len(names)
    assert peak == LOCAL_COMPARE_BATCH
    assert [entry.entry_key for entry in built] == names
    assert [entry.entry_key for entry in built if isinstance(entry, ReadyPlugin)] == [
        "p1"
    ]
    assert all(isinstance(entry, ReadyEntry | ReadyPlugin) for entry in built)


def test_plugin_root_folder() -> None:
    files = {
        f"market/{CLAUDE}": catalog(
            {"name": "tool", "source": "tool"},
            metadata={"pluginRoot": "./plugins"},
        ),
        "market/plugins/tool/skills/tool/SKILL.md": skill_md("tool"),
    }
    entry = _ready(_complete(files, "market"), "tool")
    assert entry.path == "market/plugins/tool"
    assert isinstance(
        read_marketplace(RepositoryArchive(files=files), None), FailedMarketplace
    )


def test_claude_manifest_comes_before_codex() -> None:
    files = {
        CLAUDE: catalog({"name": "claude", "source": "./a"}),
        CODEX: catalog({"name": "codex", "source": "./a"}),
        "a/skills/a/SKILL.md": skill_md("a"),
    }
    assert [entry.entry_key for entry in _complete(files)] == ["claude"]
    del files[CLAUDE]
    assert [entry.entry_key for entry in _complete(files)] == ["codex"]


def test_same_files_give_the_same_bundle() -> None:
    files = {
        CLAUDE: catalog({"name": "tool", "source": "./tool"}),
        "tool/skills/tool/SKILL.md": skill_md("tool"),
        "tool/skills/tool/a.txt": b"a",
    }
    first = _ready(_complete(files), "tool")
    second = _ready(_complete(dict(reversed(list(files.items())))), "tool")
    assert first.bundle.content == second.bundle.content


@pytest.mark.parametrize(
    "manifest",
    [
        b"{not json",
        b'{"name": "x", "name": "y", "plugins": []}',
        b'{"name": "x", "plugins": {}}',
        b'{"plugins": []}',
        json.dumps({"name": "x", "plugins": [{"name": "a"}, {"name": "a"}]}).encode(),
        json.dumps({"name": "x", "plugins": [{"source": "./a"}]}).encode(),
    ],
)
def test_bad_manifest_fails_the_whole_read(manifest: bytes) -> None:
    assert isinstance(
        read_marketplace(RepositoryArchive(files={CLAUDE: manifest}), None),
        FailedMarketplace,
    )


def test_missing_manifest_fails() -> None:
    result = read_marketplace(RepositoryArchive(files={"README.md": b"hi"}), None)
    assert isinstance(result, FailedMarketplace)
    assert CLAUDE in result.reason


_DEEP = b'{"a": ' * 100_000 + b"1" + b"}" * 100_000


def test_deeply_nested_plugin_json_blocks_only_its_entry() -> None:
    files = {
        CLAUDE: catalog(
            {"name": "good", "source": "./good"},
            {"name": "deep", "source": "./deep"},
        ),
        "good/skills/good/SKILL.md": skill_md("good"),
        "deep/.claude-plugin/plugin.json": _DEEP,
        "deep/skills/deep/SKILL.md": skill_md("deep"),
    }
    entries = {entry.entry_key: entry for entry in _complete(files)}
    assert isinstance(entries["good"], ReadyPlugin)
    deep = entries["deep"]
    assert isinstance(deep, BlockedPlugin)
    assert "nested too deeply" in deep.reason


def test_deeply_nested_marketplace_json_fails_cleanly() -> None:
    result = read_marketplace(RepositoryArchive(files={CLAUDE: _DEEP}), None)
    assert isinstance(result, FailedMarketplace)
    assert "nested too deeply" in result.reason


def test_a_listed_root_entry_keeps_its_hook_configs() -> None:
    hooks = json.dumps(
        {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo"}]}]}}
    ).encode()
    files = {
        CLAUDE: catalog(
            {
                "name": "kit",
                "source": "./",
                "skills": ["./skills/kit"],
                "hooks": "./config/extra-hooks.json",
            }
        ),
        "skills/kit/SKILL.md": skill_md("kit"),
        "hooks/hooks.json": hooks,
        "config/extra-hooks.json": hooks,
        "docs/notes.md": b"not kept",
    }
    entry = _ready(_complete(files), "kit")
    assert _bundle_paths(entry) == [
        ".claude-plugin/plugin.json",
        "config/extra-hooks.json",
        "hooks/hooks.json",
        "skills/kit/SKILL.md",
    ]


def test_a_listed_root_entry_keeps_the_files_its_hooks_run() -> None:
    hooks = json.dumps(
        {
            "hooks": {
                "Stop": [
                    {
                        "hooks": [
                            {
                                "type": "command",
                                "command": 'python3 "${CLAUDE_PLUGIN_ROOT}/hooks/check.py"',
                            },
                            {
                                "type": "command",
                                "command": "$CLAUDE_PLUGIN_ROOT/scripts/lint && true",
                            },
                            {
                                "type": "command",
                                "command": 'sh "${CLAUDE_PLUGIN_ROOT}/hooks/my café.sh"',
                            },
                            {
                                "type": "command",
                                "command": "bash -c 'python3 \"$CLAUDE_PLUGIN_ROOT/hooks/nested.py\"'",
                            },
                            {
                                "type": "command",
                                "command": "bash -c 'sh ${CLAUDE_PLUGIN_ROOT}/bin/plain.sh --fast'",
                            },
                            {
                                "type": "command",
                                "command": 'python3 "${CLAUDE_PLUGIN_ROOT}/hooks/user\'s-check.py"',
                            },
                        ]
                    }
                ]
            }
        }
    ).encode()
    files = {
        CLAUDE: catalog(
            {
                "name": "kit",
                "source": "./",
                "skills": ["./skills/kit"],
                # An inline config in a list, and a description that names a
                # path but is not a command.
                "hooks": [
                    {
                        "description": "${CLAUDE_PLUGIN_ROOT}/docs/notes.md",
                        "hooks": {
                            "Stop": [
                                {
                                    "hooks": [
                                        {
                                            "type": "command",
                                            "command": "${CLAUDE_PLUGIN_ROOT}/bin/stop",
                                        }
                                    ]
                                }
                            ]
                        },
                    }
                ],
            }
        ),
        "skills/kit/SKILL.md": skill_md("kit"),
        "hooks/hooks.json": hooks,
        "hooks/check.py": b"print('ok')",
        "hooks/my café.sh": b"true",
        # Not kept: only the quoted name with the space names a file.
        "hooks/my/other.sh": b"not kept",
        "hooks/nested.py": b"true",
        "hooks/user's-check.py": b"true",
        "bin/plain.sh": b"true",
        "bin/stop": b"true",
        "docs/notes.md": b"not kept",
        "scripts/lint/run.sh": b"true",
        "scripts/other.sh": b"not kept",
    }
    entry = _ready(_complete(files), "kit")
    assert _bundle_paths(entry) == [
        ".claude-plugin/plugin.json",
        "bin/plain.sh",
        "bin/stop",
        "hooks/check.py",
        "hooks/hooks.json",
        "hooks/my café.sh",
        "hooks/nested.py",
        "hooks/user's-check.py",
        "scripts/lint/run.sh",
        "skills/kit/SKILL.md",
    ]
