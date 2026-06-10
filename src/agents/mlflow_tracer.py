"""
MLflow Trace integration.

Wires Claude SDK hooks into MLflow Trace, building a
  run -> agent span -> subagent span -> tool span
hierarchy.

Typical usage::

    from src.agents.mlflow_tracer import MlflowTracer

    tracer = MlflowTracer()
    options = build_options(config, session_id=session_id, hooks=tracer.build_hooks())

    with mlflow.start_run(run_name="turn_1"):
        with mlflow.start_span(name="agent_turn", span_type=SpanType.AGENT) as root_span:
            tracer.set_root_span(root_span)
            async for message in run_turn(question, options):
                ...
        tracer.flush_spans()
"""

import logging
import threading
import time
from datetime import datetime

import mlflow
from mlflow.entities import SpanType
from mlflow.tracing.fluent import start_span_no_context, get_current_active_span

from claude_agent_sdk import HookMatcher

logger = logging.getLogger(__name__)


class MlflowTracer:
    """
    Encapsulates all MLflow Trace state and hook callbacks.

    Create a new instance per run to avoid global state pollution.
    """

    def __init__(self, model_name: str | None = None):
        self._trace_spans: dict[str, object] = {}
        self._subagent_spans: dict[str, object] = {}
        self._agent_span_storage = threading.local()

        # Performance tracking
        self._tool_start_times: dict[str, float] = {}
        self._subagent_start_times: dict[str, float] = {}
        self._model_name = model_name or "unknown"

        # Track tool calls per subagent
        self._subagent_tool_counts: dict[str, int] = {}
        self._subagent_tool_latencies: dict[str, list[int]] = {}

    # ── root span ──

    def set_root_span(self, span) -> None:
        self._agent_span_storage.span = span

    def _get_root_span(self):
        return getattr(self._agent_span_storage, "span", None)

    def clear_root_span(self) -> None:
        self._agent_span_storage.span = None

    # ── cleanup ──

    def flush_spans(self) -> None:
        """End all incomplete child spans. Call before ending the root span."""
        for span in list(self._trace_spans.values()):
            try:
                span.end()
            except Exception:
                pass
        self._trace_spans.clear()

        for span in list(self._subagent_spans.values()):
            try:
                span.end()
            except Exception:
                pass
        self._subagent_spans.clear()

    def cleanup(self) -> None:
        """End all incomplete spans, the MLflow run, and flush the OTel tracer provider."""
        self.flush_spans()

        if mlflow.active_run():
            mlflow.end_run()

        try:
            from opentelemetry import trace as otel_trace

            provider = otel_trace.get_tracer_provider()
            force_flush = getattr(provider, "force_flush", None)
            if callable(force_flush):
                force_flush(timeout_millis=5000)
        except Exception:
            pass

        logger.info("MLflow resources cleaned up")

    # ── internal hook implementation ──

    def _append_caller(self, input_data: dict, outputs: dict) -> None:
        outputs["session_id"] = input_data.get("session_id")
        if input_data.get("agent_id") is not None:
            outputs["caller_agent_id"] = input_data["agent_id"]
            outputs["caller_agent_type"] = input_data.get("agent_type") or "unknown"
        else:
            outputs["caller_agent_id"] = None
            outputs["caller_agent_type"] = None

    async def _handle_event(self, input_data: dict, tool_use_id: str, context) -> dict:
        hook_event = input_data.get("hook_event_name")

        if hook_event in ("SessionStart", "UserPromptSubmit"):
            return {}

        if hook_event == "SubagentStart":
            agent_id = input_data.get("agent_id")
            agent_type = input_data.get("agent_type") or "unknown"

            parent = self._get_root_span() or get_current_active_span()
            span = start_span_no_context(
                name=f"subagent_{agent_type}",
                span_type=SpanType.AGENT,
                parent_span=parent,
            )
            self._subagent_spans[agent_id] = span

            self._subagent_start_times[agent_id] = time.perf_counter()
            self._subagent_tool_counts[agent_id] = 0
            self._subagent_tool_latencies[agent_id] = []

            span.set_inputs(
                {
                    "agent_id": agent_id,
                    "agent_type": agent_type,
                    "session_id": input_data.get("session_id"),
                }
            )
            span.set_attributes(
                {
                    "agent.type": agent_type,
                    "agent.id": agent_id,
                    "model": self._model_name,
                }
            )
            return {}

        if hook_event == "PreToolUse":
            tool_name = input_data.get("tool_name")
            if not tool_name:
                logger.warning(f"PreToolUse event without tool_name: {tool_use_id}")
                return {}

            is_subagent = input_data.get("agent_id") is not None
            agent_id = input_data.get("agent_id") if is_subagent else None
            agent_type = (
                input_data.get("agent_type", "unknown") if is_subagent else None
            )
            session_id = input_data.get("session_id")

            span_name = (
                f"subagent_{agent_type}_tool.{tool_name}"
                if is_subagent
                else f"tool.{tool_name}"
            )
            parent = (
                self._subagent_spans.get(agent_id)
                if agent_id
                else self._get_root_span()
            ) or get_current_active_span()

            span = start_span_no_context(
                name=span_name,
                span_type=SpanType.TOOL,
                parent_span=parent,
            )
            self._trace_spans[tool_use_id] = span

            self._tool_start_times[tool_use_id] = time.perf_counter()

            span_inputs = {
                "tool_name": tool_name,
                "tool_input": input_data.get("tool_input"),
                "tool_use_id": tool_use_id,
                "session_id": session_id,
                "caller_agent_id": agent_id,
                "caller_agent_type": agent_type,
            }
            span.set_inputs(span_inputs)
            span.set_attributes(
                {
                    "tool.name": tool_name,
                    "tool.use_id": tool_use_id,
                    "is_subagent": is_subagent,
                    "session_id": session_id or "",
                }
            )
            if is_subagent:
                span.set_attributes({"agent.id": agent_id, "agent.type": agent_type})

            return {}

        if hook_event == "PostToolUse":
            span = self._trace_spans.pop(tool_use_id, None)
            if span:
                start_time = self._tool_start_times.pop(tool_use_id, None)
                latency_ms = 0
                if start_time:
                    latency_ms = int((time.perf_counter() - start_time) * 1000)

                agent_id = input_data.get("agent_id")
                if agent_id and agent_id in self._subagent_tool_counts:
                    self._subagent_tool_counts[agent_id] += 1
                    self._subagent_tool_latencies[agent_id].append(latency_ms)

                span.set_outputs(
                    {
                        "tool_response": input_data.get("tool_response"),
                    }
                )
                span.set_attributes(
                    {
                        "status": "success",
                        "latency_ms": latency_ms,
                    }
                )
                span.end()

            return {}

        if hook_event == "PostToolUseFailure":
            span = self._trace_spans.pop(tool_use_id, None)
            if span:
                start_time = self._tool_start_times.pop(tool_use_id, None)
                latency_ms = 0
                if start_time:
                    latency_ms = int((time.perf_counter() - start_time) * 1000)

                agent_id = input_data.get("agent_id")
                if agent_id and agent_id in self._subagent_tool_counts:
                    self._subagent_tool_counts[agent_id] += 1
                    self._subagent_tool_latencies[agent_id].append(latency_ms)

                error_message = input_data.get("error", "")

                span.set_outputs(
                    {
                        "error_message": error_message,
                    }
                )
                span.set_attributes(
                    {
                        "status": "failed",
                        "error.message": error_message,
                        "latency_ms": latency_ms,
                    }
                )
                if input_data.get("is_interrupt"):
                    span.set_attribute("error.type", "interrupt")

                span.end()
            return {}

        if hook_event == "SubagentStop":
            agent_id = input_data.get("agent_id")
            agent_type = input_data.get("agent_type")

            logger.info(f"[SubagentStop] agent_type={agent_type}, agent_id={agent_id}")

            span = self._subagent_spans.pop(agent_id, None)
            if span:
                start_time = self._subagent_start_times.pop(agent_id, None)
                latency_ms = 0
                if start_time:
                    latency_ms = int((time.perf_counter() - start_time) * 1000)

                tool_count = self._subagent_tool_counts.pop(agent_id, 0)
                tool_latencies = self._subagent_tool_latencies.pop(agent_id, [])
                total_tool_latency = sum(tool_latencies)
                avg_tool_latency = (
                    int(total_tool_latency / tool_count) if tool_count > 0 else 0
                )

                span.set_outputs(
                    {
                        "agent_type": agent_type,
                        "session_id": input_data.get("session_id"),
                        "tool_call_count": tool_count,
                        "total_tool_latency_ms": total_tool_latency,
                        "avg_tool_latency_ms": avg_tool_latency,
                    }
                )
                span.set_attributes(
                    {
                        "status": "success",
                        "latency_ms": latency_ms,
                        "tool_call_count": tool_count,
                        "total_tool_latency_ms": total_tool_latency,
                        "avg_tool_latency_ms": avg_tool_latency,
                    }
                )
                span.end()

            return {}

        if hook_event == "Stop":
            for span in list(self._trace_spans.values()):
                try:
                    span.end()
                except Exception:
                    pass
            self._trace_spans.clear()
            for span in list(self._subagent_spans.values()):
                try:
                    span.end()
                except Exception:
                    pass
            self._subagent_spans.clear()

            return {}

        if hook_event == "Notification":
            try:
                mlflow.log_param(
                    f"notification_{datetime.now().timestamp()}",
                    str(
                        {
                            "message": input_data.get("message"),
                            "type": input_data.get("notification_type"),
                            "title": input_data.get("title"),
                        }
                    ),
                )
            except Exception:
                pass
            return {}

        logger.debug(f"Ignored hook event: {hook_event}")
        return {}

    async def hook_callback(self, input_data: dict, tool_use_id: str, context) -> dict:
        """Unified hook entry point, compatible with Claude SDK HookMatcher."""
        try:
            return await self._handle_event(input_data, tool_use_id, context)
        except Exception as e:
            logger.error(f"MLflow trace logging failed: {e}")
        return {}

    # ── public interface ──

    def build_hooks(self) -> dict:
        """Return a dict ready for ClaudeAgentOptions(hooks=...)."""
        matcher = HookMatcher(hooks=[self.hook_callback])
        return {
            "PreToolUse": [matcher],
            "PostToolUse": [matcher],
            "PostToolUseFailure": [matcher],
            "UserPromptSubmit": [matcher],
            "Stop": [matcher],
            "SubagentStart": [matcher],
            "SubagentStop": [matcher],
            "Notification": [matcher],
        }
