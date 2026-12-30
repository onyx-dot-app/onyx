"""One scale run: seed, connect, index, search, measure."""

import http.cookiejar
import random
import re
import statistics
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import httpx2
from scripts.benchmark_google_drive_connector import start_mock_server
from sqlalchemy import Row, func, select
from tenacity import Retrying, retry_if_result, stop_after_delay, wait_fixed

from onyx.background.celery.apps.client import celery_app
from onyx.background.celery.celery_redis import (
    celery_get_broker_client,
    celery_get_queue_length,
)
from onyx.background.celery.tasks.pruning.tasks import prune_offset
from onyx.configs.constants import PERSONAL_INDEX_DEFAULT_PRUNE_FREQ_S, OnyxCeleryQueues
from onyx.db.engine.sql_engine import SqlEngine, get_session_with_current_tenant
from onyx.db.enums import IndexingStatus
from onyx.db.models import ConnectorCredentialPair, Document, IndexAttempt
from onyx.db.models import DocumentByConnectorCredentialPair as DocByPair
from tests.integration.common_utils import http_client
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.document_index import (
    mark_cc_pair_ids_backfill_complete,
)
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.personal_index_e2e import (
    MockDrive,
    clear_recheck_cache,
    connect_with_sign_in,
    create_drive_integration,
    create_drive_template,
    loopback_oauth_allowed,
    refresh_search_index,
)
from tests.integration.common_utils.reset import (
    reset_cache,
    reset_file_store,
    reset_postgres,
)
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.mock_services.mock_google_drive_server.mock_gdrive.patch_onyx import (
    process_env_for_mock,
)
from tests.manual.personal_index_scale.levels import (
    TEMPLATE_CONFIGS,
    Level,
    corpus_for,
    latency_for,
)
from tests.manual.personal_index_scale.local_stack import LocalOnyx

RECHECK_LINE = re.compile(
    r"Personal index re-check: (\d+) documents, (\d+) cache hits, (\d+) shared "
    r"answers, (\d+) source checks in (\d+) batches, (\d+) dropped, ([\d.]+)s"
)
RECHECK_BUDGET_S = 1.5
QUEUES = sorted(
    {
        value
        for name, value in vars(OnyxCeleryQueues).items()
        if not name.startswith("_") and isinstance(value, str)
    }
)


def wait_until[T](
    read: Callable[[], T], done: Callable[[T], bool], timeout_s: float
) -> T:
    """Reads every 5 s until ``done``; returns the last read, also on a
    timeout, so the report records how far the run got."""
    retrying = Retrying(
        retry=retry_if_result(lambda value: not done(value)),
        stop=stop_after_delay(timeout_s),
        wait=wait_fixed(5),
        retry_error_callback=lambda state: (
            state.outcome.result() if state.outcome else None
        ),
    )
    return retrying(read)


def percentiles(values: list[float]) -> dict[str, float | int]:
    if not values:
        return {"count": 0}
    ordered = sorted(values)

    def at(share: float) -> float:
        return round(ordered[min(len(ordered) - 1, int(share * len(ordered)))], 3)

    return {
        "count": len(ordered),
        "p50": at(0.50),
        "p95": at(0.95),
        "p99": at(0.99),
        "max": round(ordered[-1], 3),
        "mean": round(statistics.fmean(ordered), 3),
    }


class QueueSampler:
    """Reads the length of every Celery queue every ``period_s``."""

    def __init__(self, period_s: float = 2.0) -> None:
        self.period_s = period_s
        self.samples: list[dict[str, Any]] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=10)

    def _loop(self) -> None:
        broker = celery_get_broker_client(celery_app)
        start = time.monotonic()
        while not self._stop.is_set():
            lengths = {}
            for queue in QUEUES:
                try:
                    lengths[queue] = celery_get_queue_length(queue, broker)
                except Exception:  # noqa: BLE001 - a missed sample is not fatal
                    continue
            self.samples.append({"t": round(time.monotonic() - start, 1), **lengths})
            self._stop.wait(self.period_s)

    def summary(self) -> dict[str, Any]:
        peaks: dict[str, int] = {}
        for sample in self.samples:
            for queue, length in sample.items():
                if queue != "t" and length > peaks.get(queue, 0):
                    peaks[queue] = length
        last = self.samples[-1] if self.samples else {}
        return {
            "peak": dict(sorted(peaks.items(), key=lambda kv: -kv[1])),
            "at_end": {q: n for q, n in last.items() if q != "t" and n},
            "samples": len(self.samples),
        }


class ApiLog:
    """Reads the re-check summary lines that the API wrote since a mark."""

    def __init__(self, path: Path | None) -> None:
        self.path = path

    def mark(self) -> int:
        if self.path is None or not self.path.exists():
            return 0
        return self.path.stat().st_size

    def recheck_since(self, offset: int) -> dict[str, Any] | None:
        if self.path is None:
            return None
        with self.path.open("rb") as log:
            log.seek(offset)
            text = log.read().decode(errors="replace")
        runs = [tuple(map(float, m.groups())) for m in RECHECK_LINE.finditer(text)]
        if not runs:
            return {"runs": 0}
        documents = sum(r[0] for r in runs)
        hits = sum(r[1] for r in runs)
        elapsed = [r[6] for r in runs]
        return {
            "runs": len(runs),
            "documents": int(documents),
            "cache_hits": int(hits),
            "shared_answers": int(sum(r[2] for r in runs)),
            "source_checks": int(sum(r[3] for r in runs)),
            "dropped": int(sum(r[5] for r in runs)),
            "cache_hit_rate": round(hits / documents, 3) if documents else None,
            "latency_s": percentiles(elapsed),
            "over_budget": sum(1 for e in elapsed if e >= RECHECK_BUDGET_S),
        }


def _no_cookies_client() -> httpx2.Client:
    """Each request carries its user's cookie header. A shared cookie jar
    would send the last login's cookie with requests that have none."""
    jar = http.cookiejar.CookieJar(
        policy=http.cookiejar.DefaultCookiePolicy(allowed_domains=[])
    )
    return httpx2.Client(
        transport=http_client.RetryingTransport(),
        timeout=httpx2.Timeout(120.0, connect=10.0),
        cookies=jar,
    )


class Scenario:
    def __init__(
        self,
        *,
        level: Level,
        files_per_user: int,
        seed: int,
        report_dir: Path,
        connect_concurrency: int,
        latencies_ms: list[float],
        search_rates: list[float],
        search_seconds: float,
        hits: list[int],
        index_timeout_s: float,
    ) -> None:
        self.level = level
        self.files_per_user = files_per_user
        self.seed = seed
        self.report_dir = report_dir
        self.connect_concurrency = connect_concurrency
        self.latencies_ms = latencies_ms
        self.search_rates = search_rates
        self.search_seconds = search_seconds
        self.hits = hits
        self.index_timeout_s = index_timeout_s
        self.report: dict[str, Any] = {
            "level": level.model_dump(),
            "settings": {
                "files_per_user": files_per_user,
                "seed": seed,
                "connect_concurrency": connect_concurrency,
                "latencies_ms": latencies_ms,
                "search_rates": search_rates,
                "search_seconds": search_seconds,
                "hits": hits,
            },
            "measures": {},
            # Plan section 5.3 measures that this version does not run yet.
            "not_measured": [
                "Template edit fan-out",
                "Mass revocation (revoke tasks, pending keys, cleanup rate)",
                "Hidden-document cap and exclusion set cap",
                "Token refresh storm (N tokens expire together)",
                "Postgres statement times (pg_stat_statements)",
                "Chunk ACL growth of the company-wide file",
                "Admin API times (template detail, status page)",
                "Beat loop time",
            ],
            "errors": [],
        }

    # -- run -----------------------------------------------------------------

    def run(
        self,
        *,
        launch_local: bool,
        api_port: int,
        mock_url: str | None,
        mock_internal_url: str | None,
        api_log: Path | None,
    ) -> dict[str, Any]:
        SqlEngine.init_engine(pool_size=20, max_overflow=10)
        mock_process: subprocess.Popen[bytes] | None = None
        onyx: LocalOnyx | None = None
        sampler = QueueSampler()
        http_client.set_test_client(_no_cookies_client())
        try:
            if launch_local:
                # reset_all() also stops the tasks of the integration test
                # workers, which do not run here.
                reset_postgres()
                reset_cache()
                reset_file_store()
                mark_cc_pair_ids_backfill_complete()
                mock_process, mock_url = start_mock_server(
                    {"latency": {"enabled": False}}
                )
                onyx = LocalOnyx(
                    self.report_dir, process_env_for_mock(mock_url), api_port
                )
                onyx.start()
                api_log = onyx.api_log
            assert mock_url is not None
            self.log = ApiLog(api_log)
            if api_log is None:
                self.report["not_measured"].append(
                    "Re-check latency and cache hits: no API log (read the "
                    "'Personal index re-check' lines in Loki)"
                )
            with httpx.Client(base_url=mock_url, timeout=120) as mock_http:
                # The integration's URLs are the ones the API server reaches.
                drive = MockDrive(mock_internal_url or mock_url, mock_http)
                sampler.start()
                self._run_with(drive)
        except Exception as error:
            self.report["errors"].append(f"{type(error).__name__}: {error}")
            raise
        finally:
            sampler.stop()
            self.report["measures"]["celery_queues"] = sampler.summary()
            self.report["degraded_first"] = self._degraded_first()
            if onyx is not None:
                onyx.stop()
            if mock_process is not None:
                mock_process.terminate()
                mock_process.wait(timeout=30)
            http_client.set_test_client(None)
        return self.report

    def _run_with(self, drive: MockDrive) -> None:
        corpus = corpus_for(self.level, self.files_per_user, self.seed)
        drive.regenerate(corpus)
        drive.configure(
            {"latency": {"enabled": False}, "oauth": {"access_token_lifetime_s": 3600}}
        )
        summary = drive.http.get("/_mock/corpus/summary").json()
        self.report["corpus"] = {
            key: summary[key] for key in ("users", "folders", "content_files")
        }
        emails = [e for e in summary["user_emails"] if e != summary["admin_email"]]
        emails = emails[: self.level.users]

        admin = UserManager.create(name="admin_user")
        with loopback_oauth_allowed(admin):
            integration_id = create_drive_integration(admin, drive)
            templates = [
                create_drive_template(
                    admin,
                    integration_id,
                    name=f"scale-drive-{i}",
                    config=TEMPLATE_CONFIGS[i % len(TEMPLATE_CONFIGS)],
                )
                for i in range(self.level.templates)
            ]
            users = self._create_users(len(emails))
            readers = list(zip(users, emails, strict=True))
            drive.http.post("/_mock/stats/reset").raise_for_status()
            pairs = self._connect(readers, templates, drive)
            self._wait_for_index(pairs)
            self._wait_for_metadata_sync(pairs)
            self._indexing_reads(drive)
            self._searches(readers, drive)
            self._prune_spread([pair for pair, _ in pairs])

    # -- phases --------------------------------------------------------------

    def _create_users(self, count: int) -> list[DATestUser]:
        with ThreadPoolExecutor(self.connect_concurrency) as pool:
            return list(
                pool.map(
                    lambda i: UserManager.create(name=f"scale_user_{i:05d}"),
                    range(count),
                )
            )

    def _connect(
        self,
        readers: list[tuple[DATestUser, str]],
        templates: list[int],
        drive: MockDrive,
    ) -> list[tuple[int, int]]:
        """Each user connects each template: connect, the mock's consent and
        the callback. Returns (pair ID, template ID) for each connect."""
        durations: list[float] = []
        failures: list[str] = []
        pairs: list[tuple[int, int]] = []
        lock = threading.Lock()

        def connect(user: DATestUser, email: str, template_id: int) -> None:
            start = time.monotonic()
            try:
                pair_id = connect_with_sign_in(user, template_id, drive, email)
            except Exception as error:  # noqa: BLE001 - counted, then reported
                with lock:
                    failures.append(f"{email} template {template_id}: {error}")
                return
            with lock:
                durations.append(time.monotonic() - start)
                pairs.append((pair_id, template_id))

        start = time.monotonic()
        with ThreadPoolExecutor(self.connect_concurrency) as pool:
            futures = [
                pool.submit(connect, user, email, template_id)
                for template_id in templates
                for user, email in readers
            ]
            for future in futures:
                future.result()
        total = time.monotonic() - start
        self.connect_started = start
        self.report["measures"]["connect"] = {
            "connects": len(futures),
            "failures": len(failures),
            "failure_samples": failures[:5],
            "total_s": round(total, 1),
            "per_second": round(len(durations) / total, 2) if total else None,
            "latency_s": percentiles(durations),
        }
        return pairs

    def _wait_for_index(self, pairs: list[tuple[int, int]]) -> None:
        pair_ids = [pair for pair, _ in pairs]
        first_success: dict[int, float] = {}

        def read() -> Sequence[Row[tuple[int, IndexingStatus, int]]]:
            with get_session_with_current_tenant() as db_session:
                rows = db_session.execute(
                    select(
                        IndexAttempt.connector_credential_pair_id,
                        IndexAttempt.status,
                        func.count(),
                    )
                    .where(IndexAttempt.connector_credential_pair_id.in_(pair_ids))
                    .group_by(
                        IndexAttempt.connector_credential_pair_id, IndexAttempt.status
                    )
                ).all()
            now = time.monotonic() - self.connect_started
            for pair_id, status, _ in rows:
                if status == IndexingStatus.SUCCESS and pair_id not in first_success:
                    first_success[pair_id] = now
            return rows

        rows = wait_until(
            read, lambda _: len(first_success) == len(pair_ids), self.index_timeout_s
        )
        attempts: dict[str, int] = {}
        for _, status, count in rows:
            attempts[status.value] = attempts.get(status.value, 0) + count
        times = list(first_success.values())
        self.report["measures"]["indexing"] = {
            "pairs": len(pair_ids),
            "indexed": len(first_success),
            "not_indexed_after_timeout": len(pair_ids) - len(first_success),
            "attempts_by_status": attempts,
            "seconds_from_first_connect": percentiles(times),
            "all_indexed_s": round(max(times), 1) if times else None,
        }

    def _wait_for_metadata_sync(self, pairs: list[tuple[int, int]]) -> None:
        """A file that another pair indexed first gets the user's access
        through the metadata sync. Waits until no document of the pairs is
        behind."""
        pair_ids = [pair for pair, _ in pairs]
        start = time.monotonic()

        def read() -> int:
            with get_session_with_current_tenant() as db_session:
                return (
                    db_session.scalar(
                        select(func.count(func.distinct(Document.id)))
                        .join(DocByPair, DocByPair.id == Document.id)
                        .join(
                            ConnectorCredentialPair,
                            (
                                ConnectorCredentialPair.connector_id
                                == DocByPair.connector_id
                            )
                            & (
                                ConnectorCredentialPair.credential_id
                                == DocByPair.credential_id
                            ),
                        )
                        .where(ConnectorCredentialPair.id.in_(pair_ids))
                        .where(Document.last_modified.is_not(None))
                        .where(
                            Document.last_synced.is_(None)
                            | (Document.last_synced < Document.last_modified)
                        )
                    )
                    or 0
                )

        behind = wait_until(read, lambda count: count == 0, self.index_timeout_s)
        refresh_search_index()
        with get_session_with_current_tenant() as db_session:
            rows = db_session.scalar(
                select(func.count())
                .select_from(DocByPair)
                .join(
                    ConnectorCredentialPair,
                    (ConnectorCredentialPair.connector_id == DocByPair.connector_id)
                    & (
                        ConnectorCredentialPair.credential_id == DocByPair.credential_id
                    ),
                )
                .where(ConnectorCredentialPair.id.in_(pair_ids))
            )
            documents = db_session.scalar(
                select(func.count(func.distinct(DocByPair.id)))
                .join(
                    ConnectorCredentialPair,
                    (ConnectorCredentialPair.connector_id == DocByPair.connector_id)
                    & (
                        ConnectorCredentialPair.credential_id == DocByPair.credential_id
                    ),
                )
                .where(ConnectorCredentialPair.id.in_(pair_ids))
            )
        self.report["measures"]["metadata_sync"] = {
            "seconds_after_index": round(time.monotonic() - start, 1),
            "documents_behind_at_end": behind,
            "pair_document_rows": rows,
            "distinct_documents": documents,
        }

    def _indexing_reads(self, drive: MockDrive) -> None:
        stats = drive.http.get("/_mock/stats").json()
        unique = stats["unique_content_files"]
        self.report["measures"]["source_during_index"] = {
            "requests": stats["requests"],
            "rate_limited": stats["rate_limited"],
            "unique_content_files": unique,
            "content_fetches": stats["content_fetches"],
            "reads_per_file": (
                round(stats["content_fetches"] / unique, 2) if unique else None
            ),
            "max_inflight": stats["max_inflight"],
            "statuses": stats["statuses"],
        }

    def _queries(
        self, readers: list[tuple[DATestUser, str]], drive: MockDrive
    ) -> list[tuple[DATestUser, str]]:
        """Up to 5 queries per user: the names of files the user can see."""
        rng = random.Random(self.seed)
        queries: list[tuple[DATestUser, str]] = []
        for user, email in readers:
            files = sorted(drive.visible_files(email))
            queries.extend(
                (user, drive.file_name(file_id))
                for file_id in rng.sample(files, min(5, len(files)))
            )
        rng.shuffle(queries)
        return queries

    def _search_once(self, user: DATestUser, query: str, hits: int) -> dict[str, Any]:
        start = time.monotonic()
        response = client.post(
            f"{API_SERVER_URL}/search/send-search-message",
            json={"search_query": query, "num_hits": hits},
            headers=user.headers,
        )
        elapsed = time.monotonic() - start
        if response.status_code != 200:
            return {"ok": False, "s": elapsed, "status": response.status_code}
        body = response.json()
        return {
            "ok": body.get("error") is None,
            "s": elapsed,
            "docs": len(body.get("search_docs", [])),
        }

    def _search_phase(
        self, searches: list[tuple[DATestUser, str]], hits: int, rate: float
    ) -> dict[str, Any]:
        """Open loop: search i starts at i / rate seconds."""
        mark = self.log.mark()
        start = time.monotonic()
        futures: list[Future[dict[str, Any]]] = []
        with ThreadPoolExecutor(max(4, min(64, int(rate * 8)))) as pool:
            for i, (user, query) in enumerate(searches):
                delay = start + i / rate - time.monotonic()
                if delay > 0:
                    time.sleep(delay)  # test-flakes: allow open-loop search pacing
                futures.append(pool.submit(self._search_once, user, query, hits))
            results = [future.result() for future in futures]
        # The API writes the re-check line before it answers.
        return {
            "searches": len(results),
            "errors": sum(1 for r in results if not r["ok"]),
            "empty": sum(1 for r in results if r["ok"] and not r.get("docs")),
            "client_latency_s": percentiles([r["s"] for r in results if r["ok"]]),
            "recheck": self.log.recheck_since(mark),
        }

    def _searches(
        self, readers: list[tuple[DATestUser, str]], drive: MockDrive
    ) -> None:
        queries = self._queries(readers, drive)
        matrix: list[dict[str, Any]] = []
        for latency_ms in self.latencies_ms:
            drive.configure({"latency": latency_for(latency_ms)})
            for hits in self.hits:
                for rate in self.search_rates:
                    count = max(1, int(rate * self.search_seconds))
                    searches = [queries[i % len(queries)] for i in range(count)]
                    clear_recheck_cache()
                    cold = self._search_phase(searches, hits, rate)
                    warm = self._search_phase(searches, hits, rate)
                    matrix.append(
                        {
                            "mock_latency_ms": latency_ms,
                            "hits": hits,
                            "rate_per_s": rate,
                            "cold": cold,
                            "warm": warm,
                        }
                    )
        drive.configure({"latency": {"enabled": False}})
        self.report["measures"]["search_matrix"] = matrix

    def _prune_spread(self, pair_ids: list[int]) -> None:
        """When each user pair's first scheduled prune comes due, as a share
        of the prune period after its connect."""
        with get_session_with_current_tenant() as db_session:
            pairs = db_session.scalars(
                select(ConnectorCredentialPair).where(
                    ConnectorCredentialPair.id.in_(pair_ids)
                )
            ).all()
            due: list[datetime] = []
            freq = PERSONAL_INDEX_DEFAULT_PRUNE_FREQ_S
            for pair in pairs:
                freq = pair.connector.prune_freq or PERSONAL_INDEX_DEFAULT_PRUNE_FREQ_S
                due.append(
                    pair.credential.time_created
                    + timedelta(seconds=freq)
                    + prune_offset(pair.id, freq)
                )
        if not due:
            return
        first = min(due)
        bins = [0] * 10
        for when in due:
            share = (when - first).total_seconds() / freq
            bins[min(9, int(share * 10))] += 1
        self.report["measures"]["prune_spread"] = {
            "prune_freq_s": freq,
            "first_due": first.astimezone(timezone.utc).isoformat(),
            "pairs_per_tenth_of_period": bins,
        }

    # -- verdict -------------------------------------------------------------

    def _degraded_first(self) -> list[str]:
        """What degraded, with the symptom a user sees. Ordered as the run
        found it."""
        measures = self.report["measures"]
        found: list[str] = []
        connect = measures.get("connect", {})
        if connect.get("failures"):
            found.append(
                f"Connect failed {connect['failures']} times: users see an error "
                "after the Google consent screen"
            )
        indexing = measures.get("indexing", {})
        if indexing.get("not_indexed_after_timeout"):
            found.append(
                f"{indexing['not_indexed_after_timeout']} pairs never indexed: "
                "users see the Indexing state with no results"
            )
        sync = measures.get("metadata_sync", {})
        if sync.get("documents_behind_at_end"):
            found.append(
                "Metadata sync did not catch up: shared files stay missing "
                "for some of their readers"
            )
        reads = measures.get("source_during_index", {}).get("reads_per_file")
        if reads and reads > 1.5:
            found.append(f"Each shared file was read {reads} times during index")
        if measures.get("source_during_index", {}).get("rate_limited"):
            found.append("The mock rate-limited the indexing (Drive quota)")
        for cell in measures.get("search_matrix", []):
            warm = cell["warm"].get("recheck") or {}
            p95 = warm.get("latency_s", {}).get("p95")
            label = (
                f"latency {cell['mock_latency_ms']:.0f} ms, {cell['hits']} hits, "
                f"{cell['rate_per_s']:g}/s"
            )
            if p95 is not None and p95 > RECHECK_BUDGET_S:
                found.append(
                    f"Warm re-check p95 {p95}s over the {RECHECK_BUDGET_S}s budget "
                    f"at {label}: results missing with UNKNOWN notices"
                )
            for phase in ("cold", "warm"):
                result = cell[phase]
                recheck = result.get("recheck") or {}
                if recheck.get("over_budget"):
                    found.append(
                        f"{recheck['over_budget']} {phase} re-checks reached the "
                        f"{RECHECK_BUDGET_S}s budget at {label}, "
                        f"{recheck['dropped']} documents dropped: results missing "
                        "with UNKNOWN notices"
                    )
                if result["errors"]:
                    found.append(f"{result['errors']} search errors ({phase}, {label})")
        at_end = measures.get("celery_queues", {}).get("at_end")
        if at_end:
            found.append(f"Queues not drained at the end: {at_end}")
        return found
