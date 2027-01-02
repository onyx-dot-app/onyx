import json
from datetime import timedelta
from unittest.mock import MagicMock
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import pytest
from fastapi import BackgroundTasks, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from onyx.configs.app_configs import WEB_DOMAIN
from onyx.db.models import Marketplace, User
from onyx.db.users import delete_user_from_db__no_commit, finish_user_delete
from onyx.error_handling.exceptions import register_onyx_exception_handlers
from onyx.server.features.skill import marketplace_api as api
from onyx.server.features.skill.marketplace_models import (
    MarketplaceCreateRequest,
    MarketplaceScope,
    SyncOnPush,
)
from onyx.skills.marketplace import push_webhook, sync
from onyx.skills.marketplace.push_webhook import push_signature
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.craft.db_helpers import make_user
from tests.external_dependency_unit.craft.fake_github import FakeGitHub
from tests.external_dependency_unit.craft.marketplace.helpers import (
    OWNER,
    REPO,
    Connections,
    http_request,
    plugin_files,
    synced_plugins,
)


@pytest.fixture
def admin(
    db_session: Session, created_user_ids: list[UUID], connections: Connections
) -> User:
    user = make_user(db_session, is_admin=True)
    db_session.commit()
    created_user_ids.append(user.id)
    connections.connected.add(user.id)
    return user


def _create(
    db_session: Session, user: User, scope: MarketplaceScope = MarketplaceScope.COMPANY
) -> UUID:
    db_session.expire_all()
    request = MarketplaceCreateRequest(repository=f"{OWNER}/{REPO}", scope=scope)
    return api.create_marketplace(
        http_request(), request, BackgroundTasks(), user, db_session
    ).id


def _state(db_session: Session, user: User, marketplace_id: UUID) -> SyncOnPush:
    db_session.expire_all()
    return api.get_marketplace(
        http_request(), marketplace_id, user, db_session
    ).sync_on_push


def _deliver(path: str, ref: str, secret: str, event: str = "push") -> int:
    app = FastAPI()
    register_onyx_exception_handlers(app)
    app.include_router(api.router)
    body = json.dumps({"ref": ref, "repository": {"default_branch": "main"}}).encode()
    headers = {
        "X-GitHub-Event": event,
        "X-Hub-Signature-256": push_signature(secret, body),
    }
    return TestClient(app).post(path, content=body, headers=headers).status_code


def test_push_to_tracked_branch_syncs(
    db_session: Session,
    admin: User,
    fake_github: FakeGitHub,
    enqueued: list[UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_github.push(OWNER, REPO, plugin_files("tool-a"), private=True)
    marketplace_id = _create(db_session, admin)
    marketplace = db_session.get(Marketplace, marketplace_id)
    assert marketplace is not None and marketplace.webhook_secret is not None
    assert marketplace.webhook_id is not None
    hook = fake_github.hooks[marketplace.webhook_id]
    assert fake_github.pinged == [marketplace.webhook_id]
    assert hook["repository"] == f"{OWNER}/{REPO}" and hook["events"] == ["push"]
    # Deliver as GitHub does: to the stored URL, signed with the stored secret.
    secret, url = hook["config"]["secret"], hook["config"]["url"]
    assert secret == marketplace.webhook_secret.get_value(apply_mask=False)
    assert url.startswith(f"{WEB_DOMAIN.rstrip('/')}/api/")
    path = urlsplit(url).path.removeprefix("/api")
    tenant_id = get_current_tenant_id()
    assert path == f"/marketplaces/github-push/{tenant_id}/{marketplace_id}"

    old = fake_github.repositories[OWNER, REPO].refs["HEAD"]
    fake_github.push(OWNER, REPO, plugin_files("tool-a", "tool-b"), private=True)
    syncs = len(enqueued)
    assert _state(db_session, admin, marketplace_id) is SyncOnPush.WAITING
    assert _deliver(path, "refs/heads/main", "wrong") == 401
    assert _state(db_session, admin, marketplace_id) is SyncOnPush.WAITING
    assert _deliver(path, "refs/heads/main", secret, event="ping") == 204
    assert _state(db_session, admin, marketplace_id) is SyncOnPush.ON
    assert _deliver(path, "refs/heads/dev", secret) == 204
    assert _deliver(path.replace(tenant_id, "other"), "refs/heads/main", secret) == 404
    unknown = path.replace(str(marketplace_id), str(uuid4()))
    assert _deliver(unknown, "refs/heads/main", secret) == 404
    assert len(enqueued) == syncs

    # A push whose task is lost waits on the row for the timed check.
    with monkeypatch.context() as broker_down:
        broker_down.setattr(
            sync, "enqueue_marketplace_sync", MagicMock(side_effect=RuntimeError)
        )
        with pytest.raises(RuntimeError):
            _deliver(path, "refs/heads/main", secret)
    db_session.expire_all()
    assert marketplace.webhook_pushed_at is not None

    # GitHub's cache can still give an anonymous caller the old commit.
    fake_github.repositories[OWNER, REPO].private = False
    fake_github.stale_heads["HEAD"] = old
    assert _deliver(path, "refs/heads/main", secret) == 204
    assert len(enqueued) == syncs + 1
    assert set(synced_plugins(db_session, marketplace_id)) == {"tool-a", "tool-b"}
    assert marketplace.webhook_pushed_at is None

    # The public route has no workspace for the API gate, so it checks itself.
    with monkeypatch.context() as gated:
        gated.setattr(api, "MULTI_TENANT", True)
        gated.setattr(api, "_known_tenant", lambda _tenant_id: True)
        gated.setattr(
            api,
            "fetch_ee_implementation_or_noop",
            lambda _module, name, _default: lambda _id: name == "is_tenant_gated",
        )
        assert _deliver(path, "refs/heads/main", secret) == 402
    assert len(enqueued) == syncs + 1

    api.delete_marketplace(http_request(), marketplace_id, admin, db_session)
    assert fake_github.hooks == {}


def test_refused_webhook_keeps_the_marketplace(
    db_session: Session,
    admin: User,
    fake_github: FakeGitHub,
    enqueued: list[UUID],  # noqa: ARG001
) -> None:
    fake_github.hook_create_status = 404
    fake_github.push(OWNER, REPO, plugin_files("tool-a"))
    marketplace_id = _create(db_session, admin)
    assert _state(db_session, admin, marketplace_id) is SyncOnPush.OFF
    assert set(synced_plugins(db_session, marketplace_id)) == {"tool-a"}

    fake_github.hook_create_status = 201
    detail = api.replace_marketplace_login(
        http_request(), marketplace_id, BackgroundTasks(), admin, db_session
    )
    assert detail.sync_on_push is SyncOnPush.WAITING and len(fake_github.hooks) == 1

    # GitHub pings a new webhook at once; no delivery after a minute means
    # that GitHub cannot reach the URL.
    marketplace = db_session.get(Marketplace, marketplace_id)
    assert marketplace is not None and marketplace.webhook_created_at is not None
    marketplace.webhook_created_at -= timedelta(minutes=2)
    db_session.commit()
    assert _state(db_session, admin, marketplace_id) is SyncOnPush.UNREACHABLE


def test_replace_login_repairs_the_webhook(
    db_session: Session,
    admin: User,
    fake_github: FakeGitHub,
    enqueued: list[UUID],  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_github.push(OWNER, REPO, plugin_files("tool-a"))
    marketplace_id = _create(db_session, admin)

    def replace_login() -> int:
        db_session.expire_all()
        api.replace_marketplace_login(
            http_request(), marketplace_id, BackgroundTasks(), admin, db_session
        )
        db_session.expire_all()
        marketplace = db_session.get(Marketplace, marketplace_id)
        assert marketplace is not None and marketplace.webhook_id is not None
        return marketplace.webhook_id

    [first] = fake_github.hooks
    secret = fake_github.hooks[first]["config"]["secret"]
    monkeypatch.setattr(push_webhook, "WEB_DOMAIN", "https://new.example.com")
    assert replace_login() == first and list(fake_github.hooks) == [first]
    config = fake_github.hooks[first]["config"]
    assert config["url"].startswith("https://new.example.com/")
    assert config["secret"] == secret

    fake_github.hooks.clear()
    second = replace_login()
    assert second != first and list(fake_github.hooks) == [second]

    # A GitHub error says nothing about the webhook, so no second one is made.
    fake_github.hook_update_status = 502
    assert replace_login() == second and list(fake_github.hooks) == [second]
    fake_github.hook_update_status = 200

    fake_github.renamed[OWNER, REPO] = (OWNER, "new-name")
    monkeypatch.setattr(push_webhook, "WEB_DOMAIN", "https://newer.example.com")
    assert replace_login() == second
    url = fake_github.hooks[second]["config"]["url"]
    assert url.startswith("https://newer.example.com/")

    # GitHub answers 404 to a login that is not an admin: the webhook stays.
    fake_github.hooks.clear()
    fake_github.hook_create_status = 404
    assert replace_login() == second


def test_deleting_the_owner_deletes_the_hook_of_a_personal_marketplace(
    db_session: Session,
    admin: User,
    fake_github: FakeGitHub,
    enqueued: list[UUID],  # noqa: ARG001
) -> None:
    fake_github.push(OWNER, REPO, plugin_files("tool-a"))
    _create(db_session, admin, MarketplaceScope.PERSONAL)
    assert len(fake_github.hooks) == 1

    db_session.expire_all()
    owner = db_session.get(User, admin.id)
    assert owner is not None
    cleanup = delete_user_from_db__no_commit(owner, db_session)
    db_session.commit()
    finish_user_delete(cleanup)
    assert fake_github.hooks == {}


@pytest.mark.parametrize("connected", [False, True])
def test_delete_uses_the_login_that_saved_the_hook(
    db_session: Session,
    admin: User,
    created_user_ids: list[UUID],
    connections: Connections,
    fake_github: FakeGitHub,
    enqueued: list[UUID],  # noqa: ARG001
    connected: bool,
) -> None:
    fake_github.push(OWNER, REPO, plugin_files("tool-a"))
    marketplace_id = _create(db_session, admin)
    other = make_user(db_session, is_admin=True)
    db_session.commit()
    created_user_ids.append(other.id)
    if connected:
        connections.members.add(other.id)

    api.replace_marketplace_login(
        http_request(), marketplace_id, BackgroundTasks(), other, db_session
    )
    assert len(fake_github.hooks) == 1
    api.delete_marketplace(http_request(), marketplace_id, other, db_session)
    assert fake_github.hooks == {}


def test_delete_falls_back_to_the_current_login(
    db_session: Session,
    admin: User,
    created_user_ids: list[UUID],
    connections: Connections,
    fake_github: FakeGitHub,
    enqueued: list[UUID],  # noqa: ARG001
) -> None:
    fake_github.push(OWNER, REPO, plugin_files("tool-a"))
    marketplace_id = _create(db_session, admin)
    other = make_user(db_session, is_admin=True)
    db_session.commit()
    created_user_ids.append(other.id)
    api.replace_marketplace_login(
        http_request(), marketplace_id, BackgroundTasks(), other, db_session
    )
    # The first login lost its admin access, and the current one has it.
    connections.members.add(admin.id)
    connections.connected.add(other.id)
    api.delete_marketplace(http_request(), marketplace_id, other, db_session)
    assert fake_github.hooks == {}


def test_a_hook_that_cannot_be_saved_is_deleted(
    db_session: Session,
    admin: User,
    fake_github: FakeGitHub,
    enqueued: list[UUID],  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_github.push(OWNER, REPO, plugin_files("tool-a"))
    with monkeypatch.context() as database_down:
        database_down.setattr(
            api,
            "set_marketplace_webhook__no_commit",
            MagicMock(side_effect=RuntimeError("database down")),
        )
        with pytest.raises(RuntimeError, match="database down"):
            _create(db_session, admin)
    assert fake_github.hook_count == 1 and fake_github.hooks == {}
