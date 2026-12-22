# Release operations guide

## Before deployment

- Set agreed SLO thresholds and baseline comparisons. Changes to selectors and policy are production changes; use code review.
- Verify scrape target labels include the immutable revision and that stable and canary receive representative traffic (not only healthcheck requests). Pre-initialize the 5xx counter series as required by the example. Run a direct Prometheus query to verify all expressions produce one finite value and expected target coverage.
- Pin the evaluator revision/image and use a read-only telemetry credential. Use an outer job timeout; retain the evidence artifact and logs.
- Store the exact canary traffic start as a controller-owned timestamp, not an arbitrary operator-entered approximation.

## During rollout

Run this gate at each traffic increment, after a full observation period. Do not change the stable cohort between evaluations without recording it. Keep the app revision fixed. Use environment-level concurrency/locks in the deployment orchestrator to prevent stale or competing rollout jobs. Gate output is advice to a trusted orchestration workflow, not authority by itself.

### PROMOTE (exit 0)

Verify evidence exists, mode is `live`, revision is the intended immutable revision, policy hash is approved, and cutoff is recent enough for your deployment health model. Advance one step. Establish a new start time and gate the next step.

### REJECT (exit 2)

Freeze promotion and alert the on-call engineer. Inspect findings, service logs, traces, request mix, cohort sizes, and dependencies. If the canary is at fault, use the controller's tested abort/rollback command (e.g. revert a versioned GitOps change). Confirm traffic returns to the known-good version and that error/latency metrics recover. Preserve artifacts for incident review. Do not execute arbitrary rollback commands from a metric response.

### HOLD (exit 3 or any unrecognized nonzero)

Do not promote. Review `reason` or `window_results[].findings`. For missing/stale metrics, look at scrape health and label selectors; for low traffic, collect another complete representative interval. For baseline incidents, suspend rollout and treat the incident independently. For config or evidence-write failure, repair the pipeline. A HOLD is a safety decision, not an automatic instruction to rollback.

## Example CI integration pattern

```bash
set -euo pipefail
python -m releasegate --policy "$POLICY_FILE" --release-id "$REVISION" \
  --canary-start "$TRAFFIC_STARTED_AT" --evidence evidence/decision.json
# Reached only for a successful live evaluation; the deploy job must also
# compare revision/policy, check freshness and own its deployment lock.
# <orchestrator-specific single-step promotion goes here>
```

Artifact upload should be a separate `if: always()` step. A failure at artifact transfer is also a reason to block the promotion job when your audit process requires durable evidence. The gate does not provision or enable any Kubernetes service-account permissions.
