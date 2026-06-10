from claude_agent_sdk import create_sdk_mcp_server
from claude_agent_sdk.types import McpSdkServerConfig
import logging

from .ipython import ipython_tool
from .show_sandbox_file import show_sandbox_file
from .format_qa_pair import format_qa_pair

logger = logging.getLogger(__name__)

# Tool registry: tool name → @tool()-decorated SdkMcpTool object
_tool_registry = {
    "ipython": ipython_tool,
    "show_sandbox_file": show_sandbox_file,
    "format_qa_pair": format_qa_pair,
}


def build_mcp_server(server_name: str, tool_names: list[str]) -> McpSdkServerConfig:
    """
    Build an in-process MCP server from a list of tool names.

    Args:
        server_name: Unique MCP server name, used for allowed_tools prefix.
        tool_names:  Tool names, must be registered in _tool_registry.

    Returns:
        McpSdkServerConfig, ready for ClaudeAgentOptions.mcp_servers.
    """
    tools = []
    for name in tool_names:
        if name not in _tool_registry:
            logger.warning(
                f"[build_mcp_server:{server_name}] Tool '{name}' not found in registry, skipping"
            )
            continue
        tools.append(_tool_registry[name])
        logger.info(f"[build_mcp_server:{server_name}] Registered tool: {name}")

    logger.info(
        f"[build_mcp_server:{server_name}] Built MCP server with {len(tools)} tools"
    )
    return create_sdk_mcp_server(server_name, tools=tools)


__all__ = [
    "build_mcp_server",
    "ipython_tool",
    "show_sandbox_file",
    "format_qa_pair",
]
