import unittest
from servicemate.audit_run import audit


class RunAudit(unittest.TestCase):
    def test_truncated_duplicate_and_unexpected_results(self):
        plan = {"cases": [{"id": item} for item in ("A", "B", "C")]}
        events = [{"event": "test_case_result", "test_case_id": case, "status": "passed"}
                  for case in ("A", "A", "C", "X")]
        events.append({"event": "llm_call", "test_case_id": "A", "status": "fallback"})
        self.assertEqual(audit(plan, events), {
            "missing": ["B"], "unexpected": ["X"], "duplicates": ["A"],
            "passed_with_fallback": ["A"], "passed_without_fallback": ["C"],
        })
