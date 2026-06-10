"""
Skill execution tracer.

Detects Skill tool invocations and groups subsequent tool calls under
each skill execution, producing a tree-structured trace for debugging.
Uses the same hook pattern as ToolCallTracker and MlflowTracer.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiofiles

from claude_agent_sdk import HookMatcher

logger = logging.getLogger(__name__)


# ── Data models ────────────────────────────────────────────


@dataclass
class ToolCallStep:
    """A single tool call within or outside a skill execution."""
    step_index: int
    tool_name: str
    tool_input: dict[str, Any]
    tool_response: Any = None
    timestamp: str = ""
    latency_ms: float = 0.0
    success: bool = True
    error_message: str = ""


@dataclass
class SkillExecutionTrace:
    """Trace of a single skill invocation and all its child tool calls."""
    skill_name: str
    skill_args: str
    start_time: str
    end_time: str = ""
    steps: list[ToolCallStep] = field(default_factory=list)
    status: str = "running"  # running | completed | failed
    total_latency_ms: float = 0.0


@dataclass
class SessionTrace:
    """Complete trace for one agent turn."""
    session_id: str
    question: str
    start_time: str
    end_time: str = ""
    skill_executions: list[SkillExecutionTrace] = field(default_factory=list)
    standalone_steps: list[ToolCallStep] = field(default_factory=list)
    total_duration_ms: float = 0.0


def _truncate(obj: Any, max_len: int = 2000) -> Any:
    """Truncate long strings for display."""
    if isinstance(obj, str) and len(obj) > max_len:
        return obj[:max_len] + "... (truncated)"
    if isinstance(obj, dict):
        return {k: _truncate(v, max_len) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_truncate(v, max_len) for v in obj]
    return obj


def _serialize_tool_response(response: Any) -> Any:
    """Make tool response JSON-serializable."""
    if response is None:
        return None
    if isinstance(response, (str, int, float, bool)):
        return response
    if isinstance(response, list):
        # Handle content blocks (list of dicts with type/text)
        texts = []
        for item in response:
            if isinstance(item, dict):
                t = item.get("text") or item.get("content") or ""
                texts.append(str(t))
            else:
                texts.append(str(item))
        return "\n".join(texts)
    if isinstance(response, dict):
        return {k: _serialize_tool_response(v) for k, v in response.items()}
    return str(response)


# ── SkillTracer ────────────────────────────────────────────


class SkillTracer:
    """
    Tracks skill executions and their tool call chains via Claude SDK hooks.

    Usage:
        tracer = SkillTracer(output_dir=sandbox_path)
        options = build_options(config, hooks=tracer.build_hooks())
        ...
        # After run:
        trace = tracer.current_trace  # SessionTrace for display
        tracer.save()                 # persist to skill_trace.json
    """

    def __init__(self, output_dir: str = "traces"):
        self.output_dir = Path(output_dir)
        self._lock = threading.Lock()

        # In-memory state
        self._session_trace: SessionTrace | None = None
        self._current_skill: SkillExecutionTrace | None = None
        self._pending_calls: dict[str, ToolCallStep] = {}
        self._step_counter: int = 0
        self._start_time: float | None = None

        # Track which tool_use_ids belong to which skill
        self._tool_skill_map: dict[str, str] = {}  # tool_use_id → skill_name

    # ── public properties ──

    @property
    def current_trace(self) -> SessionTrace | None:
        """Return the current session trace (thread-safe). Thread-safe."""
        with self._lock:
            return self._session_trace

    @property
    def output_path(self) -> Path:
        return self.output_dir / "skill_trace.json"

    # ── hook builder ──

    def build_hooks(self) -> dict:
        """
        Return a hooks dict for ClaudeAgentOptions(hooks=...).

        Registers for PreToolUse, PostToolUse, PostToolUseFailure, and Stop events.
        """
        async def hook_callback(input_data: dict, tool_use_id: str, context) -> dict:
            hook_event = input_data.get("hook_event_name")
            try:
                if hook_event == "PreToolUse":
                    self._on_pre_tool_use(input_data, tool_use_id)
                elif hook_event == "PostToolUse":
                    self._on_post_tool_use(input_data, tool_use_id)
                elif hook_event == "PostToolUseFailure":
                    self._on_post_tool_use_failure(input_data, tool_use_id)
                elif hook_event == "Stop":
                    self._on_stop(input_data)
                elif hook_event == "UserPromptSubmit":
                    self._on_user_prompt(input_data)
            except Exception:
                logger.exception("SkillTracer hook error")
            return {}

        matcher = HookMatcher(hooks=[hook_callback])
        return {
            "PreToolUse": [matcher],
            "PostToolUse": [matcher],
            "PostToolUseFailure": [matcher],
            "UserPromptSubmit": [matcher],
            "Stop": [matcher],
        }

    # ── event handlers ──

    def _on_user_prompt(self, input_data: dict) -> None:
        question = input_data.get("prompt", "")
        session_id = input_data.get("session_id", "")
        now = datetime.now(timezone.utc).isoformat()

        with self._lock:
            self._session_trace = SessionTrace(
                session_id=session_id,
                question=question,
                start_time=now,
            )
            self._current_skill = None
            self._step_counter = 0
            self._pending_calls.clear()
            self._tool_skill_map.clear()
            self._start_time = time.perf_counter()

    def _on_pre_tool_use(self, input_data: dict, tool_use_id: str) -> None:
        tool_name = input_data.get("tool_name", "")
        tool_input = input_data.get("tool_input") or {}
        timestamp = datetime.now(timezone.utc).isoformat()
        session_id = input_data.get("session_id", "")

        if not tool_name:
            return

        with self._lock:
            # Ensure session trace exists (in case UserPromptSubmit didn't fire)
            if self._session_trace is None:
                self._session_trace = SessionTrace(
                    session_id=session_id,
                    question="",
                    start_time=timestamp,
                )
                self._start_time = time.perf_counter()

            # If this is a Skill invocation, start a new skill execution
            if tool_name == "Skill":
                self._finalize_current_skill()
                skill_name = tool_input.get("skill", "") if isinstance(tool_input, dict) else ""
                skill_args = tool_input.get("args", "") if isinstance(tool_input, dict) else str(tool_input)
                self._current_skill = SkillExecutionTrace(
                    skill_name=skill_name,
                    skill_args=str(skill_args),
                    start_time=timestamp,
                )
                self._session_trace.skill_executions.append(self._current_skill)
                logger.info(
                    f"[SkillTracer] Skill started: {skill_name} (args={str(skill_args)[:80]})"
                )

            # Create a pending step
            step = ToolCallStep(
                step_index=self._step_counter,
                tool_name=tool_name,
                tool_input=_truncate(tool_input),
                timestamp=timestamp,
            )
            self._step_counter += 1
            self._pending_calls[tool_use_id] = step

            # Map tool_use_id to current skill
            if self._current_skill is not None:
                self._tool_skill_map[tool_use_id] = self._current_skill.skill_name

    def _on_post_tool_use(self, input_data: dict, tool_use_id: str) -> None:
        with self._lock:
            step = self._pending_calls.pop(tool_use_id, None)
            if step is None:
                return

            step.tool_response = _serialize_tool_response(
                input_data.get("tool_response")
            )
            step.success = True
            step.latency_ms = self._calc_latency(step.timestamp)

            # Assign to appropriate container
            if tool_use_id in self._tool_skill_map:
                skill_name = self._tool_skill_map[tool_use_id]
                self._add_step_to_skill(skill_name, step)
            elif self._current_skill is not None:
                self._current_skill.steps.append(step)
            else:
                if self._session_trace is not None:
                    self._session_trace.standalone_steps.append(step)

    def _on_post_tool_use_failure(self, input_data: dict, tool_use_id: str) -> None:
        with self._lock:
            step = self._pending_calls.pop(tool_use_id, None)
            if step is None:
                return

            step.tool_response = input_data.get("error", "Unknown error")
            step.success = False
            step.error_message = input_data.get("error", "")
            step.latency_ms = self._calc_latency(step.timestamp)

            # Mark the parent skill as failed
            if self._current_skill is not None:
                self._current_skill.steps.append(step)
                self._current_skill.status = "failed"
            elif self._session_trace is not None:
                self._session_trace.standalone_steps.append(step)

    def _on_stop(self, input_data: dict) -> None:
        with self._lock:
            self._finalize_current_skill()
            if self._session_trace is not None:
                self._session_trace.end_time = datetime.now(timezone.utc).isoformat()
                if self._start_time is not None:
                    self._session_trace.total_duration_ms = (
                        time.perf_counter() - self._start_time
                    ) * 1000
            # Flush any orphaned pending calls
            for tool_use_id, step in list(self._pending_calls.items()):
                step.success = False
                step.error_message = "Turn ended before tool result received"
                if self._session_trace is not None:
                    self._session_trace.standalone_steps.append(step)
            self._pending_calls.clear()

    # ── helpers ──

    def _finalize_current_skill(self) -> None:
        """End the currently running skill execution."""
        if self._current_skill is None:
            return
        self._current_skill.end_time = datetime.now(timezone.utc).isoformat()
        if self._current_skill.status == "running":
            self._current_skill.status = "completed"
        start = datetime.fromisoformat(self._current_skill.start_time)
        end = datetime.fromisoformat(self._current_skill.end_time)
        self._current_skill.total_latency_ms = (end - start).total_seconds() * 1000
        logger.info(
            f"[SkillTracer] Skill ended: {self._current_skill.skill_name} "
            f"({len(self._current_skill.steps)} steps, "
            f"{self._current_skill.total_latency_ms:.0f}ms, "
            f"{self._current_skill.status})"
        )
        self._current_skill = None

    def _add_step_to_skill(self, skill_name: str, step: ToolCallStep) -> None:
        """Find the skill execution by name and add the step."""
        if self._session_trace is None:
            return
        for se in reversed(self._session_trace.skill_executions):
            if se.skill_name == skill_name:
                se.steps.append(step)
                return
        # Fallback: add to current skill
        if self._current_skill is not None:
            self._current_skill.steps.append(step)

    def _calc_latency(self, timestamp: str) -> float:
        """Calculate latency from timestamp to now in ms."""
        try:
            ts = datetime.fromisoformat(timestamp)
            now = datetime.now(timezone.utc)
            return (now - ts).total_seconds() * 1000
        except Exception:
            return 0.0

    # ── serialization ──

    def to_dict(self) -> dict | None:
        """Serialize current trace to a dict."""
        with self._lock:
            if self._session_trace is None:
                return None
            return self._serialize_trace(self._session_trace)

    async def save(self) -> str | None:
        """Save the current trace to skill_trace.json. Returns path or None."""
        data = self.to_dict()
        if data is None:
            return None
        self.output_dir.mkdir(parents=True, exist_ok=True)
        path = self.output_path
        async with aiofiles.open(path, "w", encoding="utf-8") as f:
            await f.write(json.dumps(data, ensure_ascii=False, indent=2))
        logger.info(f"[SkillTracer] Saved trace to {path}")
        return str(path)

    @staticmethod
    def _serialize_trace(trace: SessionTrace) -> dict:
        def _step(s: ToolCallStep) -> dict:
            return {
                "step_index": s.step_index,
                "tool_name": s.tool_name,
                "tool_input": s.tool_input,
                "tool_response": s.tool_response,
                "timestamp": s.timestamp,
                "latency_ms": round(s.latency_ms, 1),
                "success": s.success,
                "error_message": s.error_message,
            }

        def _skill(se: SkillExecutionTrace) -> dict:
            return {
                "skill_name": se.skill_name,
                "skill_args": se.skill_args,
                "start_time": se.start_time,
                "end_time": se.end_time,
                "status": se.status,
                "total_latency_ms": round(se.total_latency_ms, 1),
                "step_count": len(se.steps),
                "steps": [_step(s) for s in se.steps],
            }

        return {
            "session_id": trace.session_id,
            "question": trace.question,
            "start_time": trace.start_time,
            "end_time": trace.end_time,
            "total_duration_ms": round(trace.total_duration_ms, 1),
            "skill_count": len(trace.skill_executions),
            "standalone_step_count": len(trace.standalone_steps),
            "skill_executions": [_skill(se) for se in trace.skill_executions],
            "standalone_steps": [_step(s) for s in trace.standalone_steps],
        }
