"""
Skill trace evaluator — hard assertions on skill execution traces.

Reads skill_trace.json and runs execution-integrity checks without LLM calls.
Designed to be extended with DeepEval metrics in the future (soft assertions).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

# ── Data models ────────────────────────────────────────────


@dataclass
class AssertionResult:
    name: str
    passed: bool
    detail: str
    severity: str = "hard"  # hard | soft


@dataclass
class SkillEvalResult:
    skill_name: str
    assertions: list[AssertionResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(a.passed for a in self.assertions)

    @property
    def passed_count(self) -> int:
        return sum(1 for a in self.assertions if a.passed)

    @property
    def failed_count(self) -> int:
        return sum(1 for a in self.assertions if not a.passed)


@dataclass
class EvalReport:
    trace_path: str
    session_id: str
    question: str
    total_duration_ms: float
    skill_results: list[SkillEvalResult] = field(default_factory=list)
    summary: list[AssertionResult] = field(default_factory=list)

    @property
    def all_passed(self) -> bool:
        return all(r.passed for r in self.skill_results) and all(
            a.passed for a in self.summary
        )

    @property
    def total_assertions(self) -> int:
        s = len(self.summary)
        for sr in self.skill_results:
            s += len(sr.assertions)
        return s

    @property
    def passed_assertions(self) -> int:
        s = sum(1 for a in self.summary if a.passed)
        for sr in self.skill_results:
            s += sum(1 for a in sr.assertions if a.passed)
        return s


# ── Assertion registry ──────────────────────────────────────

# Each assertion is a function (trace_data: dict, config: dict) -> AssertionResult
_assertion_registry: dict[str, Callable] = {}


def register_assertion(name: str):
    """Decorator to register an assertion function."""
    def decorator(fn):
        _assertion_registry[name] = fn
        return fn
    return decorator


# ── Session-level assertions ────────────────────────────────


@register_assertion("session_has_skills")
def assert_session_has_skills(trace: dict, config: dict) -> AssertionResult:
    """Verify at least one skill was executed."""
    count = trace.get("skill_count", 0)
    if count > 0:
        return AssertionResult(
            name="Session has skill executions",
            passed=True,
            detail=f"Found {count} skill execution(s)",
        )
    return AssertionResult(
        name="Session has skill executions",
        passed=False,
        detail="No skill executions found — the agent may not have invoked any skill",
    )


@register_assertion("session_no_orphaned_steps")
def assert_session_no_orphaned_steps(trace: dict, config: dict) -> AssertionResult:
    """Verify no orphaned pending calls remain."""
    count = trace.get("standalone_step_count", 0)
    orphaned = 0
    for step in trace.get("standalone_steps", []):
        if not step.get("success") and "Turn ended" in step.get("error_message", ""):
            orphaned += 1

    if orphaned == 0 and count == 0:
        return AssertionResult(
            name="No orphaned tool calls",
            passed=True,
            detail="All tool calls received responses",
        )
    return AssertionResult(
        name="No orphaned tool calls",
        passed=False,
        detail=f"{orphaned} orphaned call(s) and {count} standalone step(s)",
    )


@register_assertion("session_duration_acceptable")
def assert_session_duration(trace: dict, config: dict) -> AssertionResult:
    """Verify total duration is under threshold."""
    max_seconds = config.get("max_duration_seconds", 120)
    duration_ms = trace.get("total_duration_ms", 0)
    duration_s = duration_ms / 1000

    if duration_s <= max_seconds:
        return AssertionResult(
            name=f"Duration under {max_seconds}s",
            passed=True,
            detail=f"{duration_s:.1f}s",
        )
    return AssertionResult(
        name=f"Duration under {max_seconds}s",
        passed=False,
        detail=f"{duration_s:.1f}s (exceeds {max_seconds}s threshold)",
    )


# ── Skill-level assertions ──────────────────────────────────


@register_assertion("skill_completed")
def assert_skill_completed(trace: dict, config: dict) -> list[AssertionResult]:
    """Verify each skill execution finished with status 'completed'."""
    results = []
    for se in trace.get("skill_executions", []):
        name = se.get("skill_name", "unknown")
        status = se.get("status", "unknown")
        if status == "completed":
            results.append(
                AssertionResult(
                    name=f"[{name}] Skill completed",
                    passed=True,
                    detail=f"Status: {status}",
                )
            )
        else:
            results.append(
                AssertionResult(
                    name=f"[{name}] Skill completed",
                    passed=False,
                    detail=f"Status: {status}",
                )
            )
    return results


@register_assertion("all_steps_successful")
def assert_all_steps_successful(trace: dict, config: dict) -> list[AssertionResult]:
    """Verify every tool call within each skill succeeded."""
    results = []
    for se in trace.get("skill_executions", []):
        name = se.get("skill_name", "unknown")
        failed = [s for s in se.get("steps", []) if not s.get("success")]
        if not failed:
            results.append(
                AssertionResult(
                    name=f"[{name}] All steps successful",
                    passed=True,
                    detail=f"{se.get('step_count', 0)} step(s), all passed",
                )
            )
        else:
            failed_names = [f"{s['tool_name']}({s.get('error_message', '?')[:40]})" for s in failed]
            results.append(
                AssertionResult(
                    name=f"[{name}] All steps successful",
                    passed=False,
                    detail=f"{len(failed)}/{se.get('step_count', 0)} failed: {', '.join(failed_names)}",
                )
            )
    return results


@register_assertion("step_count_reasonable")
def assert_step_count_reasonable(trace: dict, config: dict) -> list[AssertionResult]:
    """Verify step count per skill is within expected bounds."""
    min_steps = config.get("min_steps", 1)
    max_steps = config.get("max_steps", 50)
    results = []
    for se in trace.get("skill_executions", []):
        name = se.get("skill_name", "unknown")
        count = se.get("step_count", 0)
        if min_steps <= count <= max_steps:
            results.append(
                AssertionResult(
                    name=f"[{name}] Step count {min_steps}-{max_steps}",
                    passed=True,
                    detail=f"{count} step(s)",
                )
            )
        else:
            results.append(
                AssertionResult(
                    name=f"[{name}] Step count {min_steps}-{max_steps}",
                    passed=False,
                    detail=f"{count} step(s) (expected {min_steps}-{max_steps})",
                )
            )
    return results


@register_assertion("output_not_empty")
def assert_output_not_empty(trace: dict, config: dict) -> list[AssertionResult]:
    """Verify each skill produced at least one tool response."""
    results = []
    for se in trace.get("skill_executions", []):
        name = se.get("skill_name", "unknown")
        has_output = any(
            s.get("tool_response") is not None
            for s in se.get("steps", [])
        )
        if has_output:
            results.append(
                AssertionResult(
                    name=f"[{name}] Has output",
                    passed=True,
                    detail=f"{se.get('step_count', 0)} step(s) with responses",
                )
            )
        else:
            results.append(
                AssertionResult(
                    name=f"[{name}] Has output",
                    passed=False,
                    detail="No tool response found — skill may not have executed any tools",
                )
            )
    return results


# ── Evaluator ───────────────────────────────────────────────


class SkillTraceEvaluator:
    """
    Evaluate a skill_trace.json file with registered assertions.

    Usage:
        evaluator = SkillTraceEvaluator("traces/skill_trace.json")
        report = evaluator.evaluate(config={"max_duration_seconds": 60})
        print(report.all_passed)

        # With LLM-powered test cases:
        evaluator = SkillTraceEvaluator(
            "traces/skill_trace.json",
            test_cases_path=".claude/skills/xxx/tests/cases.json",
        )
    """

    def __init__(
        self,
        trace_path: str | Path,
        test_cases_path: str | Path | None = None,
    ):
        self.trace_path = Path(trace_path)
        if not self.trace_path.exists():
            raise FileNotFoundError(f"Trace file not found: {self.trace_path}")
        with open(self.trace_path, "r", encoding="utf-8") as f:
            self.trace = json.load(f)
        self.test_cases_path = test_cases_path

    def evaluate(self, config: dict | None = None) -> EvalReport:
        """
        Run all registered assertions against the trace.

        Args:
            config: Optional overrides for assertion thresholds.
                    Keys: max_duration_seconds, min_steps, max_steps.

        Returns:
            EvalReport with per-skill and session-level results.
        """
        cfg = {
            "max_duration_seconds": 120,
            "min_steps": 1,
            "max_steps": 50,
        }
        if config:
            cfg.update(config)

        report = EvalReport(
            trace_path=str(self.trace_path),
            session_id=self.trace.get("session_id", ""),
            question=self.trace.get("question", ""),
            total_duration_ms=self.trace.get("total_duration_ms", 0),
        )

        # Build per-skill eval results
        skill_results: dict[str, SkillEvalResult] = {}
        for se in self.trace.get("skill_executions", []):
            name = se.get("skill_name", "unknown")
            skill_results[name] = SkillEvalResult(skill_name=name)

        # ── Phase 1: Hard assertions (structural checks) ──
        for assertion_name, assertion_fn in _assertion_registry.items():
            try:
                result = assertion_fn(self.trace, cfg)
            except Exception as e:
                result = AssertionResult(
                    name=assertion_name,
                    passed=False,
                    detail=f"Assertion error: {e}",
                )

            if isinstance(result, AssertionResult):
                report.summary.append(result)
            elif isinstance(result, list):
                for r in result:
                    for skill_name in skill_results:
                        if skill_name in r.name:
                            skill_results[skill_name].assertions.append(r)
                            break
                    else:
                        report.summary.append(r)

        # ── Phase 2: Test-case driven assertions ──
        if self.test_cases_path:
            test_cases = self._load_test_cases()
            if test_cases:
                self._run_test_case_assertions(test_cases, skill_results, report)

        report.skill_results = list(skill_results.values())
        return report

    def _load_test_cases(self) -> dict | None:
        """Load test cases from JSON file."""
        try:
            from src.eval.llm_evaluator import load_test_cases
            return load_test_cases(str(self.test_cases_path))
        except Exception as e:
            logger.warning(f"Failed to load test cases: {e}")
            return None

    def _run_test_case_assertions(
        self,
        test_cases: dict,
        skill_results: dict[str, SkillEvalResult],
        report: EvalReport,
    ) -> None:
        """Run assertions defined in test cases against the trace."""
        from src.eval.llm_evaluator import run_test_case_assertions

        skill_name = test_cases.get("skill", "")
        cases = test_cases.get("cases", [])

        if not cases:
            report.summary.append(
                AssertionResult(
                    name="Test Cases",
                    passed=True,
                    detail="No test cases defined — skipping",
                    severity="soft",
                )
            )
            return

        # Ensure per-skill result exists
        if skill_name and skill_name not in skill_results:
            skill_results[skill_name] = SkillEvalResult(skill_name=skill_name)

        for case_def in cases:
            results = run_test_case_assertions(
                self.trace,
                case_def,
                skill_name=skill_name,
            )

            # Route results to the right skill
            target = skill_results.get(skill_name)
            for r in results:
                if target is not None:
                    target.assertions.append(r)
                else:
                    report.summary.append(r)

        report.summary.append(
            AssertionResult(
                name="Test Cases Loaded",
                passed=True,
                detail=f"Ran {len(cases)} test case(s) for skill '{skill_name}'",
                severity="soft",
            )
        )

    def print_report(self, config: dict | None = None) -> str:
        """Evaluate and return a formatted text report."""
        report = self.evaluate(config)
        lines = []
        lines.append("=" * 60)
        lines.append("Skill Trace Evaluation Report")
        lines.append("=" * 60)
        lines.append(f"Trace:      {report.trace_path}")
        lines.append(f"Session:    {report.session_id}")
        lines.append(f"Question:   {report.question[:100]}")
        lines.append(f"Duration:   {report.total_duration_ms/1000:.1f}s")
        lines.append("")

        for sr in report.skill_results:
            status = "PASS" if sr.passed else "FAIL"
            lines.append(f"[{status}] Skill: {sr.skill_name}")
            for a in sr.assertions:
                icon = "+" if a.passed else "!"
                lines.append(f"  {icon} {a.name}: {a.detail}")
            lines.append("")

        for a in report.summary:
            icon = "+" if a.passed else "!"
            lines.append(f"[{'PASS' if a.passed else 'FAIL'}] {a.name}: {a.detail}")

        lines.append("")
        overall = "ALL PASSED" if report.all_passed else "SOME FAILED"
        lines.append(f"Result: {overall} ({report.passed_assertions}/{report.total_assertions} assertions passed)")
        lines.append("=" * 60)
        return "\n".join(lines)
