"""Seed the named user's dev gallery or generate a fixed volume of reporting data."""

import argparse
from typing import Literal

from onyx.db.engine.sql_engine import SqlEngine, get_session_with_current_tenant
from onyx.db.seeding.chat_history_seeding import (
    LOCAL_SEEDING,
    dev_chat_history,
    seed_chat_history,
)
from onyx.db.users import get_user_by_email


def seed_examples(email: str, action: Literal["seed", "clear", "status"]) -> None:
    if not LOCAL_SEEDING:
        raise SystemExit(
            "Demo chats require DEV_MODE=true and a local single-tenant database."
        )
    SqlEngine.init_engine(pool_size=1, max_overflow=1)
    with get_session_with_current_tenant() as db:
        user = get_user_by_email(email, db)
        if user is None:
            raise SystemExit(f"No local account found for {email}")
        state = dev_chat_history(db, user.id, action)
        print(state.model_dump_json())


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed chat history")
    parser.add_argument("--user", help="Existing local account email")
    parser.add_argument("--action", choices=("seed", "clear", "status"))
    parser.add_argument(
        "--sessions", type=int, help="Bulk session count (default 2048)"
    )
    parser.add_argument(
        "--messages", type=int, help="Bulk messages per session (default 4)"
    )
    parser.add_argument(
        "--days", type=int, help="Bulk history age in days (default 90)"
    )
    args = parser.parse_args()
    if args.user is not None:
        if any(n is not None for n in (args.sessions, args.messages, args.days)):
            parser.error("--user cannot be combined with bulk history options")
        seed_examples(args.user, args.action or "seed")
        return
    if args.action is not None:
        parser.error("--action requires --user")
    SqlEngine.init_engine(pool_size=1, max_overflow=1)
    seed_chat_history(
        args.sessions if args.sessions is not None else 2048,
        args.messages if args.messages is not None else 4,
        args.days if args.days is not None else 90,
    )


if __name__ == "__main__":
    main()
