"""Generate a fixed volume of reporting data."""

import argparse

from onyx.db.engine.sql_engine import SqlEngine
from onyx.db.seeding.chat_history_seeding import seed_chat_history


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed chat history")
    parser.add_argument(
        "--sessions", type=int, default=2048, help="Bulk session count (default 2048)"
    )
    parser.add_argument(
        "--messages",
        type=int,
        default=4,
        help="Bulk messages per session (default 4)",
    )
    parser.add_argument(
        "--days", type=int, default=90, help="Bulk history age in days (default 90)"
    )
    args = parser.parse_args()
    SqlEngine.init_engine(pool_size=1, max_overflow=1)
    seed_chat_history(args.sessions, args.messages, args.days)


if __name__ == "__main__":
    main()
