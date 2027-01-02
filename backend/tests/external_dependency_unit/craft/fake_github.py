import hashlib
import io
import json
import threading
from typing import Any
from urllib.parse import unquote, urlparse

import pytest
import requests

from onyx.utils import github
from tests.unit.onyx.skills.marketplace_fixtures import tar_archive

API = "https://api.github.fake"
ARCHIVE = "https://codeload.github.fake"
GOOD_TOKEN = "Bearer fake-good-token"
# Reads every repository and is an admin of none.
MEMBER_TOKEN = "Bearer fake-member-token"


def _sha(*parts: bytes) -> str:
    return hashlib.sha1(b"\0".join(parts), usedforsecurity=False).hexdigest()


class FakeRepository:
    def __init__(self, private: bool) -> None:
        self.private = private
        self.refs: dict[str, str] = {}
        self.commits: dict[str, dict[str, bytes]] = {}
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
        # Repository webhooks by id. ``hook_create_status`` other than 201
        # refuses a new one, as GitHub does for a login that is not an admin.
        self.hooks: dict[int, dict[str, Any]] = {}
        self.hook_create_status = 201
        self.hook_update_status = 200
        self.hook_count = 0
        # Hook calls to a renamed repository redirect to its new name.
        self.renamed: dict[tuple[str, str], tuple[str, str]] = {}
        self.pinged: list[int] = []
        # Anonymous commit answers by ref, as GitHub's cache gives them for up
        # to a minute after a push.
        self.stale_heads: dict[str, str] = {}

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
            if authorization not in (None, GOOD_TOKEN, MEMBER_TOKEN):
                return self._response(401)
            parsed = urlparse(url)
            parts = [part for part in parsed.path.split("/") if part]
            if url.startswith(ARCHIVE):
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
                if authorization is None:
                    sha = self.stale_heads.get(ref, sha)
                if sha is None:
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

    def request(
        self, url: str, headers: dict[str, str], method: str, **kwargs: Any
    ) -> requests.Response:
        """The repository hooks API: POST /repos/{o}/{r}/hooks, and PATCH,
        DELETE and POST .../pings of /repos/{o}/{r}/hooks/{id}."""
        if headers.get("Authorization") == MEMBER_TOKEN:
            return self._response(404)
        if headers.get("Authorization") != GOOD_TOKEN:
            return self._response(401)
        _, owner, repo, _, *hook = urlparse(url).path.strip("/").split("/")
        with self._lock:
            if (owner, repo) in self.renamed:
                new_owner, new_repo = self.renamed[owner, repo]
                location = url.replace(f"/{owner}/{repo}/", f"/{new_owner}/{new_repo}/")
                return self._response(307, headers={"Location": location})
            if self.hook_update_status != 200 and method == "PATCH":
                return self._response(self.hook_update_status)
            if method == "DELETE" and hook:
                found = self.hooks.pop(int(hook[0]), None) is not None
                return self._response(204 if found else 404)
            if hook:
                saved = self.hooks.get(int(hook[0]))
                if saved is None:
                    return self._response(404)
                if hook[1:] == ["pings"]:
                    self.pinged.append(int(hook[0]))
                    return self._response(204)
                saved.update(kwargs["json"])
                return self._response(200)
            if self.hook_create_status != 201:
                return self._response(self.hook_create_status)
            self.hook_count += 1
            hook_id = self.hook_count
            self.hooks[hook_id] = {"repository": f"{owner}/{repo}", **kwargs["json"]}
            return self._response(201, json.dumps({"id": hook_id}).encode())


def install_fake_github(monkeypatch: pytest.MonkeyPatch) -> FakeGitHub:
    fake = FakeGitHub()
    monkeypatch.setattr(github, "ssrf_safe_get", fake.get)
    monkeypatch.setattr(github, "ssrf_safe_request", fake.request)
    monkeypatch.setattr(github, "GITHUB_API_BASE_URL", API)
    monkeypatch.setattr(github, "GITHUB_ARCHIVE_BASE_URL", ARCHIVE)
    return fake
