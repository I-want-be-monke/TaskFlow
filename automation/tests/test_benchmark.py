import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from benchmark_http import Pacer, loopback_url, page_fingerprint, phase_order, run_comparison, statistics_ms
from benchmark_compare import dataset_sql


class Clock:
    def __init__(self):
        self.value = 0
        self.sleeps = []

    def now(self):
        return self.value

    def pause(self, value):
        self.sleeps.append(value)
        self.value += value


class Client:
    def __init__(self, url, items):
        self.url = url
        self.items = items

    def json(self, path):
        return dict(items=self.items, totalCount=len(self.items))


class BenchmarkTests(unittest.TestCase):
    def test_only_explicit_loopback_https_origins_are_accepted(self):
        self.assertEqual("https://127.0.0.1:18443", loopback_url("https://127.0.0.1:18443/"))
        for url in ("http://localhost:80", "https://example.com:443", "https://localhost", "https://u:p@localhost:443",
                    "https://localhost:443/api", "https://localhost:443?x=1", "https://localhost:443#fragment"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                loopback_url(url)

    def test_object_key_order_does_not_change_the_dataset_identity(self):
        self.assertEqual(page_fingerprint(dict(items=[dict(id=1, name="A")], totalCount=1)),
                         page_fingerprint(dict(totalCount=1, items=[dict(name="A", id=1)])))

    def test_different_business_data_changes_the_identity(self):
        self.assertNotEqual(page_fingerprint(dict(items=[dict(id=1)], totalCount=1)),
                            page_fingerprint(dict(items=[dict(id=2)], totalCount=1)))

    def test_empty_or_invalid_pages_cannot_be_used_as_a_populated_benchmark(self):
        for page in ({}, dict(items=[], totalCount=0), dict(items=[1, 2], totalCount=1),
                     dict(items=[1], totalCount="1"), dict(items=[1], totalCount=True)):
            with self.subTest(page=page), self.assertRaises(ValueError):
                page_fingerprint(page)

    def test_nearest_rank_p95_and_sample_count_are_reported(self):
        values = statistics_ms(list(range(1, 21)))
        self.assertEqual(19, values["p95_ms"])
        self.assertEqual(20, values["samples"])
        self.assertEqual(10.5, values["median_ms"])

    def test_invalid_timings_are_rejected(self):
        for values in ([], [-1], [float("inf")], [float("nan")]):
            with self.subTest(values=values), self.assertRaises(ValueError):
                statistics_ms(values)

    def test_phase_order_balances_targets_and_alternates_the_first_target(self):
        first, second = phase_order(0, 0), phase_order(0, 1)
        self.assertEqual(("baseline", "current", "current", "baseline"), first)
        self.assertEqual(("current", "baseline", "baseline", "current"), second)
        for order in (first, second):
            self.assertEqual(2, order.count("baseline"))
            self.assertEqual(2, order.count("current"))

    def test_pacing_never_catches_up_by_sending_a_burst(self):
        clock = Clock()
        pacer = Pacer(1, 20, clock=clock.now, pause=clock.pause)
        pacer.wait()
        pacer.wait()
        clock.value = 10
        pacer.wait()
        pacer.wait()
        self.assertEqual([1, 1], clock.sleeps)

    def test_pacing_does_not_sleep_past_the_deadline(self):
        clock = Clock()
        pacer = Pacer(1, .5, clock=clock.now, pause=clock.pause)
        pacer.wait()
        with self.assertRaises(TimeoutError):
            pacer.wait()
        self.assertEqual([], clock.sleeps)

    def test_large_or_zero_request_rates_are_rejected(self):
        for rps in (0, .1, 2, float("nan")):
            with self.subTest(rps=rps), self.assertRaises(ValueError):
                Pacer(rps, 20)

    def test_different_fixtures_fail_before_collecting_or_resetting_sql(self):
        calls = []
        clients = dict(baseline=Client("https://localhost:1", [1]), current=Client("https://localhost:2", [2]))
        with self.assertRaisesRegex(RuntimeError, "fixtures differ"):
            run_comparison(clients, [("tasks", "/api/v1/tasks")], rounds=1, samples=6, rps=1,
                           capture_sql=lambda **kw: calls.append(kw), record_sample=calls.append, deadline=time.monotonic() + 10)
        self.assertEqual([], calls)

    def test_comparing_a_deployment_to_itself_is_rejected(self):
        clients = dict(baseline=Client("https://localhost:1", [1]), current=Client("https://localhost:1", [1]))
        with self.assertRaisesRegex(ValueError, "separate deployments"):
            run_comparison(clients, [], rounds=1, samples=6, rps=1,
                           capture_sql=lambda **kw: [], record_sample=lambda row: None, deadline=0)

    def test_dataset_seed_rejects_non_uuid_owner_input(self):
        with self.assertRaises(ValueError):
            dataset_sql("bad'; DROP TABLE projects; --")
        sql = dataset_sql("00000000-0000-0000-0000-000000000001")
        self.assertIn("generate_series(1,1000)", sql)
        self.assertNotIn("DELETE", sql)


if __name__ == "__main__":
    unittest.main()
