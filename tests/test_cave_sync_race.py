# -*- coding: utf-8 -*-
"""test_cave_sync_race.py — 争用失败测：同凝乳批两席抢改水。

事故形态：两个席位几乎同时对同一 curd_no 改含水，旧的「先读后写/裸 UPDATE」
会互相覆盖（lost update），甚至两个请求都返回成功。

钉死契约：
1. 改水写口以 BEGIN IMMEDIATE + water_rev 乐观版本号串行化；
   携带 base_rev 的并发请求恰好一个成功，其余收到 CC-WATER-REV-CONFLICT；
2. 赢家的双写在同一事务内完成，故最终凝乳含水/版本与压榨目标引用严格一致，
   water_rev 只前进一次（无双重提交、无覆盖）；
3. HTTP handler 层并发双请求同样只有一个 200、一个 409；
4. 8 席风暴下仍只有一个赢家；
5. 仓库自带 scripts/cave_sync_dual_request.py 并发双请求脚本 --check 自检通过。

见红阶段：water_sync 不存在 / 脚本不存在，本文件应红。
"""
from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "cave_sync_dual_request.py"

CODE_CONFLICT = "CC-WATER-REV-CONFLICT"
CODE_MISSING = "CC-WATER-REFRESH-MISSING"
CODE_OK = "CC-WATER-SYNC-OK"


@pytest.fixture
def ws(lab):
    from services import water_sync

    return water_sync


def _run_two_seats(ws, lab, cid, values=(66.0, 67.0), base_rev=0):
    outcomes: list[tuple] = []
    barrier = threading.Barrier(2)

    def seat(actor: str, value: float):
        barrier.wait()
        try:
            out = ws.change_curd_water(cid, value, actor, base_rev=base_rev)
            outcomes.append((actor, "ok", out.get("code"), out["curd"]["water_rev"], value))
        except ws.WaterSyncError as e:
            outcomes.append((actor, "err", e.code, None, value))

    threads = [
        threading.Thread(target=seat, args=("seat-a", values[0]), name="seat-a"),
        threading.Thread(target=seat, args=("seat-b", values[1]), name="seat-b"),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
        assert not t.is_alive(), "并发改水线程超时未结束"
    return outcomes


def test_race_01_two_seats_same_curd_exactly_one_success_no_overwrite(lab, ws):
    chain = lab.linked_chain(curd_no="CURD-RACE-2", press_no="PRES-RACE-2", rev=0)
    cid, pid = chain["curd_id"], chain["press_id"]

    outcomes = _run_two_seats(ws, lab, cid)

    assert len(outcomes) == 2
    oks = [o for o in outcomes if o[1] == "ok"]
    errs = [o for o in outcomes if o[1] == "err"]
    assert len(oks) == 1, f"两席不得双成功: {outcomes}"
    assert len(errs) == 1
    assert errs[0][2] == CODE_CONFLICT, f"负方必须是版本冲突码: {outcomes}"
    assert oks[0][2] == CODE_OK

    curd = lab.curd(cid)
    press = lab.press(pid)
    # 版本只前进一次；最终值必为两个提案之一（赢家值），绝不出现互相覆盖的中间态
    assert int(curd["water_rev"]) == 1
    assert curd["water_pct"] in (66.0, 67.0)
    assert abs(press["target_water_pct"] - curd["water_pct"]) < 1e-9
    assert int(press["target_sync_rev"]) == 1
    assert press["target_sync_code"] == CODE_OK


def test_race_02_repeated_rounds_always_single_winner(lab, ws):
    """多轮不同批次重复争用，调度抖动下结论稳定。"""
    for round_i in range(5):
        no = f"CURD-RACE-R{round_i}"
        chain = lab.linked_chain(curd_no=no, press_no=f"PRES-RACE-R{round_i}", rev=0)
        cid, pid = chain["curd_id"], chain["press_id"]
        outcomes = _run_two_seats(ws, lab, cid, values=(60.0 + round_i + 0.1, 61.0 + round_i + 0.2))
        oks = [o for o in outcomes if o[1] == "ok"]
        errs = [o for o in outcomes if o[1] == "err"]
        assert len(oks) == 1, (round_i, outcomes)
        assert len(errs) == 1 and errs[0][2] == CODE_CONFLICT, (round_i, outcomes)
        curd = lab.curd(cid)
        assert int(curd["water_rev"]) == 1
        assert abs(lab.press(pid)["target_water_pct"] - curd["water_pct"]) < 1e-9


def test_race_03_concurrent_http_dual_requests_one_200_one_409(lab):
    """联引并发双请求：经 http_core.handle 走完整路由/鉴权/写口。"""
    chain = lab.linked_chain(curd_no="CURD-RACE-HTTP", press_no="PRES-RACE-HTTP")
    cid, pid = chain["curd_id"], chain["press_id"]
    tok_a = lab.login("seat_a")
    tok_b = lab.login("seat_b")

    results: list[dict] = []
    barrier = threading.Barrier(2)

    def dual(token: str, value: float):
        barrier.wait()
        resp = lab.http("POST", f"/api/curds/{cid}/water",
                        {"water_pct": value, "base_rev": 0}, token=token)
        results.append({"status": resp.status, "code": (resp.data or {}).get("code")})

    t1 = threading.Thread(target=dual, args=(tok_a, 71.0))
    t2 = threading.Thread(target=dual, args=(tok_b, 72.0))
    t1.start(); t2.start()
    t1.join(timeout=60); t2.join(timeout=60)
    assert not t1.is_alive() and not t2.is_alive()

    statuses = sorted(r["status"] for r in results)
    assert statuses == [200, 409], results
    conflict = next(r for r in results if r["status"] == 409)
    assert conflict["code"] == CODE_CONFLICT
    curd = lab.curd(cid)
    assert int(curd["water_rev"]) == 1
    assert curd["water_pct"] in (71.0, 72.0)
    assert abs(lab.press(pid)["target_water_pct"] - curd["water_pct"]) < 1e-9


def test_race_04_eight_seat_storm_has_single_winner(lab, ws):
    chain = lab.linked_chain(curd_no="CURD-RACE-STORM", press_no="PRES-RACE-STORM")
    cid, pid = chain["curd_id"], chain["press_id"]
    n = 8
    outcomes: list[tuple] = []
    barrier = threading.Barrier(n)

    def seat(i: int):
        barrier.wait()
        try:
            out = ws.change_curd_water(cid, 60.0 + i, f"storm-{i}", base_rev=0)
            outcomes.append(("ok", out["code"]))
        except ws.WaterSyncError as e:
            outcomes.append(("err", e.code))

    threads = [threading.Thread(target=seat, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
        assert not t.is_alive()

    oks = [o for o in outcomes if o[0] == "ok"]
    conflicts = [o for o in outcomes if o[0] == "err" and o[1] == CODE_CONFLICT]
    assert len(oks) == 1, outcomes
    assert len(conflicts) == n - 1, outcomes
    curd = lab.curd(cid)
    assert int(curd["water_rev"]) == 1
    assert 60.0 <= curd["water_pct"] <= 60.0 + (n - 1)
    assert abs(lab.press(pid)["target_water_pct"] - curd["water_pct"]) < 1e-9


def test_race_05_dual_request_script_selfcheck():
    """仓库脚本 scripts/cave_sync_dual_request.py --check 必须自带复现并通过。"""
    assert SCRIPT.is_file(), f"缺少联引并发双请求脚本: {SCRIPT}"
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--check"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=180,
        env={**__import__("os").environ, "PYTHONPATH": str(ROOT / "backend")},
    )
    assert proc.returncode == 0, (
        f"并发脚本自检失败 rc={proc.returncode}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    assert "RACE" in proc.stdout or "race" in proc.stdout.lower()
