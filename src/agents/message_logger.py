"""
Message logger.

Records full Claude conversation messages to JSON Lines format files.
"""

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiofiles

logger = logging.getLogger(__name__)


class MessageLogger:
    """Records the full message stream of a session to JSONL files."""

    def __init__(
        self,
        log_dir: str = "logs/conversations",
        max_file_size_mb: int = 100,
    ):
        """
        Initialize MessageLogger.

        Args:
            log_dir: Log file directory
            max_file_size_mb: Max log file size (MB), auto-rotates when exceeded
        """
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.max_file_size_bytes = max_file_size_mb * 1024 * 1024
        self._session_files: dict[str, Path] = {}

    def _get_log_file(self, session_id: str) -> Path:
        """Get the log file path for a session."""
        if session_id not in self._session_files:
            filename = f"session_{session_id}.jsonl"
            self._session_files[session_id] = self.log_dir / filename
        return self._session_files[session_id]

    async def _rotate_if_needed(self, log_file: Path) -> None:
        """Rotate the log file if it exceeds the size limit."""
        try:
            if not log_file.exists():
                return

            stat = log_file.stat()
            if stat.st_size < self.max_file_size_bytes:
                return

            timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            backup_name = log_file.stem + f"_{timestamp}.jsonl"
            backup_path = log_file.parent / backup_name

            log_file.rename(backup_path)
            logger.info(
                f"[MessageLogger] Rotated log file: {log_file.name} -> {backup_name}"
            )
        except Exception as e:
            logger.warning(f"[MessageLogger] Failed to rotate log file {log_file}: {e}")

    async def _write_log_line(
        self,
        log_file: Path,
        log_entry: dict[str, Any],
    ) -> None:
        """Write one log line asynchronously."""
        try:
            await self._rotate_if_needed(log_file)

            async with aiofiles.open(log_file, "a", encoding="utf-8") as f:
                line = json.dumps(log_entry, ensure_ascii=False)
                await f.write(line + "\n")
        except Exception as e:
            logger.error(
                f"[MessageLogger] Failed to write log to {log_file}: {e}",
                exc_info=True,
            )

    async def log_request(
        self,
        session_id: str,
        question: str,
        session_status: str,
        sys_prompt: str | None = None,
    ) -> None:
        """Log a user request."""
        log_file = self._get_log_file(session_id)
        log_entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "session_id": session_id,
            "type": "request",
            "data": {
                "question": question,
                "session_status": session_status,
                "sys_prompt": sys_prompt,
            },
        }
        await self._write_log_line(log_file, log_entry)
        logger.debug(f"[MessageLogger] Logged request for session {session_id}")

    async def log_message(
        self,
        session_id: str,
        message: Any,
        claude_session_id: str | None = None,
    ) -> None:
        """Log a Claude response message."""
        from src.agents.common import serialize_message

        log_file = self._get_log_file(session_id)

        if isinstance(message, dict):
            message_data = message
        else:
            message_data = serialize_message(message)

        message_type = message_data.get("type", "unknown")

        log_entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "session_id": session_id,
            "claude_session_id": claude_session_id,
            "type": message_type,
            "data": message_data,
        }
        await self._write_log_line(log_file, log_entry)
        logger.debug(
            f"[MessageLogger] Logged message type={message_type} for session {session_id}"
        )

    async def log_error(
        self,
        session_id: str,
        error: str,
        traceback_str: str | None = None,
    ) -> None:
        """Log an error."""
        log_file = self._get_log_file(session_id)
        log_entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "session_id": session_id,
            "type": "error",
            "data": {
                "error": error,
                "traceback": traceback_str,
            },
        }
        await self._write_log_line(log_file, log_entry)
        logger.debug(f"[MessageLogger] Logged error for session {session_id}: {error}")

    @staticmethod
    def create_from_env() -> "MessageLogger | None":
        """
        Create a MessageLogger from environment variables.

        Reads:
        - ENABLE_MESSAGE_LOGGING: enable/disable (true/false)
        - MESSAGE_LOG_DIR: log directory
        - MESSAGE_LOG_MAX_FILE_SIZE_MB: max file size (MB)

        Returns:
            MessageLogger instance, or None if disabled.
        """
        enabled = os.environ.get("ENABLE_MESSAGE_LOGGING", "true").lower() == "true"
        if not enabled:
            logger.info("[MessageLogger] Message logging is disabled")
            return None

        log_dir = os.environ.get("MESSAGE_LOG_DIR", "logs/conversations")
        max_size_mb = int(os.environ.get("MESSAGE_LOG_MAX_FILE_SIZE_MB", "100"))

        logger.info(
            f"[MessageLogger] Enabled (log_dir={log_dir}, max_size={max_size_mb}MB)"
        )
        return MessageLogger(log_dir=log_dir, max_file_size_mb=max_size_mb)
