import json
from collections.abc import Iterator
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
)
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
def admin(db_session: Session, created_user_ids: list[UUID]) -> User:
    user = make_user(db_session, is_admin=True)
    db_session.commit()
    created_user_ids.append(user.id)
    return user


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = FastAPI()
    register_onyx_exception_handlers(app)
    app.include_router(api.router)
    with TestClient(app) as test_client:
        yield test_client


def _create(db_session: Session, user: User) -> UUID:
    db_session.expire_all()
    fresh = db_session.get(User, user.id)
    assert fresh is not None
    return api.create_marketplace(
        http_request(),
        MarketplaceCreateRequest(
            repository=f"{OWNER}/{REPO}", scope=MarketplaceScope.COMPANY
        ),
        BackgroundTasks(),
        fresh,
        db_session,
    ).id


def _deliver(
    client: TestClient,
    path: str,
    payload: dict[str, object],
    *,
    secret: str,
    event: str = "push",
) -> int:
    body = json.dumps(payload).encode()
    response = client.post(
        path,
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": event,
            "X-Hub-Signature-256": push_signature(secret, body),
        },
    )
    return response.status_code


def _push(ref: str) -> dict[str, object]:
    return {"ref": ref, "repository": {"default_branch": "main"}}


def test_push_to_tracked_branch_syncs(
    db_session: Session,
    admin: User,
    fake_github: FakeGitHub,
    connections: Connections,
    enqueued: list[UUID],
    client: TestClient,
) -> None:
    connections.connected.add(admin.id)
    fake_github.push(OWNER, REPO, plugin_files("tool-a"), private=True)
    marketplace_id = _create(db_session, admin)

    db_session.expire_all()
    marketplace = db_session.get(Marketplace, marketplace_id)
    assert marketplace is not None and marketplace.webhook_id is not None
    assert marketplace.webhook_secret is not None
    hook = fake_github.hooks[marketplace.webhook_id]
    assert hook["repository"] == f"{OWNER}/{REPO}"
    assert hook["events"] == ["push"]
    config = hook["config"]
    assert isinstance(config, dict)
    # Deliver as GitHub does: to the stored URL, signed with the stored secret.
    secret, hook_url = config.get("secret"), config.get("url")
    assert isinstance(secret, str) and isinstance(hook_url, str)
    assert secret == marketplace.webhook_secret.get_value(apply_mask=False)
    url = urlsplit(hook_url)
    assert f"{url.scheme}://{url.netloc}" == WEB_DOMAIN.rstrip("/")
    assert url.path.startswith("/api/")
    path = url.path.removeprefix("/api")
    tenant_id = get_current_tenant_id()
    assert path == f"/marketplaces/github-push/{tenant_id}/{marketplace_id}"
    assert set(synced_plugins(db_session, marketplace_id)) == {"tool-a"}

    fake_github.push(OWNER, REPO, plugin_files("tool-a", "tool-b"), private=True)
    syncs = len(enqueued)

    assert _deliver(client, path, _push("refs/heads/main"), secret="x") == 401
    assert _deliver(client, path, {"zen": "hi"}, secret=secret, event="ping") == 204
    assert _deliver(client, path, _push("refs/heads/dev"), secret=secret) == 204
    other_tenant = path.replace(f"/{tenant_id}/", "/other/")
    assert (
        _deliver(client, other_tenant, _push("refs/heads/main"), secret=secret) == 404
    )
    unknown = path.replace(str(marketplace_id), str(uuid4()))
    assert _deliver(client, unknown, _push("refs/heads/main"), secret=secret) == 404
    assert len(enqueued) == syncs

    assert _deliver(client, path, _push("refs/heads/main"), secret=secret) == 204
    assert len(enqueued) == syncs + 1
    assert set(synced_plugins(db_session, marketplace_id)) == {"tool-a", "tool-b"}

    api.delete_marketplace(http_request(), marketplace_id, admin, db_session)
    assert fake_github.hooks == {}


def test_refused_webhook_keeps_the_marketplace(
    db_session: Session,
    admin: User,
    fake_github: FakeGitHub,
    connections: Connections,
    enqueued: list[UUID],  # noqa: ARG001
) -> None:
    connections.connected.add(admin.id)
    fake_github.hook_create_status = 404
    fake_github.push(OWNER, REPO, plugin_files("tool-a"))
    marketplace_id = _create(db_session, admin)

    detail = api.get_marketplace(http_request(), marketplace_id, admin, db_session)
    assert not detail.sync_on_push
    assert set(synced_plugins(db_session, marketplace_id)) == {"tool-a"}

    fake_github.hook_create_status = 201
    detail = api.replace_marketplace_login(
        http_request(), marketplace_id, BackgroundTasks(), admin, db_session
    )
    assert detail.sync_on_push
    assert len(fake_github.hooks) == 1


def test_deleting_the_owner_deletes_the_hook_of_a_personal_marketplace(
    db_session: Session,
    fake_github: FakeGitHub,
    connections: Connections,
    enqueued: list[UUID],  # noqa: ARG001
    created_user_ids: list[UUID],
) -> None:
    owner = make_user(db_session, is_admin=True)
    db_session.commit()
    created_user_ids.append(owner.id)
    connections.connected.add(owner.id)
    fake_github.push(OWNER, REPO, plugin_files("tool-a"))
    api.create_marketplace(
        http_request(),
        MarketplaceCreateRequest(
            repository=f"{OWNER}/{REPO}", scope=MarketplaceScope.PERSONAL
        ),
        BackgroundTasks(),
        owner,
        db_session,
    )
    assert len(fake_github.hooks) == 1

    db_session.expire_all()
    fresh = db_session.get(User, owner.id)
    assert fresh is not None
    cleanup = delete_user_from_db__no_commit(fresh, db_session)
    db_session.commit()
    finish_user_delete(cleanup)
    assert fake_github.hooks == {}


def test_a_paused_workspace_syncs_no_push(
    db_session: Session,
    admin: User,
    fake_github: FakeGitHub,
    connections: Connections,
    enqueued: list[UUID],
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connections.connected.add(admin.id)
    fake_github.push(OWNER, REPO, plugin_files("tool-a"))
    marketplace_id = _create(db_session, admin)
    db_session.expire_all()
    marketplace = db_session.get(Marketplace, marketplace_id)
    assert marketplace is not None and marketplace.webhook_secret is not None
    secret = marketplace.webhook_secret.get_value(apply_mask=False)
    path = f"/marketplaces/github-push/{get_current_tenant_id()}/{marketplace_id}"
    syncs = len(enqueued)

    monkeypatch.setattr(api, "MULTI_TENANT", True)
    monkeypatch.setattr(api, "_known_tenant", lambda _tenant_id: True)
    monkeypatch.setattr(
        api,
        "fetch_ee_implementation_or_noop",
        lambda _module, name, _default: lambda _tenant_id: name == "is_tenant_gated",
    )
    assert _deliver(client, path, _push("refs/heads/main"), secret=secret) == 402
    assert len(enqueued) == syncs
