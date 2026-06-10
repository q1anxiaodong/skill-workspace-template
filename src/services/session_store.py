from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path


@dataclass(slots=True, frozen=True)
class SessionRecord:
    session_id: str
    workspace_path: str
    claude_session_id: str | None
    created_at: datetime
    last_access_at: datetime


class InMemorySessionStore:
    def __init__(self) -> None:
        self._sessions: dict[str, SessionRecord] = {}

    def create(self, *, session_id: str, workspace_path: str | Path) -> SessionRecord:
        if session_id in self._sessions:
            raise ValueError(f"session {session_id} already exists")
        now = datetime.now(timezone.utc)
        record = SessionRecord(
            session_id=session_id,
            workspace_path=str(workspace_path),
            claude_session_id=None,
            created_at=now,
            last_access_at=now,
        )
        self._sessions[session_id] = record
        return record

    def get(self, session_id: str) -> SessionRecord | None:
        return self._sessions.get(session_id)

    def touch(self, session_id: str) -> SessionRecord:
        record = self._sessions[session_id]
        updated = replace(record, last_access_at=datetime.now(timezone.utc))
        self._sessions[session_id] = updated
        return updated

    def set_claude_session_id(
        self,
        session_id: str,
        claude_session_id: str | None,
    ) -> SessionRecord:
        record = self._sessions[session_id]
        updated = replace(
            record,
            claude_session_id=claude_session_id,
            last_access_at=datetime.now(timezone.utc),
        )
        self._sessions[session_id] = updated
        return updated
