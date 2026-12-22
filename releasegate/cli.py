from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .evaluate import evaluate
from .policy import ConfigError, Policy
from .prometheus import PrometheusClient

EXIT = {"PROMOTE": 0, "REJECT": 2, "HOLD": 3}


def _write_atomic(path: Path, text: str) -> None:
    # Never accept promotion if the required evidence failed to persist.
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Evaluate stable vs canary SLOs; fail closed when evidence is missing.")
    p.add_argument("--policy", required=True, type=Path)
    p.add_argument("--prometheus-url", default=os.getenv("PROMETHEUS_URL", "http://127.0.0.1:9090"))
    p.add_argument("--release-id", required=True, help="Immutable release revision/image digest from the caller")
    p.add_argument("--evidence", required=True, type=Path)
    p.add_argument("--canary-start", type=float, required=True, help="Unix timestamp when this release began receiving canary traffic")
    p.add_argument("--at", type=float, help="Unix evaluation cutoff; use for replay, not live promotion")
    p.add_argument("--timeout", type=float, default=4)
    p.add_argument("--attempts", type=int, default=3)
    args = p.parse_args(argv)
    try:
        if not re.fullmatch(r"[A-Za-z0-9_.:@/-]{1,200}", args.release_id):
            raise ConfigError("invalid release ID")
        now = time.time()
        at = now if args.at is None else args.at
        if not math.isfinite(at) or at <= 0 or at > now + 1:
            raise ConfigError("evaluation cutoff must be a valid past Unix timestamp")
        if not math.isfinite(args.canary_start) or not 0 < args.canary_start <= at:
            raise ConfigError("canary start must be a valid Unix timestamp no later than cutoff")
        raw = args.policy.read_bytes()
        policy = Policy.from_bytes(raw)
        client = PrometheusClient(args.prometheus_url, token=os.getenv("PROMETHEUS_TOKEN"), timeout=args.timeout, attempts=args.attempts)
        if at - policy.windows * policy.window_seconds < args.canary_start:
            result = {"decision": "HOLD", "window_results": [], "reason": "CANARY_OBSERVATION_TOO_SHORT"}
        else:
            result = evaluate(policy, client, at, args.release_id)
        evidence = {"schema_version": 1, "gate_version": __version__, "release_id": args.release_id,
                    "policy": policy.name, "policy_sha256": hashlib.sha256(raw).hexdigest(),
                    "generated_at": datetime.now(timezone.utc).isoformat(), "evaluation_cutoff": at, "canary_start": args.canary_start,
                    "mode": "live" if args.at is None else "replay", **result}
        # Replay can produce a retrospective PROMOTE decision, but exit nonzero
        # so replayed history cannot accidentally unlock a live deploy job.
        serialized = json.dumps(evidence, indent=2, sort_keys=True, allow_nan=False) + "\n"
        _write_atomic(args.evidence, serialized)
        print(f"{result['decision']} ({evidence['mode']}) — evidence: {args.evidence}")
        return 3 if args.at is not None and result["decision"] == "PROMOTE" else EXIT[result["decision"]]
    except (ConfigError, OSError, ValueError) as exc:
        print(f"HOLD: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
