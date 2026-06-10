import json
import os
from logging import getLogger
from traceback import format_exc

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from src.services.agent_service import AgentService

router = APIRouter()
logger = getLogger(__name__)

# Message logging config from environment variables
enable_message_logging = (
    os.environ.get("ENABLE_MESSAGE_LOGGING", "true").lower() == "true"
)
message_log_dir = os.environ.get("MESSAGE_LOG_DIR", "logs/conversations")
message_log_max_file_size_mb = int(
    os.environ.get("MESSAGE_LOG_MAX_FILE_SIZE_MB", "100")
)

agent_service = AgentService(
    enable_message_logging=enable_message_logging,
    message_log_dir=message_log_dir,
    message_log_max_file_size_mb=message_log_max_file_size_mb,
)


class AgentRequest(BaseModel):
    question: str
    session_id: str | None = None
    sys_prompt: str | None = None


@router.post("/agent", response_class=EventSourceResponse, response_model=None)
async def agent(payload: AgentRequest) -> EventSourceResponse | JSONResponse:
    try:
        logger.info(
            "Request: question=%s..., session_id=%s",
            payload.question[:50],
            payload.session_id,
        )
        prepared = agent_service.prepare(
            question=payload.question,
            session_id=payload.session_id,
            sys_prompt=payload.sys_prompt,
        )

        async def event_generator():
            async for chunk in prepared.stream():
                yield {
                    "event": chunk.event,
                    "data": json.dumps(chunk.data, ensure_ascii=False),
                }

        return EventSourceResponse(event_generator())
    except Exception as exc:
        logger.error("Error: %s, Traceback:%s", exc, format_exc())
        return JSONResponse(status_code=500, content={"detail": str(exc)})
