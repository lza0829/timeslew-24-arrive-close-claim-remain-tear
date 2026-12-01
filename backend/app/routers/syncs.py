from __future__ import annotations
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from app.db import db
from app.services import arrival
from app.services.common import now_iso, row_to_dict

router = APIRouter(tags=["校时单"])


class OpenSync(BaseModel):
    device_id: int
    source_id: int
    mode: str = Field(description="步进 或 缓变")


def _ticket_view(conn, row) -> dict:
    """单的统一读侧投影：到站灯/剩余/收口痕/未收项都从真实库算，不另立状态。"""
    t = row_to_dict(row)
    t["到站"] = arrival.is_arrived(row)
    t["remain_ms"] = arrival.remain_ms(conn, row)
    t["有收口痕"] = arrival.has_close_trace(conn, row["id"])
    # 到站未收项：灯亮但单仍在途——灯不能代表已经收到口
    t["未收"] = row["status"] == "在途" and row["arrived_at"] is not None
    return t


def _panel_tickets_impl():
    with db() as conn:
        rows = conn.execute("SELECT * FROM sync_tickets ORDER BY id DESC").fetchall()
        return [_ticket_view(conn, r) for r in rows]


def _panel_open_impl(body: OpenSync):
    if body.mode not in ("步进", "缓变"):
        raise HTTPException(400, "mode 只能是 步进 或 缓变")
    with db() as conn:
        device = conn.execute("SELECT * FROM devices WHERE id=?", (body.device_id,)).fetchone()
        source = conn.execute("SELECT * FROM sources WHERE id=?", (body.source_id,)).fetchone()
        if not device or not source:
            raise HTTPException(404, "设备或源钟不存在")
        if not source["reachable"]:
            raise HTTPException(409, "源钟不可达")
        open_n = conn.execute(
            "SELECT COUNT(*) AS c FROM sync_tickets WHERE device_id=? AND status='在途'",
            (body.device_id,),
        ).fetchone()["c"]
        if open_n:
            raise HTTPException(409, "该设备已有在途校时单")
        # 目标钟：本地钟按源钟偏移拉齐（源钟 offset 表示「本地相对源」的改正量）
        target = device["local_ms"] + source["offset_ms"]
        cur = conn.execute(
            """
            INSERT INTO sync_tickets(device_id, source_id, mode, status, target_ms, locked_offset_ms, opened_at, detail)
            VALUES (?,?,?,?,?,?,?,?)
            """,
            (
                body.device_id,
                body.source_id,
                body.mode,
                "在途",
                target,
                source["offset_ms"],
                now_iso(),
                f"开单模式={body.mode}",
            ),
        )
        tid = cur.lastrowid
        conn.execute("UPDATE devices SET sync_state=? WHERE id=?", ("校时中", body.device_id))
        arrival.add_event(conn, tid, arrival.EV_OPEN, f"模式={body.mode} 目标={target}")
        conn.execute(
            "INSERT INTO align_bucket(kind, ref_id, projection, at) VALUES (?,?,?,?)",
            ("校时单", tid, f"在途/{body.mode}/目标{target}", now_iso()),
        )
        return row_to_dict(conn.execute("SELECT * FROM sync_tickets WHERE id=?", (tid,)).fetchone())


def _panel_close_impl(ticket_id: int):
    with db() as conn:
        # 立即拿写锁：与拧表末笔/另一人点收口撞车时，后到者看到已提交口径而非旧快照，
        # 到站人工收口只许成功一次，痕不翻倍；撞车失败方整笔回滚到到站前。
        conn.execute("BEGIN IMMEDIATE")
        t = conn.execute("SELECT * FROM sync_tickets WHERE id=?", (ticket_id,)).fetchone()
        if not t:
            raise HTTPException(404, "校时单不存在")
        if t["status"] != "在途":
            raise HTTPException(409, "校时单不在途")
        ts = now_iso()
        conn.execute(
            "UPDATE sync_tickets SET status=?, closed_at=? WHERE id=?",
            ("已收口", ts, ticket_id),
        )
        conn.execute("UPDATE devices SET sync_state=? WHERE id=?", ("空闲", t["device_id"]))
        # 人工收口是「只亮到站」臂唯一的收口痕来源；到站事件本身不算收口痕
        arrival.add_event(
            conn,
            ticket_id,
            arrival.EV_MANUAL_CLOSE,
            "到站人工收口" if t["arrived_at"] else "人工收口（未到站）",
        )
        out = _ticket_view(conn, conn.execute("SELECT * FROM sync_tickets WHERE id=?", (ticket_id,)).fetchone())
        return out


def _panel_rollback_impl(ticket_id: int):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        t = conn.execute("SELECT * FROM sync_tickets WHERE id=?", (ticket_id,)).fetchone()
        if not t:
            raise HTTPException(404, "校时单不存在")
        if t["status"] != "在途":
            raise HTTPException(409, "仅在途单可回滚")
        conn.execute(
            "UPDATE sync_tickets SET status=?, closed_at=?, detail=? WHERE id=?",
            ("已回滚", now_iso(), (t["detail"] or "") + " | 失败回滚", ticket_id),
        )
        conn.execute("UPDATE devices SET sync_state=? WHERE id=?", ("空闲", t["device_id"]))
        arrival.add_event(conn, ticket_id, arrival.EV_ROLLBACK, "失败回滚，设备回空闲")
        return _ticket_view(conn, conn.execute("SELECT * FROM sync_tickets WHERE id=?", (ticket_id,)).fetchone())


@router.get("/校时单/{ticket_id}/事件")
def ticket_events(ticket_id: int):
    with db() as conn:
        t = conn.execute("SELECT * FROM sync_tickets WHERE id=?", (ticket_id,)).fetchone()
        if not t:
            raise HTTPException(404, "校时单不存在")
        events = arrival.list_events(conn, ticket_id)
        dev = conn.execute("SELECT * FROM devices WHERE id=?", (t["device_id"],)).fetchone()
        return {
            "校时单": _ticket_view(conn, t),
            "设备": arrival.device_view(conn, dev) if dev is not None else {},
            "事件": events,
            "到站": arrival.is_arrived(t),
            "有收口痕": arrival.has_close_trace(conn, ticket_id),
            "对账": arrival.ticket_reconciliation(conn, t),
            "审计": arrival.audit_findings(conn, ticket_id),
        }

@router.post("/校时单")
def open_ticket(body: OpenSync):
    return _panel_open_impl(body)


@router.get("/校时单")
def list_tickets():
    return _panel_tickets_impl()


@router.get("/校时单/审计")
def audit_arrivals():
    """AC-24 到站审计：只读真实库，逐单翻出到站灯与剩余对不上的那笔。"""
    with db() as conn:
        return {
            "发现": arrival.audit_findings(conn),
            "到站未收项": arrival.open_arrival_backlog(conn),
        }


@router.post("/校时单/{ticket_id}/收口")
def close_ticket(ticket_id: int):
    return _panel_close_impl(ticket_id)


@router.post("/校时单/{ticket_id}/失败回滚")
def rollback_ticket(ticket_id: int):
    return _panel_rollback_impl(ticket_id)

