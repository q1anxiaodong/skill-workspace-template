from __future__ import annotations

import shutil
import tempfile
from datetime import datetime
from pathlib import Path


class WorkspaceManager:
    def __init__(self, base_dir: str | Path | None = None) -> None:
        # 如果没有指定 base_dir，使用 /tmp（兼容旧架构）
        if base_dir is None:
            self.use_tmp = True
            self.base_dir = None
        else:
            self.use_tmp = False
            self.base_dir = Path(base_dir)
            self.base_dir.mkdir(parents=True, exist_ok=True)
        self._session_path: Path | None = None

    def create_session(self, session_prefix: str = "session") -> str:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        session_id = f"{session_prefix}_{timestamp}"

        if self.use_tmp:
            # 旧架构：使用 /tmp
            self._session_path = Path(tempfile.mkdtemp(prefix=f"{session_id}_"))
            self._copy_skills_to_sandbox()
        else:
            # 新架构：使用指定目录，创建 outputs/ 目录
            self._session_path = self.base_dir / session_id
            self._session_path.mkdir(parents=True, exist_ok=False)
            (self._session_path / "outputs").mkdir(exist_ok=True)

        return session_id

    def _copy_skills_to_sandbox(self) -> None:
        """复制 .claude/skills 到沙盒目录（仅 /tmp 模式）"""
        source_skills = Path(".claude/skills")
        if source_skills.exists() and self._session_path:
            target_skills = self._session_path / ".claude" / "skills"
            shutil.copytree(source_skills, target_skills)

    def _require_session(self) -> Path:
        if self._session_path is None:
            raise RuntimeError("No active session")
        return self._session_path

    def get_session_path(self) -> Path:
        return self._require_session()

    def get_outputs_dir(self) -> Path:
        if self.use_tmp:
            # 旧架构：没有独立的 outputs 目录
            return self._require_session()
        return self._require_session() / "outputs"

    def get_sandbox_dir(self) -> Path:
        return self.get_session_path()
