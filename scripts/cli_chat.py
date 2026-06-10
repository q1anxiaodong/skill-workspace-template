"""
CLI interactive script — runs the agent via AgentService, same logic as the FastAPI endpoint.
Supports optional MLflow metrics tracking.
"""

import asyncio
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv

from src.services.agent_service import AgentService

load_dotenv()

_log_dir = Path(__file__).parent.parent / "logs"
_log_dir.mkdir(exist_ok=True)
_log_file = _log_dir / f"output_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"

logging.basicConfig(
    format="%(asctime)s %(levelname)s [%(filename)s:%(lineno)d] %(message)s",
    level=logging.INFO,
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(_log_file, encoding="utf-8"),
    ],
)

logger = logging.getLogger(__name__)

DEBUG_MESSAGE = os.getenv("DEBUG_PRINT_MESSAGE", "0") == "1"


def _render_message_payload(payload: dict) -> list[str]:
    if payload.get("type") != "assistant":
        return []

    rendered: list[str] = []
    for block in payload.get("content", []):
        if block.get("type") == "text":
            rendered.append(block["text"])
        elif block.get("type") == "tool_use":
            tool_name = block["name"]
            tool_input = block.get("input", {})
            input_repr = repr(tool_input)
            if len(input_repr) > 100:
                input_repr = input_repr[:100] + "..."
            rendered.append(f"\n\033[91m[Tool] {tool_name} {input_repr}\033[0m")
    return rendered


def _render_end_payload(payload: dict, *, result_subtype: str | None) -> str:
    session_status = payload["session_status"]
    if result_subtype:
        return f"\n\033[94m[Done] {result_subtype} ({session_status})\033[0m"
    if payload["message"] == "<error>":
        return f"\n\033[91m[End] error ({session_status})\033[0m"
    return f"\n\033[94m[End] {payload['message']} ({session_status})\033[0m"


def _prepare_run(
    agent_service: AgentService,
    *,
    question: str,
    session_id: str | None,
    sys_prompt: str | None,
):
    try:
        return agent_service.prepare(
            question=question,
            session_id=session_id,
            sys_prompt=sys_prompt,
        )
    except Exception as exc:
        logger.exception("Failed to prepare agent run")
        print(f"\033[91m[Error] {exc}\033[0m", flush=True)
        return None


async def chat() -> None:
    logger.info("Log file: %s", _log_file)
    print("Agent CLI — enter a question to start, type 'exit' to quit\n")

    agent_service = AgentService(
        enable_tool_tracking=True,
        enable_mlflow_tracing=False,
    )
    service_session_id: str | None = None
    turn_count = 0

    while True:
        try:
            user_input = input("You> ").strip()
        except (EOFError, KeyboardInterrupt):
            logger.info("Conversation ended (user interrupt)")
            print("\nBye.")
            break

        if not user_input:
            continue
        if user_input.lower() in ("exit", "quit"):
            logger.info("Conversation ended (user exit)")
            print("Bye.")
            break

        turn_count += 1
        logger.info("Turn %d | User input: %s", turn_count, user_input)

        prepared = _prepare_run(
            agent_service,
            question=user_input,
            session_id=service_session_id,
            sys_prompt=None,
        )
        if prepared is None:
            continue

        print("Agent> ", end="", flush=True)
        result_subtype: str | None = None
        result_payload: dict | None = None

        async for chunk in prepared.stream():
            if DEBUG_MESSAGE:
                print(
                    f"\n\033[95m[DEBUG] event={chunk.event}, type={chunk.data.get('type')}\033[0m"
                )
                print(f"\033[95m{chunk.data}\033[0m", flush=True)

            if chunk.event == "message":
                payload = chunk.data

                if payload.get("type") == "assistant":
                    for block in payload.get("content", []):
                        if block.get("type") == "tool_use":
                            logger.info(
                                "Turn %d | Tool call: %s input=%s",
                                turn_count,
                                block.get("name"),
                                block.get("input"),
                            )

                if payload.get("type") == "result":
                    result_subtype = payload.get("subtype")
                    result_payload = payload

                for part in _render_message_payload(payload):
                    print(part, end="", flush=True)
            elif chunk.event == "error":
                print(
                    f"\n\033[91m[Error] {chunk.data['error']}\033[0m",
                    flush=True,
                )
            elif chunk.event == "end":
                service_session_id = chunk.data["session_id"]
                print(
                    _render_end_payload(
                        chunk.data, result_subtype=result_subtype
                    ),
                    flush=True,
                )

        # Print usage summary if available
        if result_payload:
            usage = result_payload.get("usage") or {}
            duration = (result_payload.get("duration_ms", 0) or 0) / 1000
            total_tokens = usage.get("input_tokens", 0) + usage.get("output_tokens", 0)
            print(f"   Duration: {duration:.1f}s | Tokens: {total_tokens:,}")


if __name__ == "__main__":
    asyncio.run(chat())
