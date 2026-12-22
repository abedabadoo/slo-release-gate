from __future__ import annotations

import json
import math
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any


class QueryError(RuntimeError):
    """Telemetry must be treated as unavailable, never as a zero."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never forward credentials to a different location.


@dataclass(frozen=True)
class Sample:
    value: float
    timestamp: float


class PrometheusClient:
    def __init__(self, base_url: str, *, token: str | None = None, timeout: float = 4, attempts: int = 3):
        if not 0 < timeout <= 60 or not 1 <= attempts <= 5:
            raise ValueError("invalid timeout/attempts")
        url = urllib.parse.urlsplit(base_url)
        if url.scheme not in {"http", "https"} or not url.hostname or url.query or url.fragment or url.username or url.password:
            raise ValueError("Prometheus URL must be http(s), without embedded credentials, query or fragment")
        if token and url.scheme != "https" and url.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("bearer tokens require HTTPS except on loopback")
        self.url = base_url.rstrip("/") + "/api/v1/query"
        self.timeout = timeout
        self.attempts = attempts
        self.headers = {"Accept": "application/json"}
        if token:
            self.headers["Authorization"] = f"Bearer {token}"
        self.opener = urllib.request.build_opener(_NoRedirect())

    def query(self, expression: str, at: float) -> Sample:
        params = urllib.parse.urlencode({"query": expression, "time": str(at), "timeout": f"{max(1, int(self.timeout))}s"})
        req = urllib.request.Request(f"{self.url}?{params}", headers=self.headers)
        for attempt in range(self.attempts):
            try:
                with self.opener.open(req, timeout=self.timeout) as response:
                    payload = response.read(1_048_577)
                    if len(payload) > 1_048_576:
                        raise QueryError("response exceeds 1 MiB")
                return self._parse(payload, at)
            except urllib.error.HTTPError as exc:
                retriable = exc.code == 429 or 500 <= exc.code <= 599
                reason = f"HTTP {exc.code}"
                exc.close()
            except (urllib.error.URLError, TimeoutError, socket.timeout) as exc:
                retriable = True
                reason = f"transport error ({type(exc).__name__})"
            if not retriable or attempt + 1 == self.attempts:
                raise QueryError(reason)
            time.sleep(0.15 * 2**attempt)
        raise AssertionError("unreachable")

    @staticmethod
    def _parse(payload: bytes, at: float) -> Sample:
        try:
            obj: Any = json.loads(payload)
            if obj["status"] != "success" or obj.get("warnings") or obj.get("infos"):
                raise QueryError("Prometheus returned an error or query annotations")
            data = obj["data"]
            if data["resultType"] != "vector" or not isinstance(data["result"], list) or len(data["result"]) != 1:
                raise QueryError("expected exactly one instant-vector series")
            ts, value = data["result"][0]["value"]
            ts, value = float(ts), float(value)
            if not math.isfinite(ts) or not math.isfinite(value):
                raise QueryError("non-finite metric")
            if abs(ts - at) > 1.0:
                raise QueryError("unexpected evaluation timestamp")
            return Sample(value, ts)
        except (KeyError, TypeError, ValueError, IndexError, OverflowError, AttributeError) as exc:
            raise QueryError("invalid Prometheus response") from exc
