import random
import shutil
import subprocess
from pathlib import Path

import pytest

from onyx.library.commit import (
    MERGE_MAX_LINES,
    file_text,
    marked_regions,
    mergeable_text,
)
from onyx.library.merge import (
    MergeClean,
    MergeConflict,
    MergeResult,
    merge3,
    unified_diff,
)

HEAD_LABEL = "library v14"
YOURS_LABEL = "your copy"


def _merge(base: str, head: str, yours: str) -> MergeResult:
    return merge3(
        base,
        head,
        yours,
        head_label=HEAD_LABEL,
        yours_label=YOURS_LABEL,
    )


def _clean(base: str, head: str, yours: str) -> str:
    result = _merge(base, head, yours)
    assert isinstance(result, MergeClean), result.text
    return result.text


def _conflict(base: str, head: str, yours: str) -> MergeConflict:
    result = _merge(base, head, yours)
    assert isinstance(result, MergeConflict), result.text
    return result


BASE = "one\ntwo\nthree\nfour\nfive\n"


def test_one_sided_change_returns_that_side() -> None:
    edited = "one\nTWO\nthree\nfour\nfive\nsix\n"
    assert _clean(BASE, edited, BASE) == edited
    assert _clean(BASE, BASE, edited) == edited
    assert _clean(BASE, BASE, BASE) == BASE


def test_identical_changes_apply_once() -> None:
    edited = "one\nTWO\nthree\nfive\nsix\n"
    assert _clean(BASE, edited, edited) == edited


def test_disjoint_edits_both_apply() -> None:
    head = "ONE\ntwo\nthree\nfour\nfive\n"
    yours = "one\ntwo\nthree\nfour\nFIVE\n"
    assert _clean(BASE, head, yours) == "ONE\ntwo\nthree\nfour\nFIVE\n"


def test_adjacent_edits_both_apply() -> None:
    head = "one\nTWO\nthree\nfour\nfive\n"
    yours = "one\ntwo\nTHREE\nfour\nfive\n"
    assert _clean(BASE, head, yours) == "one\nTWO\nTHREE\nfour\nfive\n"


def test_overlapping_edits_conflict() -> None:
    head = "one\nhead two\nhead three\nfour\nfive\n"
    yours = "one\ntwo\nyours three\nyours four\nfive\n"
    result = _conflict(BASE, head, yours)
    assert result.text == (
        "one\n"
        "<<<<<<< library v14\n"
        "head two\n"
        "head three\n"
        "four\n"
        "=======\n"
        "two\n"
        "yours three\n"
        "yours four\n"
        ">>>>>>> your copy\n"
        "five\n"
    )
    assert len(result.regions) == 1
    region = result.regions[0]
    assert region.both_rewrote
    lines = result.text.splitlines()
    assert lines[region.start_line - 1] == "<<<<<<< library v14"
    assert lines[region.end_line - 1] == ">>>>>>> your copy"
    assert marked_regions(result.text, new_file=False) == 1


def test_delete_versus_edit_conflicts() -> None:
    head = "one\nthree\nfour\nfive\n"
    yours = "one\nTWO\nthree\nfour\nfive\n"
    result = _conflict(BASE, head, yours)
    assert result.text == (
        "one\n<<<<<<< library v14\n=======\nTWO\n>>>>>>> your copy\nthree\nfour\nfive\n"
    )
    assert result.regions[0].both_rewrote


def test_insert_inside_other_change_conflicts() -> None:
    head = "one\nfive\n"
    yours = "one\ntwo\nnew\nthree\nfour\nfive\n"
    result = _conflict(BASE, head, yours)
    assert [r.both_rewrote for r in result.regions] == [False]


def test_insert_at_boundary_of_other_change_applies() -> None:
    head = "one\nTWO\nTHREE\nfour\nfive\n"
    before = "one\nnew\ntwo\nthree\nfour\nfive\n"
    after = "one\ntwo\nthree\nnew\nfour\nfive\n"
    assert _clean(BASE, head, before) == "one\nnew\nTWO\nTHREE\nfour\nfive\n"
    assert _clean(BASE, head, after) == "one\nTWO\nTHREE\nnew\nfour\nfive\n"
    assert _clean(BASE, before, head) == "one\nnew\nTWO\nTHREE\nfour\nfive\n"


def test_same_point_inserts_apply_head_first() -> None:
    head = "one\ntwo\nfrom head\nthree\nfour\nfive\n"
    yours = "one\ntwo\nfrom yours\nthree\nfour\nfive\n"
    assert _clean(BASE, head, yours) == (
        "one\ntwo\nfrom head\nfrom yours\nthree\nfour\nfive\n"
    )
    assert _clean(BASE, yours, head) == (
        "one\ntwo\nfrom yours\nfrom head\nthree\nfour\nfive\n"
    )


def test_appends_at_end_from_both_sides_land_in_order() -> None:
    log = "- entry 1\n- entry 2\n"
    head = log + "- entry 3 (chat A)\n"
    yours = log + "- entry 3 (chat B)\n- entry 4 (chat B)\n"
    assert _clean(log, head, yours) == (
        log + "- entry 3 (chat A)\n- entry 3 (chat B)\n- entry 4 (chat B)\n"
    )


def test_no_trailing_newline_round_trips() -> None:
    base = "a\nb\nc"
    assert _clean(base, base, base) == base
    assert _clean(base, "A\nb\nc", base) == "A\nb\nc"
    assert _clean(base, "A\nb\nc", "a\nb\nC") == "A\nb\nC"
    assert _clean(base, "a\nb\nc\n", base) == "a\nb\nc\n"
    assert _clean(base, base, "a\nb\nc\nd") == "a\nb\nc\nd"


def test_no_trailing_newline_appends_from_both_sides() -> None:
    assert _clean("a", "a\nh", "a\ny") == "a\nh\ny"
    assert _clean("a\n", "a\nh", "a\ny\n") == "a\nh\ny"
    assert _clean("", "h", "y") == "h\ny"


def test_crlf_head_with_lf_yours_keeps_crlf() -> None:
    base = "one\ntwo\nthree\n"
    head = "ONE\r\ntwo\r\nthree\r\n"
    yours = "one\ntwo\nTHREE\n"
    assert _clean(base, head, yours) == "ONE\r\ntwo\r\nTHREE\r\n"


def test_crlf_conflict_markers_use_crlf() -> None:
    base = "a\r\nb\r\n"
    result = _conflict(base, "a\r\nX\r\n", "a\r\nY\r\n")
    assert result.text.count("\r\n") == len(result.text.splitlines())
    assert marked_regions(result.text, new_file=False) == 1


def test_bom_follows_head() -> None:
    bom = "﻿"
    base = "a\nb\nc\n"
    assert _clean(bom + base, bom + "A\nb\nc\n", "a\nb\nC\n") == bom + "A\nb\nC\n"
    assert _clean(base, "A\nb\nc\n", bom + "a\nb\nC\n") == "A\nb\nC\n"


def test_repeated_csv_rows_align() -> None:
    # The two lines that start at index 0 match in both diffs. difflib aligns
    # head's deletion to the second "1,a" row, which overlaps yours' edit.
    base = "1,a\n1,a\n3,c\n"
    head = "1,a\n3,c\n"
    yours = "9,z\n1,a\n3,c\n"
    assert _clean(base, head, yours) == "9,z\n3,c\n"


def test_repeated_json_braces_align() -> None:
    base = (
        '[\n  {\n    "id": 1\n  },\n  {\n    "id": 2\n  },\n  {\n    "id": 3\n  }\n]\n'
    )
    head = base.replace('    "id": 1\n', '    "id": 1,\n    "tag": "x"\n')
    yours = base.replace('  {\n    "id": 2\n  },\n', "")
    assert _clean(base, head, yours) == (
        '[\n  {\n    "id": 1,\n    "tag": "x"\n  },\n  {\n    "id": 3\n  }\n]\n'
    )


def test_cr_only_lines_merge_as_lines_and_keep_their_ending() -> None:
    base = "a\rb\rc\rd\re\r"
    head = "A\rb\rc\rd\re\r"
    yours = "a\rb\rc\rd\rE\r"
    assert _clean(base, head, yours) == "A\rb\rc\rd\rE\r"
    assert unified_diff(base, head, "x", "y").count("\n-") == 1


def test_form_feed_is_not_a_line_break() -> None:
    base = "a\x0cb\nc"
    assert _clean(base, base, "a\x0cb\nC") == "a\x0cb\nC"
    assert unified_diff(base, base, "x", "y") == ""


def test_unified_diff() -> None:
    diff = unified_diff("a\nb\n", "a\nc", "base", "yours")
    assert diff.startswith("--- base\n+++ yours\n")
    assert "-b\n" in diff
    assert "+c\n\\ No newline at end of file\n" in diff
    assert unified_diff("a\n", "a\n", "x", "y") == ""


def _random_edit(rnd: random.Random, lines: list[str], tag: str, parity: int) -> str:
    """Edit unique lines. Insertions go only before base lines with this
    parity, so two sides never insert at the same base point."""
    out: list[str] = []
    for i, line in enumerate(lines + [""]):
        if i % 2 == parity and rnd.random() < 0.15:
            out.append(f"{tag} insert {i}\n")
        if not line:
            break
        roll = rnd.random()
        if roll < 0.1:
            continue
        out.append(f"{tag} edit {i}\n" if roll < 0.2 else line)
    return "".join(out)


def test_merge_is_symmetric_without_same_point_inserts() -> None:
    rnd = random.Random(1234)
    for _ in range(500):
        lines = [f"line {i}\n" for i in range(rnd.randint(0, 12))]
        base = "".join(lines)
        head = _random_edit(rnd, lines, "head", 0)
        yours = _random_edit(rnd, lines, "yours", 1)
        forward = _merge(base, head, yours)
        backward = _merge(base, yours, head)
        assert forward.kind == backward.kind
        if isinstance(forward, MergeClean):
            assert forward.text == backward.text
        else:
            assert isinstance(backward, MergeConflict)
            assert len(forward.regions) == len(backward.regions)


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_matches_git_merge_file(tmp_path: Path) -> None:
    """Where git merges cleanly, the result is the same. Where git conflicts,
    this merge can be clean only for touching hunks and same-point inserts,
    which git conflicts on."""
    rnd = random.Random(42)
    paths = [tmp_path / name for name in ("head", "base", "yours")]
    clean_where_git_conflicts = 0
    for _ in range(150):
        lines = [f"line {i}\n" for i in range(rnd.randint(1, 10))]
        base = "".join(lines)
        head = _random_edit(rnd, lines, "head", rnd.randint(0, 1))
        yours = _random_edit(rnd, lines, "yours", rnd.randint(0, 1))
        for path, text in zip(paths, (head, base, yours), strict=True):
            path.write_text(text)
        git = subprocess.run(
            ["git", "merge-file", "-p", *(str(p) for p in paths)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert git.returncode >= 0, git.stderr
        ours = _merge(base, head, yours)
        if git.returncode == 0:
            assert isinstance(ours, MergeClean), (base, head, yours)
            assert ours.text == git.stdout
        elif isinstance(ours, MergeClean):
            clean_where_git_conflicts += 1
    assert clean_where_git_conflicts > 0


def test_marked_regions_counts_only_our_labeled_markers() -> None:
    conflict = "<<<<<<< library v3\nA\n=======\nB\n>>>>>>> your copy\n"
    assert marked_regions(BASE, new_file=False) == 0
    # A Markdown heading, git's own markers and lookalike labels are not ours.
    assert marked_regions("Title\n=======\n\nBody\n", new_file=False) == 0
    assert marked_regions("<<<<<<< HEAD\nA\n>>>>>>> main\n", new_file=False) == 0
    assert marked_regions("<<<<<<< library v3 notes\n", new_file=False) == 0
    assert marked_regions(">>>>>>> your copy of it\n", new_file=False) == 0
    # One labeled marker of an existing file is one region; either counts.
    assert marked_regions("a\n<<<<<<< library v3\nA\n", new_file=False) == 1
    assert marked_regions("B\n>>>>>>> your copy\n", new_file=False) == 1
    assert marked_regions(conflict * 2, new_file=False) == 2
    assert marked_regions("\ufeff" + conflict, new_file=False) == 1
    # A new file counts only with both labeled markers.
    assert marked_regions("B\n>>>>>>> your copy\n", new_file=True) == 0
    assert marked_regions(conflict, new_file=True) == 1


def test_file_text_and_mergeable_text() -> None:
    assert file_text("main.go", b"package main\n") == "package main\n"
    assert file_text("Makefile", b"all:\n") == "all:\n"
    assert file_text(".env", b"A=1\n") == "A=1\n"
    assert file_text("blob", b"a\0b") is None
    assert file_text("deck.pptx", b"text") is None
    assert file_text("notes.ipynb", b"{}") is None
    assert file_text("notes.md", b"\xff\xfe") is None
    big = b"x\n" * (MERGE_MAX_LINES + 1)
    assert file_text("big.md", big) is not None
    assert mergeable_text("big.md", big) is None
    assert mergeable_text("big.md", big.replace(b"\n", b"\r")) is None
    assert mergeable_text("small.rs", b"fn main() {}\n") == "fn main() {}\n"
