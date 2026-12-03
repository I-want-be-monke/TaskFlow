"""Synthetic temporary fixtures test the reporter, not application performance."""
import copy
import csv
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from benchmark_http import phase_order, statistics_ms
from report_performance import aggregate


def fixture():
    result = dict(status="PASS", cleanup=dict(status="PASS", owned_api_processes_stopped=True),
                  dataset_before={"count": 100}, dataset_after={"count": 100},
                  source_sha256=dict(baseline="a", current="b"), rounds=1, samples_per_phase=6,
                  deployments=dict(baseline=dict(url="https://localhost:12443"),
                                   current=dict(url="https://localhost:22443")), phases=[])
    rows = []
    for scenario_number, scenario in enumerate(("projects-25", "tasks-25", "tasks-100")):
        for target in phase_order(0, scenario_number):
            phase = len(result["phases"]) + 1
            values = [1, 1, 1, 1, 1, 100] if phase == 1 else [1] * 6
            result["phases"].append(dict(phase=phase, scenario=scenario, target=target,
                response_sha256="same-fixture", latency=statistics_ms(values), sql_calls=6,
                sql=[dict(calls=6, query="SELECT 1")]))
            rows.extend(dict(phase=phase, scenario=scenario, target=target, sample=i + 1,
                             elapsed_ms=value, status="PASS", error="") for i, value in enumerate(values))
    return result, rows


def evaluate(result, rows):
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        (folder / "summary.json").write_text(json.dumps(result), encoding="utf-8")
        with (folder / "requests.csv").open("w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=["phase", "scenario", "target", "sample", "elapsed_ms", "status", "error"])
            writer.writeheader()
            writer.writerows(rows)
        return aggregate(folder)[1]


class PerformanceReportTests(unittest.TestCase):
    def test_p95_is_recomputed_from_all_samples_instead_of_averaging_phase_percentiles(self):
        result, rows = fixture()
        summary = evaluate(result, rows)
        value = next(row for row in summary["measurements"] if row["scenario"] == "projects-25" and row["target"] == "baseline")
        self.assertEqual(100, value["p95_ms"])
        self.assertEqual(12, value["samples"])
        self.assertFalse(summary["claims_speedup"])

    def test_missing_failed_or_duplicated_samples_cannot_be_a_successful_report(self):
        result, original = fixture()
        for change in ("missing", "failed", "duplicate"):
            rows = copy.deepcopy(original)
            if change == "missing":
                rows.pop()
            elif change == "failed":
                rows[0]["status"] = "FAIL"
            else:
                rows[1] = rows[0].copy()
            with self.subTest(change=change), self.assertRaises(ValueError):
                evaluate(result, rows)

    def test_changed_data_invented_statistics_or_reused_phase_ids_are_rejected(self):
        original, rows = fixture()
        for change in ("data", "statistics", "phase-id", "dataset-hash"):
            result = copy.deepcopy(original)
            if change == "data":
                result["dataset_after"]["count"] = 101
            elif change == "statistics":
                result["phases"][0]["latency"]["p95_ms"] = 1
            elif change == "phase-id":
                result["phases"][1]["phase"] = 1
            else:
                result["phases"][0]["response_sha256"] = "different"
            with self.subTest(change=change), self.assertRaises(ValueError):
                evaluate(result, rows)


if __name__ == "__main__":
    unittest.main()
