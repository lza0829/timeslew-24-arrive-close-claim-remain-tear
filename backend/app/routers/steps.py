from __future__ import annotations
from fastapi import APIRouter, HTTPException
from app.db import db
from app.services import arrival
from app.services.common import now_iso, row_to_dict
from app.services import arrive_veil

router = APIRouter(tags=["拨表轨"])


def _panel_steps_list_impl():
    with db() as conn:
        return [row_to_dict(r) for r in conn.execute("SELECT * FROM step_runs ORDER BY id DESC").fetchall()]


def _panel_step_impl(ticket_id: int):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        t = conn.execute("SELECT * FROM sync_tickets WHERE id=?", (ticket_id,)).fetchone()
        if not t:
            raise HTTPException(404, "校时单不存在")
        if t["status"] != "在途":
            raise HTTPException(409, "校时单不在途")
        if t["mode"] != "步进":
            raise HTTPException(409, "本单不是步进模式")
        d = conn.execute("SELECT * FROM devices WHERE id=?", (t["device_id"],)).fetchone()
        before = d["local_ms"]
        after = t["target_ms"]
        conn.execute("UPDATE devices SET local_ms=?, drift_ppm=? WHERE id=?", (after, 0, d["id"]))
        conn.execute(
            "INSERT INTO step_runs(ticket_id, before_ms, after_ms, at, result) VALUES (?,?,?,?,?)",
            (ticket_id, before, after, now_iso(), "步进完成"),
        )
        # 拨准即到站，终态口径与拧表轨完全一致
        outcome = arrival.finalize_on_arrival(conn, ticket_id)
        t2 = conn.execute("SELECT * FROM sync_tickets WHERE id=?", (ticket_id,)).fetchone()
        d2 = conn.execute("SELECT * FROM devices WHERE id=?", (t["device_id"],)).fetchone()
        return {
            "校时单": row_to_dict(t2),
            "设备": row_to_dict(d2),
            "到站口径": outcome[0] if outcome else None,
            "到站动作": outcome[1] if outcome else None,
            "已终态": t2["status"] != "在途",
            "有收口痕": arrival.has_close_trace(conn, ticket_id),
        }

@router.post("/拨表/{ticket_id}")
def run_step(ticket_id: int):
    out = _panel_step_impl(ticket_id)
    if not isinstance(out, dict):
        return out
    if out.get("错误") or out.get("ok") is False:
        return out
    with db() as _sc:
        return arrive_veil.after_action(_sc, out)

@router.get("/拨表")
def list_steps():
    out = _panel_steps_list_impl()
    with db() as _sc:
        return arrive_veil.overlay_overview(out, _sc)

