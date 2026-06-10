"""
common.py — lightweight shared types used by the Agent layer and API layer.

Message streaming is driven by ClaudeSDKClient.receive_response().
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from claude_agent_sdk import AssistantMessage, ResultMessage, UserMessage
from claude_agent_sdk.types import (
    StreamEvent,
    TaskNotificationMessage,
    TaskProgressMessage,
    TaskStartedMessage,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
)


@dataclass
class AgentTurn:
    """Records all messages from a single conversation turn for API SSE history."""

    messages: list[Any] = field(default_factory=list)

    def append(self, message: Any) -> None:
        self.messages.append(message)

    def to_history(self) -> list[dict]:
        return [serialize_message(msg) for msg in self.messages]


def serialize_message(message: Any) -> dict:
    """
    Serialize a claude_agent_sdk message object to a dict for SSE transport or logging.
    """
    if isinstance(message, AssistantMessage):
        blocks = []
        for block in message.content:
            if isinstance(block, TextBlock):
                blocks.append({"type": "text", "text": block.text})
            elif isinstance(block, ThinkingBlock):
                blocks.append({"type": "thinking", "thinking": block.thinking})
            elif isinstance(block, ToolUseBlock):
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": block.id,
                        "name": block.name,
                        "input": block.input,
                    }
                )
            elif isinstance(block, ToolResultBlock):
                blocks.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block.tool_use_id,
                        "content": block.content,
                        "is_error": block.is_error,
                    }
                )
            else:
                blocks.append({"type": "unknown", "raw": str(block)})
        return {
            "type": "assistant",
            "content": blocks,
            "model": getattr(message, "model", None),
        }

    elif isinstance(message, ResultMessage):
        return {
            "type": "result",
            "subtype": message.subtype,
            "session_id": message.session_id,
            "result": message.result,
            "is_error": message.is_error,
            "num_turns": message.num_turns,
            "duration_ms": message.duration_ms,
            "total_cost_usd": message.total_cost_usd,
            "usage": message.usage,
        }

    elif isinstance(message, TaskStartedMessage):
        return {
            "type": "task_started",
            "task_id": message.task_id,
            "description": message.description,
            "session_id": message.session_id,
        }

    elif isinstance(message, TaskProgressMessage):
        return {
            "type": "task_progress",
            "task_id": message.task_id,
            "description": message.description,
            "session_id": message.session_id,
            "usage": message.usage,
            "last_tool_name": message.last_tool_name,
        }

    elif isinstance(message, TaskNotificationMessage):
        return {
            "type": "task_notification",
            "task_id": message.task_id,
            "status": message.status,
            "summary": message.summary,
            "session_id": message.session_id,
            "usage": message.usage,
        }

    elif isinstance(message, StreamEvent):
        return {
            "type": "stream_event",
            "uuid": message.uuid,
            "session_id": message.session_id,
            "event": message.event,
        }

    elif isinstance(message, UserMessage):
        if isinstance(message.content, str):
            blocks = [{"type": "text", "text": message.content}]
        elif isinstance(message.content, list):
            blocks = []
            for block in message.content:
                if isinstance(block, TextBlock):
                    blocks.append({"type": "text", "text": block.text})
                elif isinstance(block, ThinkingBlock):
                    blocks.append({"type": "thinking", "thinking": block.thinking})
                elif isinstance(block, ToolUseBlock):
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": block.id,
                            "name": block.name,
                            "input": block.input,
                        }
                    )
                elif isinstance(block, ToolResultBlock):
                    blocks.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": block.tool_use_id,
                            "content": block.content,
                            "is_error": block.is_error,
                        }
                    )
                else:
                    blocks.append({"type": "unknown", "raw": str(block)})
        else:
            blocks = [{"type": "unknown", "raw": str(message.content)}]

        return {
            "type": "user",
            "content": blocks,
            "uuid": getattr(message, "uuid", None),
            "parent_tool_use_id": getattr(message, "parent_tool_use_id", None),
        }

    else:
        return {"type": message.__class__.__name__, "raw": str(message)}
