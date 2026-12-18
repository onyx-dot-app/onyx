"""One local user's dev workspace, shared by the overlay and ODS."""

import argparse
from typing import get_args

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.auth.permissions import has_global_permission
from onyx.db.engine.sql_engine import SqlEngine, get_session_with_current_tenant
from onyx.db.enums import Permission
from onyx.db.models import KVStore, User
from onyx.db.seeding import chat_history_seeding as gallery
from onyx.db.seeding.catalog import apply_catalog, catalog_ids, clear_catalog
from onyx.db.seeding.models import (
    DemoRecord,
    DemoTransition,
    SeedPreset,
    SeedScope,
    SeedState,
    WorkspaceSeedRequest,
    WorkspaceSeedState,
)
from onyx.db.seeding.scenarios import (
    apply_scenarios,
    clear_scenarios,
    scenario_chat_ids,
    scenario_ids,
)
from onyx.db.seeding.simulation import examples, simulate
from onyx.db.users import get_user_by_email

SCOPES: tuple[SeedScope, ...] = get_args(SeedScope)
_CREATE = {
    "agents": Permission.ADD_AGENTS,
    "skills": Permission.CREATE_PLUGINS,
    "plugins": Permission.CREATE_PLUGINS,
    "integrations": Permission.CREATE_INTEGRATIONS,
}


class _Preview(BaseModel):
    profiles: dict[str, SeedPreset] = {}
    records: list[DemoRecord] = []
    history: list[str] = []


def _load(db: Session, user: User, *, lock: bool) -> tuple[str, _Preview]:
    if not gallery.LOCAL_SEEDING:
        raise ValueError(
            "Workspace demos require DEV_MODE and a local single-tenant database."
        )
    if lock:
        db.execute(
            select(1).select_from(User).filter_by(id=user.id).with_for_update()
        ).scalar_one()
    key = f"dev/workspace/{user.id}"
    row = db.get(KVStore, key, populate_existing=lock)
    return key, _Preview.model_validate(row.value) if row else _Preview()


def _sync_gallery(preview: _Preview, chats: SeedState) -> None:
    # The chat-only CLI also manages the gallery independently of the overlay.
    if chats.kept == len(chats.ids):
        preview.profiles.pop("chats", None)
        preview.records = [r for r in preview.records if r.scope != "chats"]
    elif "chats" not in preview.profiles:
        preview.profiles["chats"] = "populated"
        preview.records.extend(examples("chats", "populated"))


def workspace_status(db: Session, user: User) -> WorkspaceSeedState:
    _, preview = _load(db, user, lock=False)
    chats = gallery.dev_chat_status(db, user.id)
    ids = {
        **scenario_ids(db, user),
        **catalog_ids(db, user),
        "chats": [str(id_) for id_ in chats.ids],
    }
    for scope in ("admin", "automations"):
        ids[scope] = [r.id for r in preview.records if r.scope == scope]
    _sync_gallery(preview, chats)
    return WorkspaceSeedState(
        **preview.model_dump(),
        ids=ids,
        run_chats=scenario_chat_ids(db, user),
        gallery=chats,
    )


def change_workspace(
    db: Session,
    user: User,
    request: WorkspaceSeedRequest | DemoTransition,
    *,
    allowed: set[Permission] | None = None,
) -> WorkspaceSeedState:
    key, preview = _load(db, user, lock=True)
    if isinstance(request, DemoTransition):
        if not any(
            row.id == request.id and row.scope != "chats" for row in preview.records
        ):
            _sync_gallery(preview, gallery.dev_chat_status(db, user.id))
        preview.records = simulate(preview.records, request)
        row = next(item for item in preview.records if item.id == request.id)
        preview.history = [
            f"{row.title} · {request.action} → {row.state}",
            *preview.history[:19],
        ]
    else:
        selected = SCOPES if request.scope == "all" else (request.scope,)
        clear = request.action == "clear" or request.preset == "empty"
        changed: set[str] = {
            scope
            for scope in selected
            if clear or preview.profiles.get(scope) not in (None, request.preset)
        }
        if changed:
            clear_scenarios(db, user, changed)
            db.flush()
            clear_catalog(db, user, changed)
            db.flush()
        if not clear:
            # Role previews never confer real write access. A user without the
            # grant still gets the in-memory presentation of that collection.
            writable: set[str] = {
                scope
                for scope in selected
                if scope not in _CREATE
                or (
                    has_global_permission(user, _CREATE[scope])
                    and (allowed is None or _CREATE[scope] in allowed)
                )
            }
            apply_catalog(db, user, writable, request.preset)
            db.flush()
            apply_scenarios(db, user, writable, request.preset)
            db.flush()
        if "chats" in selected:
            gallery.change_gallery__no_commit(db, user.id, "clear" if clear else "seed")
        reset = {
            scope
            for scope in selected
            if clear or preview.profiles.get(scope) != request.preset
        }
        preview.records = [row for row in preview.records if row.scope not in reset]
        if reset:
            preview.history = []
        for scope in selected:
            if clear:
                preview.profiles.pop(scope, None)
            elif scope in reset:
                preview.profiles[scope] = request.preset
                preview.records.extend(examples(scope, request.preset))
    if preview.profiles:
        db.merge(KVStore(key=key, value=preview.model_dump(mode="json")))
    elif (row_to_delete := db.get(KVStore, key)) is not None:
        db.delete(row_to_delete)
    db.flush()
    result = workspace_status(db, user)
    db.commit()
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user", required=True)
    parser.add_argument("--scope", required=True, choices=(*SCOPES, "all"))
    parser.add_argument("--preset", choices=get_args(SeedPreset), default="populated")
    parser.add_argument("--action", choices=("seed", "clear", "status"), required=True)
    args = parser.parse_args()
    if not gallery.LOCAL_SEEDING:
        parser.error(
            "Workspace demos require DEV_MODE and a local single-tenant database."
        )
    SqlEngine.init_engine(pool_size=1, max_overflow=1)
    with get_session_with_current_tenant() as db:
        user = get_user_by_email(args.user, db)
        if user is None:
            parser.error(f"No local account found for {args.user}")
        result = (
            workspace_status(db, user)
            if args.action == "status"
            else change_workspace(
                db,
                user,
                WorkspaceSeedRequest(
                    scope=args.scope, preset=args.preset, action=args.action
                ),
            )
        )
        print(result.model_dump_json())


if __name__ == "__main__":
    main()
