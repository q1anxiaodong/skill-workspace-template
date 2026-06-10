"""
Tool call history tracker.

Records all tool calls during agent execution for later analysis and data pipeline use.
"""

import json
from typing import List, Dict, Any
from datetime import datetime
from pathlib import Path
import logging
import aiofiles

logger = logging.getLogger(__name__)


class ToolCallTracker:
    """Tracks tool call history across agent execution."""

    def __init__(self, output_dir: str = "output"):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.tool_calls: List[Dict[str, Any]] = []
        self._pending_calls: Dict[str, Dict[str, Any]] = {}

    def add_tool_call(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        result: Any,
        timestamp: str = None,
        agent_name: str = None,
    ):
        """Record a single tool call."""
        call_record = {
            "tool_name": tool_name,
            "arguments": arguments,
            "result": result,
            "timestamp": timestamp or datetime.now().isoformat(),
        }
        if agent_name:
            call_record["agent_name"] = agent_name

        self.tool_calls.append(call_record)
        agent_info = f" by {agent_name}" if agent_name else ""
        logger.info(f"[ToolCallTracker] Recorded call to {tool_name}{agent_info}")

    async def save(self, filename: str = "tool_calls.json") -> str:
        """Save tool calls to a JSON file asynchronously."""
        output_path = self.output_dir / filename
        async with aiofiles.open(output_path, "w", encoding="utf-8") as f:
            await f.write(
                json.dumps(
                    {
                        "total_calls": len(self.tool_calls),
                        "tool_calls": self.tool_calls,
                        "created_at": datetime.now().isoformat(),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )

        logger.info(
            f"[ToolCallTracker] Saved {len(self.tool_calls)} tool calls to {output_path}"
        )
        return str(output_path)

    def clear(self):
        """Clear all recorded tool calls."""
        self.tool_calls = []

    @staticmethod
    async def load(filepath: str) -> List[Dict[str, Any]]:
        """Load tool calls from a JSON file asynchronously."""
        async with aiofiles.open(filepath, "r", encoding="utf-8") as f:
            content = await f.read()
            data = json.loads(content)
            return data.get("tool_calls", [])

    def build_hooks(self) -> dict:
        """
        Return a hooks dict ready for ClaudeAgentOptions(hooks=...).

        Records tool calls from ALL agents (no filter).
        Saves to tool_calls.json on SubagentStop and Stop events.
        """
        from claude_agent_sdk import HookMatcher

        async def hook_callback(input_data: dict, tool_use_id: str, context) -> dict:
            hook_event = input_data.get("hook_event_name")

            if hook_event == "PreToolUse":
                tool_name = input_data.get("tool_name")
                if tool_name:
                    self._pending_calls[tool_use_id] = {
                        "tool_name": tool_name,
                        "tool_input": input_data.get("tool_input"),
                        "timestamp": datetime.now().isoformat(),
                        "agent_type": input_data.get("agent_type"),
                    }

            elif hook_event == "PostToolUse":
                if tool_use_id in self._pending_calls:
                    call_info = self._pending_calls.pop(tool_use_id)
                    self.add_tool_call(
                        tool_name=call_info["tool_name"],
                        arguments=call_info["tool_input"],
                        result=input_data.get("tool_response"),
                        timestamp=call_info["timestamp"],
                        agent_name=call_info.get("agent_type"),
                    )

            elif hook_event == "SubagentStop":
                if self.tool_calls:
                    await self.save("tool_calls.json")

            elif hook_event == "Stop":
                if self.tool_calls:
                    await self.save("tool_calls.json")

            return {}

        matcher = HookMatcher(hooks=[hook_callback])
        return {
            "PreToolUse": [matcher],
            "PostToolUse": [matcher],
            "SubagentStop": [matcher],
            "Stop": [matcher],
        }
