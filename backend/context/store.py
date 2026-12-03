"""Structured project sources: the spreadsheets, read with exact cell references.

Spreadsheets are parsed directly (no RAG): every row carries its source reference so a
project manager can check any number Amber reports.
"""
from __future__ import annotations

import difflib
import re
import threading
from pathlib import Path

from openpyxl import load_workbook

from ..config import DATA

REGISTERS: dict[str, tuple[str, str, str]] = {
    # name: (relative path, sheet, key column)
    "submittals": ("registers/submittal_register.xlsx", "Submittals", "Submittal No"),
    "schedule": ("schedule/project_schedule.xlsx", "Schedule", "Activity ID"),
    "vendors": ("vendors/vendor_directory.xlsx", "Vendors", "Vendor ID"),
    "purchase_orders": ("procurement/purchase_orders.xlsx", "POs", "PO No"),
    "rfis": ("registers/rfi_log.xlsx", "RFIs", "RFI No"),
}

_xlsx_lock = threading.Lock()


def _col_letter(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def read_register(name: str) -> list[dict]:
    if name not in REGISTERS:
        raise ValueError(f"unknown register '{name}'. Known: {', '.join(REGISTERS)}")
    rel, sheet, _ = REGISTERS[name]
    with _xlsx_lock:
        wb = load_workbook(DATA / rel, read_only=True)
        ws = wb[sheet]
        rows = list(ws.iter_rows(values_only=True))
        wb.close()
    header = [str(h) for h in rows[0]]
    last = _col_letter(len(header) - 1)
    out = []
    for i, r in enumerate(rows[1:], start=2):
        if not any(v not in (None, "") for v in r):
            continue
        rec = {h: (v if v not in ("",) else None) for h, v in zip(header, r)}
        rec["_source"] = f"{Path(rel).name}!{sheet}!A{i}:{last}{i}"
        out.append(rec)
    return out


def get_record(name: str, record_id: str) -> dict | None:
    key = REGISTERS[name][2]
    for r in read_register(name):
        if str(r.get(key, "")).strip().upper() == record_id.strip().upper():
            return r
    return None


def update_cell(name: str, record_id: str, field: str, value) -> tuple[str | None, str]:
    """Write one cell. Returns (old value, cell reference)."""
    rel, sheet, key = REGISTERS[name]
    with _xlsx_lock:
        wb = load_workbook(DATA / rel)
        ws = wb[sheet]
        header = [str(c.value) for c in ws[1]]
        if field not in header:
            wb.close()
            raise ValueError(f"field '{field}' not in {name}. Fields: {header}")
        kcol, fcol = header.index(key) + 1, header.index(field) + 1
        for row in range(2, ws.max_row + 1):
            if str(ws.cell(row, kcol).value or "").strip().upper() == record_id.strip().upper():
                cell = ws.cell(row, fcol)
                old = cell.value
                cell.value = value
                wb.save(DATA / rel)
                wb.close()
                return (None if old is None else str(old)), f"{Path(rel).name}!{sheet}!{_col_letter(fcol - 1)}{row}"
        wb.close()
    raise ValueError(f"record '{record_id}' not found in {name}")


def append_row(name: str, values: dict) -> str:
    rel, sheet, _ = REGISTERS[name]
    with _xlsx_lock:
        wb = load_workbook(DATA / rel)
        ws = wb[sheet]
        header = [str(c.value) for c in ws[1]]
        ws.append([values.get(h) for h in header])
        row = ws.max_row
        wb.save(DATA / rel)
        wb.close()
    return f"{Path(rel).name}!{sheet}!A{row}"


# ------------------------------------------------------------------ vendors
def _norm(s: str) -> str:
    s = s.lower()
    s = re.sub(r"\b(co|inc|llc|ltd|corp|company|the|protection|systems|electric(al)?s?)\b\.?", " ", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def match_vendor(name_or_email: str) -> tuple[dict | None, float]:
    """Fuzzy-match a vendor name or email against the directory. Returns (row, confidence)."""
    vendors = read_register("vendors")
    probe = name_or_email.strip().lower()
    for v in vendors:
        if probe == str(v["Email"]).lower():
            return v, 1.0
        if probe == str(v["Vendor Name"]).lower():
            return v, 1.0
    best, score = None, 0.0
    for v in vendors:
        s = difflib.SequenceMatcher(None, _norm(probe), _norm(str(v["Vendor Name"]))).ratio()
        if probe.split("@")[-1].split(".")[0] in str(v["Email"]).lower():
            s = max(s, 0.9)
        if s > score:
            best, score = v, s
    return (best, round(score, 2)) if score >= 0.6 else (None, round(score, 2))
