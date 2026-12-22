# Design decisions and threat model

## Invariants

1. Only an explicitly successful live evaluation with persisted evidence may exit 0.
2. No samples from before the recorded traffic start are eligible.
3. Compare cohorts with a single cutoff per window. A single trustworthy rejection blocks promotion across all windows; otherwise every window must pass.
4. Missing telemetry is not zero. Low traffic is not health. A healthy deployment is not necessarily a healthy service.
5. The evaluation process has no deployment authority.

## Data flow and failure containment

A trusted deployment controller passes the revision and the first-traffic timestamp to the worker. The worker hashes and validates the policy bytes, builds the eight named queries per window, and requests instant-vector results with the same time parameter. The client permits only one finite series for each query. The decision engine uses unrounded numeric values; formatting happens only in messages. The evidence artifact is written atomically to a temp file in the target directory, synced, and renamed. A write failure returns HOLD rather than unlock a deployment.

With 3 windows, the worker issues 24 instant queries in batches of four. With default per-request timeout 4s/3 attempts, a rough upper bound for connection failures is 3 × 2 batches × (3 × 4s + 0.45s) ≈ 75s excluding scheduling, socket read stalls, and server overhead. Configure a hard outer job deadline (e.g. 2 minutes) to cap pathological runs. Retry 429/5xx or transport failures, not query/schema/client errors. Query concurrency is intentionally low to avoid a thundering herd on the monitoring backend.

## Security boundaries

| Risk | Defense | Remaining responsibility |
|---|---|---|
| Promoting an older/replayed decision | Replay never returns 0; revision, cutoff and policy hash are in evidence | Caller binds artifact to exact immutable deployment and enforces max age |
| Credential exfiltration | Token via environment, TLS for non-loopback, redirects blocked; no token/URL printed in query errors | Protect runner secrets and use a trusted endpoint/network |
| Query injection | Restricted revision identifier, fixed schema, reviewed policy | PromQL is trusted configuration; no untrusted users control it |
| Unavailable/partial telemetry | Missing or ambiguous data holds; warnings/info annotations hold | Validate expected target population and keep scrape metrics complete |
| Unauthorized infrastructure changes | Evaluator only reads Prometheus, writes evidence | Use release-scoped service accounts and reviewed abort mechanisms |
| Tampering with evidence | Policy hash and atomic write | Artifact store immutability/signing and CI identity checks; hash is not a signature |

## Deliberate tradeoffs

- SLOs are per-window thresholds, not multi-burn-rate alerts or statistical significance. With very low traffic, route a safe synthetic load or collect longer rather than reducing the floor arbitrarily. If you need confidence intervals, model independent trials and test with realistic correlated traffic.
- Histogram p95 is bucket-interpolated and approximate. Compare against identical bucket definitions and request mixes. Native histograms need alternate queries.
- A stable/canary split must represent comparable traffic; sticky sessions, changes in geographic mix, retries, and different cache warmth can invalidate comparisons. Analyze by route or region when important.
- `up` tracks discovered targets, not an intended replica set. Production integration should include expected vs observed target counts, rollout health and per-series freshness. Unseen workloads cannot be inferred from `up` alone.
- The checker is stateless; CI supplies a truthful traffic-start time, version label, and authenticated context. For an automated multi-step rollout, re-evaluate after each traffic change with a new observation interval.
- This is a portable Python reference implementation. A Kubernetes controller, larger-scale queueing and distributed decision store are deliberately outside scope.
