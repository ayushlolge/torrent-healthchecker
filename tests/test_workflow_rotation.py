import contextlib
import io
import json
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from live_smoke import run_workflows, workflow_session


class WorkflowRotationTests(unittest.TestCase):
    def test_rotation_survives_split_invocations_and_multiple_cases(self):
        case = {"query":"Lawful fixture", "captured_at":"2026-12-02T16:00:00Z",
                "candidates":[{"expected_info_hash":"a"*40}, {"expected_info_hash":"b"*40}],
                "observations":[{"report":{"hash":"a"*40}}, {"report":{"hash":"b"*40}}]}
        with tempfile.TemporaryDirectory() as folder:
            paths = [str(Path(folder)/name) for name in ("first.json", "second.json")]
            for path in paths:
                Path(path).write_text(json.dumps(case))
            with patch("live_smoke.main", return_value={"outcome":"abstained"}) as execute, contextlib.redirect_stdout(io.StringIO()):
                batch = run_workflows(paths, 3, 0, 1048576, 10)
                split = run_workflows(paths[:1], 1, 0, 1048576, 10)
                split += run_workflows(paths[:1], 5, 1, 1048576, 10)
            self.assertEqual(execute.call_count, 36)
            for first, second in zip(batch, split):
                for field in ("session_index", "order", "candidate_order_reversed", "case_snapshot"):
                    self.assertEqual(first[field], second[field])
                snapshot = first["case_snapshot"]
                self.assertEqual([r["expected_info_hash"] for r in snapshot["candidates"]],
                                 [r["report"]["hash"] for r in snapshot["observations"]])
                self.assertEqual(snapshot["query"], case["query"])
                self.assertEqual(snapshot["captured_at"], case["captured_at"])
            self.assertEqual(Counter(run["order"][0] for run in batch),
                             {"highest_listed":2, "compare_only":2, "checker":2})
            self.assertEqual(sum(run["candidate_order_reversed"] for run in batch), 3)
            self.assertEqual(batch[1]["order"], ["compare_only", "checker", "highest_listed"])
            self.assertEqual(batch[0]["case_snapshot"], case)
            self.assertEqual(case["candidates"][0]["expected_info_hash"], "a"*40)
        with self.assertRaises(ValueError):
            workflow_session(case, -1)
