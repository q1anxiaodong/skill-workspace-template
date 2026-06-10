"""
LLM-powered assertion evaluator.

Extracts LLMTestCase data from skill_trace.json and runs DeepEval metrics
for soft assertions (faithfulness, answer_relevancy) plus additional
hard assertions (contains_sections) that complement the structural checks
in skill_evaluator.py.

Model configuration (environment variables):
  DEEPEVAL_MODEL     — model name (default: gpt-4o-mini)
  DEEPEVAL_API_KEY   — API key (default: uses OPENAI_API_KEY)
  DEEPEVAL_BASE_URL  — API base URL (for OpenAI-compatible endpoints)

IMPORTANT: The evaluation model MUST support structured JSON output
(response_format with json_schema). gpt-4o-mini is recommended.
deepseek-chat does NOT fully support this and will fail.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

# Optional import — soft assertions require deepeval
try:
    from deepeval.test_case import LLMTestCase
    from deepeval.metrics import FaithfulnessMetric, AnswerRelevancyMetric
    from deepeval.models import GPTModel

    _has_deepeval = True
except ImportError:
    _has_deepeval = False
    LLMTestCase = None  # type: ignore
    FaithfulnessMetric = None  # type: ignore
    AnswerRelevancyMetric = None  # type: ignore
    GPTModel = None  # type: ignore


def _get_eval_model():
    """Build a DeepEval model instance from environment config.

    Defaults to gpt-4o-mini via OPENAI_API_KEY.
    Override with DEEPEVAL_MODEL / DEEPEVAL_API_KEY / DEEPEVAL_BASE_URL.
    """
    if not _has_deepeval:
        return None

    eval_model_name = os.environ.get("DEEPEVAL_MODEL", "gpt-4o-mini")
    eval_api_key = os.environ.get("DEEPEVAL_API_KEY", os.environ.get("OPENAI_API_KEY", ""))
    eval_base_url = os.environ.get("DEEPEVAL_BASE_URL", "")

    if not eval_api_key:
        return None

    try:
        kwargs: dict[str, str] = {"model": eval_model_name, "api_key": eval_api_key}
        if eval_base_url:
            kwargs["base_url"] = eval_base_url
        return GPTModel(**kwargs)
    except Exception as e:
        logger.warning(f"Failed to create eval model: {e}")
        return None


@dataclass
class AssertionResult:
    """Unified assertion result. Mirrors skill_evaluator.AssertionResult."""
    name: str
    passed: bool
    detail: str
    severity: str = "soft"  # hard | soft


# ── Data extraction ────────────────────────────────────────


def _extract_skill_text_output(trace: dict, skill_name: str = "") -> str:
    """Extract the human-readable output from a skill's tool responses."""
    outputs: list[str] = []
    for se in trace.get("skill_executions", []):
        if skill_name and se.get("skill_name") != skill_name:
            continue
        for step in se.get("steps", []):
            if not step.get("success"):
                continue
            # Write, format_qa_pair, and similar output-producing tools
            tool = step.get("tool_name", "")
            resp = step.get("tool_response")
            if resp and isinstance(resp, str) and tool in ("Write", "format_qa_pair"):
                outputs.append(resp)
    return "\n".join(outputs)


def _extract_retrieval_context(trace: dict, skill_name: str = "") -> list[str]:
    """Extract retrieval context from WebSearch and Read steps."""
    context: list[str] = []
    for se in trace.get("skill_executions", []):
        if skill_name and se.get("skill_name") != skill_name:
            continue
        for step in se.get("steps", []):
            if not step.get("success"):
                continue
            tool = step.get("tool_name", "")
            resp = step.get("tool_response")
            if resp and isinstance(resp, str) and tool in ("WebSearch", "Read", "Grep"):
                context.append(str(resp))
    return context


def build_llm_test_case(trace: dict, skill_name: str = "") -> "LLMTestCase | None":
    """Build a DeepEval LLMTestCase from trace data."""
    if not _has_deepeval:
        return None

    actual_output = _extract_skill_text_output(trace, skill_name)
    retrieval_context = _extract_retrieval_context(trace, skill_name)

    if not actual_output:
        return None

    return LLMTestCase(
        input=trace.get("question", ""),
        actual_output=actual_output,
        retrieval_context=retrieval_context,
    )


# ── Soft assertions (require DeepEval + LLM) ───────────────


def assert_faithfulness(
    trace: dict, assertion_def: dict, skill_name: str = ""
) -> AssertionResult:
    """Check if the skill output is faithful to the retrieval context."""
    if not _has_deepeval:
        return AssertionResult(
            name="Faithfulness",
            passed=False,
            detail="DeepEval is not installed. Run: uv add deepeval",
            severity="soft",
        )

    test_case = build_llm_test_case(trace, skill_name)
    if test_case is None:
        return AssertionResult(
            name="Faithfulness",
            passed=False,
            detail="No text output found in trace to evaluate",
            severity="soft",
        )

    eval_model = _get_eval_model()
    if eval_model is None:
        return AssertionResult(
            name="Faithfulness",
            passed=False,
            detail="No API key configured for eval model. Set DEEPEVAL_API_KEY or DEEPSEEK_API_TOKEN or OPENAI_API_KEY.",
            severity="soft",
        )

    threshold = assertion_def.get("threshold", 0.7)
    try:
        metric = FaithfulnessMetric(model=eval_model, threshold=threshold)
        metric.measure(test_case)
        passed = metric.score >= threshold
        return AssertionResult(
            name=f"Faithfulness (threshold={threshold})",
            passed=passed,
            detail=f"Score: {metric.score:.2f} — {metric.reason or ''}",
            severity="soft",
        )
    except Exception as e:
        msg = str(e)
        if "invalid JSON" in msg:
            msg = (
                f"Model '{os.environ.get('DEEPEVAL_MODEL', 'gpt-4o-mini')}' "
                f"does not support structured JSON output required by DeepEval. "
                f"Set OPENAI_API_KEY and use gpt-4o-mini, or set DEEPEVAL_MODEL "
                f"to a model with JSON schema support."
            )
        logger.exception("FaithfulnessMetric failed")
        return AssertionResult(
            name="Faithfulness",
            passed=False,
            detail=msg,
            severity="soft",
        )


def assert_answer_relevancy(
    trace: dict, assertion_def: dict, skill_name: str = ""
) -> AssertionResult:
    """Check if the skill output is relevant to the user's question."""
    if not _has_deepeval:
        return AssertionResult(
            name="Answer Relevancy",
            passed=False,
            detail="DeepEval is not installed. Run: uv add deepeval",
            severity="soft",
        )

    test_case = build_llm_test_case(trace, skill_name)
    if test_case is None:
        return AssertionResult(
            name="Answer Relevancy",
            passed=False,
            detail="No text output found in trace to evaluate",
            severity="soft",
        )

    eval_model = _get_eval_model()
    if eval_model is None:
        return AssertionResult(
            name="Answer Relevancy",
            passed=False,
            detail="No API key configured for eval model. Set DEEPEVAL_API_KEY or DEEPSEEK_API_TOKEN or OPENAI_API_KEY.",
            severity="soft",
        )

    threshold = assertion_def.get("threshold", 0.7)
    try:
        metric = AnswerRelevancyMetric(model=eval_model, threshold=threshold)
        metric.measure(test_case)
        passed = metric.score >= threshold
        return AssertionResult(
            name=f"Answer Relevancy (threshold={threshold})",
            passed=passed,
            detail=f"Score: {metric.score:.2f} — {metric.reason or ''}",
            severity="soft",
        )
    except Exception as e:
        msg = str(e)
        if "invalid JSON" in msg:
            msg = (
                f"Model '{os.environ.get('DEEPEVAL_MODEL', 'gpt-4o-mini')}' "
                f"does not support structured JSON output required by DeepEval. "
                f"Set OPENAI_API_KEY and use gpt-4o-mini, or set DEEPEVAL_MODEL "
                f"to a model with JSON schema support."
            )
        logger.exception("AnswerRelevancyMetric failed")
        return AssertionResult(
            name="Answer Relevancy",
            passed=False,
            detail=msg,
            severity="soft",
        )


# ── Hard assertions from test cases (no LLM needed) ────────


def assert_contains_sections(
    trace: dict, assertion_def: dict, skill_name: str = ""
) -> AssertionResult:
    """Check if the output contains all required sections (case-insensitive)."""
    sections = assertion_def.get("sections", [])
    if not sections:
        return AssertionResult(
            name="Contains Sections",
            passed=True,
            detail="No sections specified to check",
            severity="hard",
        )

    output = _extract_skill_text_output(trace, skill_name).lower()
    if not output:
        return AssertionResult(
            name="Contains Sections",
            passed=False,
            detail="No text output found in trace",
            severity="hard",
        )

    missing = []
    found = []
    for section in sections:
        if section.lower() in output:
            found.append(section)
        else:
            missing.append(section)

    if not missing:
        return AssertionResult(
            name="Contains Sections",
            passed=True,
            detail=f"All {len(sections)} section(s) found: {', '.join(found)}",
            severity="hard",
        )
    return AssertionResult(
        name="Contains Sections",
        passed=False,
        detail=f"Missing {len(missing)}/{len(sections)}: {', '.join(missing)}",
        severity="hard",
    )


# ── Assertion dispatch ─────────────────────────────────────

# Maps assertion type → runner function
_SOFT_ASSERTION_RUNNERS: dict[str, Any] = {
    "faithfulness": assert_faithfulness,
    "answer_relevancy": assert_answer_relevancy,
}

_HARD_ASSERTION_RUNNERS: dict[str, Any] = {
    "contains_sections": assert_contains_sections,
}


def run_test_case_assertions(
    trace: dict,
    test_case_def: dict,
    skill_name: str = "",
) -> list[AssertionResult]:
    """
    Run all assertions defined in a test case against trace data.

    Args:
        trace: The loaded skill_trace.json data.
        test_case_def: A single test case dict with 'name', 'description', 'assertions'.
        skill_name: Optional skill name filter.

    Returns:
        List of AssertionResult objects.
    """
    results: list[AssertionResult] = []
    case_name = test_case_def.get("name", "unnamed")

    for assertion_def in test_case_def.get("assertions", []):
        assertion_type = assertion_def.get("type", "")
        label = f"[{case_name}] {assertion_type}"

        # Try soft assertion runners first (DeepEval-based)
        if assertion_type in _SOFT_ASSERTION_RUNNERS:
            runner = _SOFT_ASSERTION_RUNNERS[assertion_type]
            try:
                result = runner(trace, assertion_def, skill_name)
                result.name = label
                results.append(result)
            except Exception as e:
                logger.exception(f"Soft assertion '{assertion_type}' failed")
                results.append(
                    AssertionResult(
                        name=label,
                        passed=False,
                        detail=f"Assertion error: {e}",
                        severity="soft",
                    )
                )
            continue

        # Try hard assertion runners
        if assertion_type in _HARD_ASSERTION_RUNNERS:
            runner = _HARD_ASSERTION_RUNNERS[assertion_type]
            try:
                result = runner(trace, assertion_def, skill_name)
                result.name = label
                results.append(result)
            except Exception as e:
                logger.exception(f"Hard assertion '{assertion_type}' failed")
                results.append(
                    AssertionResult(
                        name=label,
                        passed=False,
                        detail=f"Assertion error: {e}",
                        severity="hard",
                    )
                )
            continue

        # Unknown assertion type
        results.append(
            AssertionResult(
                name=label,
                passed=False,
                detail=f"Unknown assertion type: '{assertion_type}'",
                severity="soft",
            )
        )

    return results


def load_test_cases(test_cases_path: str) -> dict | None:
    """Load test cases from a JSON file. Returns None if not found or invalid."""
    import json
    from pathlib import Path

    path = Path(test_cases_path)
    if not path.exists():
        logger.warning(f"Test cases file not found: {path}")
        return None

    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        logger.info(
            f"Loaded {len(data.get('cases', []))} test case(s) from {path}"
        )
        return data
    except Exception as e:
        logger.error(f"Failed to load test cases from {path}: {e}")
        return None
