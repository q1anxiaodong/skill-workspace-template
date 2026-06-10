"""
agent_runner.py — Agent core: builds ClaudeAgentOptions and runs conversation turns.

Exposes two public functions:
  - build_options() → build ClaudeAgentOptions from YAML config
  - run_turn()      → single conversation turn (async with ClaudeSDKClient)

Multi-turn conversations use ClaudeAgentOptions(resume=session_id).

MCP servers and subagents are both driven by config (main_agent.yaml).
If neither is configured, the agent runs in single-agent mode.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any

from claude_agent_sdk import (
    AgentDefinition,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultMessage,
)
from claude_agent_sdk.types import (
    PermissionResultAllow,
    ToolPermissionContext,
)

from omegaconf import OmegaConf

from src.tools import build_mcp_server
from src.services.agent_service import build_runtime_env

logger = logging.getLogger(__name__)

# Built-in Claude Code tools that don't need MCP prefix
_BUILTIN_TOOLS = {"Skill", "Read", "Write", "Bash", "Edit", "Glob", "Grep", "Agent"}


async def _allow_all(
    _tool_name: str,
    _input_data: dict,
    _context: ToolPermissionContext,
) -> PermissionResultAllow:
    """Allow all tool calls."""
    return PermissionResultAllow(updated_input=_input_data)


def _build_mcp_servers(config: Any) -> dict:
    """
    Build MCP server configs from the mcp_servers section of main_agent.yaml.

    Returns:
        dict of {server_name: McpSdkServerConfig}
    """
    mcp_servers = {}
    if not hasattr(config, "mcp_servers") or not config.mcp_servers:
        return mcp_servers

    for server_name, cfg in config.mcp_servers.items():
        tool_names = list(cfg.get("tools", []))
        mcp_servers[server_name] = build_mcp_server(server_name, tool_names)
        logger.info(
            f"Built MCP server '{server_name}' with {len(tool_names)} tools"
        )

    return mcp_servers


def _build_tool_to_server_map(config: Any) -> dict[str, str]:
    """
    Build {tool_name: server_name} mapping from MCP config.
    Used to resolve subagent tool references with the correct MCP prefix.
    """
    tool_map = {}
    if not hasattr(config, "mcp_servers") or not config.mcp_servers:
        return tool_map

    for server_name, cfg in config.mcp_servers.items():
        for tool_name in cfg.get("tools", []):
            tool_map[tool_name] = server_name

    return tool_map


def _build_subagents(config: Any, sandbox_dir: str | None) -> dict[str, AgentDefinition]:
    """
    Load and register subagents from config.
    If no subagents section exists, returns an empty dict.
    """
    agents: dict[str, AgentDefinition] = {}

    if not hasattr(config, "subagents") or not config.subagents:
        return agents

    from pathlib import Path
    import yaml

    subagents_config = config.subagents
    config_dir = subagents_config.get("config_dir", "config/agents/subagents")
    agent_names = subagents_config.get("agents", [])
    tool_to_server = _build_tool_to_server_map(config)

    for agent_name in agent_names:
        agent_config_path = Path(config_dir) / f"{agent_name}.yaml"
        if not agent_config_path.exists():
            logger.warning(f"Subagent config not found: {agent_config_path}")
            continue

        with open(agent_config_path, "r", encoding="utf-8") as f:
            sub_config = OmegaConf.create(yaml.safe_load(f))

        # Resolve tool names: builtins stay as-is, MCP tools get prefix
        sub_tools = []
        for tool in sub_config.get("tools", []):
            if tool in _BUILTIN_TOOLS:
                sub_tools.append(tool)
            elif tool in tool_to_server:
                server = tool_to_server[tool]
                sub_tools.append(f"mcp__{server}__{tool}")
            else:
                logger.warning(
                    f"Unknown tool '{tool}' for agent '{agent_name}', skipping"
                )

        # Inject sandbox path into sub-agent prompt
        sub_prompt = sub_config.get("prompt", "")
        if sandbox_dir:
            sub_prompt += "\n\n# Sandbox Environment\n"
            sub_prompt += f"Sandbox directory: {sandbox_dir}\n"
            sub_prompt += f"Working directory: {sandbox_dir}\n"
            sub_prompt += f"Skills location: {sandbox_dir}/.claude/skills/\n"
            sub_prompt += "\nAll file operations and script execution must happen within the sandbox directory.\n"

        agents[agent_name] = AgentDefinition(
            description=sub_config.get("description", ""),
            prompt=sub_prompt,
            tools=sub_tools,
        )
        logger.info(
            f"Registered subagent '{agent_name}' with {len(sub_tools)} tools"
        )

    return agents


def build_options(
    config: Any,
    session_id: str | None = None,
    hooks: dict | None = None,
    sandbox_dir: str | None = None,
    provider: str | None = None,
) -> ClaudeAgentOptions:
    """
    Build ClaudeAgentOptions from agent configuration.

    Args:
        config:      OmegaConf config object (from main_agent.yaml)
        session_id:  Existing session ID for multi-turn resume; None for first turn
        hooks:       Optional hooks config
        sandbox_dir: Sandbox directory path
        provider:    LLM provider name
    """
    # ===== 1. Build system_prompt =====
    system_prompt = config.get("prompt", "")
    if sandbox_dir:
        system_prompt += "\n\n# Sandbox Environment\n"
        system_prompt += f"- Working directory (cwd): {sandbox_dir}\n"
        system_prompt += "- All file operations use relative paths, executed in the sandbox\n"

    # ===== 2. Build MCP servers from config =====
    mcp_servers = _build_mcp_servers(config)

    # ===== 3. Build subagents from config =====
    agents = _build_subagents(config, sandbox_dir)

    # ===== 4. Build ClaudeAgentOptions =====
    return ClaudeAgentOptions(
        system_prompt=system_prompt,
        allowed_tools=list(config.get("allowed_tools", [])),
        mcp_servers=mcp_servers,
        agents=agents,
        can_use_tool=_allow_all,
        resume=session_id,
        hooks=hooks or {},
        cwd=sandbox_dir,
        setting_sources=["project"],
        env=build_runtime_env(provider),
    )


async def run_turn(
    question: str,
    options: ClaudeAgentOptions,
) -> AsyncIterator[Any]:
    """
    Run a single conversation turn, yielding each message until ResultMessage.
    """
    async with ClaudeSDKClient(options=options) as client:
        logger.info(f"[run_turn] Querying: {question[:80]}...")
        await client.query(question)

        last_message = None
        async for message in client.receive_response():
            last_message = message
            msg_type = type(message).__name__
            if isinstance(message, ResultMessage):
                logger.info(
                    "[run_turn] ResultMessage: subtype=%s is_error=%s stop_reason=%s "
                    "num_turns=%s usage=%s",
                    message.subtype,
                    message.is_error,
                    message.stop_reason,
                    message.num_turns,
                    message.usage,
                )
                logger.debug("[run_turn] ResultMessage raw: %s", vars(message))
            else:
                logger.debug("[run_turn] %s received", msg_type)
            yield message

        if last_message is None or not isinstance(last_message, ResultMessage):
            logger.warning("[run_turn] Stream ended without ResultMessage")
