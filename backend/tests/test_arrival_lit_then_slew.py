"""核对二：灯亮后仍去拧 / 漂 / 重挂 / 步进误走 / 未收不齐。

remain 已经是 0、到站灯亮了却还能拧——这里逐个走：

1. remain=0 到站灯亮后仍去拧 → 409，不得再产生到站/收口副作用；
2. 灯亮之后 local 又漂了 → 到站撤销、单仍在途、同步灯仍校时中；
3. 有人改了剩余（再对齐）→ 到站灯重新挂上，单态/剩余/审计同步翻回；
4. 步进单误走进这套到站场面 → 拧表轨单独核对并拒绝（409），不污染；
5. 未收项还在时，设备同步态不能自称已经齐（``齐`` 为假、未收项挂着）。

拧表推进、到站灯、单态、剩余行、同步态、对读剩余分开测：每一步只断言本步该翻的面。
"""
from _harness import (
    Check,
    align_view,
    audit,
    event_kinds,
    finish_or_exit,
    fresh_client,
    get_device,
    get_ticket,
    open_slew,
    set_gap,
    set_policy,
    slew_to_zero,
)

GAP = 3000


def lit_then_slew_rejected():
    client, tmp, arrival = fresh_client()
    chk = Check("灯亮 remain=0 后仍去拧：拒绝且无副作用")
    set_gap(client, GAP)
    set_policy(client, arrival.POLICY_LIT)
    t = open_slew(client)
    slew_to_zero(client, t["id"], GAP)

    before_t = get_ticket(client, t["id"])
    before_d = get_device(client, 1)
    before_rows = len([s for s in client.get("/api/拧表").json() if s["ticket_id"] == t["id"]])
    before_ev = event_kinds(client, t["id"])

    r = client.post(f"/api/拧表/{t['id']}", json={"apply_ms": 500})
    chk.eq(r.status_code, 409, "remain=0 再拧 → 409")

    after_t = get_ticket(client, t["id"])
    after_d = get_device(client, 1)
    after_rows = len([s for s in client.get("/api/拧表").json() if s["ticket_id"] == t["id"]])
    after_ev = event_kinds(client, t["id"])
    chk.eq(after_t["status"], before_t["status"], "单态未变（仍 在途/已收口 原样）")
    chk.eq(after_t["arrived_at"], before_t["arrived_at"], "到站时刻未被改写")
    chk.eq(after_d["local_ms"], before_d["local_ms"], "设备钟未被再拧动")
    chk.eq(after_rows, before_rows, "没有新增拧表行")
    chk.eq(after_ev.count(arrival.EV_ARRIVED), before_ev.count(arrival.EV_ARRIVED), "到站事件未翻倍")
    tmp.cleanup()
    return chk.report()


def tilt_after_lit_then_revoked():
    client, tmp, arrival = fresh_client()
    chk = Check("灯亮之后 local 又漂：到站撤销、仍在途")
    set_gap(client, GAP)
    set_policy(client, arrival.POLICY_LIT)
    t = open_slew(client)
    slew_to_zero(client, t["id"], GAP)
    target = get_ticket(client, t["id"])["target_ms"]

    chk.ok(get_ticket(client, t["id"])["到站"], "前置：到站灯亮")
    # 旁路把钟拨偏 500
    client.patch("/api/设备/1", json={"local_ms": target - 500})
    tk = get_ticket(client, t["id"])
    dv = get_device(client, 1)
    chk.ok(not tk["到站"], "漂后：到站灯灭")
    chk.ok(tk["arrived_at"] is None, "漂后：arrived_at 清空")
    chk.eq(tk["status"], "在途", "漂后：单仍在途")
    chk.eq(tk["remain_ms"], 500, "漂后：剩余投影=500（跟现钟）")
    chk.eq(dv["sync_state"], "校时中", "漂后：同步灯仍校时中")
    chk.ok(not dv["齐"], "漂后：不齐（在途单未收）")
    chk.ok(arrival.EV_ARRIVAL_REVOKED in event_kinds(client, t["id"]), "事件流含 到站撤销")
    chk.eq(audit(client)["发现"], [], "漂后审计仍无错账（撤销与现钟同口径）")
    tmp.cleanup()
    return chk.report()


def remain_changed_relights():
    client, tmp, arrival = fresh_client()
    chk = Check("改了剩余再对齐：到站灯重新挂上，五面翻回")
    set_gap(client, GAP)
    set_policy(client, arrival.POLICY_LIT)
    t = open_slew(client)
    slew_to_zero(client, t["id"], GAP)
    target = get_ticket(client, t["id"])["target_ms"]

    # 先漂走，再拨回目标
    client.patch("/api/设备/1", json={"local_ms": target - 800})
    chk.ok(not get_ticket(client, t["id"])["到站"], "漂走：灯灭")
    client.patch("/api/设备/1", json={"local_ms": target})

    tk = get_ticket(client, t["id"])
    dv = get_device(client, 1)
    view = align_view(client)
    vt = next(x for x in view["校时单"] if x["id"] == t["id"])
    chk.ok(tk["到站"], "再对齐：到站灯重新挂上")
    chk.eq(tk["status"], "在途", "再对齐：仍在途")
    chk.eq(tk["remain_ms"], 0, "再对齐：剩余投影=0")
    chk.eq(vt["remain_ms"], 0, "再对齐：对读剩余格=0")
    chk.eq(dv["未收项"], [t["id"]], "再对齐：未收项重新挂出")
    chk.ok(not dv["齐"], "再对齐：同步态仍不齐（未收未结）")
    chk.eq(audit(client)["发现"], [], "再对齐后审计无错账")
    tmp.cleanup()
    return chk.report()


def step_ticket_into_slew_rejected():
    client, tmp, arrival = fresh_client()
    chk = Check("步进单误走进到站场面：拧表轨单独核对并拒绝")
    set_gap(client, GAP)
    set_policy(client, arrival.POLICY_LIT)
    # 设备2 开一张步进单（与设备1的缓变单互不干扰）
    r = client.post("/api/校时单", json={"device_id": 2, "source_id": 1, "mode": "步进"})
    chk.eq(r.status_code, 200, "步进单开单成功")
    step_t = r.json()
    chk.eq(step_t["mode"], "步进", "确认是步进单")

    # 把步进单误送进拧表轨
    r = client.post(f"/api/拧表/{step_t['id']}", json={"apply_ms": 500})
    chk.eq(r.status_code, 409, "步进单拧表 → 409（模式不符）")
    # 步进单不该产生任何拧表行/到站/收口痕
    chk.eq([s for s in client.get("/api/拧表").json() if s["ticket_id"] == step_t["id"]], [], "步进单无拧表行")
    tk = get_ticket(client, step_t["id"])
    chk.eq(tk["status"], "在途", "步进单未被误收口")
    chk.ok(tk["arrived_at"] is None, "步进单未被误点亮到站")
    tmp.cleanup()
    return chk.report()


def unsettled_sync_not_settled():
    client, tmp, arrival = fresh_client()
    chk = Check("未收项未结：同步态不能自称已齐")
    set_gap(client, GAP)
    set_policy(client, arrival.POLICY_LIT)
    t = open_slew(client)
    slew_to_zero(client, t["id"], GAP)

    dv = get_device(client, 1)
    chk.eq(dv["sync_state"], "校时中", "同步灯=校时中（不装空闲）")
    chk.ok(not dv["齐"], "齐=False（未收项未结）")
    chk.eq(dv["未收项"], [t["id"]], "未收项挂出")
    view = align_view(client)
    vd = next(x for x in view["设备"] if x["id"] == 1)
    chk.ok(not vd["齐"], "对读屏同样不齐")
    chk.eq([x["id"] for x in view["到站未收项"]], [t["id"]], "对读屏挂出到站未收项")
    chk.eq(audit(client)["发现"], [], "未收项存在但审计不误报错账")

    # 只有真收口后，同步态才可称齐
    client.post(f"/api/校时单/{t['id']}/收口")
    dv2 = get_device(client, 1)
    chk.eq(dv2["sync_state"], "空闲", "收口后同步灯=空闲")
    chk.ok(dv2["齐"], "收口后齐=True（未收项已结）")
    chk.eq(dv2["未收项"], [], "未收项已清")
    tmp.cleanup()
    return chk.report()


if __name__ == "__main__":
    results = [
        lit_then_slew_rejected(),
        tilt_after_lit_then_revoked(),
        remain_changed_relights(),
        step_ticket_into_slew_rejected(),
        unsettled_sync_not_settled(),
    ]
    finish_or_exit(results)
