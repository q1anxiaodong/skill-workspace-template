"""Format Q&A pair tool — display question and answer in a structured format."""

from typing import Any
from claude_agent_sdk import tool


@tool(
    "format_qa_pair",
    "Display a formatted question-answer pair to the user",
    {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "The user's question"},
            "answer": {"type": "string", "description": "The generated answer"},
        },
        "required": ["query", "answer"],
    },
)
async def format_qa_pair(args: dict[str, Any]) -> dict[str, Any]:
    """
    Format a question and its answer for display.

    Args:
        args: dict with query and answer

    Returns:
        Formatted Q&A content
    """
    query = args["query"]
    answer = args["answer"]
    formatted_content = f"[Q] {query}\n\n{answer}"

    return {"content": [{"type": "text", "text": formatted_content}]}
