"""Tool registry: the catalogue of capabilities Amber can plan with.

Every tool declares a JSON schema, a permission level and (for actions) how to build its
idempotency key. The registry, not the model, enforces those:
  read      - runs immediately
  auto      - reversible / internal (drafts, waits, notes): runs immediately, logged
  approval  - irreversible or consequential: becomes an approval request; the system
              executes the exact approved payload later, through the action ledger
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .. import db
from ..bus import audit


class ToolFailure(RuntimeError):
    """Transient failure of an external system (retryable)."""


class ToolInputError(ValueError):
    """The model passed arguments that don't fit the tool's schema or the data."""


@dataclass
class ToolContext:
    job_id: str
    task_id: str | None = None


@dataclass
class Tool:
    name: str
    description: str
    params: dict
    fn: Callable[..., Any]
    permission: str = "read"            # read | auto | approval
    category: str = "context"           # context | analysis | action | control | specialist
    idem: Callable[[dict, ToolContext], str] | None = None
    reconcile: Callable[[str], Any] | None = None   # find the effect of an action in the external system
    preview: Callable[[dict], str] | None = None    # one-line human summary for approval cards
    precheck: Callable[[dict], dict | None] | None = None  # grounding checks; raise ToolInputError, may normalise args
    required: list[str] = field(default_factory=list)

    def schema(self) -> dict:
        return {"type": "function", "function": {
            "name": self.name, "description": self.description,
            "parameters": {"type": "object", "properties": self.params, "required": self.required}}}


REGISTRY: dict[str, Tool] = {}


def tool(name: str, description: str, params: dict, required: list[str] | None = None, **kw):
    def deco(fn):
        REGISTRY[name] = Tool(name=name, description=description, params=params, fn=fn,
                              required=required or [], **kw)
        return fn
    return deco


def catalogue() -> list[dict]:
    return [{"name": t.name, "description": t.description, "permission": t.permission, "category": t.category,
             "params": {k: v.get("description", v.get("type")) for k, v in t.params.items()}}
            for t in REGISTRY.values()]


def schemas(names: list[str]) -> list[dict]:
    return [REGISTRY[n].schema() for n in names if n in REGISTRY]


# ------------------------------------------------------------------ validation
_TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict}


def validate(t: Tool, args: dict) -> dict:
    if not isinstance(args, dict):
        raise ToolInputError("arguments must be a JSON object")
    unknown = set(args) - set(t.params)
    if unknown:
        raise ToolInputError(f"unknown argument(s) {sorted(unknown)}; allowed: {sorted(t.params)}")
    for r in t.required:
        if args.get(r) in (None, ""):
            raise ToolInputError(f"missing required argument '{r}'")
    clean = {}
    for k, v in args.items():
        spec = t.params[k]
        typ = spec.get("type")
        if v is None:
            continue
        if typ == "integer" and isinstance(v, str) and v.strip().lstrip("-").isdigit():
            v = int(v)
        if typ == "number" and isinstance(v, str):
            try:
                v = float(v.replace(",", "").replace("$", ""))
            except ValueError:
                pass
        if typ and not isinstance(v, _TYPES[typ]):
            raise ToolInputError(f"argument '{k}' must be {typ}")
        if "enum" in spec and v not in spec["enum"]:
            raise ToolInputError(f"argument '{k}' must be one of {spec['enum']}")
        clean[k] = v
    return clean


# ------------------------------------------------------------------ fault injection
def inject_fault(tool_name: str, times: int) -> None:
    db.x("INSERT INTO faults(tool,remaining) VALUES(?,?) ON CONFLICT(tool) DO UPDATE SET remaining=excluded.remaining",
         (tool_name, times))


def _consume_fault(tool_name: str) -> bool:
    for key in (tool_name, "*"):
        r = db.q1("SELECT remaining FROM faults WHERE tool=?", (key,))
        if r and r["remaining"] > 0:
            db.x("UPDATE faults SET remaining=remaining-1 WHERE tool=?", (key,))
            return True
    return False


def check_fault(tool_name: str) -> None:
    if _consume_fault(tool_name):
        raise ToolFailure(f"{tool_name}: upstream system unavailable (HTTP 503)")


# ------------------------------------------------------------------ call
def call(name: str, args: dict, ctx: ToolContext) -> dict:
    from ..amber import approvals  # avoid import cycle

    t = REGISTRY.get(name)
    if t is None:
        return {"error": f"unknown tool '{name}'"}
    try:
        args = validate(t, args)
        if t.precheck:
            args = t.precheck(args) or args
    except ToolInputError as e:
        audit("tool_rejected", f"{name}: invalid arguments ({e})", job_id=ctx.job_id, task_id=ctx.task_id,
              actor="system", details={"args": args})
        return {"error": f"invalid arguments: {e}"}

    actor = "specialist" if t.category == "specialist" else "amber"
    audit("specialist_call" if t.category == "specialist" else "tool_call",
          f"{name}({_short(args)})", job_id=ctx.job_id, task_id=ctx.task_id, actor=actor,
          details={"tool": name, "args": args, "permission": t.permission})

    if t.permission == "approval":
        return approvals.request(t, args, ctx)

    last: Exception | None = None
    for attempt in range(3):
        try:
            check_fault(name)
            result = t.fn(ctx, **args)
            audit("tool_result", f"{name} -> {_short(result, 160)}", job_id=ctx.job_id, task_id=ctx.task_id,
                  actor=actor, details={"tool": name})
            return result
        except ToolFailure as e:
            last = e
            audit("tool_failure", f"{name} failed (attempt {attempt + 1}/3): {e}", job_id=ctx.job_id,
                  task_id=ctx.task_id, actor="system")
            time.sleep(0.5 * (attempt + 1))
        except (ToolInputError, ValueError, KeyError, FileNotFoundError) as e:
            audit("tool_error", f"{name}: {e}", job_id=ctx.job_id, task_id=ctx.task_id, actor="system")
            return {"error": str(e)}
    return {"error": f"{last}", "retryable": True,
            "hint": "The system is down after 3 attempts. Continue with what you can, and report this so the step can be retried later."}


def _short(v: Any, n: int = 120) -> str:
    s = json.dumps(v, default=str)
    return s if len(s) <= n else s[: n - 3] + "..."
