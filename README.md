# SLO Release Gate

**Progressive delivery should earn promotion, not just survive a pipeline.**

A standalone, fail-closed release gate that evaluates a new service revision against a stable baseline using Prometheus telemetry. It distinguishes an actual regression from insufficient evidence, makes promotion conditional on multiple complete observation windows, and writes auditable decision evidence. This is an independent reference implementation, not exported employer code or a claim of production deployment.

```text
                 deploy canary / begin traffic
                              |
              record revision + traffic start
                              |
        +---------------------v---------------------+
        | release-gate          validated policy    |
        | 3 non-overlapping windows                 |
        |  fixed evaluation timestamps              |
        +----------+----------------------+---------+
                   |                      |
             Prometheus API       atomic JSON evidence
             stable vs canary     revision / policy hash
                   |                      |
            +------v----------------------v---------+
            | PROMOTE (0) | REJECT (2) | HOLD (3)   |
            +---------------------------------------+
                         CI/CD owns the action
```

## Why this exists

A deployment can be healthy at the pod level while increasing request errors or latency. An HTTP health check, single point-in-time dashboard, or brief regression test is not enough to decide whether a rollout is safe. The gate combines absolute SLO limits, baseline-relative limits, minimum traffic and instrumentation checks. A bad or unknown signal never produces a successful live promotion exit code.

| Decision | Meaning | Caller behavior |
|---|---|---|
| `PROMOTE` / 0 | Every complete window passed; evidence written | Advance a single rollout step for this revision |
| `REJECT` / 2 | A trustworthy window breached a canary absolute/relative limit | Stop; invoke the orchestrator's reviewed abort procedure |
| `HOLD` / 3 | Missing, stale, malformed, contradictory, low-volume, or insufficiently old telemetry; unhealthy baseline; configuration/evidence failure | Stop. Investigate or wait for another complete analysis |

The gate does not mutate infrastructure. GitOps or the deployment controller owns promotion/rollback; this prevents the evaluator from acquiring cluster-admin rights. A replay cannot exit successfully even if its historical decision is `PROMOTE`.

## Run locally

Requires Python 3.11+; no runtime third-party packages. From the repository root:

```bash
make test
make demo
```

The fast demo uses a deterministic local HTTP fixture implementing the Prometheus instant-vector API. It exercises the production client, policy evaluator, CLI exits and atomic evidence persistence. These are simulated service metrics, not live deployment results.

Expected outcomes:

```text
healthy     : PROMOTE (exit 0)
regression  : REJECT  (exit 2)
low-traffic : HOLD    (exit 3)
missing     : HOLD    (exit 3)
```

For an integration against **real Prometheus** and synthetic scrape targets (Docker + Compose required):

```bash
python3 -m scripts.live_smoke --scenario healthy
python3 -m scripts.live_smoke --scenario regression
```

Each run starts a local Compose stack, collects ~80 seconds of data and evaluates actual PromQL. The default policy uses three five-minute windows; the smoke policy uses two thirty-second windows just to keep the exercise short. The Docker stack is illustrative; it consumes no cloud resources. It was not executed in the initial local environment because Docker was unavailable; the CI workflow includes both scenarios. The demo container tags are versioned but not digest-pinned; pin and review images before adapting them for production.

## Evaluate a real canary

1. Expose metrics with a `job`, `track` and immutable `revision` label (the canary revision must correspond to the exact image/config being promoted).
2. Ensure the `http_requests_total` counter contains an initialized series for 5xx errors, and expose a classic `http_request_duration_seconds` histogram. Customize the query set to your instrumentation. Missing error counters are **not** assumed to be zero.
3. Record the time when that revision actually starts receiving canary traffic. Keep the stable and canary cohorts meaningful/comparable.
4. Use a read-only Prometheus endpoint. Run only after the full observation interval has elapsed:

```bash
export PROMETHEUS_URL=https://prometheus.example.internal
# Set PROMETHEUS_TOKEN via your CI secret mechanism if required.
python3 -m releasegate \
  --policy examples/checkout-policy.json \
  --release-id "$IMMUTABLE_REVISION" \
  --canary-start "$CANARY_TRAFFIC_START_UNIX" \
  --evidence evidence/decision.json
```

Upload `decision.json` even on failed/held executions. Guard any promotion job on a zero gate exit, an exact matching revision and an adequately fresh decision. Never swallow the exit with `|| true` or mark the gate `continue-on-error`. Restrict who can change policies. See [operating guide](docs/operations.md).

### Example policy (illustrative, tune for your SLO)

| Signal | Threshold |
|---|---:|
| Window | 5 minutes × 3 |
| Requests (each cohort/window) | ≥ 200 |
| Canary error rate | ≤ 1.0% |
| Canary error rate minus stable | ≤ 0.5 percentage points |
| Canary p95 latency | ≤ 500 ms |
| Canary / stable p95 | ≤ 1.25× |
| Scrape age | ≤ 45 s |

A breach in any eligible window blocks promotion, including one surrounded by healthy windows. An unhealthy stable cohort prevents relative approval, while a measured absolute canary breach is still a rejection. The gate uses historical non-overlapping intervals anchored to one cutoff; if any would precede the recorded canary traffic start, it holds without querying.

## Engineering notes

- Prometheus instant queries use explicit equal evaluation timestamps, validate cardinality, finite numeric values and annotated responses. Request retries are bounded and only transient HTTP/transport errors retry. Redirects are rejected to avoid forwarding credentials. HTTP tokens require HTTPS outside loopback.
- Queries expand only schema-controlled `{window}` and a restricted revision identifier. The policy must be trusted, version-controlled and reviewed. Every canary expression must reference the revision placeholder; validation does not parse or prove PromQL selector semantics.
- Decision artifacts include the actual policy SHA-256, immutable revision, canary start, cutoff, mode, values, decision and per-window finding codes. Artifacts are not signed; integrity depends on the CI artifact store and access control.
- Query concurrency is bounded; no background daemons or mutable deployment credentials. Runtime uses the standard library.
- `up` freshness is an exporter reachability proxy, not a guarantee that all expected replicas exist or have valid request metrics. Empty/multi-series/malformed data fails closed. `min_requests` is an operational sample floor, not a statistical confidence interval; the relative comparison is only meaningful for comparable cohorts.

See [architecture and threat model](docs/design.md), [operations](docs/operations.md), [sample policy](examples/checkout-policy.json), and [tests](tests/test_gate.py).

## Reference material

- [Prometheus HTTP API](https://prometheus.io/docs/prometheus/latest/querying/api/)
- [Prometheus histograms](https://prometheus.io/docs/practices/histograms/)

## License

MIT
