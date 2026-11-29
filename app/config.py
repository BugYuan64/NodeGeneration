"""运行时配置与路径。"""
from __future__ import annotations

import json
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
JOBS_DIR = DATA_DIR / "jobs"
CONTENT_DIR = BASE_DIR / "app" / "content"
PPT_DIR = CONTENT_DIR / "ppt"
STATIC_DIR = BASE_DIR / "app" / "static"
TEMPLATE_PATH = BASE_DIR / "app" / "render" / "template.pdf"

DATA_DIR.mkdir(parents=True, exist_ok=True)
JOBS_DIR.mkdir(parents=True, exist_ok=True)

TOKEN_TTL_MIN = int(os.getenv("NOTE_TOKEN_TTL_MIN", "120"))
MAIN_MIN_CHARS, MAIN_MAX_CHARS, MAIN_DEFAULT_CHARS = 150, 450, 250
TAKEAWAY_MIN_CHARS, TAKEAWAY_MAX_CHARS, TAKEAWAY_DEFAULT_CHARS = 50, 150, 100
# 兼容旧常量名（指向重点内容字数范围）
MIN_CHARS, MAX_CHARS, DEFAULT_CHARS = MAIN_MIN_CHARS, MAIN_MAX_CHARS, MAIN_DEFAULT_CHARS
FONT_SIZES = ("small", "medium", "large")
DEFAULT_FONT_SIZE = "medium"
DIVERSITY_MIN, DIVERSITY_MAX = 0.0, 1.0
DIVERSITY_DEFAULT = max(DIVERSITY_MIN, min(DIVERSITY_MAX, float(os.getenv("NOTE_DIVERSITY", "0.85"))))
DIVERSITY_PRESETS = (
    {"value": 0.6, "label": "标准"},
    {"value": 0.85, "label": "强差异"},
    {"value": 1.0, "label": "极高"},
)
JOB_TTL_SEC = 6 * 3600

SECRET_PATH = DATA_DIR / "secret.key"
CODES_PATH = DATA_DIR / "invite_codes.json"
LLM_PATH = DATA_DIR / "llm.json"
DIVERSITY_HISTORY_PATH = DATA_DIR / "diversity_history.json"


def read_json(path: Path, default):
    try:
        with path.open(encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default
    except json.JSONDecodeError:
        return default


def llm_settings() -> dict | None:
    """优先环境变量，其次 data/llm.json。未配置返回 None。"""
    env_key = os.getenv("LLM_API_KEY", "").strip()
    if env_key:
        verify_env = os.getenv("LLM_VERIFY_WITH_LLM", "true").strip().lower()
        return {
            "api_key": env_key,
            "base_url": os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
            "model": os.getenv("LLM_MODEL", "gpt-4o-mini"),
            "temperature": float(os.getenv("LLM_TEMPERATURE", "1.0")),
            "timeout": float(os.getenv("LLM_TIMEOUT", "90")),
            "concurrency": int(os.getenv("LLM_CONCURRENCY", "10")),
            "verify_with_llm": verify_env not in ("0", "false", "no"),
            "disable_thinking": True,
        }
    cfg = read_json(LLM_PATH, None)
    if isinstance(cfg, dict) and cfg.get("api_key"):
        return {
            "api_key": str(cfg["api_key"]),
            "base_url": str(cfg.get("base_url", "https://api.openai.com/v1")).rstrip("/"),
            "model": str(cfg.get("model", "gpt-4o-mini")),
            "temperature": float(cfg.get("temperature", 1.0)),
            "timeout": float(cfg.get("timeout", 90)),
            "concurrency": int(cfg.get("concurrency", 10)),
            "verify_with_llm": bool(cfg.get("verify_with_llm", True)),
            "disable_thinking": bool(cfg.get("disable_thinking", True)),
        }
    return None
