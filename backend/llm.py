"""Groq client with role-based model routing for the free tier.

- Each role has a preference list of models; models Groq doesn't currently serve are dropped.
- 429s put that model on cooldown (honouring retry-after) and the call falls through to the
  next model in the role, since each model has its own per-minute token budget.
- Responses are cached by request hash in SQLite, so a restart that replays a step does not
  spend quota again.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from typing import Any

from . import db
from .bus import audit
from .config import GROQ_API_KEY, MODEL_ROLES

log = logging.getLogger("amber.llm")


class LLMError(RuntimeError):
    pass


class LLM:
    def __init__(self) -> None:
        self._client = None
        self.roles = {k: list(v) for k, v in MODEL_ROLES.items()}
        self.available: list[str] | None = None
        self._cooldown: dict[str, float] = {}
        self._lock = threading.Lock()

    @property
    def client(self):
        if self._client is None:
            if not GROQ_API_KEY:
                raise LLMError("GROQ_API_KEY is not set. Add it to .env in the project root and restart the backend.")
            from groq import Groq
            self._client = Groq(api_key=GROQ_API_KEY, max_retries=0, timeout=120)
        return self._client

    def refresh_models(self) -> dict:
        ids = sorted(m.id for m in self.client.models.list().data)
        self.available = ids
        for role, prefs in MODEL_ROLES.items():
            keep = [m for m in prefs if m in ids]
            self.roles[role] = keep or prefs
        log.info("groq models by role: %s", self.roles)
        return {"available": ids, "roles": self.roles}

    # ------------------------------------------------------------------ core call
    def chat(self, role: str, messages: list[dict], *, tools: list[dict] | None = None, json_mode: bool = False,
             temperature: float = 0.2, max_tokens: int = 4096, job_id: str | None = None,
             task_id: str | None = None, purpose: str = "", cache: bool = True) -> dict:
        key = hashlib.sha256(json.dumps([role, messages, tools, json_mode, temperature], sort_keys=True,
                                        default=str).encode()).hexdigest()
        if cache:
            hit = db.q1("SELECT response_json FROM llm_cache WHERE hash=?", (key,))
            if hit:
                return json.loads(hit["response_json"])

        from groq import APIConnectionError, APIStatusError, BadRequestError, RateLimitError

        models = self.roles.get(role) or self.roles["reason"]
        last_err: Exception | None = None
        deadline = time.time() + 240
        malformed = 0
        skip: set[str] = set()
        while time.time() < deadline:
            if all(m in skip for m in models):
                raise LLMError(f"request too large for every '{role}' model's free-tier budget: {last_err}")
            progressed = False
            for model in models:
                if model in skip or self._cooldown.get(model, 0) > time.time():
                    continue
                progressed = True
                kwargs: dict[str, Any] = dict(model=model, messages=messages, temperature=temperature,
                                              max_completion_tokens=max_tokens)
                if tools:
                    kwargs.update(tools=tools, tool_choice="auto")
                if json_mode and not tools:
                    kwargs["response_format"] = {"type": "json_object"}
                if model.startswith("openai/gpt-oss"):
                    kwargs["reasoning_effort"] = "medium" if role == "reason" else "low"
                t0 = time.time()
                try:
                    resp = self.client.chat.completions.create(**kwargs)
                except RateLimitError as e:
                    wait = _retry_after(e)
                    self._cooldown[model] = time.time() + wait
                    log.warning("rate limited on %s, cooling down %.0fs", model, wait)
                    audit("llm_rate_limit", f"Groq rate limit on {model}; cooling down {wait:.0f}s", job_id=job_id,
                          task_id=task_id, actor="system", details={"model": model})
                    last_err = e
                    continue
                except BadRequestError as e:
                    # tool_use_failed / json_validate_failed: the model produced malformed output; retry, then fall through
                    last_err = e
                    malformed += 1
                    if malformed >= 4:
                        raise LLMError(f"model output kept failing validation: {e}") from e
                    continue
                except APIStatusError as e:
                    last_err = e
                    if e.status_code == 413:  # request bigger than this model's per-minute budget
                        skip.add(model)
                    else:
                        self._cooldown[model] = time.time() + 5
                    continue
                except APIConnectionError as e:
                    last_err = e
                    self._cooldown[model] = time.time() + 5
                    continue
                msg = resp.choices[0].message
                out = {
                    "model": model,
                    "content": msg.content or "",
                    "tool_calls": [{"id": tc.id, "name": tc.function.name, "arguments": tc.function.arguments or "{}"}
                                   for tc in (msg.tool_calls or [])],
                    "usage": {"prompt": resp.usage.prompt_tokens, "completion": resp.usage.completion_tokens}
                    if resp.usage else {},
                }
                audit("llm_call", f"{purpose or role} via {model} ({time.time() - t0:.1f}s)", job_id=job_id,
                      task_id=task_id, actor="llm", details={"model": model, "usage": out["usage"],
                                                              "tool_calls": [t["name"] for t in out["tool_calls"]]})
                if cache:
                    db.x("INSERT OR REPLACE INTO llm_cache(hash,response_json,created_at) VALUES(?,?,?)",
                         (key, json.dumps(out), db.now()))
                return out
            if not progressed:
                soonest = min(self._cooldown.get(m, 0) for m in models if m not in skip) - time.time()
                time.sleep(max(1.0, min(soonest, 30.0)))
        raise LLMError(f"Groq unavailable for role '{role}': {last_err}")

    def json(self, role: str, system: str, user: str, **kw) -> dict:
        out = self.chat(role, [{"role": "system", "content": system}, {"role": "user", "content": user}],
                        json_mode=True, **kw)
        return parse_json(out["content"])


def _retry_after(e) -> float:
    try:
        h = e.response.headers
        v = h.get("retry-after")
        if v:
            return min(float(v) + 0.5, 120.0)
    except Exception:
        pass
    m = re.search(r"try again in ([\d.]+)(m?s)", str(e))
    if m:
        v = float(m.group(1)) / (1000 if m.group(2) == "ms" else 1)
        return min(v + 0.5, 120.0)
    return 20.0


def parse_json(text: str) -> dict:
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        v = json.loads(text)
        return v if isinstance(v, dict) else {"items": v}
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                pass
    raise LLMError(f"model did not return valid JSON: {text[:300]}")


LLM_CLIENT = LLM()
