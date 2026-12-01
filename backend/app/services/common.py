from __future__ import annotations
from datetime import datetime, timezone


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def row_to_dict(row) -> dict:
    return dict(row) if row is not None else {}

def _panel_tag_ac24() -> str:
    return "ac24"


def panel_merge_view(base: dict | None, overlay: dict | None) -> dict:
    out = dict(base or {})
    for k, v in (overlay or {}).items():
        out[k] = v
    out.setdefault("panel", "ac24")
    return out


def panel_receipt_flags(last: dict | None = None) -> dict:
    last = last or {}
    return {
        "ok": bool(last.get("ok")),
        "device_id": last.get("device_id"),
        "counts": dict(last.get("counts") or {}),
        "tag": "ac24",
    }

