"""Deterministic end-to-end exercise against a local Prometheus API fixture.

The responses are synthetic on purpose; this does not benchmark a live service.
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


@contextmanager
def fixture(scenario: str):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            query = parse_qs(urlsplit(self.path).query)
            expr = query["query"][0]
            at = float(query["time"][0])
            candidate = 'track="canary"' in expr
            if candidate and 'revision="demo-sha-01"' not in expr:
                self.send_error(400)
                return
            amplitude = 1 if not candidate else 1.05 if scenario == "healthy" else 3 if scenario == "regression" else 1
            if "timestamp(up" in expr:
                value = 3
            elif "histogram_quantile" in expr:
                value = 0.2 * amplitude
            elif 'status=~"5.."' in expr:
                value = 2 if not candidate or scenario != "regression" else 60
            else:
                value = 1000 if not candidate or scenario != "low-traffic" else 3
            result = [] if scenario == "missing" and candidate and "histogram_quantile" in expr else [{"metric": {}, "value": [at, str(value)]}]
            content = json.dumps({"status": "success", "data": {"resultType": "vector", "result": result}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        t.join()


def main() -> int:
    for scenario, expected in (("healthy", 0), ("regression", 2), ("low-traffic", 3), ("missing", 3)):
        with fixture(scenario) as address:
            evidence = Path("evidence") / f"{scenario}.json"
            cmd = [sys.executable, "-m", "releasegate", "--policy", "examples/checkout-policy.json", "--prometheus-url", address,
                   "--release-id", "demo-sha-01", "--canary-start", str(time.time() - 1200), "--evidence", str(evidence)]
            completed = subprocess.run(cmd, text=True, capture_output=True, check=False, timeout=30)
            print(f"{scenario:12s}: {completed.stdout.strip()} (exit {completed.returncode})")
            if completed.returncode != expected or not evidence.is_file():
                raise RuntimeError(f"unexpected outcome: {completed.stderr}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
