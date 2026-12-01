"""核对三：到站与手动收口交错（撞车失败、退回、痕不翻倍）。

覆盖：

1. 到站触发撞在半截：末笔写进站分叉中途注入故障 → 整笔回滚到拧末笔前，
   单态/剩余/同步灯/审计/事件全部回到「到站前」，半点脏态不落库；
2. 回滚后再点到站人工收口：单态走到已收口，痕=人工收口，五面同齐；
3. 到站与手动收口同时进行（并发收口）：只许一次收口成功，另一人 409；
   收口痕不翻倍，单态回到一致终态，不出现「两头都赢」；
4. 未收项未结时（已亮到站、在途），同步态不能自称已齐——收口前后各核一次。
"""
import threading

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


def _tick_to_last(client, ticket_id: int, target_ms: int):
    while get_device(client, 1)["local_ms"] != target_ms - 500:
        r = client.post(f"/api/拧表/{ticket_id}", json={"apply_ms": 500})
        assert r.status_code == 200, r.text


def collision_mid_arrival_rolls_back():
    client, tmp, arrival = fresh_client()
    chk = Check("到站撞在半截：整笔回滚到到站前")
    set_gap(client, GAP)
    set_policy(client, arrival.POLICY_LIT)
    t = open_slew(client)
    _tick_to_last(client, t["id"], t["target_ms"])

    # 到站前快照
    before_t = get_ticket(client, t["id"])
    before_d = get_device(client, 1)
    before_rows = len([s for s in client.get("/api/拧表").json() if s["ticket_id"] == t["id"]])
    before_ev = event_kinds(client, t["id"])
    chk.eq(before_t["status"], "在途", "到站前：单在途")
    chk.ok(not before_t["到站"], "到站前：灯未亮")

    # 末笔写进站分叉中途故障
    arrival.arm_failure(True)
    r = client.post(f"/api/拧表/{t['id']}", json={"apply_ms": 500})
    arrival.arm_failure(False)
    chk.eq(r.status_code, 500, "撞在半截：末笔请求 500")

    after_t = get_ticket(client, t["id"])
    after_d = get_device(client, 1)
    after_rows = len([s for s in client.get("/api/拧表").json() if s["ticket_id"] == t["id"]])
    after_ev = event_kinds(client, t["id"])

    # 单态回到到站前
    chk.eq(after_t["status"], before_t["status"], "退回：单态回到到站前")
    chk.ok(after_t["arrived_at"] is None and not after_t["到站"], "退回：到站灯未亮（无半截）")
    chk.eq(after_t["remain_ms"], 500, "退回：剩余投影=500（回到 remain 归零前）")
    # 同步灯/齐同时翻回
    chk.eq(after_d["local_ms"], before_d["local_ms"], "退回：设备钟回到拧末笔前")
    chk.eq(after_d["sync_state"], "校时中", "退回：同步灯仍校时中")
    chk.ok(not after_d["齐"], "退回：未收项未结，不齐")
    chk.eq(after_d["未收项"], [], "退回：无到站未收项（灯未亮）")
    # 轨/事件无脏态
    chk.eq(after_rows, before_rows, "退回：没有多出 remained=0 的脏拧表行")
    chk.eq(after_ev.count(arrival.EV_ARRIVED), before_ev.count(arrival.EV_ARRIVED), "退回：无半截到站事件")
    chk.ok(arrival.EV_AUTO_CLOSE not in after_ev, "退回：无半截收口痕")
    chk.eq(audit(client)["发现"], [], "退回：审计无错账")
    chk.eq(align_view(client)["到站未收项"], [], "退回：对读屏无到站未收项")
    tmp.cleanup()
    return chk.report()


def after_rollback_manual_close_clean():
    client, tmp, arrival = fresh_client()
    chk = Check("撞车退回后再人工收口：五面同齐")
    set_gap(client, GAP)
    set_policy(client, arrival.POLICY_LIT)
    t = open_slew(client)
    _tick_to_last(client, t["id"], t["target_ms"])
    arrival.arm_failure(True)
    client.post(f"/api/拧表/{t['id']}", json={"apply_ms": 500})
    arrival.arm_failure(False)
    chk.eq(get_ticket(client, t["id"])["status"], "在途", "前置：已退回在途、未到站")

    # 先正常拧到 0 点亮到站
    r = client.post(f"/api/拧表/{t['id']}", json={"apply_ms": 500})
    chk.eq(r.status_code, 200, "解除故障后末笔正常")
    chk.ok(get_ticket(client, t["id"])["到站"], "到站灯亮")
    # 未收项未结 → 不齐
    chk.ok(not get_device(client, 1)["齐"], "收口前：未收未结，不齐")

    r = client.post(f"/api/校时单/{t['id']}/收口")
    chk.eq(r.status_code, 200, "人工收口成功")
    tk = get_ticket(client, t["id"])
    dv = get_device(client, 1)
    chk.eq(tk["status"], "已收口", "收口后：单已收口")
    chk.ok(tk["有收口痕"], "收口后：有收口痕")
    chk.eq(dv["sync_state"], "空闲", "收口后：同步灯=空闲")
    chk.ok(dv["齐"], "收口后：齐=True")
    chk.eq(dv["未收项"], [], "收口后：未收项已清")
    chk.ok(arrival.EV_MANUAL_CLOSE in event_kinds(client, t["id"]), "收口痕=人工收口")
    chk.eq(audit(client)["发现"], [], "收口后：审计无错账")
    tmp.cleanup()
    return chk.report()


def concurrent_manual_close_single_winner():
    client, tmp, arrival = fresh_client()
    chk = Check("到站与手动收口同时进行：一次成功、一次 409、痕不翻倍")
    set_gap(client, GAP)
    set_policy(client, arrival.POLICY_LIT)
    t = open_slew(client)
    slew_to_zero(client, t["id"], GAP)
    chk.ok(get_ticket(client, t["id"])["到站"], "前置：到站灯亮、仍在途")

    codes = []

    def worker():
        r = client.post(f"/api/校时单/{t['id']}/收口")
        codes.append(r.status_code)

    th1 = threading.Thread(target=worker)
    th2 = threading.Thread(target=worker)
    th1.start(); th2.start(); th1.join(); th2.join()

    chk.eq(sorted(codes), [200, 409], "并发收口：一个 200 一个 409（不许两头都赢）")
    tk = get_ticket(client, t["id"])
    dv = get_device(client, 1)
    chk.eq(tk["status"], "已收口", "终态：已收口（唯一）")
    chk.eq(dv["sync_state"], "空闲", "终态：同步灯空闲")
    chk.ok(dv["齐"], "终态：齐")
    kinds = event_kinds(client, t["id"])
    chk.eq(kinds.count(arrival.EV_MANUAL_CLOSE), 1, "人工收口痕恰好一行（不翻倍）")
    chk.eq(kinds.count(arrival.EV_ARRIVED), 1, "到站事件恰好一行")
    chk.eq(audit(client)["发现"], [], "终态：审计无错账")
    tmp.cleanup()
    return chk.report()


def auto_arm_concurrent_close():
    """自动收口臂：已到末笔自动收口后，再点收口应 409，不重复写痕。"""
    client, tmp, arrival = fresh_client()
    chk = Check("自动收口臂：到站已自动收口，再收口 409、痕不翻倍")
    set_gap(client, GAP)
    set_policy(client, arrival.POLICY_AUTO)
    t = open_slew(client)
    slew_to_zero(client, t["id"], GAP)
    chk.eq(get_ticket(client, t["id"])["status"], "已收口", "前置：自动收口已终态")

    r = client.post(f"/api/校时单/{t['id']}/收口")
    chk.eq(r.status_code, 409, "已自动收口再手动收口 → 409")
    kinds = event_kinds(client, t["id"])
    chk.eq(kinds.count(arrival.EV_AUTO_CLOSE), 1, "自动收口痕恰好一行")
    chk.eq(kinds.count(arrival.EV_MANUAL_CLOSE), 0, "无人工收口痕（未伪造）")
    chk.ok(get_device(client, 1)["齐"], "自动收口后齐")
    tmp.cleanup()
    return chk.report()


if __name__ == "__main__":
    results = [
        collision_mid_arrival_rolls_back(),
        after_rollback_manual_close_clean(),
        concurrent_manual_close_single_winner(),
        auto_arm_concurrent_close(),
    ]
    finish_or_exit(results)
