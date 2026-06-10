"""
util.py — terminal printing helpers for streaming agent output.
"""

from __future__ import annotations

from typing import AsyncGenerator, Any

from claude_agent_sdk import AssistantMessage, ResultMessage
from claude_agent_sdk.types import ToolUseBlock, ToolResultBlock


def _color(text: str, color: str) -> str:
    codes = {
        "blue": "\033[94m",
        "green": "\033[92m",
        "yellow": "\033[93m",
        "red": "\033[91m",
        "purple": "\033[95m",
        "reset": "\033[0m",
    }
    return f"{codes.get(color, '')}{text}{codes['reset']}"


async def print_stream_msg(
    async_generator: AsyncGenerator[Any, None],
) -> None:
    """
    Iterate over the message stream from an agent call and print formatted output
    to the terminal with color coding.

    Tool use/result blocks and result messages are highlighted for visibility.
    """
    async for message in async_generator:
        if isinstance(message, AssistantMessage):
            for block in message.content:
                if isinstance(block, ToolUseBlock):
                    print(
                        _color(f"[Tool ▶] {block.name}", "red"),
                        _color(str(block.input)[:200], "yellow"),
                        flush=True,
                    )
                elif isinstance(block, ToolResultBlock):
                    print(
                        _color("[Tool ◀] result", "yellow"),
                        _color(str(block.content)[:200], "green"),
                        flush=True,
                    )
        elif isinstance(message, ResultMessage):
            print(
                _color(f"\n[Done] subtype={message.subtype}", "blue"),
                flush=True,
            )
