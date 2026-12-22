from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from typing import Protocol

from .policy import METRICS, VARIANTS, Policy
from .prometheus import QueryError, Sample


class QueryClient(Protocol):
    def query(self, expression: str, at: float) -> Sample: ...


@dataclass(frozen=True)
class Finding:
    code: str
    detail: str
    disposition: str


@dataclass(frozen=True)
class Window:
    at: float
    values: dict[str, dict[str, float | None]]
    findings: list[Finding]
    decision: str


def verdict(findings: list[Finding]) -> str:
    if any(f.disposition == "REJECT" for f in findings):
        return "REJECT"
    if findings:
        return "HOLD"
    return "PROMOTE"


def assess(policy: Policy, values: dict[str, dict[str, float | None]]) -> list[Finding]:
    findings: list[Finding] = []
    eligible = True
    for v in VARIANTS:
        x = values[v]
        for key in METRICS:
            value = x[key]
            if value is None or not math.isfinite(value) or value < 0:
                findings.append(Finding("METRIC_INVALID", f"{v}.{key} missing or invalid", "HOLD"))
                eligible = False
        if any(x[k] is None or not math.isfinite(x[k]) or x[k] < 0 for k in METRICS):
            continue
        # All values now numeric and nonnegative.
        if x["errors"] > x["requests"]:
            findings.append(Finding("COUNTER_INCONSISTENT", f"{v} errors exceed requests", "HOLD"))
            eligible = False
        if x["requests"] < policy.min_requests:
            findings.append(Finding("LOW_TRAFFIC", f"{v}: {x['requests']:.1f} requests < {policy.min_requests:g}", "HOLD"))
            eligible = False
        if x["scrape_age_seconds"] > policy.max_scrape_age_seconds:
            findings.append(Finding("STALE_SCRAPE", f"{v}: scrape age {x['scrape_age_seconds']:.1f}s", "HOLD"))
            eligible = False
        if x["p95_seconds"] <= 0:
            findings.append(Finding("HISTOGRAM_INVALID", f"{v}: p95 must be positive; check instrumentation", "HOLD"))
            eligible = False
    if not eligible:
        return findings
    s, c = values["stable"], values["canary"]
    er_s, er_c = s["errors"] / s["requests"], c["errors"] / c["requests"]
    if er_c > policy.max_error_rate:
        findings.append(Finding("CANARY_ERROR_SLO", f"canary error rate {er_c:.4%} exceeds {policy.max_error_rate:.4%}", "REJECT"))
    if c["p95_seconds"] > policy.max_p95_seconds:
        findings.append(Finding("CANARY_LATENCY_SLO", f"canary p95 {c['p95_seconds']:.3f}s exceeds {policy.max_p95_seconds:.3f}s", "REJECT"))
    # Treat an unhealthy reference as unsafe to promote. Do not blame canary solely
    # for a comparison to an already incident-affected baseline.
    if er_s > policy.max_error_rate or s["p95_seconds"] > policy.max_p95_seconds:
        findings.append(Finding("BASELINE_UNHEALTHY", "stable exceeds an absolute SLO; investigate incident", "HOLD"))
        return findings
    if er_c - er_s > policy.max_error_delta:
        findings.append(Finding("ERROR_REGRESSION", f"error-rate delta {(er_c-er_s):.4%} exceeds budget {policy.max_error_delta:.4%}", "REJECT"))
    if c["p95_seconds"] / s["p95_seconds"] > policy.max_p95_ratio:
        findings.append(Finding("LATENCY_REGRESSION", f"canary/stable p95 ratio {c['p95_seconds']/s['p95_seconds']:.2f} exceeds {policy.max_p95_ratio:g}", "REJECT"))
    return findings


def evaluate(policy: Policy, client: QueryClient, at: float, release_id: str) -> dict:
    results: list[Window] = []
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="prom-query") as pool:
        # Non-overlapping historical windows, oldest first, same cutoff per query.
        for n in reversed(range(policy.windows)):
            cutoff = at - n * policy.window_seconds
            values: dict[str, dict[str, float | None]] = {v: {} for v in VARIANTS}
            errors: list[Finding] = []
            jobs = {(v, m): pool.submit(client.query, policy.queries[v][m].replace("{window}", f"{policy.window_seconds}s").replace("{release_id}", release_id), cutoff)
                    for v in VARIANTS for m in METRICS}
            for (v, m), future in jobs.items():
                try:
                    values[v][m] = future.result().value
                except QueryError as exc:
                    values[v][m] = None
                    errors.append(Finding("QUERY_UNAVAILABLE", f"{v}.{m}: {exc}", "HOLD"))
            findings = errors + assess(policy, values)
            results.append(Window(cutoff, values, findings, verdict(findings)))
    decisions = {w.decision for w in results}
    decision = "REJECT" if "REJECT" in decisions else "HOLD" if "HOLD" in decisions else "PROMOTE"
    return {"decision": decision, "window_results": [asdict(w) for w in results]}
