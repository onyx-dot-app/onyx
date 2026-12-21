"""One local user's dev workspace, shared by the overlay and ODS."""

import argparse
import json
from datetime import datetime, timezone
from typing import get_args
from uuid import UUID, uuid4, uuid5

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from onyx.auth.permissions import has_global_permission
from onyx.db.engine.sql_engine import SqlEngine, get_session_with_current_tenant
from onyx.db.enums import AccountType, Permission, ScheduledTaskStatus
from onyx.db.models import (
    ChatMessage,
    ChatSession,
    KVStore,
    User,
)
from onyx.db.seeding import chat_history_seeding as gallery
from onyx.db.seeding import environment
from onyx.db.seeding.admin_examples import admin_examples
from onyx.db.seeding.automations import AUTOMATIONS, automation_views
from onyx.db.seeding.catalog import (
    apply_catalog,
    catalog_ids,
    clear_catalog,
)
from onyx.db.seeding.models import (
    DemoCommand,
    DemoRecord,
    MockRun,
    SeedPreset,
    SeedScope,
    WorkspaceSeedRequest,
    WorkspaceSeedState,
)
from onyx.db.seeding.scenarios import (
    apply_scenarios,
    chat_snapshot,
    clear_scenarios,
    scenario_chat_ids,
    scenario_ids,
)
from onyx.db.users import get_user_by_email
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError

SCOPES: tuple[SeedScope, ...] = get_args(SeedScope)
_CREATE = {
    "agents": Permission.ADD_AGENTS,
    "skills": Permission.CREATE_PLUGINS,
    "plugins": Permission.CREATE_PLUGINS,
    "integrations": Permission.CREATE_INTEGRATIONS,
}


class _Preview(BaseModel):
    revision: UUID | None = None
    profiles: dict[str, SeedPreset] = {}
    records: list[DemoRecord] = []
    automation_seeded_at: datetime | None = None
    runs: list[MockRun] = []
    run_chats: dict[str, UUID] = {}
    snapshots: dict[UUID, str] = {}

    @property
    def reports(self) -> set[UUID]:
        return set(self.run_chats.values()) | {run.chat_session_id for run in self.runs}


def require_demo_user(user: User) -> None:
    if user.account_type == AccountType.SERVICE_ACCOUNT:
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Demo workspaces require a personal account.",
        )


def _restore_automation_time(db: Session, user: User, preview: _Preview) -> None:
    # Existing workspaces saved reports and task choices before they saved a
    # schedule anchor. Include soft-deleted reports so repair keeps the timeline.
    if "automations" in preview.profiles and preview.automation_seeded_at is None:
        preview.automation_seeded_at = (
            db.scalar(
                select(func.min(ChatSession.time_created)).where(
                    ChatSession.user_id == user.id,
                    ChatSession.id.in_(preview.run_chats.values()),
                )
            )
            or user.created_at
        )


def _load(db: Session, user: User, *, lock: bool) -> tuple[str, _Preview]:
    if not environment.LOCAL_SEEDING:
        raise ValueError(
            "Workspace demos require DEV_MODE and a local single-tenant database."
        )
    require_demo_user(user)
    if lock:
        db.execute(
            select(1).select_from(User).filter_by(id=user.id).with_for_update()
        ).scalar_one()
    key = f"dev/workspace/{user.id}"
    row = db.get(KVStore, key, populate_existing=lock)
    preview = _Preview.model_validate(row.value) if row else _Preview()
    _restore_automation_time(db, user, preview)
    if not preview.snapshots:
        return key, preview

    # A developer can delete reports and mock chats outside the dev panel.
    active = list(
        db.scalars(
            select(ChatSession.id)
            .where(
                ChatSession.id.in_(preview.snapshots),
                ChatSession.user_id == user.id,
                ChatSession.deleted.is_(False),
            )
            .order_by(
                select(func.min(ChatMessage.id))
                .where(ChatMessage.chat_session_id == ChatSession.id)
                .scalar_subquery()
                .desc()
            )
        )
    )
    preview.snapshots = {chat: preview.snapshots[chat] for chat in active}
    preview.runs = [
        run for run in preview.runs if run.chat_session_id in preview.snapshots
    ]
    preview.run_chats = {
        task: chat
        for task, chat in preview.run_chats.items()
        if chat in preview.snapshots
    }
    return key, preview


def _clear_mock_chats(
    db: Session, user: User, preview: _Preview, scopes: set[str]
) -> list[str]:
    retained = []
    reports = preview.reports
    for chat_id, digest in list(preview.snapshots.items()):
        if ("automations" if chat_id in reports else "chats") not in scopes:
            continue
        chat = db.get(
            ChatSession, chat_id, with_for_update=True, populate_existing=True
        )
        if chat and chat.user_id == user.id and not chat.deleted:
            if chat_snapshot(db, chat_id) == digest:
                chat.deleted = True
            else:
                retained.append(str(chat_id))
        del preview.snapshots[chat_id]
    if "automations" in scopes:
        preview.automation_seeded_at = None
        preview.runs.clear()
        preview.run_chats.clear()
    return retained


def _automation_record(preview: _Preview, key: str) -> DemoRecord:
    # The panel and ODS share the saved pause/resume choice across checkouts.
    for row in preview.records:
        if row.scope == "automations" and row.id == key:
            return row
    task = AUTOMATIONS[key]
    row = DemoRecord(
        scope="automations",
        category="Automations",
        id=key,
        title=task.name,
        detail=task.prompt,
        state="",
    )
    preview.records.append(row)
    return row


def _seed_reports(db: Session, user: User, preview: _Preview) -> None:
    from onyx.db.seeding.mock_turn import run_mock_turn

    for key, task in AUTOMATIONS.items():
        _automation_record(preview, key)
        if key in preview.run_chats:
            continue
        chat_id, _ = run_mock_turn(
            db,
            user,
            title=task.name,
            prompt=task.prompt,
            answer=task.answer,
        )
        db.flush()
        preview.run_chats[key] = chat_id
        preview.snapshots[chat_id] = chat_snapshot(db, chat_id)
    _restore_automation_time(db, user, preview)


def _execute(db: Session, user: User, preview: _Preview, command: DemoCommand) -> None:
    from onyx.db.seeding.mock_turn import run_mock_turn

    if command.action == "sync":
        from onyx.db.seeding.mock_connector import sync_example

        row = next(
            (
                r
                for r in preview.records
                if r.id == command.id and r.category == "Connectors"
            ),
            None,
        )
        if row is None or preview.profiles.get("admin") in (None, "restricted"):
            raise ValueError("This example is unavailable.")
        row.detail = sync_example(row.title)
        row.state = "Parsed locally"
        return
    if command.id == "chat" and command.action == "create":
        title = "Mock LLM"
        prompt = "What can I try in this local chat?"
        answer = "Ask for a **table**, **code**, a **list** or **markdown** to test streaming and replay. This chat uses a local mock model with tools disabled."
    else:
        task = AUTOMATIONS.get(command.id)
        if task is None or preview.profiles.get("automations") in (None, "restricted"):
            raise ValueError("This example is unavailable.")
        if (
            command.action in ("pause", "resume")
            and task.status != ScheduledTaskStatus.COMPLETED
        ):
            row = _automation_record(preview, command.id)
            row.state = "Paused" if command.action == "pause" else "Ready"
            return
        if command.action != "run":
            raise ValueError("Unsupported demo command.")
        title, prompt, answer = task.name, task.prompt, task.answer

    if len(preview.snapshots) - len(preview.run_chats) >= 50:
        raise ValueError("Clear demo chats or automation reports before creating more.")
    started = datetime.now(timezone.utc)
    chat_id, result = run_mock_turn(db, user, title=title, prompt=prompt, answer=answer)
    db.flush()
    preview.snapshots[chat_id] = chat_snapshot(db, chat_id)
    if command.action == "run":
        preview.runs.insert(
            0,
            MockRun(
                task_id=command.id,
                chat_session_id=chat_id,
                summary=result,
                started_at=started,
                finished_at=datetime.now(timezone.utc),
            ),
        )


def workspace_status(db: Session, user: User) -> WorkspaceSeedState:
    _, preview = _load(db, user, lock=False)
    return _status(db, user, preview)


def _status(db: Session, user: User, preview: _Preview) -> WorkspaceSeedState:
    chats = gallery.dev_chat_status(db, user.id)
    ids = {
        **scenario_ids(db, user),
        **catalog_ids(db, user),
        "chats": [str(id_) for id_ in chats.ids],
        "project_chats": [str(id_) for id_ in scenario_chat_ids(db, user)],
    }
    ids["admin"] = [r.id for r in preview.records if r.scope == "admin"]
    ids["automations"] = list(AUTOMATIONS) if "automations" in preview.profiles else []
    # Reset can reuse IDs. Repair can replace IDs without changing the preset
    # or the counts. Bind the panel to both the generation and the live IDs.
    revision = None
    if preview.revision or preview.snapshots or any(ids.values()):
        revision = uuid5(
            user.id,
            json.dumps(
                [str(preview.revision), ids, sorted(map(str, preview.snapshots))],
                sort_keys=True,
            ),
        )
    profiles = preview.profiles.copy()
    if chats.kept == len(chats.ids):
        profiles.pop("chats", None)
    else:
        profiles.setdefault("chats", "populated")
    reports = preview.reports
    return WorkspaceSeedState(
        revision=revision,
        profiles=profiles,
        records=[row for row in preview.records if row.scope == "admin"],
        automations=automation_views(
            profiles["automations"],
            preview.automation_seeded_at,
            datetime.now(timezone.utc),
            {
                row.id: row.state
                for row in preview.records
                if row.scope == "automations"
            },
            preview.run_chats,
            preview.runs,
        )
        if preview.automation_seeded_at and "automations" in profiles
        else [],
        mock_chats=[chat_id for chat_id in preview.snapshots if chat_id not in reports],
        runs=preview.runs,
        ids=ids,
        run_chats=preview.run_chats,
        gallery=chats,
    )


def change_workspace(
    db: Session,
    user: User,
    request: WorkspaceSeedRequest | DemoCommand,
    *,
    allowed: set[Permission] | None = None,
) -> WorkspaceSeedState:
    key, preview = _load(db, user, lock=True)
    retained: dict[str, list[str]] = {}
    # The panel sends the revision it reviewed, including null for an empty
    # workspace. ODS operates on the current state under this lock.
    check_revision = (
        request.action != "create"
        if isinstance(request, DemoCommand)
        else "revision" in request.model_fields_set
    )
    if check_revision and request.revision != _status(db, user, preview).revision:
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            "The demo workspace changed. Review the current examples and try again.",
        )
    if isinstance(request, DemoCommand):
        _execute(db, user, preview, request)
    else:
        selected = SCOPES if request.scope == "all" else (request.scope,)
        clear = request.action == "clear" or request.preset == "empty"
        changed: set[str] = {
            scope
            for scope in selected
            if clear
            or request.action == "reset"
            or preview.profiles.get(scope) not in (None, request.preset)
        }
        writable: set[str] = {
            scope
            for scope in selected
            if scope not in _CREATE
            or (
                has_global_permission(user, _CREATE[scope])
                and (allowed is None or _CREATE[scope] in allowed)
            )
        }
        denied = changed - writable
        if denied:
            tracked = {**catalog_ids(db, user), **scenario_ids(db, user)}
            if any(tracked.get(scope) for scope in denied):
                raise OnyxError(
                    OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
                    "You cannot remove examples in this scope.",
                )
        if changed:
            chats = _clear_mock_chats(db, user, preview, changed)
            retained = clear_scenarios(db, user, changed)
            if chats:
                retained.setdefault("chats", []).extend(chats)
            retained.update(clear_catalog(db, user, changed))
        if not clear:
            apply_catalog(db, user, writable, request.preset)
            db.flush()
            apply_scenarios(db, user, writable, request.preset)
            db.flush()
        if "chats" in selected:
            gallery.change_gallery__no_commit(
                db,
                user.id,
                "clear" if clear else "seed",
                include_renamed=request.include_modified
                and request.action in ("clear", "reset"),
            )
        reset = {
            scope
            for scope in selected
            if scope in changed or scope not in preview.profiles
        }
        preview.records = [row for row in preview.records if row.scope not in reset]
        for scope in selected:
            if clear:
                preview.profiles.pop(scope, None)
            elif scope in reset:
                preview.profiles[scope] = request.preset
                if scope == "admin":
                    preview.records.extend(admin_examples(request.preset))
        if not clear and "automations" in selected:
            _seed_reports(db, user, preview)
        if reset and not clear:
            preview.revision = uuid4()
    if preview.profiles or preview.snapshots:
        db.merge(KVStore(key=key, value=preview.model_dump(mode="json")))
    elif (row_to_delete := db.get(KVStore, key)) is not None:
        db.delete(row_to_delete)
    db.flush()
    result = workspace_status(db, user)
    result.retained = retained
    db.commit()
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user", required=True)
    parser.add_argument("--scope", required=True, choices=(*SCOPES, "all"))
    parser.add_argument("--preset", choices=get_args(SeedPreset), default="populated")
    parser.add_argument(
        "--action", choices=("seed", "clear", "reset", "status"), required=True
    )
    parser.add_argument("--include-modified", action="store_true")
    args = parser.parse_args()
    if not environment.LOCAL_SEEDING:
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
                    scope=args.scope,
                    preset=args.preset,
                    action=args.action,
                    include_modified=args.include_modified,
                ),
            )
        )
        # The original ods seed chats output is consumed by scripts.
        if args.scope == "chats" and args.preset == "populated":
            print(result.gallery.model_dump_json())
        else:
            print(result.model_dump_json())


if __name__ == "__main__":
    main()
