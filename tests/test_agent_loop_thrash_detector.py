import contextlib
import io
import json
import os
import tempfile
import unittest
from agent_loop_thrash_detector import AgentLoopThrashDetector, normalize_error_signature
from agent_loop_thrash_detector.cli import main


class TestAgentLoopThrashDetector(unittest.TestCase):
    def test_healthy_trajectory_has_zero_thrash(self):
        steps = [
            {"step": 1, "tool": "read_file", "args": {"path": "a.py"}, "tokens": 100},
            {"step": 2, "tool": "edit_file", "file_path": "a.py", "content_hash": "h1", "tokens": 150},
            {"step": 3, "tool": "pytest", "args": {"target": "tests/"}, "status": "ok", "tokens": 120},
        ]
        report = AgentLoopThrashDetector().analyze(steps)
        self.assertFalse(report.thrashing)
        self.assertEqual(report.health_status, "healthy")
        self.assertEqual(report.wasted_steps, 0)

    def test_detects_identical_repeated_tool_calls(self):
        steps = [
            {"step": i, "tool": "grep", "args": {"q": "foo", "dir": "src"}, "tokens": 200}
            for i in range(1, 5)
        ]
        report = AgentLoopThrashDetector(repeat_threshold=3).analyze(steps)
        self.assertTrue(report.thrashing)
        self.assertEqual(report.events[0].kind, "identical_tool_loop")
        self.assertEqual(report.events[0].occurrences, 4)
        self.assertEqual(report.wasted_tokens, 600)

    def test_detects_edit_revert_flip_flop(self):
        steps = [
            {"step": 1, "tool": "edit", "file_path": "src/x.py", "content_hash": "state_a", "tokens": 100},
            {"step": 2, "tool": "edit", "file_path": "src/x.py", "content_hash": "state_b", "tokens": 150},
            {"step": 3, "tool": "edit", "file_path": "src/x.py", "content_hash": "state_a", "tokens": 160},
        ]
        report = AgentLoopThrashDetector().analyze(steps)
        self.assertTrue(report.thrashing)
        kinds = {e.kind for e in report.events}
        self.assertIn("edit_revert_flip_flop", kinds)

    def test_error_signature_normalization_catches_stagnant_loops(self):
        sig1 = normalize_error_signature("TypeError at /tmp/run_12/app.py:14 object at 0x7f1a2b")
        sig2 = normalize_error_signature("TypeError at /tmp/run_99/app.py:42 object at 0xdeadbeef")
        self.assertEqual(sig1, sig2)

        steps = [
            {"step": 1, "tool": "pytest", "error": "ValueError at line 10 object at 0x111", "tokens": 100},
            {"step": 2, "tool": "edit", "file_path": "a.py", "content_hash": "h2", "tokens": 100},
            {"step": 3, "tool": "pytest", "error": "ValueError at line 14 object at 0x222", "tokens": 120},
            {"step": 4, "tool": "edit", "file_path": "a.py", "content_hash": "h3", "tokens": 100},
            {"step": 5, "tool": "pytest", "error": "ValueError at line 18 object at 0x333", "tokens": 130},
        ]
        report = AgentLoopThrashDetector().analyze(steps)
        self.assertTrue(report.thrashing)
        self.assertIn("stagnant_error_loop", {e.kind for e in report.events})

    def test_zero_progress_burn_streak(self):
        steps = [
            {"step": i, "tool": f"cmd_{i}", "status": "error", "tokens": 50}
            for i in range(1, 7)
        ]
        report = AgentLoopThrashDetector(burn_window_steps=5).analyze(steps)
        self.assertIn("zero_progress_burn", {e.kind for e in report.events})

    def test_cli_with_jsonl_and_demo(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, "steps.jsonl")
            with open(log_path, "w", encoding="utf-8") as fh:
                for i in range(1, 4):
                    fh.write(json.dumps({"step": i, "tool": "bash", "args": {"cmd": "pytest"}, "tokens": 90}) + "\n")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = main(["--log", log_path])
            self.assertEqual(rc, 1)
            self.assertTrue(json.loads(buf.getvalue())["thrashing"])

            demo_buf = io.StringIO()
            with contextlib.redirect_stdout(demo_buf):
                self.assertEqual(main([]), 0)
            self.assertFalse(json.loads(demo_buf.getvalue())["thrashing"])


if __name__ == "__main__":
    unittest.main()
