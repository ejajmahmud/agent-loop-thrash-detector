"""CLI for Agent Loop Thrash Detector."""
import argparse
import json
from typing import List, Optional
from .core import AgentLoopThrashDetector

_DEMO_STEPS = [
    {"step": 1, "tool": "read_file", "args": {"path": "src/calc.py"}, "tokens": 250},
    {"step": 2, "tool": "edit_file", "file_path": "src/calc.py", "content_hash": "abc111", "tokens": 300},
    {"step": 3, "tool": "run_tests", "args": {"cmd": "pytest"}, "status": "error", "error": "AssertionError at line 12", "tokens": 400},
    {"step": 4, "tool": "edit_file", "file_path": "src/calc.py", "content_hash": "def222", "tokens": 310},
    {"step": 5, "tool": "run_tests", "args": {"cmd": "pytest"}, "status": "ok", "tokens": 280},
]


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Detect coding-agent loop thrashing from JSON/JSONL step logs")
    parser.add_argument("--log", help="Path to JSON array or JSONL step log")
    parser.add_argument("--repeat-threshold", type=int, default=3, help="Consecutive identical call threshold")
    args = parser.parse_args(argv)

    detector = AgentLoopThrashDetector(repeat_threshold=args.repeat_threshold)
    if args.log:
        with open(args.log, "r", encoding="utf-8") as fh:
            raw = fh.read()
        stripped = raw.strip()
        if stripped.startswith("["):
            report = detector.analyze(json.loads(stripped))
        else:
            report = detector.analyze_jsonl(raw)
    else:
        report = detector.analyze(_DEMO_STEPS)

    print(json.dumps(report.to_dict(), indent=2))
    return 1 if report.thrashing else 0


if __name__ == "__main__":
    raise SystemExit(main())
