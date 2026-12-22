from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

METRICS = ("requests", "errors", "p95_seconds", "scrape_age_seconds")
VARIANTS = ("stable", "canary")


class ConfigError(ValueError):
    """A configuration that cannot safely be evaluated."""


def _number(value: Any, name: str, minimum: float, maximum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{name}: expected a number")
    try:
        result = float(value)
    except (OverflowError, ValueError) as exc:
        raise ConfigError(f"{name}: number out of range") from exc
    if not math.isfinite(result) or result < minimum or (maximum is not None and result > maximum):
        raise ConfigError(f"{name}: outside permitted range")
    return result


def _fields(value: Any, expected: set[str], name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"{name}: expected an object")
    if set(value) != expected:
        raise ConfigError(f"{name}: missing={sorted(expected-set(value))}, unexpected={sorted(set(value)-expected)}")
    return value


def _integer(value: Any, name: str, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ConfigError(f"{name}: expected integer in [{minimum}, {maximum}]")
    return value


@dataclass(frozen=True)
class Policy:
    name: str
    window_seconds: int
    windows: int
    min_requests: float
    max_error_rate: float
    max_error_delta: float
    max_p95_seconds: float
    max_p95_ratio: float
    max_scrape_age_seconds: float
    queries: dict[str, dict[str, str]]

    @classmethod
    def load(cls, path: Path) -> Policy:
        try:
            return cls.from_bytes(path.read_bytes())
        except (OSError, ValueError) as exc:
            raise ConfigError(f"cannot load policy: {exc}") from exc

    @classmethod
    def from_bytes(cls, data: bytes) -> Policy:
        try:
            return cls.parse(json.loads(data.decode("utf-8"), object_pairs_hook=_unique_keys))
        except (UnicodeError, ValueError) as exc:
            raise ConfigError(f"invalid policy: {exc}") from exc

    @classmethod
    def parse(cls, raw: Any) -> Policy:
        d = _fields(raw, {"name", "window_seconds", "windows", "thresholds", "queries"}, "policy")
        if not isinstance(d["name"], str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", d["name"]):
            raise ConfigError("name: use 1–80 letters, digits, dots, underscores or hyphens")
        window = _integer(d["window_seconds"], "window_seconds", 30, 3600)
        windows = _integer(d["windows"], "windows", 1, 12)
        t = _fields(d["thresholds"], {"min_requests", "max_error_rate", "max_error_delta", "max_p95_seconds", "max_p95_ratio", "max_scrape_age_seconds"}, "thresholds")
        queries = _fields(d["queries"], set(VARIANTS), "queries")
        for variant in VARIANTS:
            queries[variant] = _fields(queries[variant], set(METRICS), f"queries.{variant}")
            for metric, query in queries[variant].items():
                if not isinstance(query, str) or not query.strip() or len(query) > 4096:
                    raise ConfigError(f"queries.{variant}.{metric}: expected non-empty PromQL (max 4096 characters)")
                if metric != "scrape_age_seconds" and "{window}" not in query:
                    raise ConfigError(f"queries.{variant}.{metric}: must contain literal {{window}} placeholder")
                if variant == "canary" and "{release_id}" not in query:
                    raise ConfigError(f"queries.{variant}.{metric}: must contain literal {{release_id}} placeholder")
        return cls(d["name"], window, windows,
                   _number(t["min_requests"], "min_requests", 1),
                   _number(t["max_error_rate"], "max_error_rate", 0, 1),
                   _number(t["max_error_delta"], "max_error_delta", 0, 1),
                   _number(t["max_p95_seconds"], "max_p95_seconds", 0.001),
                   _number(t["max_p95_ratio"], "max_p95_ratio", 1),
                   _number(t["max_scrape_age_seconds"], "max_scrape_age_seconds", 1, window),
                   {v: dict(q) for v, q in queries.items()})


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for k, v in pairs:
        if k in result:
            raise ConfigError(f"duplicate key: {k}")
        result[k] = v
    return result
