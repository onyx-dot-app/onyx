"""The mock Google Drive server's per-user access controls and call log,
which the personal index end-to-end tests use to change a user's access at
run time and to count what Onyx asked."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from tests.integration.mock_services.mock_google_drive_server.mock_gdrive.app import (
    app,
)

_READONLY = "https://www.googleapis.com/auth/drive.readonly"
_ALICE = "user1@onyx-mock.test"
_BOB = "user2@onyx-mock.test"


@pytest.fixture
def mock() -> Iterator[TestClient]:
    with TestClient(app) as client:
        client.post(
            "/_mock/corpus",
            json={
                "num_users": 3,
                "num_groups": 0,
                "num_shared_drives": 0,
                "files_per_user": 4,
                "share_fraction": 0,
                "shortcut_fraction": 0,
            },
        ).raise_for_status()
        client.patch("/_mock/config", json={"latency": {"enabled": False}})
        for email in (_ALICE, _BOB):
            client.post(
                "/_mock/tokens",
                json={"token": f"t-{email}", "email": email, "scopes": [_READONLY]},
            ).raise_for_status()
        yield client


def _visible(mock: TestClient, email: str) -> set[str]:
    return set(mock.get(f"/_mock/corpus/users/{email}/content-ids").json()["file_ids"])


def _get(mock: TestClient, email: str, file_id: str) -> int:
    return mock.get(
        f"/drive/v3/files/{file_id}", headers={"authorization": f"Bearer t-{email}"}
    ).status_code


def _access(
    mock: TestClient, email: str, file_id: str, access: str, **extra: int
) -> None:
    mock.post(
        "/_mock/access",
        json={"email": email, "file_ids": [file_id], "access": access, **extra},
    ).raise_for_status()


def test_shared_adds_access_and_granted_takes_it_back(mock: TestClient) -> None:
    bob_file = min(_visible(mock, _BOB) - _visible(mock, _ALICE))
    assert _get(mock, _ALICE, bob_file) == 404

    _access(mock, _ALICE, bob_file, "shared")
    assert _get(mock, _ALICE, bob_file) == 200
    assert bob_file in _visible(mock, _ALICE)

    _access(mock, _ALICE, bob_file, "granted")
    assert _get(mock, _ALICE, bob_file) == 404
    assert bob_file not in _visible(mock, _ALICE)


def test_deleted_is_gone_for_everyone(mock: TestClient) -> None:
    alice_file = min(_visible(mock, _ALICE))
    _access(mock, _BOB, alice_file, "deleted")
    assert _get(mock, _ALICE, alice_file) == 404
    assert alice_file not in _visible(mock, _ALICE)


def test_flaky_answers_404_then_the_corpus_answer(mock: TestClient) -> None:
    alice_file = min(_visible(mock, _ALICE))
    _access(mock, _ALICE, alice_file, "flaky", calls=2)
    assert [_get(mock, _ALICE, alice_file) for _ in range(3)] == [404, 404, 200]


@pytest.mark.parametrize(
    ("access", "status"),
    [("unavailable", 503), ("rate_limited", 429), ("forbidden_scope", 403)],
)
def test_faults_answer_only_that_user_about_that_file(
    mock: TestClient, access: str, status: int
) -> None:
    alice_file = min(_visible(mock, _ALICE))
    _access(mock, _ALICE, alice_file, access)
    assert _get(mock, _ALICE, alice_file) == status
    other = min(_visible(mock, _ALICE) - {alice_file})
    assert _get(mock, _ALICE, other) == 200


def test_call_log_and_reset_state(mock: TestClient) -> None:
    alice_file = min(_visible(mock, _ALICE))
    _access(mock, _ALICE, alice_file, "revoked")
    _get(mock, _ALICE, alice_file)
    _get(mock, _BOB, min(_visible(mock, _BOB)))

    calls = mock.get(
        "/_mock/calls", params={"email": _ALICE, "op": "drive.files.get"}
    ).json()["calls"]
    assert calls == [
        {
            "email": _ALICE,
            "op": "drive.files.get",
            "item_id": alice_file,
            "status": 404,
            "signed_in": True,
        }
    ]

    mock.post("/_mock/reset-state").raise_for_status()
    assert mock.get("/_mock/calls").json()["calls"] == []
    # Tokens and access changes are gone; the corpus stays.
    assert _get(mock, _ALICE, alice_file) == 401
    assert alice_file in _visible(mock, _ALICE)


def test_permission_list_follows_access_changes(mock: TestClient) -> None:
    """A permission sync reads what the access controls say."""
    alice_file = min(_visible(mock, _ALICE))

    def emails() -> set[str]:
        response = mock.get(
            f"/drive/v3/files/{alice_file}/permissions",
            params={"fields": "permissions(emailAddress)"},
            headers={"authorization": f"Bearer t-{_ALICE}"},
        )
        response.raise_for_status()
        return {p.get("emailAddress") for p in response.json()["permissions"]}

    assert _BOB not in emails()
    _access(mock, _BOB, alice_file, "shared")
    assert _BOB in emails()
    _access(mock, _BOB, alice_file, "revoked")
    assert _BOB not in emails()
    assert _ALICE in emails()
