"""Exercise real Prometheus and PromQL using synthetic exporters (Docker Compose)."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", choices=("healthy", "regression"), default="healthy")
    args = parser.parse_args()
    env = dict(os.environ, CANARY_ERROR_PCT="8" if args.scenario == "regression" else "0.2")
    base = ["docker", "compose", "-p", "release-gate-smoke"]
    url = "http://127.0.0.1:19090"
    try:
        subprocess.run(base + ["up", "-d"], check=True, env=env, timeout=180)
        for _ in range(60):
            try:
                with urllib.request.urlopen(url + "/-/ready", timeout=2) as response:
                    if response.status == 200:
                        break
            except OSError:
                time.sleep(1)
        else:
            raise RuntimeError("Prometheus never became ready")
        start = time.time()
        print("Collecting two non-overlapping windows and scrape warmup (80s)...", flush=True)
        time.sleep(80)
        evidence = Path("evidence") / f"prometheus-{args.scenario}.json"
        code = subprocess.run([sys.executable, "-m", "releasegate", "--policy", "examples/smoke-policy.json", "--prometheus-url", url,
                               "--release-id", "demo-sha-01", "--canary-start", str(start), "--evidence", str(evidence)], timeout=60).returncode
        expected = 2 if args.scenario == "regression" else 0
        if code != expected:
            if evidence.exists():
                print(evidence.read_text(), file=sys.stderr)
            raise RuntimeError(f"expected exit {expected}, got {code}")
        return 0
    finally:
        # Scope cleanup to the named demo's project. Avoid --volumes: users may want to examine TSDB data.
        subprocess.run(base + ["down", "--remove-orphans"], env=env, check=False, timeout=120)


if __name__ == "__main__":
    raise SystemExit(main())
