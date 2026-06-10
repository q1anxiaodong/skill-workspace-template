from __future__ import annotations

import asyncio
import base64
import logging
import mimetypes
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Literal

from claude_agent_sdk import (
    AgentDefinition,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultMessage,
)
from claude_agent_sdk.types import PermissionResultAllow, ToolPermissionContext
from omegaconf import OmegaConf

from src.agents.common import serialize_message
from src.config import load_agent_config
from src.services.session_store import InMemorySessionStore, SessionRecord
from src.tools import build_mcp_server
from src.workspace import WorkspaceManager

SessionStatus = Literal["created", "resumed", "reset"]
logger = logging.getLogger(__name__)

MAX_ARTIFACT_INLINE_BYTES = 256 * 1024

RUNTIME_ENV_KEYS = (
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
    "no_proxy",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_API_KEY",
    "API_TIMEOUT_MS",
    "ANTHROPIC_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_SMALL_FAST_MODEL",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
    "DISABLE_NON_ESSENTIAL_MODEL_CALLS",
    "DISABLE_TELEMETRY",
    "ANTHROPIC_CUSTOM_HEADERS",
)

# Built-in tools that don't need MCP prefix
_BUILTIN_TOOLS = {"Skill", "Read", "Write", "Bash", "Edit", "Glob", "Grep", "Agent"}


def _deepseek_defaults() -> dict[str, str]:
    return {
        "HTTPS_PROXY": os.environ.get("AGENT_HTTP_PROXY", ""),
        "HTTP_PROXY": os.environ.get("AGENT_HTTP_PROXY", ""),
        "ANTHROPIC_BASE_URL": "https://api.deepseek.com/anthropic",
        "ANTHROPIC_AUTH_TOKEN": os.environ.get("DEEPSEEK_API_TOKEN", ""),
        "API_TIMEOUT_MS": "3000000",
        "ANTHROPIC_MODEL": "deepseek-chat",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": "deepseek-chat",
        "ANTHROPIC_DEFAULT_OPUS_MODEL": "deepseek-chat",
        "ANTHROPIC_DEFAULT_SONNET_MODEL": "deepseek-chat",
        "ANTHROPIC_SMALL_FAST_MODEL": "deepseek-chat",
    }


def _claude_defaults() -> dict[str, str]:
    return {
        "HTTP_PROXY": "",
        "HTTPS_PROXY": "",
        "ANTHROPIC_AUTH_TOKEN": os.environ.get("CLAUDE_PROXY_TOKEN", ""),
        "ANTHROPIC_BASE_URL": "http://localhost:8777",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": "claude-4.5-haiku",
        "ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-4.5-opus-thinking",
        "ANTHROPIC_DEFAULT_SONNET_MODEL": "claude-4.5-sonnet",
        "ANTHROPIC_MODEL": "claude-4.5-sonnet",
        "ANTHROPIC_SMALL_FAST_MODEL": "claude-4.5-haiku",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_NON_ESSENTIAL_MODEL_CALLS": "1",
        "DISABLE_TELEMETRY": "1",
    }


def _glm_defaults() -> dict[str, str]:
    return {
        "ANTHROPIC_BASE_URL": "https://open.bigmodel.cn/api/anthropic",
        "ANTHROPIC_AUTH_TOKEN": os.environ.get("GLM_API_TOKEN", ""),
        "ANTHROPIC_MODEL": "glm-5",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": "glm-5",
        "ANTHROPIC_DEFAULT_OPUS_MODEL": "glm-5",
        "ANTHROPIC_DEFAULT_SONNET_MODEL": "glm-5",
        "ANTHROPIC_SMALL_FAST_MODEL": "glm-5",
    }


def _litellm_defaults() -> dict[str, str]:
    model = os.environ.get("LITELLM_MODEL", "claude-opus-4-7")
    custom_headers = os.environ.get("LITELLM_CUSTOM_HEADERS", "")
    result = {
        "HTTP_PROXY": "",
        "HTTPS_PROXY": "",
        "ANTHROPIC_BASE_URL": os.environ.get("LITELLM_BASE_URL", ""),
        "ANTHROPIC_AUTH_TOKEN": os.environ.get("LITELLM_API_TOKEN", ""),
        "ANTHROPIC_MODEL": model,
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": model,
        "ANTHROPIC_DEFAULT_OPUS_MODEL": model,
        "ANTHROPIC_DEFAULT_SONNET_MODEL": model,
        "ANTHROPIC_SMALL_FAST_MODEL": model,
    }
    if custom_headers:
        result["ANTHROPIC_CUSTOM_HEADERS"] = custom_headers
    result["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    result["DISABLE_NON_ESSENTIAL_MODEL_CALLS"] = "1"
    result["DISABLE_TELEMETRY"] = "1"
    return result


_PROVIDER_PRESETS: dict[str, Callable[[], dict[str, str]]] = {
    "deepseek": _deepseek_defaults,
    "claude": _claude_defaults,
    "glm": _glm_defaults,
    "litellm": _litellm_defaults,
}


def build_runtime_env(provider: str | None = None) -> dict[str, str]:
    """Read runtime config from os.environ; fall back to provider preset if not set."""
    env = {key: value for key in RUNTIME_ENV_KEYS if (value := os.environ.get(key))}
    if "ANTHROPIC_MODEL" not in env:
        resolved = provider or os.environ.get("LLM_PROVIDER", "deepseek")
        defaults_fn = _PROVIDER_PRESETS.get(resolved, _deepseek_defaults)
        env.update(defaults_fn())
        logger.info("Using provider preset: %s", resolved)
    return env


async def _allow_all(
    _tool_name: str,
    _input_data: dict,
    _context: ToolPermissionContext,
) -> PermissionResultAllow:
    return PermissionResultAllow(updated_input=_input_data)


def _build_mcp_servers(config: Any) -> dict:
    """Build MCP server configs from the mcp_servers section of config."""
    servers = {}
    if not hasattr(config, "mcp_servers") or not config.mcp_servers:
        return servers

    for server_name, cfg in config.mcp_servers.items():
        tool_names = list(cfg.get("tools", []))
        servers[server_name] = build_mcp_server(server_name, tool_names)
        logger.info(f"Built MCP server '{server_name}' with {len(tool_names)} tools")

    return servers


def _build_tool_to_server_map(config: Any) -> dict[str, str]:
    """Build {tool_name: server_name} mapping from MCP config."""
    tool_map = {}
    if not hasattr(config, "mcp_servers") or not config.mcp_servers:
        return tool_map

    for server_name, cfg in config.mcp_servers.items():
        for tool_name in cfg.get("tools", []):
            tool_map[tool_name] = server_name

    return tool_map


def _build_subagents(config: Any, sandbox_dir: str | None) -> dict[str, AgentDefinition]:
    """Load and register subagents from config. Returns empty dict if none configured."""
    agents: dict[str, AgentDefinition] = {}

    if not hasattr(config, "subagents") or not config.subagents:
        return agents

    import yaml

    subagents_config = config.subagents
    config_dir = subagents_config.get("config_dir", "config/agents/subagents")
    agent_names = subagents_config.get("agents", [])
    tool_to_server = _build_tool_to_server_map(config)

    for agent_name in agent_names:
        agent_path = Path(config_dir) / f"{agent_name}.yaml"
        if not agent_path.exists():
            logger.warning(f"Subagent config not found: {agent_path}")
            continue

        with open(agent_path, "r", encoding="utf-8") as f:
            sub_config = OmegaConf.create(yaml.safe_load(f))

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
        logger.info(f"Registered subagent '{agent_name}' with {len(sub_tools)} tools")

    return agents


def _build_artifact_payload(
    tool_name: str, tool_input: dict[str, Any]
) -> dict[str, Any] | None:
    """Build an artifact payload from a workspace tool call."""
    # format_qa_pair tool
    if tool_name.endswith("__format_qa_pair"):
        query = tool_input.get("query")
        answer = tool_input.get("answer")
        if not query or not answer:
            return None

        content = f"[Q] {query}\n\n{answer}"
        size_bytes = len(content.encode("utf-8"))
        truncated = size_bytes > MAX_ARTIFACT_INLINE_BYTES
        return {
            "tool_name": tool_name,
            "query": query,
            "answer": answer,
            "content_type": "text/plain",
            "encoding": "utf-8",
            "content": content if not truncated else content[:MAX_ARTIFACT_INLINE_BYTES],
            "truncated": truncated,
            "size_bytes": size_bytes,
        }

    # show_sandbox_file tool
    sandbox_path_raw = tool_input.get("sandbox_path")
    filename = tool_input.get("filename")
    if not sandbox_path_raw or not filename:
        return None

    sandbox_path = Path(sandbox_path_raw).resolve()
    source_path = (sandbox_path / filename).resolve()
    if not source_path.is_relative_to(sandbox_path):
        return None
    if not source_path.exists() or not source_path.is_file():
        return None

    raw_bytes = source_path.read_bytes()
    size_bytes = len(raw_bytes)
    truncated = size_bytes > MAX_ARTIFACT_INLINE_BYTES
    if truncated:
        raw_bytes = raw_bytes[:MAX_ARTIFACT_INLINE_BYTES]

    try:
        content = raw_bytes.decode("utf-8")
        encoding = "utf-8"
    except UnicodeDecodeError:
        content = base64.b64encode(raw_bytes).decode("ascii")
        encoding = "base64"

    content_type = mimetypes.guess_type(filename)[0] or (
        "application/octet-stream" if encoding == "base64" else "text/plain"
    )

    return {
        "tool_name": tool_name,
        "filename": filename,
        "sandbox_path": str(sandbox_path),
        "source_path": str(source_path),
        "content_type": content_type,
        "encoding": encoding,
        "content": content,
        "truncated": truncated,
        "size_bytes": size_bytes,
    }


@dataclass(frozen=True, slots=True)
class ServiceChunk:
    event: Literal["message", "artifact", "error", "end"]
    data: dict[str, Any]


@dataclass(slots=True)
class PreparedAgentRun:
    question: str
    session_id: str
    session_status: SessionStatus
    session_store: InMemorySessionStore
    options: Any
    client_cls: type
    message_logger: Any = None
    skill_tracer: Any = None

    def _extract_artifact_chunks(
        self,
        payload: dict[str, Any],
        pending_artifacts: dict[str, dict[str, Any]],
    ) -> list[ServiceChunk]:
        if payload.get("type") not in ("assistant", "user"):
            return []

        chunks: list[ServiceChunk] = []
        for block in payload.get("content", []):
            if not isinstance(block, dict):
                continue

            if block.get("type") == "tool_use":
                tool_name = block.get("name", "")
                tool_use_id = block.get("id")
                tool_input = block.get("input")
                if tool_use_id and isinstance(tool_input, dict) and (
                    "__format_qa_pair" in tool_name or "__show_sandbox_file" in tool_name
                ):
                    pending_artifacts[tool_use_id] = {
                        "tool_name": tool_name,
                        "tool_input": tool_input,
                    }
                continue

            if block.get("type") != "tool_result":
                continue

            tool_use_id = block.get("tool_use_id")
            if not tool_use_id:
                continue

            artifact_meta = pending_artifacts.pop(tool_use_id, None)
            if artifact_meta is None or block.get("is_error"):
                continue

            artifact_payload = _build_artifact_payload(
                artifact_meta["tool_name"],
                artifact_meta["tool_input"],
            )
            if artifact_payload is not None:
                logger.info(
                    f"Emitting artifact event for tool '{artifact_meta['tool_name']}' "
                    f"(tool_use_id: {tool_use_id})"
                )
                chunks.append(ServiceChunk(event="artifact", data=artifact_payload))

        return chunks

    async def stream(self) -> AsyncIterator[ServiceChunk]:
        import traceback

        try:
            saw_result = False
            pending_artifacts: dict[str, dict[str, Any]] = {}
            claude_session_id: str | None = None

            async with self.client_cls(options=self.options) as client:
                await client.query(self.question)

                if self.message_logger:
                    await self.message_logger.log_request(
                        session_id=self.session_id,
                        question=self.question,
                        session_status=self.session_status,
                        sys_prompt=getattr(self.options, "system_prompt", None),
                    )

                async for message in client.receive_response():
                    payload = serialize_message(message)
                    yield ServiceChunk(event="message", data=payload)

                    if self.message_logger:
                        await self.message_logger.log_message(
                            session_id=self.session_id,
                            message=payload,
                            claude_session_id=claude_session_id,
                        )

                    for artifact_chunk in self._extract_artifact_chunks(
                        payload, pending_artifacts
                    ):
                        yield artifact_chunk

                    if isinstance(message, ResultMessage):
                        saw_result = True
                        claude_session_id = getattr(message, "session_id", None)
                        self.session_store.set_claude_session_id(
                            self.session_id,
                            claude_session_id,
                        )
                        break

            if not saw_result:
                raise RuntimeError("Stream ended without ResultMessage")

            if self.skill_tracer is not None:
                await self.skill_tracer.save()

            yield ServiceChunk(
                event="end",
                data={
                    "message": "<stop>",
                    "session_id": self.session_id,
                    "session_status": self.session_status,
                },
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if self.message_logger:
                await self.message_logger.log_error(
                    session_id=self.session_id,
                    error=str(exc),
                    traceback_str=traceback.format_exc(),
                )

            yield ServiceChunk(event="error", data={"error": str(exc)})
            yield ServiceChunk(
                event="end",
                data={
                    "message": "<error>",
                    "session_id": self.session_id,
                    "session_status": self.session_status,
                },
            )


class AgentService:
    def __init__(
        self,
        *,
        session_store: InMemorySessionStore | None = None,
        config_loader=load_agent_config,
        workspace_manager_factory=WorkspaceManager,
        client_cls=ClaudeSDKClient,
        workspace_base_dir: str | Path | None = None,
        agents_dir: str = "config/agents",
        enable_tool_tracking: bool = True,
        enable_skill_tracing: bool = True,
        enable_mlflow_tracing: bool = False,
        enable_message_logging: bool = True,
        message_log_dir: str = "logs/conversations",
        message_log_max_file_size_mb: int = 100,
        provider: str | None = None,
    ) -> None:
        self.session_store = session_store or InMemorySessionStore()
        self.config_loader = config_loader
        self.workspace_manager_factory = workspace_manager_factory
        self.client_cls = client_cls
        self.workspace_base_dir = (
            Path(workspace_base_dir) if workspace_base_dir else None
        )
        self.agents_dir = agents_dir
        self.enable_tool_tracking = enable_tool_tracking
        self.enable_skill_tracing = enable_skill_tracing
        self.enable_mlflow_tracing = enable_mlflow_tracing
        self.enable_message_logging = enable_message_logging
        self.message_log_dir = message_log_dir
        self.message_log_max_file_size_mb = message_log_max_file_size_mb
        self.provider = provider or os.environ.get("LLM_PROVIDER", "deepseek")

    def prepare(
        self,
        *,
        question: str,
        session_id: str | None,
        sys_prompt: str | None,
    ) -> PreparedAgentRun:
        record, session_status = self._resolve_session(session_id)
        config = self.config_loader(self.agents_dir)

        if sys_prompt:
            config = OmegaConf.merge(config, {"prompt": sys_prompt})

        options = self._build_options(
            config,
            claude_session_id=record.claude_session_id,
            sandbox_dir=record.workspace_path,
        )

        message_logger = None
        if self.enable_message_logging:
            from src.agents.message_logger import MessageLogger

            message_logger = MessageLogger(
                log_dir=self.message_log_dir,
                max_file_size_mb=self.message_log_max_file_size_mb,
            )

        skill_tracer = getattr(self, "_skill_tracer", None)

        return PreparedAgentRun(
            question=question,
            session_id=record.session_id,
            session_status=session_status,
            session_store=self.session_store,
            options=options,
            client_cls=self.client_cls,
            message_logger=message_logger,
            skill_tracer=skill_tracer,
        )

    def _resolve_session(
        self,
        requested_session_id: str | None,
    ) -> tuple[SessionRecord, SessionStatus]:
        if not requested_session_id:
            return self._create_session(), "created"

        record = self.session_store.get(requested_session_id)
        if record is None:
            return self._create_session(), "reset"

        return self.session_store.touch(requested_session_id), "resumed"

    def _create_session(self) -> SessionRecord:
        manager = self.workspace_manager_factory(base_dir=self.workspace_base_dir)
        session_id = manager.create_session(session_prefix="svc")
        return self.session_store.create(
            session_id=session_id,
            workspace_path=manager.get_sandbox_dir(),
        )

    def _build_runtime_env(self) -> dict[str, str]:
        return build_runtime_env(self.provider)

    def _merge_hooks(self, hooks1: dict, hooks2: dict) -> dict:
        merged = dict(hooks1)
        for event_name, matchers in hooks2.items():
            if event_name in merged:
                merged[event_name].extend(matchers)
            else:
                merged[event_name] = list(matchers)
        return merged

    def _build_options(
        self,
        config: Any,
        *,
        claude_session_id: str | None,
        sandbox_dir: str,
    ) -> ClaudeAgentOptions:
        system_prompt = config.get("prompt", "")
        if sandbox_dir:
            system_prompt += (
                "\n\n# Sandbox Environment\n"
                f"- Working directory (cwd): {sandbox_dir}\n"
                "- All file operations use relative paths, executed in the sandbox\n"
                "- Skills are located in .claude/skills/ within the sandbox\n"
            )

        hooks = {}

        if self.enable_tool_tracking:
            from src.agents.tool_call_tracker import ToolCallTracker

            self._tool_call_tracker = ToolCallTracker(output_dir=sandbox_dir)
            tool_hooks = self._tool_call_tracker.build_hooks()
            hooks = self._merge_hooks(hooks, tool_hooks)

        if self.enable_skill_tracing:
            from src.agents.skill_tracer import SkillTracer

            self._skill_tracer = SkillTracer(output_dir=sandbox_dir)
            skill_hooks = self._skill_tracer.build_hooks()
            hooks = self._merge_hooks(hooks, skill_hooks)

        if self.enable_mlflow_tracing:
            from src.agents.mlflow_tracer import MlflowTracer

            model_name = self._build_runtime_env().get("ANTHROPIC_MODEL", "unknown")
            self._mlflow_tracer = MlflowTracer(model_name=model_name)
            mlflow_hooks = self._mlflow_tracer.build_hooks()
            hooks = self._merge_hooks(hooks, mlflow_hooks)

        return ClaudeAgentOptions(
            system_prompt=system_prompt,
            allowed_tools=list(config.get("allowed_tools", [])),
            mcp_servers=_build_mcp_servers(config),
            agents=_build_subagents(config, sandbox_dir),
            can_use_tool=_allow_all,
            resume=claude_session_id,
            cwd=sandbox_dir,
            setting_sources=["project"],
            env=self._build_runtime_env(),
            hooks=hooks if hooks else None,
        )
