from __future__ import annotations

import copy
import json
import os
from pathlib import Path

DEFAULT_AGENT_RULES = [
    {
        "type": "Claude Code",
        "patterns": [r"(^|/)claude$", r"@anthropic-ai/claude-code", r"claude-code"],
    },
    {
        "type": "OpenAI Codex",
        "patterns": [r"(^|/)codex$", r"@openai/codex"],
    },
    {
        "type": "GitHub Copilot CLI",
        "patterns": [r"(^|/)copilot$", r"@github/copilot"],
    },
    {
        "type": "OpenCode",
        "patterns": [r"(^|/)opencode$"],
    },
]

DEFAULT_CONFIG = {
    "host": "127.0.0.1",
    "port": 8787,
    "retention_minutes": 60,
    "idle_threshold_seconds": 3.0,
    "poll_interval": 0.5,
    "report_ttl_seconds": 10.0,
    "quiet_hours": None,  # {"start": "23:00", "end": "08:00"}
    "notifications": {"desktop": True, "webhook_url": None, "slack_webhook_url": None},
    "agent_rules": DEFAULT_AGENT_RULES,
    "orchestrations": [],
    "workspaces": [],
}


def home_dir() -> Path:
    return Path(os.environ.get("ORCHTERM_HOME") or (Path.home() / ".orchterm"))


def config_path() -> Path:
    return home_dir() / "config.json"


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: Path | None = None) -> dict:
    path = path or config_path()
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if path.exists():
        try:
            cfg = _deep_merge(cfg, json.loads(path.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, OSError):
            pass
    return cfg


def ensure_config(path: Path | None = None) -> Path:
    path = path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path
