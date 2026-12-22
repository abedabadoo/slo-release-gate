import copy
import json
import math
import tempfile
import time
import unittest
from pathlib import Path

from releasegate.cli import main
from releasegate.evaluate import assess, evaluate, verdict
from releasegate.policy import ConfigError, Policy
from releasegate.prometheus import PrometheusClient, QueryError, Sample
from scripts.demo import fixture

EXAMPLE = Path("examples/checkout-policy.json")
POLICY = Policy.load(EXAMPLE)


def metrics(stable=None, canary=None):
    healthy = {"requests": 1000.0, "errors": 2.0, "p95_seconds": 0.2, "scrape_age_seconds": 5.0}
    return {"stable": healthy | (stable or {}), "canary": healthy | (canary or {})}


class PolicyTests(unittest.TestCase):
    def test_load(self):
        self.assertEqual(POLICY.windows, 3)
        self.assertEqual(POLICY.window_seconds, 300)

    def test_bad_policy_fields(self):
        raw = json.loads(EXAMPLE.read_text())
        for change in ({"foo": "bar"}, {"windows": 0}, {"windows": True}, {"window_seconds": 10}):
            with self.subTest(change=change), self.assertRaises(ConfigError):
                Policy.parse(raw | change)

    def test_bad_thresholds(self):
        for value in (-1, 1.01, True, math.inf, math.nan, "0.17"):
            with self.subTest(value=value), self.assertRaises(ConfigError):
                raw = json.loads(EXAMPLE.read_text())
                raw["thresholds"]["max_error_rate"] = value
                Policy.parse(raw)

    def test_revision_selector_required(self):
        raw = json.loads(EXAMPLE.read_text())
        raw["queries"]["canary"]["requests"] = raw["queries"]["stable"]["requests"]
        with self.assertRaises(ConfigError):
            Policy.parse(raw)

    def test_duplicate_keys(self):
        with self.assertRaises(ConfigError):
            Policy.from_bytes(b'{"name":"one","name":"two"}')


class DecisionTests(unittest.TestCase):
    def check(self, values, decision, code=None):
        findings = assess(POLICY, values)
        self.assertEqual(verdict(findings), decision, findings)
        if code:
            self.assertIn(code, [f.code for f in findings])

    def test_healthy(self):
        self.check(metrics(), "PROMOTE")

    def test_absolute_error(self):
        self.check(metrics(canary={"errors": 25}), "REJECT", "CANARY_ERROR_SLO")

    def test_absolute_latency(self):
        self.check(metrics(canary={"p95_seconds": 0.6}), "REJECT", "CANARY_LATENCY_SLO")

    def test_relative_error(self):
        self.check(metrics(canary={"errors": 8}), "REJECT", "ERROR_REGRESSION")

    def test_relative_latency(self):
        self.check(metrics(canary={"p95_seconds": 0.27}), "REJECT", "LATENCY_REGRESSION")

    def test_low_traffic(self):
        self.check(metrics(canary={"requests": 40, "errors": 0}), "HOLD", "LOW_TRAFFIC")

    def test_invalid_counter(self):
        self.check(metrics(canary={"errors": 1021}), "HOLD", "COUNTER_INCONSISTENT")

    def test_missing_metric(self):
        self.check(metrics(canary={"errors": None}), "HOLD", "METRIC_INVALID")

    def test_stale(self):
        self.check(metrics(stable={"scrape_age_seconds": 70}), "HOLD", "STALE_SCRAPE")

    def test_invalid_histogram(self):
        self.check(metrics(canary={"p95_seconds": 0}), "HOLD", "HISTOGRAM_INVALID")

    def test_baseline_incident(self):
        self.check(metrics(stable={"errors": 30}), "HOLD", "BASELINE_UNHEALTHY")

    def test_baseline_incident_and_canary_failure(self):
        self.check(metrics(stable={"errors": 50}, canary={"errors": 60}), "REJECT", "CANARY_ERROR_SLO")

    def test_exact_error_boundary(self):
        self.check(metrics(stable={"errors": 5}, canary={"errors": 10}), "PROMOTE")

    def test_nonfinite(self):
        self.check(metrics(canary={"p95_seconds": math.nan}), "HOLD", "METRIC_INVALID")


class PrometheusTests(unittest.TestCase):
    def test_timestamp_and_value(self):
        sample = PrometheusClient._parse(b'{"status":"success","data":{"resultType":"vector","result":[{"value":[100,"7.5"]}]}}', 100)
        self.assertEqual(sample, Sample(7.5, 100))

    def test_bad_shapes(self):
        for result in ([], [{"value": [100,"2"]}, {"value": [100,"3"]}], [{"value": [100,"NaN"]}], [{"value": [100,"+Inf"]}], [{"value": [90,"5"]}], [{}]):
            with self.subTest(result=result), self.assertRaises(QueryError):
                PrometheusClient._parse(json.dumps({"status":"success","data":{"resultType":"vector","result":result}}).encode(), 100)

    def test_warning_is_not_a_clean_signal(self):
        with self.assertRaises(QueryError):
            PrometheusClient._parse(b'{"status":"success","warnings":["partial"]}', 100)

    def test_transport_config(self):
        for url in ("file:///etc/passwd", "https://user:password@example.com", "https://example.com?x=1", "http://example.com"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                PrometheusClient(url, token="secret")

    def test_live_http_fixture_malformed_cardinality(self):
        with fixture("missing") as url, self.assertRaises(QueryError):
            PrometheusClient(url, attempts=1).query('histogram_quantile(track="canary",revision="demo-sha-01")', 100)


class EndToEndTests(unittest.TestCase):
    def run_gate(self, scenario, *, replay=False, too_short=False):
        with tempfile.TemporaryDirectory() as directory, fixture(scenario) as url:
            evidence = Path(directory) / "decisions" / "gate.json"
            now = time.time()
            args = ["--policy", str(EXAMPLE), "--prometheus-url", url, "--release-id", "demo-sha-01", "--evidence", str(evidence),
                    "--canary-start", str(now - (10 if too_short else 1200)), "--attempts", "1"]
            if replay:
                args += ["--at", str(now)]
            code = main(args)
            self.assertTrue(evidence.exists())
            data = json.loads(evidence.read_text())
            self.assertEqual(data["release_id"], "demo-sha-01")
            self.assertEqual(len(data["policy_sha256"]), 64)
            return code, data

    def test_healthy(self):
        code, data = self.run_gate("healthy")
        self.assertEqual((code, data["decision"]), (0, "PROMOTE"))
        self.assertEqual(len(data["window_results"]), 3)
        timestamps = [w["at"] for w in data["window_results"]]
        self.assertEqual([timestamps[i+1]-timestamps[i] for i in range(2)], [300, 300])

    def test_regression(self):
        code, data = self.run_gate("regression")
        self.assertEqual((code, data["decision"]), (2, "REJECT"))

    def test_missing(self):
        code, data = self.run_gate("missing")
        self.assertEqual((code, data["decision"]), (3, "HOLD"))
        self.assertIn("QUERY_UNAVAILABLE", {f["code"] for w in data["window_results"] for f in w["findings"]})

    def test_replay_cannot_unlock_deploy(self):
        code, data = self.run_gate("healthy", replay=True)
        self.assertEqual((code, data["decision"], data["mode"]), (3, "PROMOTE", "replay"))

    def test_insufficient_canary_age(self):
        code, data = self.run_gate("healthy", too_short=True)
        self.assertEqual((code, data["reason"]), (3, "CANARY_OBSERVATION_TOO_SHORT"))
        self.assertEqual(data["window_results"], [])

    def test_one_bad_window_blocks_promotion(self):
        class Client:
            def query(self, expression, at):
                canary = 'track="canary"' in expression
                self_assert = 'revision="demo-sha-01"' in expression
                if canary and not self_assert:
                    raise AssertionError("revision missing")
                if "timestamp(up" in expression:
                    value = 3
                elif "histogram_quantile" in expression:
                    value = 0.2
                elif 'status=~"5.."' in expression:
                    value = 90 if canary and at == 700 else 2
                else:
                    value = 1000
                return Sample(value, at)
        result = evaluate(POLICY, Client(), 1000, "demo-sha-01")
        self.assertEqual(result["decision"], "REJECT")
        self.assertEqual([w["decision"] for w in result["window_results"]], ["PROMOTE", "REJECT", "PROMOTE"])


if __name__ == "__main__":
    unittest.main()
