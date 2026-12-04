import time

from onyx.skills.diff import diff_file_manifests, diff_text
from onyx.skills.models import PluginFileEntry


def _shown(old: str, new: str) -> list[str]:
    marks = {"context": " ", "added": "+", "removed": "-", "skip": "@"}
    return [
        f"{marks[line.kind]}{line.number}:{line.text}" for line in diff_text(old, new)
    ]


def test_equal_texts_and_line_endings_give_no_lines() -> None:
    assert diff_text("a\nb\n", "a\r\nb\r\n") == []


def test_a_unicode_line_separator_is_a_change() -> None:
    assert _shown("a\nb", "a\u2028b") == ["-1:a", "-2:b", "+1:a\u2028b"]


def test_changes_keep_three_lines_of_context_and_mark_skips() -> None:
    old = [f"l{i}" for i in range(1, 31)]
    new = list(old)
    new[4] = "five"
    new[25] = "twenty-six"
    assert _shown("\n".join(old), "\n".join(new)) == [
        "@2:",
        " 2:l2", " 3:l3", " 4:l4", "-5:l5", "+5:five", " 6:l6", " 7:l7", " 8:l8",
        "@23:",
        " 23:l23", " 24:l24", " 25:l25", "-26:l26", "+26:twenty-six", " 27:l27", " 28:l28", " 29:l29",
    ]  # fmt: skip


def test_near_changes_share_one_run_and_appends_work() -> None:
    assert _shown("a\nb\nc", "a\nB\nc\nd") == [" 1:a", "-2:b", "+2:B", " 3:c", "+4:d"]


def test_repeated_lines_stay_fast() -> None:
    # difflib takes ~2 s on this input.
    start = time.perf_counter()
    assert diff_text(
        "\n".join(["- item"] * 5000 + ["end"]), "\n".join(["end"] + ["- item"] * 5000)
    )
    assert time.perf_counter() - start < 0.5


def test_file_changes_compare_hashes_by_path() -> None:
    def entry(path: str, sha: str, size: int = 1) -> PluginFileEntry:
        return PluginFileEntry(path=path, size=size, sha256=sha)

    old = [
        entry("SKILL.md", "s1"),
        entry("kept", "k"),
        entry("edited", "e1"),
        entry("gone", "g", 7),
        entry("__MACOSX/x", "m"),
    ]
    new = [
        entry("SKILL.md", "s2"),
        entry("kept", "k"),
        entry("edited", "e2", 3),
        entry("new/file.py", "n", 4),
    ]
    assert [(c.path, c.status, c.size) for c in diff_file_manifests(old, new)] == [
        ("edited", "modified", 3),
        ("gone", "removed", 7),
        ("new/file.py", "added", 4),
    ]
