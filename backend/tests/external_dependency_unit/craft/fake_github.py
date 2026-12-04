import hashlib
import io
import json
import threading
from urllib.parse import unquote, urlparse

import pytest
import requests

from onyx.utils import github
from tests.unit.onyx.skills.marketplace_fixtures import tar_archive

API = "https://api.github.fake"
ARCHIVE = "https://codeload.github.fake"
GOOD_TOKEN = "Bearer fake-good-token"


def _sha(*parts: bytes) -> str:
    return hashlib.sha1(b"\0".join(parts), usedforsecurity=False).hexdigest()


class FakeRepository:
    def __init__(self, private: bool) -> None:
        self.private = private
        self.refs: dict[str, str] = {}
        self.commits: dict[str, dict[str, bytes]] = {}
        # The symbolic links of each commit: path to target.
        self.links: dict[str, dict[str, str]] = {}

    def resolve(self, ref: str) -> str | None:
        """The commit a branch, tag, HEAD or full SHA names, if any."""
        return self.refs.get(ref) or (ref if ref in self.commits else None)

    def tarball(self, owner: str, repo: str, sha: str) -> bytes:
        return tar_archive(
            self.commits[sha],
            wrapper=f"{owner}-{repo}-{sha[:7]}/",
            links=self.links[sha],
        )


class FakeGitHub:
    def __init__(self) -> None:
        self.repositories: dict[tuple[str, str], FakeRepository] = {}
        self.urls: list[str] = []
        # Epoch seconds; every call gets GitHub's rate limit answer until reset.
        self.rate_limit_reset: int | None = None
        # Scripted answers: a request whose URL contains the key takes the
        # first queued (status, headers) before the normal answer.
        self.scripted: dict[str, list[tuple[int, dict[str, str]]]] = {}
        # A request whose URL contains the key waits at the barrier, so a
        # test can require that many such requests in flight at once.
        self.barriers: dict[str, threading.Barrier] = {}
        # A request whose URL contains the key waits until the event is set.
        self.gates: dict[str, threading.Event] = {}
        self.in_flight = 0
        self.max_in_flight = 0
        self._lock = threading.Lock()

    def push(
        self,
        owner: str,
        repo: str,
        files: dict[str, bytes],
        *,
        ref: str = "main",
        private: bool = False,
        links: dict[str, str] | None = None,
    ) -> str:
        repository = self.repositories.setdefault(
            (owner, repo), FakeRepository(private)
        )
        sha = _sha(
            owner.encode(),
            repo.encode(),
            str(len(repository.commits)).encode(),
            *(
                part
                for path in sorted(files)
                for part in (path.encode(errors="surrogateescape"), files[path])
            ),
            *(
                part
                for path, target in sorted((links or {}).items())
                for part in (
                    path.encode(errors="surrogateescape"),
                    target.encode(errors="surrogateescape"),
                )
            ),
        )
        repository.commits[sha] = dict(files)
        repository.links[sha] = dict(links or {})
        repository.refs[ref] = sha
        repository.refs["HEAD"] = sha
        return sha

    def _response(
        self,
        status: int,
        body: bytes = b"",
        headers: dict[str, str] | None = None,
    ) -> requests.Response:
        response = requests.Response()
        response.status_code = status
        response.raw = io.BytesIO(body)
        response.headers.update(headers or {})
        return response

    def get(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        **_kwargs: object,
    ) -> requests.Response:
        with self._lock:
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            self.urls.append(url)
            scripted = next(
                (
                    answers.pop(0)
                    for part, answers in self.scripted.items()
                    if part in url and answers
                ),
                None,
            )
        try:
            if scripted is not None:
                return self._response(scripted[0], headers=scripted[1])
            for part, barrier in self.barriers.items():
                if part in url:
                    barrier.wait(timeout=30)
            for part, gate in self.gates.items():
                if part in url and not gate.wait(timeout=30):
                    raise TimeoutError(f"The gate for {part} never opened.")
            if self.rate_limit_reset is not None:
                return self._response(
                    403,
                    headers={
                        "X-RateLimit-Remaining": "0",
                        "X-RateLimit-Reset": str(self.rate_limit_reset),
                    },
                )
            authorization = (headers or {}).get("Authorization")
            if authorization is not None and authorization != GOOD_TOKEN:
                return self._response(401)
            parsed = urlparse(url)
            parts = [part for part in parsed.path.split("/") if part]
            if url.startswith(ARCHIVE):
                # Codeload serves a commit, a branch, a tag or HEAD. Like
                # GitHub, it takes a "/" in a ref raw or encoded as %2F.
                owner, repo = parts[0], parts[1]
                ref = unquote("/".join(parts[3:]))
                repository = self.repositories.get((owner, repo))
                sha = repository.resolve(ref) if repository is not None else None
                signed = parsed.query == "signed"
                if (
                    repository is None
                    or sha is None
                    or (repository.private and not signed)
                ):
                    return self._response(404)
                return self._response(200, repository.tarball(owner, repo, sha))
            if not url.startswith(API) or parts[0] != "repos":
                return self._response(404)
            owner, repo = parts[1], parts[2]
            repository = self.repositories.get((owner, repo))
            if repository is None or (repository.private and authorization is None):
                return self._response(404)
            if len(parts) == 3:
                return self._response(
                    200,
                    json.dumps(
                        {"full_name": f"{owner}/{repo}", "default_branch": "main"}
                    ).encode(),
                )
            kind = parts[3]
            if kind == "commits":
                ref = unquote("/".join(parts[4:]))
                sha = repository.resolve(ref)
                if sha is None:
                    # GitHub answers 422 for a ref that names no commit.
                    return self._response(422)
                return self._response(200, json.dumps({"sha": sha}).encode())
            if kind == "tarball":
                sha = "/".join(parts[4:])
                return self._response(
                    302,
                    headers={
                        "Location": f"{ARCHIVE}/{owner}/{repo}/tar.gz/{sha}?signed"
                    },
                )
            return self._response(404)
        finally:
            with self._lock:
                self.in_flight -= 1


def install_fake_github(monkeypatch: pytest.MonkeyPatch) -> FakeGitHub:
    fake = FakeGitHub()
    monkeypatch.setattr(github, "ssrf_safe_get", fake.get)
    monkeypatch.setattr(github, "GITHUB_API_BASE_URL", API)
    monkeypatch.setattr(github, "GITHUB_ARCHIVE_BASE_URL", ARCHIVE)
    return fake
