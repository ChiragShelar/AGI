"""Simulated project clock. Days only move when someone advances them (UI or API)."""
from __future__ import annotations

from datetime import date, timedelta

from . import db
from .config import PROJECT_START


def today() -> str:
    return db.kv_get("sim_date", PROJECT_START) or PROJECT_START


def today_date() -> date:
    return date.fromisoformat(today())


def set_today(d: date) -> None:
    db.kv_set("sim_date", d.isoformat())


def day_offset(d: str | None = None) -> int:
    return (date.fromisoformat(d or today()) - date.fromisoformat(PROJECT_START)).days


def add_days(d: str, days: int) -> str:
    return (date.fromisoformat(d) + timedelta(days=days)).isoformat()
