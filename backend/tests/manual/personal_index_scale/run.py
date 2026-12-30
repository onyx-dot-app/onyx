"""Personal index scale harness. See README.md.

A run seeds the mock Drive server with one account per user, adds one Drive
integration and M templates, signs N users in through Onyx's real OAuth
routes, waits for every user pair to index, then runs searches at a list of
mock latencies and search rates. It writes report.json and report.md in the
report directory.

With ``--launch-local`` the harness starts the mock, the API server, the
Celery workers and beat itself, against the Postgres, Redis, OpenSearch and
file store of the environment (an isolated ``ods`` stack). Without it, it
uses ``--api-url`` and ``--mock-url`` of a deployment whose API server and
workers already route Google calls to that mock (mock sitecustomize), and
the Postgres and Redis of the environment (for example a port-forward).
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

from tests.manual.personal_index_scale.levels import LEVELS


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--level", choices=sorted(LEVELS), default="L1")
    parser.add_argument("--users", type=int, help="Override the users of the level")
    parser.add_argument(
        "--templates", type=int, help="Override the templates of the level"
    )
    parser.add_argument("--files-per-user", type=int, default=200)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument(
        "--launch-local",
        action="store_true",
        help="Reset the isolated stack's data and start the mock, API and workers",
    )
    parser.add_argument("--api-url", help="Without --launch-local: the API URL")
    parser.add_argument("--mock-url", help="Without --launch-local: the mock URL")
    parser.add_argument(
        "--mock-internal-url",
        help="The mock URL as the API server reaches it (default: --mock-url)",
    )
    parser.add_argument("--api-log", help="Without --launch-local: the API log")
    parser.add_argument("--connect-concurrency", type=int, default=8)
    parser.add_argument(
        "--latencies-ms",
        default="50,200,800",
        help="Mock latencies of the re-check matrix",
    )
    parser.add_argument("--search-rates", default="1,5", help="Searches per second")
    parser.add_argument("--search-seconds", type=float, default=20)
    parser.add_argument("--hits", default="10,50", help="Result set sizes")
    parser.add_argument("--index-timeout-s", type=float, default=3600)
    parser.add_argument(
        "--report-dir",
        default=str(Path.cwd() / "personal_index_scale_reports"),
    )
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    level = LEVELS[args.level].model_copy()
    if args.users:
        level.users = args.users
    if args.templates:
        level.templates = args.templates
    report_dir = Path(args.report_dir) / time.strftime(f"{level.name}-%Y%m%d-%H%M%S")
    report_dir.mkdir(parents=True)

    from tests.manual.personal_index_scale.local_stack import (
        free_port,
        refuse_shared_stack,
    )

    refuse_shared_stack()
    if args.launch_local:
        api_port = free_port()
        os.environ["API_SERVER_HOST"] = "127.0.0.1"
        os.environ["API_SERVER_PORT"] = str(api_port)
    else:
        if not args.api_url or not args.mock_url:
            sys.exit("Give --api-url and --mock-url, or --launch-local")
        api = urlparse(args.api_url)
        os.environ["API_SERVER_PROTOCOL"] = api.scheme
        os.environ["API_SERVER_HOST"] = api.hostname or ""
        os.environ["API_SERVER_PORT"] = str(api.port or 443)
        api_port = 0

    # API_SERVER_URL of the test helpers comes from the environment at import.
    from tests.manual.personal_index_scale.scenario import Scenario

    scenario = Scenario(
        level=level,
        files_per_user=args.files_per_user,
        seed=args.seed,
        report_dir=report_dir,
        connect_concurrency=args.connect_concurrency,
        latencies_ms=[float(v) for v in args.latencies_ms.split(",") if v],
        search_rates=[float(v) for v in args.search_rates.split(",") if v],
        search_seconds=args.search_seconds,
        hits=[int(v) for v in args.hits.split(",") if v],
        index_timeout_s=args.index_timeout_s,
    )
    report = scenario.run(
        launch_local=args.launch_local,
        api_port=api_port,
        mock_url=args.mock_url,
        mock_internal_url=args.mock_internal_url,
        api_log=Path(args.api_log) if args.api_log else None,
    )
    (report_dir / "report.json").write_text(json.dumps(report, indent=2))
    from tests.manual.personal_index_scale.report import render_markdown

    (report_dir / "report.md").write_text(render_markdown(report))
    print(f"Report: {report_dir}")


if __name__ == "__main__":
    main()
