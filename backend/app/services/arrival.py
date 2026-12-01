"""到站触发与终态口径。

硬约束：remain_ms=0 之后单是否已终态，全系统只许一种口径，由
``clock_rules.arrive_policy`` 唯一决定：

* ``自动收口``：末笔同事务把单收成「已收口」、设备回「空闲」，并写收口痕；
* ``只亮到站``：末笔只点亮到站（``arrived_at`` + 到站事件），单仍「在途」、
  设备仍「校时中」，直到人工点收口才终态，且只在此时写收口痕。

收口痕（``ticket_events.kind`` 为 ``到站自动收口`` 或 ``人工收口``）只在这两处
产生，只亮臂不得伪造。
"""
from __future__ import annotations

from app.services.common import now_iso

# 钟规口径二选一
POLICY_AUTO = "自动收口"
POLICY_LIT = "只亮到站"
POLICIES = (POLICY_AUTO, POLICY_LIT)

# 事件种类
EV_OPEN = "开单"
EV_ARRIVED = "到站"
EV_ARRIVAL_REVOKED = "到站撤销"
EV_AUTO_CLOSE = "到站自动收口"
EV_MANUAL_CLOSE = "人工收口"
EV_ROLLBACK = "失败回滚"

# 收口痕的唯二来源
CLOSE_TRACE_KINDS = (EV_AUTO_CLOSE, EV_MANUAL_CLOSE)

# 测试用故障注入开关：置 True 后下一次末笔终态处理抛错，
# 验证同事务半截回滚（脏态不得落库）。
_fail_next_arrival = False


def arm_failure(armed: bool = True) -> None:
    global _fail_next_arrival
    _fail_next_arrival = armed


def add_event(conn, ticket_id: int, kind: str, detail: str = "") -> int:
    cur = conn.execute(
        "INSERT INTO ticket_events(ticket_id, kind, at, detail) VALUES (?,?,?,?)",
        (ticket_id, kind, now_iso(), detail or None),
    )
    return cur.lastrowid


def list_events(conn, ticket_id: int | None = None) -> list[dict]:
    if ticket_id is None:
        rows = conn.execute("SELECT * FROM ticket_events ORDER BY id DESC LIMIT 100").fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM ticket_events WHERE ticket_id=? ORDER BY id", (ticket_id,)
        ).fetchall()
    return [dict(r) for r in rows]


def has_close_trace(conn, ticket_id: int) -> bool:
    """收口痕复核：只认两种收口事件，到站事件不算。"""
    row = conn.execute(
        "SELECT COUNT(*) AS c FROM ticket_events WHERE ticket_id=? AND kind IN (?,?)",
        (ticket_id, *CLOSE_TRACE_KINDS),
    ).fetchone()
    return row["c"] > 0


def is_arrived(ticket) -> bool:
    """到站的唯一读侧口径：在途且已落到站时刻。

    终态单（已收口/已回滚）不算「在途到站」；到站灯只对仍可收口的在途单点亮。
    """
    return ticket is not None and ticket["status"] == "在途" and ticket["arrived_at"] is not None


def live_remain_ms(conn, ticket) -> int | None:
    """按设备当前钟读数现算的剩余：target - local。

    这是「对读剩余格」与到站灯互证的实时口径；设备不存在时返回 None。
    """
    d = conn.execute("SELECT local_ms FROM devices WHERE id=?", (ticket["device_id"],)).fetchone()
    if d is None:
        return None
    return ticket["target_ms"] - d["local_ms"]


def last_remain_row(conn, ticket_id: int):
    """拧表轨最后一笔剩余行——到站事件必须能对到同一条。"""
    return conn.execute(
        "SELECT * FROM slew_runs WHERE ticket_id=? ORDER BY id DESC LIMIT 1", (ticket_id,)
    ).fetchone()


def last_step_remain(conn, ticket) -> int | None:
    """步进轨最后一笔折算出的剩余（目标 - 拨后钟）；无步进行时返回 None。"""
    row = conn.execute(
        "SELECT after_ms FROM step_runs WHERE ticket_id=? ORDER BY id DESC LIMIT 1",
        (ticket["id"],),
    ).fetchone()
    if row is None:
        return None
    return ticket["target_ms"] - row["after_ms"]


def stored_remain_ms(conn, ticket) -> int | None:
    """落到轨上的剩余：拧表末笔优先，退而取步进末笔折算；都没有返回 None。"""
    row = last_remain_row(conn, ticket["id"])
    if row is not None:
        return row["remain_ms"]
    return last_step_remain(conn, ticket)


def remain_ms(conn, ticket) -> int | None:
    """单的剩余投影。

    * 在途单：以设备现钟为准（``target - local``）——旁路改钟后剩余要跟着变，
      这样到站灯与对读剩余格、到站撤销/重亮才同一口径；
    * 终态单：冻结在轨上末笔（拧表/步进），收口后再漂也不翻旧账。
    """
    if ticket["status"] == "在途":
        return live_remain_ms(conn, ticket)
    stored = stored_remain_ms(conn, ticket)
    return stored if stored is not None else live_remain_ms(conn, ticket)


def first_event(conn, ticket_id: int, kind: str):
    return conn.execute(
        "SELECT * FROM ticket_events WHERE ticket_id=? AND kind=? ORDER BY id LIMIT 1",
        (ticket_id, kind),
    ).fetchone()


def ticket_reconciliation(conn, ticket) -> dict:
    """单内对账：到站事件与剩余行必须是同一条单。

    到站灯亮 ⟺ 轨上末笔剩余为 0。返回可独立核对的对账块，供到站审计与对读屏共用。
    """
    arrived_ev = first_event(conn, ticket["id"], EV_ARRIVED)
    remain_row = last_remain_row(conn, ticket["id"])
    step_remain = last_step_remain(conn, ticket)
    stored = remain_row["remain_ms"] if remain_row is not None else step_remain
    has_arrival = arrived_ev is not None
    return {
        "ticket_id": ticket["id"],
        "mode": ticket["mode"],
        "到站事件": arrived_ev["id"] if has_arrival else None,
        "到站时刻": arrived_ev["at"] if has_arrival else None,
        "剩余行": remain_row["id"] if remain_row is not None else None,
        "剩余ms": stored,
        "一致": has_arrival == (stored == 0),
    }


def open_arrival_backlog(conn, device_id: int | None = None) -> list[dict]:
    """到站未收项：已点亮到站但仍「在途」的单，每台设备都要挂出来。"""
    if device_id is None:
        rows = conn.execute(
            "SELECT * FROM sync_tickets WHERE status='在途' AND arrived_at IS NOT NULL ORDER BY id"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM sync_tickets WHERE status='在途' AND arrived_at IS NOT NULL AND device_id=? ORDER BY id",
            (device_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def device_is_settled(conn, device) -> bool:
    """同步态是否真「齐」：空闲、无在途单、无到站未收项三者同时成立。

    单看同步灯会误判——灯本身不算到站已经收完。
    """
    if device["sync_state"] != "空闲":
        return False
    open_n = conn.execute(
        "SELECT COUNT(*) AS c FROM sync_tickets WHERE device_id=? AND status='在途'",
        (device["id"],),
    ).fetchone()["c"]
    return open_n == 0


def device_view(conn, row) -> dict:
    """设备读侧投影：同步灯、剩余对读格、到站未收项、是否真齐都从真实库算。

    同步灯（``sync_state``）只反映设备自身；``齐``（settled）才代表到站收口
    与在途单都结清。未收项非空时 ``齐`` 必为假，灯不能独撑「已齐」。
    """
    d = dict(row)
    open_rows = conn.execute(
        "SELECT * FROM sync_tickets WHERE device_id=? AND status='在途' ORDER BY id",
        (row["id"],),
    ).fetchall()
    backlog = [dict(r) for r in open_rows if r["arrived_at"] is not None]
    rem = None
    if open_rows:
        rem = remain_ms(conn, open_rows[-1])
    d["remain_ms"] = rem
    d["在途单"] = [r["id"] for r in open_rows]
    d["未收项"] = [r["id"] for r in backlog]
    d["齐"] = device_is_settled(conn, row)
    return d


def audit_findings(conn, ticket_id: int | None = None) -> list[dict]:
    """AC-24 到站/剩余一致性审计。

    AC-24 要能翻出「到站灯与 remain 对不上」的那一笔。审计只读真实库表，
    逐单在五个面上互证：到站灯、校时单态、剩余投影、设备同步灯、对读剩余格。
    返回的每一条都带单号与面，供同步态与到站审计各自独立核对。
    """
    if ticket_id is None:
        tickets = conn.execute("SELECT * FROM sync_tickets ORDER BY id").fetchall()
    else:
        tickets = conn.execute("SELECT * FROM sync_tickets WHERE id=?", (ticket_id,)).fetchall()
    findings: list[dict] = []
    for t in tickets:
        d = conn.execute("SELECT * FROM devices WHERE id=?", (t["device_id"],)).fetchone()
        rem = remain_ms(conn, t)
        arrived = is_arrived(t)
        base = {
            "ticket_id": t["id"],
            "device_id": t["device_id"],
            "status": t["status"],
            "arrived_at": t["arrived_at"],
            "remain_ms": rem,
            "sync_state": d["sync_state"] if d is not None else None,
            "到站": arrived,
        }

        def add(problem: str, surfaces: list[str]):
            findings.append({**base, "problem": problem, "surfaces": surfaces})

        # 到站灯亮，但剩余不为零 → 核心 AC-24：灯与 remain 打架
        if t["arrived_at"] is not None and t["status"] == "在途" and rem != 0:
            add("到站灯亮但剩余非零", ["到站灯", "剩余投影", "对读剩余格"])
        # 剩余已归零，到站灯却没亮（在途单）
        if t["status"] == "在途" and rem == 0 and t["arrived_at"] is None:
            add("剩余归零但到站灯未亮", ["到站灯", "剩余投影", "对读剩余格"])
        # 已收口单剩余却非零
        if t["status"] == "已收口" and rem not in (0, None):
            add("已收口单剩余非零", ["校时单态", "剩余投影", "对读剩余格"])
        # 已收口却无收口痕
        if t["status"] == "已收口" and not has_close_trace(conn, t["id"]):
            add("已收口单无收口痕", ["校时单态", "到站审计"])
        # 设备同步灯与在途单/未收项打架
        if d is not None:
            open_n = conn.execute(
                "SELECT COUNT(*) AS c FROM sync_tickets WHERE device_id=? AND status='在途'",
                (d["id"],),
            ).fetchone()["c"]
            backlog = len(open_arrival_backlog(conn, d["id"]))
            if d["sync_state"] == "空闲" and open_n:
                add("设备同步灯空闲但在途单未收", ["设备同步灯", "校时单态"])
            if d["sync_state"] == "空闲" and backlog:
                add("设备同步灯空闲但到站未收项未结", ["设备同步灯", "到站审计"])
            if d["sync_state"] == "校时中" and open_n == 0:
                add("设备同步灯校时中但无在途单", ["设备同步灯", "校时单态"])
    return findings


def finalize_on_arrival(conn, ticket_id: int) -> tuple[str, str] | None:
    """末笔 remain_ms=0 后的唯一分叉入口，必须与拧表写在同一事务里。

    返回 ``(口径, 动作)``；非在途单返回 None。
    """
    t = conn.execute("SELECT * FROM sync_tickets WHERE id=?", (ticket_id,)).fetchone()
    if t is None or t["status"] != "在途":
        return None
    rules = conn.execute("SELECT * FROM clock_rules WHERE id=1").fetchone()
    policy = rules["arrive_policy"]
    ts = now_iso()

    # 两种口径都先落到站时刻与到站事件（只亮臂的到站徽章读这里）
    if t["arrived_at"] is None:
        conn.execute("UPDATE sync_tickets SET arrived_at=? WHERE id=?", (ts, ticket_id))
    add_event(conn, ticket_id, EV_ARRIVED, f"末笔 remain_ms=0 / 口径={policy}")

    # 故障注入点：模拟到站触发中途失败，整个事务回滚到拧末笔前
    if _fail_next_arrival:
        raise RuntimeError("注入故障：到站触发中途失败")

    if policy == POLICY_AUTO:
        # 自动收口口径：末笔 0 即终态，设备同事务回空闲，并写可核收口痕
        conn.execute(
            "UPDATE sync_tickets SET status=?, closed_at=? WHERE id=?",
            ("已收口", ts, ticket_id),
        )
        conn.execute("UPDATE devices SET sync_state=? WHERE id=?", ("空闲", t["device_id"]))
        add_event(conn, ticket_id, EV_AUTO_CLOSE, "末笔自动收口，设备回空闲")
        return policy, EV_AUTO_CLOSE

    # 只亮到站口径：终态不许自动变化，单仍在途、设备仍校时中，等人工收口
    return policy, EV_ARRIVED


def reconcile_device_arrivals(conn, device_id: int) -> None:
    """旁路改 local 后重算在途单到站标记。

    终态单（已收口/已回滚）一律不碰——自动收口单不得被改钟打回在途；
    只重算仍「在途」的单，保证到站色与设备钟读数同一口径。
    """
    d = conn.execute("SELECT * FROM devices WHERE id=?", (device_id,)).fetchone()
    if d is None:
        return
    rows = conn.execute(
        "SELECT * FROM sync_tickets WHERE device_id=? AND status='在途' ORDER BY id",
        (device_id,),
    ).fetchall()
    for t in rows:
        on_target = d["local_ms"] == t["target_ms"]
        if on_target and t["arrived_at"] is None:
            conn.execute(
                "UPDATE sync_tickets SET arrived_at=? WHERE id=?", (now_iso(), t["id"])
            )
            add_event(conn, t["id"], EV_ARRIVED, "旁路改钟后重新对齐目标")
        elif not on_target and t["arrived_at"] is not None:
            conn.execute("UPDATE sync_tickets SET arrived_at=NULL WHERE id=?", (t["id"],))
            add_event(conn, t["id"], EV_ARRIVAL_REVOKED, "旁路改 local 后重新偏离目标")
