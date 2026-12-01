from __future__ import annotations
from fastapi import APIRouter
from app.db import db
from app.services import arrival
from app.services.common import now_iso, row_to_dict

router = APIRouter(tags=["对读屏"])


def _panel_align_impl():
    with db() as conn:
        raw_devices = conn.execute("SELECT * FROM devices ORDER BY id").fetchall()
        sources = [row_to_dict(r) for r in conn.execute("SELECT * FROM sources ORDER BY id").fetchall()]
        raw_tickets = conn.execute("SELECT * FROM sync_tickets ORDER BY id DESC LIMIT 20").fetchall()
        stamps = [row_to_dict(r) for r in conn.execute("SELECT * FROM write_stamps ORDER BY id DESC LIMIT 20").fetchall()]
        drifts = [row_to_dict(r) for r in conn.execute("SELECT * FROM drift_rows ORDER BY id DESC LIMIT 20").fetchall()]
        bucket = [row_to_dict(r) for r in conn.execute("SELECT * FROM align_bucket ORDER BY id DESC LIMIT 30").fetchall()]
        events = [row_to_dict(r) for r in conn.execute("SELECT * FROM ticket_events ORDER BY id DESC LIMIT 50").fetchall()]

        # 读侧派生：到站色/剩余格/收口痕/未收项只从库里的唯一口径算，不另立状态
        tickets = []
        for t in raw_tickets:
            rem = arrival.remain_ms(conn, t)
            tickets.append(
                {
                    **row_to_dict(t),
                    "到站": arrival.is_arrived(t),
                    "remain_ms": rem,
                    "有收口痕": arrival.has_close_trace(conn, t["id"]),
                    "未收": t["status"] == "在途" and t["arrived_at"] is not None,
                }
            )
        devices = [arrival.device_view(conn, d) for d in raw_devices]

        # refresh projections
        for d in raw_devices:
            conn.execute(
                "INSERT INTO align_bucket(kind, ref_id, projection, at) VALUES (?,?,?,?)",
                ("设备", d["id"], f"{d['name']}:{d['local_ms']}/{d['sync_state']}", now_iso()),
            )
        return {
            "设备": devices,
            "源钟": sources,
            "校时单": tickets,
            "写戳": stamps,
            "漂移": drifts,
            "投影桶": bucket,
            "单事件": events,
            "到站审计": arrival.audit_findings(conn),
            "到站未收项": arrival.open_arrival_backlog(conn),
        }

@router.get("/对读")
def align_view():
    return _panel_align_impl()
