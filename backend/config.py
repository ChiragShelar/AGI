"""Paths, environment and model routing."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
# overridable so tests can run against a throwaway copy
DATA = Path(os.getenv("AMBER_DATA", ROOT / "data" / "project_alpha"))
STATE_DIR = Path(os.getenv("AMBER_STATE", ROOT / "state"))
STATE_DIR.mkdir(exist_ok=True)
DB_PATH = STATE_DIR / "amber.db"
CHECKPOINT_PATH = STATE_DIR / "checkpoints.db"
EMBED_CACHE = STATE_DIR / "embed_cache"

load_dotenv(ROOT / ".env")

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()


def _models(env: str, default: str) -> list[str]:
    return [m.strip() for m in os.getenv(env, default).split(",") if m.strip()]


# Each role is a preference list. Unavailable models are dropped at startup, and on a
# long rate-limit wait the client falls through to the next model (each Groq model has
# its own per-minute token budget, which matters a lot on the free tier).
MODEL_ROLES: dict[str, list[str]] = {
    # planning, replanning, final reports, the technical compliance agent
    "reason": _models("AMBER_REASON_MODELS", "openai/gpt-oss-120b,llama-3.3-70b-versatile,openai/gpt-oss-20b,qwen/qwen3.8-27b"),
    # the per-task tool-calling loop
    "worker": _models("AMBER_WORKER_MODELS", "openai/gpt-oss-120b,openai/gpt-oss-20b,llama-3.3-70b-versatile,qwen/qwen3.8-27b"),
    # cheap extraction / summarisation
    "fast": _models("AMBER_FAST_MODELS", "llama-3.1-8b-instant,openai/gpt-oss-20b,qwen/qwen3.8-27b"),
}

AGENT_EMAIL = "pe@projectalpha.example"
PROJECT_START = "2026-12-03"

# limits that keep one job from running away
MAX_WORKER_TURNS = 8
MAX_REPLANS = 12
WAIT_DEFAULT_DAYS = 3
