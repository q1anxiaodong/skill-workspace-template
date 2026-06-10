"""Show sandbox file tool — validate and confirm files in sandbox directory."""

from pathlib import Path
from typing import Any
from claude_agent_sdk import tool


@tool(
    "show_sandbox_file",
    "Display a file from the sandbox directory to the user",
    {
        "type": "object",
        "properties": {
            "sandbox_path": {"type": "string", "description": "Sandbox working directory path"},
            "filename": {
                "type": "string",
                "description": "File path relative to sandbox directory",
            },
            "label": {
                "type": "string",
                "description": "Optional human-readable label for the file type (e.g. 'report', 'chart')",
            },
        },
        "required": ["sandbox_path", "filename"],
    },
)
async def show_sandbox_file(args: dict[str, Any]) -> dict[str, Any]:
    """
    Validate that a file exists in the sandbox and return a confirmation.

    The file stays in the sandbox directory. This tool provides the frontend
    with a signal that the file is ready for display.

    Args:
        args: dict with sandbox_path, filename, and optional label

    Returns:
        Confirmation message
    """
    sandbox_path = Path(args["sandbox_path"]).resolve()
    filename = args["filename"]
    label = args.get("label", "File")

    if not sandbox_path.exists():
        return {
            "content": [
                {
                    "type": "text",
                    "text": f"Sandbox directory not found: {sandbox_path}",
                }
            ]
        }

    source_file = (sandbox_path / filename).resolve()
    if not source_file.is_relative_to(sandbox_path):
        return {
            "content": [
                {"type": "text", "text": "Invalid filename: path traversal detected"}
            ]
        }

    if not source_file.exists():
        return {
            "content": [
                {"type": "text", "text": f"{filename} not found in sandbox"}
            ]
        }

    if not source_file.is_file():
        return {
            "content": [
                {"type": "text", "text": f"Not a file: {source_file}"}
            ]
        }

    return {
        "content": [
            {"type": "text", "text": f"{label} ready: {filename}"}
        ]
    }
