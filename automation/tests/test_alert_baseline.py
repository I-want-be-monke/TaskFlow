import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

path = Path(__file__).resolve().parents[2] / "kubernetes/alerts/demo.py"
spec = importlib.util.spec_from_file_location("taskflow_alert_demo", path)
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)

class Clock:
    def __init__(self):
        self.value = 0
        self.sleeps = []
    def now(self):
        return self.value
    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.value += seconds

def snapshot(state="inactive", health="ok"):
    rules = [dict(name=name, state="inactive", health="ok") for name in sorted(demo.REQUIRED)]
    rules.append(dict(name="TaskFlowApiUnavailable", state=state, health=health))
    return dict(data=dict(groups=[dict(rules=rules)]))

class AlertBaselineTests(unittest.TestCase):
    def test_pending_is_waited_out_before_a_clean_baseline_is_accepted(self):
        clock = Clock()
        replies = iter([snapshot("pending"), snapshot()])
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            demo.wait_for_baseline("http://unused", out, timeout=5, interval=1,
                                   fetch=lambda _: next(replies), clock=clock.now, pause=clock.sleep)
            trace = json.loads((out / "baseline-transitions.json").read_text())
            self.assertEqual("pending", trace[0]["states"]["TaskFlowApiUnavailable"])
            self.assertEqual("inactive", trace[1]["states"]["TaskFlowApiUnavailable"])
            self.assertEqual([1], clock.sleeps)
            self.assertTrue((out / "rules-baseline.json").is_file())

    def test_timeout_remains_a_failure_with_no_successful_baseline(self):
        clock = Clock()
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            with self.assertRaisesRegex(RuntimeError, "baseline timeout"):
                demo.wait_for_baseline("http://unused", out, timeout=2, interval=1,
                                       fetch=lambda _: snapshot("firing"), clock=clock.now, pause=clock.sleep)
            self.assertFalse((out / "rules-baseline.json").exists())
            self.assertEqual([1, 1], clock.sleeps)

    def test_rule_query_errors_are_not_hidden_by_waiting(self):
        clock = Clock()
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(RuntimeError, "five healthy rules"):
                demo.wait_for_baseline("http://unused", Path(temp), fetch=lambda _: snapshot(health="err"),
                                       clock=clock.now, pause=clock.sleep)
            self.assertEqual([], clock.sleeps)

    def test_an_unexpected_rule_does_not_replace_a_required_rule(self):
        data = snapshot()
        data["data"]["groups"][0]["rules"][-1]["name"] = "UnexpectedRule"
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(RuntimeError, "five healthy rules"):
                demo.wait_for_baseline("http://unused", Path(temp), fetch=lambda _: data)

if __name__ == "__main__":
    unittest.main()
