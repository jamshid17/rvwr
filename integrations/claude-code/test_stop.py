import contextlib
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch
import subprocess

spec = importlib.util.spec_from_file_location("rvwr_stop", Path(__file__).with_name("stop.py"))
stop = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stop)


class StopTests(unittest.TestCase):
    def invoke(self, verdict, code, active=False):
        result = subprocess.CompletedProcess([], code, json.dumps({"verdict": verdict, "line_comments": []}))
        output = io.StringIO()
        with patch.object(stop.sys, "stdin", io.StringIO(json.dumps({"cwd": "/tmp/project with spaces", "stop_hook_active": active}))), patch.dict(stop.os.environ, {}, clear=True), patch.object(stop.subprocess, "run", return_value=result) as run, contextlib.redirect_stdout(output):
            stop.main()
            self.assertEqual(run.call_args.args[0], ["rvwr", "--repo", "/tmp/project with spaces", "--agent=Claude Code"])
        return json.loads(output.getvalue()) if output.getvalue() else None

    def test_approval_ends_turn(self):
        self.assertIsNone(self.invoke("approved", 0))

    def test_changes_request_another_turn(self):
        result = self.invoke("changes_requested", 1)
        self.assertEqual(result["decision"], "block")
        self.assertIn("changes_requested", result["reason"])

    def test_corrections_are_reviewed_again(self):
        self.assertEqual(self.invoke("changes_requested", 1, active=True)["decision"], "block")

    def test_cancellation_stops_agent(self):
        self.assertFalse(self.invoke("cancelled", 2)["continue"])

    def test_operational_failure_is_not_approval(self):
        with self.assertRaises(RuntimeError):
            self.invoke("approved", 3)


if __name__ == "__main__":
    unittest.main()
