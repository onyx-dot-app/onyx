import json

import pytest

from onyx.skills.marketplace.push_webhook import (
    push_matches_ref,
    push_signature,
    signature_valid,
)


def _body(ref: object, default_branch: str = "main") -> bytes:
    return json.dumps(
        {"ref": ref, "repository": {"default_branch": default_branch}}
    ).encode()


@pytest.mark.parametrize(
    ("body", "tracked", "matches"),
    [
        (_body("refs/heads/main"), "", True),
        (_body("refs/heads/dev"), "", False),
        (_body("refs/heads/trunk", default_branch="trunk"), "", True),
        (_body("refs/tags/main"), "", False),
        (_body("refs/heads/main"), "HEAD", True),
        (_body("refs/tags/main"), "HEAD", False),
        (_body("refs/heads/release"), "release", True),
        (_body("refs/heads/main"), "release", False),
        (_body("refs/tags/v1.2"), "v1.2", True),
        (_body("refs/tags/v1.2"), "v1.3", False),
        (_body("refs/heads/release"), "heads/release", True),
        (_body("refs/tags/release"), "heads/release", False),
        (_body(["refs/heads/main"]), "", False),
        (b"not json", "", False),
        (json.dumps({"ref": "refs/heads/main"}).encode(), "", False),
        (json.dumps([1, 2]).encode(), "main", False),
    ],
)
def test_push_matches_ref(body: bytes, tracked: str, matches: bool) -> None:
    assert push_matches_ref(body, tracked) is matches


def test_signature_valid() -> None:
    body = b'{"ref": "refs/heads/main"}'
    assert signature_valid("s3cret", body, push_signature("s3cret", body))
    assert not signature_valid("other", body, push_signature("s3cret", body))
    assert not signature_valid("s3cret", body, None)
    assert not signature_valid("s3cret", body, "sha256=\xe9")
