"""核对一：单态与剩余是否一致（AC-24 五面对读）。

remain 归零之后先看到站灯，再核对单态与剩余行，最后刷新同步态和对读剩余格。
本脚本在同一夹具上把五个面摆到一起，确认它们说的是同一件事：

1. 到站灯（``arrived_at`` / ``到站``）
2. 校时单态（``status`` 与到站未收标记）
3. 剩余投影（``remain_ms`` 与拧表末笔剩余行）
4. 设备同步灯（``sync_state`` 与「齐」判定、未收项）
5. 对读屏剩余格（``/对读`` 里的单/设备 ``remain_ms``）

两臂各验一遍：只亮到站（末笔 0 仍在途、未收项挂着、灯不独撑已齐）与
自动收口（末笔 0 即已收口、设备空闲、齐）。再到库内注入一笔错账，AC-24
必须在上述面上把「到站灯与 remain 对不上」的那一笔翻出来。
"""
from _harness import (
    Check,
    align_view,
    audit,
    finish_or_exit,
    fresh_client,
    get_device,
    get_ticket,
    open_slew,
    raw_sql,
    set_gap,
    set_policy,
    slew_to_zero,
    ticket_detail,
)

GAP = 3000  # 种子设备1本地慢 3200；开单前把缺口摆成 3000，正好 6 笔拧完


def light_arm_five_surfaces_agree():
    client, tmp, arrival = fresh_client()
    chk = Check("只亮臂：remain=0 到站灯亮，五面同口径")
    set_gap(client, GAP)
    set_policy(client, arrival.POLICY_LIT)
    t = open_slew(client)
    slew_to_zero(client, t["id"], GAP)

    tk = get_ticket(client, t["id"])
    dv = get_device(client, 1)
    view = align_view(client)
    vt = next(x for x in view["校时单"] if x["id"] == t["id"])
    vd = next(x for x in view["设备"] if x["id"] == 1)

    # 1 到站灯
    chk.ok(tk["arrived_at"] is not None and tk["到站"], "到站灯亮")
    # 2 单态
    chk.eq(tk["status"], "在途", "单态仍在途（只亮口径，不自动收口）")
    chk.ok(tk["未收"], "单标记到站未收")
    chk.ok(not tk["有收口痕"], "只亮臂无收口痕（不得伪造）")
    # 3 剩余投影
    chk.eq(tk["remain_ms"], 0, "单剩余投影=0")
    rows = [s for s in client.get("/api/拧表").json() if s["ticket_id"] == t["id"]]
    chk.eq(rows[0]["remain_ms"], 0, "拧表末笔剩余行=0")
    # 4 设备同步灯
    chk.eq(dv["sync_state"], "校时中", "设备同步灯=校时中")
    chk.ok(not dv["齐"], "未收项未结：同步态不齐（灯不独撑已齐）")
    chk.eq(dv["未收项"], [t["id"]], "设备挂出到站未收项")
    # 5 对读剩余格
    chk.eq(vt["remain_ms"], 0, "对读屏单剩余格=0")
    chk.eq(vd["remain_ms"], 0, "对读屏设备剩余格=0")
    chk.eq(vd["sync_state"], "校时中", "对读屏同步灯=校时中")
    # 到站审计无错账
    chk.eq(audit(client)["发现"], [], "到站审计无对不上的一笔")
    chk.eq(audit(client)["到站未收项"][0]["id"], t["id"], "审计挂出同一条未收项")
    tmp.cleanup()
    return chk.report()


def auto_arm_five_surfaces_agree():
    client, tmp, arrival = fresh_client()
    chk = Check("自动收口臂：remain=0 即收口，五面同口径")
    set_gap(client, GAP)
    set_policy(client, arrival.POLICY_AUTO)
    t = open_slew(client)
    slew_to_zero(client, t["id"], GAP)

    tk = get_ticket(client, t["id"])
    dv = get_device(client, 1)
    view = align_view(client)
    vt = next(x for x in view["校时单"] if x["id"] == t["id"])
    vd = next(x for x in view["设备"] if x["id"] == 1)

    chk.eq(tk["status"], "已收口", "单态=已收口")
    chk.ok(tk["有收口痕"], "有可核收口痕")
    chk.eq(tk["remain_ms"], 0, "单剩余投影=0")
    chk.eq(dv["sync_state"], "空闲", "设备同步灯=空闲")
    chk.ok(dv["齐"], "无未收项：同步态真齐")
    chk.eq(dv["未收项"], [], "无到站未收项")
    chk.eq(vt["remain_ms"], 0, "对读屏单剩余格=0")
    chk.eq(vt["status"], "已收口", "对读屏单态=已收口")
    chk.eq(audit(client)["发现"], [], "到站审计无对不上的一笔")
    tmp.cleanup()
    return chk.report()


def arrival_event_correlates_to_remain_row():
    client, tmp, arrival = fresh_client()
    chk = Check("到站事件与剩余行对到同一条")
    set_gap(client, GAP)
    set_policy(client, arrival.POLICY_AUTO)
    t = open_slew(client)
    slew_to_zero(client, t["id"], GAP)

    recon = ticket_detail(client, t["id"])["对账"]
    chk.ok(recon["一致"], "对账一致：到站灯亮 ⟺ 轨上末笔剩余 0")
    chk.ok(recon["到站事件"] is not None, "对账带出到站事件 id")
    chk.ok(recon["剩余行"] is not None, "对账带出剩余行 id")
    chk.eq(recon["剩余ms"], 0, "对账剩余行=0")

    detail = ticket_detail(client, t["id"])
    ev = next(e for e in detail["事件"] if e["kind"] == "到站")
    slew = next(s for s in client.get("/api/拧表").json() if s["ticket_id"] == t["id"])
    chk.eq(ev["ticket_id"], slew["ticket_id"], "到站事件与剩余行同一 ticket_id")
    chk.eq(detail["校时单"]["id"], slew["ticket_id"], "单号可对上同一条")
    tmp.cleanup()
    return chk.report()


def ac24_surfaces_mismatch():
    """到库内注入错账：AC-24 必须在五个面上翻出「灯与 remain 对不上」的那笔。"""
    client, tmp, arrival = fresh_client()
    chk = Check("AC-24：五面翻出到站灯与 remain 对不上的那一笔")
    set_gap(client, GAP)
    set_policy(client, arrival.POLICY_LIT)
    t = open_slew(client)
    slew_to_zero(client, t["id"], GAP)
    target = get_ticket(client, t["id"])["target_ms"]

    # 既到站又偏离：直接改设备钟、绕过旁路重算，制造「灯亮但 remain 非零」
    raw_sql([("UPDATE devices SET local_ms=? WHERE id=1", (target - 500,))])
    # 再让同步灯谎称空闲：制造「空闲但在途/未收」
    raw_sql([("UPDATE devices SET sync_state='空闲' WHERE id=1", ())])

    findings = audit(client)["发现"]
    chk.ok(len(findings) >= 1, "审计至少翻出一笔")
    surfaces = {s for f in findings for s in f["surfaces"]}
    for face in ("到站灯", "校时单态", "剩余投影", "设备同步灯", "对读剩余格"):
        chk.ok(face in surfaces, f"审计覆盖面：{face}")
    lamp = next((f for f in findings if f["problem"] == "到站灯亮但剩余非零"), None)
    chk.ok(lamp is not None, "翻出核心错账：到站灯亮但剩余非零")
    chk.eq(lamp["remain_ms"], 500, "错账带出真实剩余=500")
    chk.eq(lamp["ticket_id"], t["id"], "错账指向同一条单")

    # 对读屏与设备读侧同口径暴露错账
    view = align_view(client)
    chk.ok(len(view["到站审计"]) >= 1, "对读屏能单独看到 AC-24")
    vd = next(x for x in view["设备"] if x["id"] == 1)
    chk.ok(not vd["齐"], "设备读侧不齐（灯不独撑已齐）")
    chk.ok(vd["remain_ms"] == 500, "对读剩余格=500（与灯矛盾）")
    tmp.cleanup()
    return chk.report()


if __name__ == "__main__":
    results = [
        light_arm_five_surfaces_agree(),
        auto_arm_five_surfaces_agree(),
        arrival_event_correlates_to_remain_row(),
        ac24_surfaces_mismatch(),
    ]
    finish_or_exit(results)
