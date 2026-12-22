"""Synthetic monotonic telemetry exporter for the isolated Compose demo."""
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

START = time.monotonic()
ERROR_PCT = float(os.getenv("ERROR_PCT", "0.2"))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path != "/metrics":
            self.send_error(404)
            return
        count = int((time.monotonic() - START) * 100)
        errors = int(count * ERROR_PCT / 100)
        lines = [
            "# TYPE http_requests_total counter",
            f'http_requests_total{{status="200"}} {count - errors}',
            f'http_requests_total{{status="500"}} {errors}',
            "# TYPE http_request_duration_seconds histogram",
        ]
        for upper, fraction in (("0.05", 0.15), ("0.1", 0.7), ("0.25", 0.98), ("0.5", 1), ("+Inf", 1)):
            lines.append(f'http_request_duration_seconds_bucket{{le="{upper}"}} {int(count * fraction)}')
        lines += [f"http_request_duration_seconds_sum {count * 0.115}", f"http_request_duration_seconds_count {count}"]
        body = ("\n".join(lines) + "\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
