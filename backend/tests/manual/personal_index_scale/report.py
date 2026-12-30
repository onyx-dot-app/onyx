"""Renders the report of a scale run as Markdown."""

import json
from typing import Any


def _pct(stats: dict[str, Any] | None) -> str:
    if not stats or not stats.get("count"):
        return "-"
    return f"{stats['p50']} / {stats['p95']} / {stats['p99']}"


def render_markdown(report: dict[str, Any]) -> str:
    level = report["level"]
    measures = report["measures"]
    lines = [
        f"# Personal index scale run: {level['name']}",
        "",
        f"{level['users']} users, {level['templates']} templates "
        f"({level['users'] * level['templates']} pairs). {level['purpose']}.",
        "",
        "## What degraded first",
        "",
    ]
    degraded = report.get("degraded_first") or []
    lines += [f"- {item}" for item in degraded] or ["- Nothing passed a mark."]
    if report.get("errors"):
        lines += ["", "## Errors", ""] + [f"- {e}" for e in report["errors"]]

    connect = measures.get("connect")
    if connect:
        lines += [
            "",
            "## Connect",
            "",
            f"{connect['connects']} connects in {connect['total_s']} s "
            f"({connect['per_second']}/s), {connect['failures']} failed. "
            f"Latency p50 / p95 / p99: {_pct(connect['latency_s'])} s.",
        ]
    indexing = measures.get("indexing")
    if indexing:
        lines += [
            "",
            "## Indexing fan-out",
            "",
            f"{indexing['indexed']} of {indexing['pairs']} pairs indexed. All "
            f"indexed {indexing['all_indexed_s']} s after the first connect. "
            f"First success p50 / p95 / p99: "
            f"{_pct(indexing['seconds_from_first_connect'])} s. Attempts: "
            f"{indexing['attempts_by_status']}.",
        ]
    sync = measures.get("metadata_sync")
    if sync:
        lines += [
            "",
            f"Metadata sync: caught up {sync['seconds_after_index']} s after "
            f"the last index ({sync['documents_behind_at_end']} documents "
            f"behind at the end). {sync['distinct_documents']} documents, "
            f"{sync['pair_document_rows']} pair rows.",
        ]
    source = measures.get("source_during_index")
    if source:
        lines += [
            "",
            f"Source during index: {source['requests']} requests, "
            f"{source['content_fetches']} content reads of "
            f"{source['unique_content_files']} files "
            f"({source['reads_per_file']} per file), "
            f"{source['rate_limited']} rate limited, max in flight "
            f"{source['max_inflight']}.",
        ]
    matrix = measures.get("search_matrix") or []
    if matrix:
        lines += [
            "",
            "## Search and re-check",
            "",
            "Latency columns are p50 / p95 / p99 in seconds. Re-check figures "
            "come from the API's re-check log lines.",
            "",
            "| Mock ms | Hits | Rate/s | Phase | Searches | Errors | Empty | Client "
            "latency | Re-check runs | Re-check latency | Over budget | "
            "Cache hit rate | Source checks | Dropped |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- "
            "| --- | --- | --- |",
        ]
        for cell in matrix:
            for phase in ("cold", "warm"):
                result = cell[phase]
                recheck = result.get("recheck") or {}
                lines.append(
                    f"| {cell['mock_latency_ms']:.0f} | {cell['hits']} | "
                    f"{cell['rate_per_s']:g} | {phase} | {result['searches']} | "
                    f"{result['errors']} | {result['empty']} | "
                    f"{_pct(result['client_latency_s'])} | "
                    f"{recheck.get('runs', '-')} | "
                    f"{_pct(recheck.get('latency_s'))} | "
                    f"{recheck.get('over_budget', '-')} | "
                    f"{recheck.get('cache_hit_rate', '-')} | "
                    f"{recheck.get('source_checks', '-')} | "
                    f"{recheck.get('dropped', '-')} |"
                )
    queues = measures.get("celery_queues")
    if queues:
        lines += [
            "",
            "## Celery queues",
            "",
            f"Peak lengths: {json.dumps(queues['peak'])}. At the end: "
            f"{json.dumps(queues['at_end']) if queues['at_end'] else 'empty'}.",
        ]
    prune = measures.get("prune_spread")
    if prune:
        lines += [
            "",
            "## Prune spread",
            "",
            f"First scheduled prunes over one period of {prune['prune_freq_s']} s, "
            f"pairs per tenth: {prune['pairs_per_tenth_of_period']}.",
        ]
    if report.get("not_measured"):
        lines += ["", "## Not measured", ""] + [
            f"- {item}" for item in report["not_measured"]
        ]
    return "\n".join(lines) + "\n"
