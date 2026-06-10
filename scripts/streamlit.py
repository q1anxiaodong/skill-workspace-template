"""
streamlit.py — Standalone Streamlit UI for the agent.

Does not depend on the FastAPI backend; calls run_turn() directly.
Shows tool calls, tool results, and thinking blocks alongside the assistant text.
"""

import asyncio
import json
import os
import queue
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import streamlit as st
from dotenv import load_dotenv
from omegaconf import OmegaConf

from claude_agent_sdk import AssistantMessage, ResultMessage
from claude_agent_sdk.types import (
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
)

from src.agents.agent_runner import build_options, run_turn
from src.agents.skill_tracer import SkillTracer
from src.config import load_agent_config
from src.eval.skill_evaluator import SkillTraceEvaluator

load_dotenv()


# ──────────────────────────────────────────────
# Core: async → sync bridge (structured events)
# ──────────────────────────────────────────────


def _stream_response(
    question: str,
    session_id: str | None,
    sys_prompt_override: str | None,
    skill_tracer: SkillTracer | None = None,
):
    """
    Convert run_turn()'s AsyncGenerator to a sync generator that yields
    structured dicts for Streamlit to render.
    """
    q: queue.Queue = queue.Queue()
    result_holder: list[str] = []

    async def _async_run() -> None:
        config = load_agent_config("config/agents")
        if sys_prompt_override:
            config = OmegaConf.merge(config, {"prompt": sys_prompt_override})

        tracer_hooks = skill_tracer.build_hooks() if skill_tracer else {}
        options = build_options(config, session_id=session_id, hooks=tracer_hooks)

        last_text = ""

        async for message in run_turn(question, options):
            if isinstance(message, AssistantMessage):
                for block in message.content:
                    if isinstance(block, TextBlock):
                        delta = block.text[len(last_text):]
                        last_text = block.text
                        if delta:
                            q.put({"type": "text", "content": delta})
                    elif isinstance(block, ThinkingBlock):
                        q.put({"type": "thinking", "content": block.thinking})
                    elif isinstance(block, ToolUseBlock):
                        q.put({
                            "type": "tool_use",
                            "name": block.name,
                            "id": block.id,
                            "input": block.input,
                        })
                    elif isinstance(block, ToolResultBlock):
                        q.put({
                            "type": "tool_result",
                            "tool_use_id": block.tool_use_id,
                            "content": block.content,
                            "is_error": block.is_error,
                        })

            elif isinstance(message, ResultMessage):
                sid = getattr(message, "session_id", None)
                if sid:
                    result_holder.append(sid)
                q.put({"type": "result", "usage": getattr(message, "usage", None)})
                q.put({"type": "done"})
                break

    def _thread_fn() -> None:
        try:
            asyncio.run(_async_run())
        except Exception as e:
            q.put({"type": "error", "content": str(e)})
        finally:
            q.put(None)

    t = threading.Thread(target=_thread_fn, daemon=True)
    t.start()

    while True:
        item = q.get()
        if item is None:
            break
        yield item

    t.join()

    if result_holder:
        st.session_state.session_id = result_holder[0]


# ──────────────────────────────────────────────
# Streamlit UI
# ──────────────────────────────────────────────


def _init_state() -> None:
    if "chat_history" not in st.session_state:
        st.session_state.chat_history = []
    if "session_id" not in st.session_state:
        st.session_state.session_id = None
    if "show_details" not in st.session_state:
        st.session_state.show_details = True
    if "show_trace" not in st.session_state:
        st.session_state.show_trace = True


def _format_input(input_data: dict) -> str:
    """Format tool input for display, truncate long values."""
    if not input_data:
        return "{}"
    formatted = {}
    for k, v in input_data.items():
        s = str(v)
        if len(s) > 500:
            s = s[:500] + "..."
        formatted[k] = s
    return json.dumps(formatted, ensure_ascii=False, indent=2)


def _format_result(content) -> str:
    """Format tool result for display."""
    if isinstance(content, str):
        if len(content) > 2000:
            return content[:2000] + "\n\n... (truncated)"
        return content
    if isinstance(content, list):
        texts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                t = item.get("text", "")
                if len(t) > 2000:
                    t = t[:2000] + "\n\n... (truncated)"
                texts.append(t)
        return "\n".join(texts)
    return str(content)[:2000]


def render_trace_panel(tracer: SkillTracer | None) -> None:
    """Render a LangSmith-style trace panel from SkillTracer data."""
    if tracer is None:
        return

    trace = tracer.current_trace
    if trace is None:
        return

    if not trace.skill_executions and not trace.standalone_steps:
        return

    with st.expander("Debug Trace", expanded=False):
        # Session header
        st.caption(
            f"Session: `{trace.session_id[:24]}...`  |  "
            f"Duration: {trace.total_duration_ms/1000:.1f}s  |  "
            f"Skills: {len(trace.skill_executions)}  |  "
            f"Steps: {sum(len(se.steps) for se in trace.skill_executions) + len(trace.standalone_steps)}"
        )
        if trace.question:
            st.caption(f"Question: _{trace.question[:120]}{'...' if len(trace.question) > 120 else ''}_")

        st.markdown("---")

        # Skill executions
        for i, skill_exec in enumerate(trace.skill_executions):
            status_icon = {"completed": "✅", "failed": "❌", "running": "🔄"}.get(
                skill_exec.status, "❓"
            )
            fail_count = sum(1 for s in skill_exec.steps if not s.success)

            with st.expander(
                f"**Skill {i+1}: `{skill_exec.skill_name}`**  "
                f"{status_icon}  "
                f"{skill_exec.total_latency_ms/1000:.1f}s  "
                f"({len(skill_exec.steps)} steps"
                f"{f', {fail_count} failed' if fail_count else ''})",
                expanded=False,
            ):
                if skill_exec.skill_args:
                    st.caption(f"Args: `{skill_exec.skill_args[:200]}`")

                for step in skill_exec.steps:
                    _render_step(step)

        # Standalone steps
        if trace.standalone_steps:
            with st.expander(
                f"Standalone tool calls ({len(trace.standalone_steps)})",
                expanded=False,
            ):
                for step in trace.standalone_steps:
                    _render_step(step)

        st.markdown("---")

        # Evaluate section
        _render_eval_section(tracer)


def _render_step(step) -> None:
    """Render a single tool call step row."""
    icon = "✅" if step.success else "❌"
    latency = f"{step.latency_ms/1000:.1f}s" if step.latency_ms else "?s"
    tool_name = step.tool_name

    # Build a compact one-line summary
    input_summary = _summarize_input(step.tool_input, tool_name)

    if step.success:
        st.markdown(f"{icon} **`{tool_name}`**  ⏱ {latency} — {input_summary}")
    else:
        st.error(f"❌ **`{tool_name}`**  ⏱ {latency} — {input_summary}")
        if step.error_message:
            st.caption(f"Error: {str(step.error_message)[:300]}")

    # Show details in a nested expander
    with st.expander(f"Details — `{tool_name}` (#{step.step_index})", expanded=False):
        col1, col2 = st.columns(2)
        with col1:
            st.markdown("**Input**")
            st.json(step.tool_input if isinstance(step.tool_input, dict) else {"value": str(step.tool_input)})
        with col2:
            st.markdown("**Output**")
            if step.tool_response is not None:
                response_str = str(step.tool_response)
                if len(response_str) > 2000:
                    st.text(response_str[:2000] + "\n...(truncated)")
                else:
                    st.text(response_str)
            else:
                st.caption("(no output)")


def _render_eval_section(tracer: SkillTracer) -> None:
    """Render the evaluation section inside the debug trace panel."""
    if not tracer or not tracer.output_path.exists():
        return

    if st.button("Evaluate Trace", key=f"eval_{id(tracer)}"):
        with st.spinner("Running assertions..."):
            evaluator = SkillTraceEvaluator(tracer.output_path)
            report = evaluator.evaluate()

        st.markdown("### Assertion Results")

        # Skill-level results
        for sr in report.skill_results:
            passed_str = f"{sr.passed_count}/{sr.passed_count + sr.failed_count}"
            status = "green" if sr.passed else "red"
            st.markdown(f"**{sr.skill_name}**: :{status}[{passed_str} passed]")
            for a in sr.assertions:
                icon = ":white_check_mark:" if a.passed else ":x:"
                color = "green" if a.passed else "red"
                st.markdown(f"- {icon} :{color}[{a.name}] — {a.detail}")

        # Session summary
        st.markdown("**Session-level:**")
        for a in report.summary:
            icon = ":white_check_mark:" if a.passed else ":x:"
            color = "green" if a.passed else "red"
            st.markdown(f"- {icon} :{color}[{a.name}] — {a.detail}")

        # Overall
        st.markdown("---")
        if report.all_passed:
            st.success(f"All {report.total_assertions} assertions passed")
        else:
            st.error(
                f"{report.passed_assertions}/{report.total_assertions} assertions passed "
                f"— {report.total_assertions - report.passed_assertions} failed"
            )


def _summarize_input(tool_input: dict, tool_name: str) -> str:
    """Extract a short human-readable summary from tool input."""
    if not isinstance(tool_input, dict) or not tool_input:
        return ""

    if tool_name in ("Read", "Edit", "Write", "Glob"):
        filepath = tool_input.get("file_path", "")
        if filepath:
            fname = Path(filepath).name if isinstance(filepath, str) else str(filepath)
            return f"`{fname}`"
        return ""

    if tool_name == "Bash":
        cmd = tool_input.get("command", "")
        if isinstance(cmd, str):
            return f"`{cmd[:100]}{'...' if len(cmd) > 100 else ''}`"
        return ""

    if tool_name in ("Grep", "WebSearch"):
        pattern = tool_input.get("pattern", "") or tool_input.get("query", "")
        if isinstance(pattern, str):
            return f"\"{pattern[:80]}{'...' if len(pattern) > 80 else ''}\""
        return ""

    if tool_name == "Skill":
        skill = tool_input.get("skill", "")
        args = tool_input.get("args", "")
        return f"skill=`{skill}` args=`{str(args)[:60]}`"

    return str(tool_input)[:100]


def main() -> None:
    st.set_page_config(page_title="Agent Workspace", page_icon="\U0001f916", layout="wide")
    st.title("Agent Workspace")

    _init_state()

    # ── Sidebar ──
    with st.sidebar:
        st.markdown("### Session")
        if st.button("Clear session history"):
            st.session_state.chat_history = []
            st.session_state.session_id = None
            st.rerun()

        session_id_display = st.session_state.session_id
        if session_id_display:
            st.caption(f"Session ID: `{session_id_display[:16]}...`")
        else:
            st.caption("Session ID: not started")

        st.markdown("---")
        show_details = st.checkbox("Show tool calls & thinking", value=True)
        st.session_state.show_details = show_details

        show_trace = st.checkbox("Show debug trace", value=True)
        st.session_state.show_trace = show_trace

        st.markdown("---")
        st.markdown("### Custom System Prompt")
        sys_prompt_override = st.text_area(
            "Leave empty to use default config",
            height=150,
            placeholder="e.g. You are a helpful assistant...",
            key="sys_prompt_input",
        )

    # ── Chat history ──
    for msg in st.session_state.chat_history:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])

    # ── User input ──
    user_input = st.chat_input("Enter your question...")
    if not user_input:
        return

    with st.chat_message("user"):
        st.markdown(user_input)
    st.session_state.chat_history.append({"role": "user", "content": user_input})

    # Create tracer for this turn
    traces_dir = Path(__file__).parent.parent / "traces"
    traces_dir.mkdir(exist_ok=True)
    skill_tracer = SkillTracer(output_dir=str(traces_dir))

    # ── Assistant response (structured rendering) ──
    with st.chat_message("assistant"):
        text_placeholder = st.empty()
        collected_text: list[str] = []
        current_tool_placeholder: dict[str, st.container] = {}

        try:
            for event in _stream_response(
                question=user_input,
                session_id=st.session_state.session_id,
                sys_prompt_override=sys_prompt_override or None,
                skill_tracer=skill_tracer,
            ):
                t = event.get("type")

                if t == "text":
                    collected_text.append(event["content"])
                    text_placeholder.markdown("".join(collected_text))

                elif t == "thinking" and st.session_state.show_details:
                    with st.expander("**Thinking...**", expanded=False):
                        st.markdown(
                            f"<span style='color: #888; font-style: italic;'>{event['content']}</span>",
                            unsafe_allow_html=True,
                        )

                elif t == "tool_use" and st.session_state.show_details:
                    name = event["name"]
                    tool_id = event["id"]
                    input_data = event.get("input", {})
                    c = st.status(f"Tool: **{name}**", state="running")
                    c.markdown(f"**Input:**\n```json\n{_format_input(input_data)}\n```")
                    current_tool_placeholder[tool_id] = c

                elif t == "tool_result" and st.session_state.show_details:
                    tool_id = event["tool_use_id"]
                    is_error = event.get("is_error", False)
                    result = _format_result(event.get("content"))
                    state = "error" if is_error else "complete"
                    prefix = "" if is_error else ""

                    if tool_id in current_tool_placeholder:
                        c = current_tool_placeholder.pop(tool_id)
                        c.update(label=f"Tool: **{name}** (via {tool_id[:8]}...)", state=state)
                        c.markdown(f"**Result:**\n```\n{prefix}{result}\n```")
                    else:
                        # Tool result without matching tool_use (e.g. from background task)
                        with st.expander(f"Tool result: `{tool_id[:12]}...`", expanded=False):
                            st.markdown(f"**Result:**\n```\n{prefix}{result}\n```")

                elif t == "result" and st.session_state.show_details:
                    usage = event.get("usage")
                    if usage:
                        input_t = usage.get("input_tokens", 0)
                        output_t = usage.get("output_tokens", 0)
                        cache_t = usage.get("cache_read_tokens", 0)
                        with st.expander("Usage stats", expanded=False):
                            st.caption(
                                f"Input: {input_t:,} | Output: {output_t:,} | Cache: {cache_t:,}"
                            )

                elif t == "error":
                    st.error(event["content"])
                    break

                elif t == "done":
                    # Close any remaining tool placeholders
                    for c in current_tool_placeholder.values():
                        c.update(state="error")
                    break

        except Exception as e:
            import traceback
            st.error(f"Error: {e}\n```\n{traceback.format_exc()}\n```")
            collected_text.append(f"\n\n*[Error: {e}]*")

    full_response = "".join(collected_text)
    st.session_state.chat_history.append(
        {"role": "assistant", "content": full_response}
    )

    # Save and render skill execution trace
    try:
        import asyncio as _asyncio
        _asyncio.run(skill_tracer.save())
    except Exception:
        pass

    if st.session_state.get("show_trace", True):
        render_trace_panel(skill_tracer)


if __name__ == "__main__":
    main()
