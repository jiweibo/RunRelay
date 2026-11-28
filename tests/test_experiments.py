import json
from pathlib import Path
import runpy
import unittest


cli = runpy.run_path(str(Path(__file__).resolve().parents[1] / "runrelay"))
RULE = {"unit": "items/s", "direction": "higher", "max_regression_pct": 5}


def completed(**overrides):
    receipt = {"files": {}, "git_commit": "commit", "command": "bench", "cwd": ".", "target": "lab",
               "host": "gpu", "venv": None, "inspect_env": [], "environment": {}, "metric_rules": {"rate": RULE}}
    return {"run_id": "fixture", "task": "bench", "state": "succeeded", "exit_code": 0, "receipt": receipt,
            "metrics": {"rate": 100}, "conditions": {"batch": 4}, "metrics_error": None, **overrides}


class ExperimentTests(unittest.TestCase):
    def test_metric_rules_and_capture_allowlist_validation(self):
        settings = cli["receipt_settings"]
        self.assertEqual(settings({})["env_keys"], [])
        for config in ({"inspect_env": "PATH"}, {"inspect_env": ["A", "A"]}, {"inspect_env": ["A-B"]},
                       {"metrics": []}, {"metrics": {"q": {**RULE, "direction": "auto"}}},
                       {"metrics": {"q": {**RULE, "max_regression_pct": True}}},
                       {"metrics": {"q": {**RULE, "max_regression_pct": -1}}}):
            with self.subTest(config=config), self.assertRaises(ValueError):
                settings(config)

    def test_metrics_formats_and_invalid_numbers(self):
        parse = cli["parse_metrics"]
        self.assertEqual(parse(b'{"time":3.4}'), ({"time": 3.4}, {}, None))
        sample = {"values": {"rate": 9}, "conditions": {"dataset": "test", "batch": 4}}
        self.assertEqual(parse(json.dumps(sample)), (sample["values"], sample["conditions"], None))
        self.assertIsNotNone(parse(None)[2])
        for invalid in (b'{}!', b'[]', b'{"rate":true}', b'{"rate":NaN}', b'{"rate":1e400}',
                        b'{"values":{},"conditions":{"name":[]}}'):
            with self.subTest(data=invalid), self.assertRaises(ValueError):
                parse(invalid)

    def test_regression_threshold_and_direction(self):
        change = cli["metric_change"]
        for direction, before, after, expected in (
            ("higher", 10, 9.5, "pass"), ("higher", 10, 9.4999, "regressed"),
            ("lower", 0.1, 0.105, "pass"), ("lower", 0.1, 0.1051, "regressed"),
            ("lower", 0, 0, "pass"), ("lower", 0, 1, "regressed"), ("higher", 0, 10, "pass"),
            ("higher", -20, -19, "pass"), ("higher", -20, -22, "regressed"),
        ):
            with self.subTest(direction=direction, before=before, after=after):
                row = change(before, after, {**RULE, "direction": direction})
                self.assertEqual(row["status"], expected)
                if before == 0:
                    self.assertIsNone(row["change_pct"])

    def test_no_verdict_when_measurements_are_incompatible(self):
        compare = cli["compare_runs"]
        base = completed()
        different_rule = {"rate": {**RULE, "unit": "bytes/s"}}
        for cand in (completed(receipt=None), completed(state="running", exit_code=None),
                     completed(state="failed", exit_code=7), completed(conditions={"batch": 8}),
                     completed(task="profile"), completed(metrics_error="invalid file"),
                     completed(receipt={**base["receipt"], "metric_rules": different_rule}),
                     completed(receipt={**base["receipt"], "deps": {"go": "a" * 64}}),
                     completed(receipt={**base["receipt"], "resources": ["gpu0"]}),
                     completed(receipt={**base["receipt"], "environment": {"DATASET": "different"}})):
            with self.subTest(candidate=cand):
                report = compare(base, cand)
                self.assertEqual(report["verdict"], "inconclusive")
                self.assertEqual(report["metrics"]["rate"]["status"], "inconclusive")
                self.assertTrue(report["reasons"])
        self.assertIsNone(compare(completed(receipt=None), base)["files"])

    def test_extra_missing_and_unconfigured_metrics(self):
        compare = cli["compare_runs"]
        base = completed(metrics={"rate": 100, "extra": 2})
        report = compare(base, completed(metrics={"rate": 95, "extra": 3}))
        self.assertEqual(report["verdict"], "pass")
        self.assertEqual(report["metrics"]["extra"]["status"], "unrated")
        self.assertEqual(report["metrics"]["extra"]["change_pct"], 50)
        report = compare(base, completed(metrics={"extra": 2}))
        self.assertEqual(report["verdict"], "inconclusive")
        self.assertEqual(report["metrics"]["rate"]["status"], "missing")
        base["receipt"]["metric_rules"] = {}
        self.assertEqual(compare(base, base)["verdict"], "inconclusive")


    def series(self, scores, *, batches=None):
        rounds = []
        for i, score in enumerate(scores):
            conditions = {"batch": batches[i] if batches else 4}
            rounds.append({"baseline": completed(run_id=f"b{i}", conditions=conditions),
                           "candidate": completed(run_id=f"c{i}", conditions=conditions, metrics={"rate": score})})
        return cli["summarize_rounds"]("series", len(rounds), rounds)

    def test_series_consistent_and_mixed_thresholds(self):
        passing = self.series([96, 95, 101])
        self.assertEqual(passing["verdict"], "pass")
        self.assertEqual(passing["metrics"]["rate"]["candidate"], {"median": 96, "mad": 1})
        self.assertEqual(self.series([92, 94, 93])["verdict"], "regressed")
        noisy = self.series([90, 99, 94])
        self.assertEqual(noisy["verdict"], "inconclusive")
        self.assertTrue(any("threshold" in r for r in noisy["reasons"]))
        self.assertEqual([p["candidate"]["metrics"]["rate"] for p in noisy["rounds"]], [90, 99, 94])

    def test_series_requires_three_pairs_and_common_conditions_across_rounds(self):
        self.assertEqual(self.series([84, 85])["verdict"], "inconclusive")
        result = self.series([80, 81, 80], batches=[4, 8, 4])
        self.assertEqual(result["verdict"], "inconclusive")
        self.assertTrue(any("conditions" in r for r in result["reasons"]))

    def test_partial_series_preserves_failed_run(self):
        pair = {"candidate": completed(run_id="failed", state="failed", exit_code=9)}
        report = cli["summarize_rounds"]("series", 3, [pair])
        self.assertEqual(report["verdict"], "inconclusive")
        self.assertEqual(report["rounds"][0]["candidate"]["exit_code"], 9)
        self.assertTrue(any("failed" in r for r in report["reasons"]))


if __name__ == "__main__":
    unittest.main()
