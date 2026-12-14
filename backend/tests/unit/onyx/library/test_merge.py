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
_BOM = "\ufeff"
_JSON = '[\n  {\n    "id": 1\n  },\n  {\n    "id": 2\n  },\n  {\n    "id": 3\n  }\n]\n'
_LOG = "- entry 1\n- entry 2\n"
_BOUNDARY_HEAD = "one\nTWO\nTHREE\nfour\nfive\n"
_BEFORE = "one\nnew\ntwo\nthree\nfour\nfive\n"


@pytest.mark.parametrize(
    ("base", "head", "yours", "merged"),
    [
        # One side changes, or both make the same change.
        (BASE, "one\nTWO\nthree\n", BASE, "one\nTWO\nthree\n"),
        (BASE, BASE, "one\nTWO\nthree\n", "one\nTWO\nthree\n"),
        (BASE, BASE, BASE, BASE),
        (BASE, "one\nTWO\nfive\n", "one\nTWO\nfive\n", "one\nTWO\nfive\n"),
        # Disjoint and adjacent edits both apply.
        (
            BASE,
            "ONE\n" + BASE[4:],
            BASE[:-5] + "FIVE\n",
            "ONE\ntwo\nthree\nfour\nFIVE\n",
        ),
        (
            BASE,
            "one\nTWO\nthree\nfour\nfive\n",
            "one\ntwo\nTHREE\nfour\nfive\n",
            "one\nTWO\nTHREE\nfour\nfive\n",
        ),
        # An insert at the edge of the other side's change applies.
        (BASE, _BOUNDARY_HEAD, _BEFORE, "one\nnew\nTWO\nTHREE\nfour\nfive\n"),
        (BASE, _BEFORE, _BOUNDARY_HEAD, "one\nnew\nTWO\nTHREE\nfour\nfive\n"),
        (
            BASE,
            _BOUNDARY_HEAD,
            "one\ntwo\nthree\nnew\nfour\nfive\n",
            "one\nTWO\nTHREE\nnew\nfour\nfive\n",
        ),
        # Inserts at one point apply head first; appends land in order.
        ("a\nb\n", "a\nh\nb\n", "a\ny\nb\n", "a\nh\ny\nb\n"),
        ("a\nb\n", "a\ny\nb\n", "a\nh\nb\n", "a\ny\nh\nb\n"),
        (
            _LOG,
            _LOG + "- 3 A\n",
            _LOG + "- 3 B\n- 4 B\n",
            _LOG + "- 3 A\n- 3 B\n- 4 B\n",
        ),
        # A missing final newline is its own flag.
        ("a\nb\nc", "a\nb\nc", "a\nb\nc", "a\nb\nc"),
        ("a\nb\nc", "A\nb\nc", "a\nb\nC", "A\nb\nC"),
        ("a\nb\nc", "a\nb\nc\n", "a\nb\nc", "a\nb\nc\n"),
        ("a\nb\nc", "a\nb\nc", "a\nb\nc\nd", "a\nb\nc\nd"),
        ("a", "a\nh", "a\ny", "a\nh\ny"),
        ("a\n", "a\nh", "a\ny\n", "a\nh\ny"),
        ("", "h", "y", "h\ny"),
        # Line endings and the BOM follow head; a lone CR ends a line, a form
        # feed does not.
        ("one\ntwo\n", "ONE\r\ntwo\r\n", "one\nTWO\n", "ONE\r\nTWO\r\n"),
        (_BOM + "a\nb\nc\n", _BOM + "A\nb\nc\n", "a\nb\nC\n", _BOM + "A\nb\nC\n"),
        ("a\nb\nc\n", "A\nb\nc\n", _BOM + "a\nb\nC\n", "A\nb\nC\n"),
        ("a\rb\rc\rd\re\r", "A\rb\rc\rd\re\r", "a\rb\rc\rd\rE\r", "A\rb\rc\rd\rE\r"),
        ("a\x0cb\nc", "a\x0cb\nc", "a\x0cb\nC", "a\x0cb\nC"),
        # Repeated lines align (difflib would misalign them).
        ("1,a\n1,a\n3,c\n", "1,a\n3,c\n", "9,z\n1,a\n3,c\n", "9,z\n3,c\n"),
        (
            _JSON,
            _JSON.replace('    "id": 1\n', '    "id": 1,\n    "tag": "x"\n'),
            _JSON.replace('  {\n    "id": 2\n  },\n', ""),
            '[\n  {\n    "id": 1,\n    "tag": "x"\n  },\n  {\n    "id": 3\n  }\n]\n',
        ),
    ],
)
def test_clean_merges(base: str, head: str, yours: str, merged: str) -> None:
    assert _clean(base, head, yours) == merged


def test_overlapping_edits_conflict() -> None:
    head = "one\nhead two\nhead three\nfour\nfive\n"
    yours = "one\ntwo\nyours three\nyours four\nfive\n"
    result = _conflict(BASE, head, yours)
    assert result.text == (
        "one\n<<<<<<< library v14\nhead two\nhead three\nfour\n=======\n"
        "two\nyours three\nyours four\n>>>>>>> your copy\nfive\n"
    )
    [region] = result.regions
    assert region.both_rewrote
    lines = result.text.splitlines()
    assert lines[region.start_line - 1] == "<<<<<<< library v14"
    assert lines[region.end_line - 1] == ">>>>>>> your copy"
    assert marked_regions(result.text, new_file=False) == 1
    # A delete against an edit conflicts; an insert inside the other side's
    # change conflicts without both sides rewriting.
    deleted = _conflict(BASE, "one\nthree\nfour\nfive\n", "one\nTWO\n" + BASE[8:])
    assert deleted.text == (
        "one\n<<<<<<< library v14\n=======\nTWO\n>>>>>>> your copy\nthree\nfour\nfive\n"
    )
    inserted = _conflict(BASE, "one\nfive\n", "one\ntwo\nnew\nthree\nfour\nfive\n")
    assert [r.both_rewrote for r in inserted.regions] == [False]
    crlf = _conflict("a\r\nb\r\n", "a\r\nX\r\n", "a\r\nY\r\n")
    assert crlf.text.count("\r\n") == len(crlf.text.splitlines())


def test_unified_diff() -> None:
    diff = unified_diff("a\nb\n", "a\nc", "base", "yours")
    assert diff.startswith("--- base\n+++ yours\n")
    assert "-b\n" in diff
    assert "+c\n\\ No newline at end of file\n" in diff
    assert unified_diff("a\n", "a\n", "x", "y") == ""
    assert unified_diff("a\rb\r", "A\rb\r", "x", "y").count("\n-") == 1
    assert unified_diff("a\x0cb\nc", "a\x0cb\nc", "x", "y") == ""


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
