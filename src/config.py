"""
config.py — Agent configuration loader.

Loads main agent config from config/agents/main_agent.yaml.
"""

from __future__ import annotations

from pathlib import Path

from omegaconf import DictConfig, OmegaConf


def load_agent_config(agents_dir: str = "config/agents") -> DictConfig:
    """
    Load agent configuration.

    Args:
        agents_dir: Path to directory containing main_agent.yaml.

    Returns:
        OmegaConf DictConfig with prompt and allowed_tools.
    """
    base = Path(agents_dir)
    config: DictConfig = OmegaConf.load(base / "main_agent.yaml")
    return config
