"""
eval_trace.py — Evaluate a skill_trace.json file from the command line.

Usage:
    uv run python scripts/eval_trace.py <trace_path>
    uv run python scripts/eval_trace.py traces/skill_trace.json --max-duration 60
    uv run python scripts/eval_trace.py traces/skill_trace.json --json  # machine-readable output
"""

import argparse
import json as _json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.eval.skill_evaluator import SkillTraceEvaluator


def main():
    parser = argparse.ArgumentParser(
        description="Evaluate a skill execution trace"
    )
    parser.add_argument(
        "trace_path",
        help="Path to skill_trace.json",
    )
    parser.add_argument(
        "--max-duration",
        type=int,
        default=120,
        help="Max acceptable duration in seconds (default: 120)",
    )
    parser.add_argument(
        "--min-steps",
        type=int,
        default=1,
        help="Minimum expected steps per skill (default: 1)",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=50,
        help="Maximum acceptable steps per skill (default: 50)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output as machine-readable JSON",
    )
    args = parser.parse_args()

    trace_path = Path(args.trace_path)
    if not trace_path.exists():
        print(f"Error: trace file not found: {trace_path}", file=sys.stderr)
        sys.exit(1)

    evaluator = SkillTraceEvaluator(trace_path)
    config = {
        "max_duration_seconds": args.max_duration,
        "min_steps": args.min_steps,
        "max_steps": args.max_steps,
    }

    report = evaluator.evaluate(config)

    if args.json:
        output = {
            "trace_path": report.trace_path,
            "session_id": report.session_id,
            "all_passed": report.all_passed,
            "total_assertions": report.total_assertions,
            "passed_assertions": report.passed_assertions,
            "skill_results": [
                {
                    "skill_name": sr.skill_name,
                    "passed": sr.passed,
                    "assertions": [
                        {"name": a.name, "passed": a.passed, "detail": a.detail}
                        for a in sr.assertions
                    ],
                }
                for sr in report.skill_results
            ],
            "summary": [
                {"name": a.name, "passed": a.passed, "detail": a.detail}
                for a in report.summary
            ],
        }
        print(_json.dumps(output, indent=2, ensure_ascii=False))
    else:
        print(evaluator.print_report(config))

    # Exit with non-zero if any hard assertion failed
    if not report.all_passed:
        sys.exit(1)


if __name__ == "__main__":
    main()
