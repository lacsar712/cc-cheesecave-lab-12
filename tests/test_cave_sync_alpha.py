# -*- coding: utf-8 -*-
"""test_cave_sync_alpha.py — 甲案：改水必须同事务双写「凝乳含水 + 压榨目标引用」。

投产事故复现（失败测甲）：curd_cut 含水被改新，press_form 目标含水引用仍旧，
两边对不上（含水新、目标旧）。

甲案契约（缺刷新 → 整笔回滚，含水正式零改）：
1. 改水在同一个 BEGIN IMMEDIATE 事务内写 curd_cut.water_pct 并刷新
   press_form.target_water_pct（按 curd_no 联引，含旧目标归档）；
2. 刷新缺失（无联引目标 / 刷新步失败）→ 事务回滚，curd 含水与版本零改动，
   抛 WaterSyncError(code=CC-WATER-REFRESH-MISSING)；
3. 缺刷拒因以独立短事务落到 curd_cut.water_sync_code/water_sync_detail
   （详情留缺刷码）并写审计/台账；列表行携带同一代码（列表无半改）；
4. 列表、详情、HTTP 拒写载荷、前端进度条/徽标共用同一代码常量；
5. 成功路径双写后三表（curd/press/台账）账实相符。

见红阶段：services.water_sync 尚不存在，本文件全部用例应红。
"""
from __future__ import annotations

import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"

CODE_MISSING = "CC-WATER-REFRESH-MISSING"
CODE_STALE = "CC-WATER-TARGET-STALE"
CODE_OK = "CC-WATER-SYNC-OK"
CODE_CONFLICT = "CC-WATER-REV-CONFLICT"


@pytest.fixture
def ws(lab):
    # 延迟导入：见红阶段这里直接 ModuleNotFoundError，逐条挂红而不是收集期中断。
    from services import water_sync

    return water_sync


def test_alpha_01_missing_target_refresh_rolls_back_and_detail_keeps_code(lab, ws):
    """夹具：凝乳改水但漏刷压榨目标（该批根本没有联引 press）→ 甲案整笔回滚。"""
    cid = lab.add_curd("CURD-ALPHA-NO-TARGET", water=60.0, rev=0, status="正式")
    before = lab.curd(cid)

    with pytest.raises(ws.WaterSyncError) as ei:
        ws.change_curd_water(cid, 66.0, "dispatcher", base_rev=0)

    assert ei.value.code == CODE_MISSING
    assert ei.value.http_status in (409, 400)

    after = lab.curd(cid)
    # 正式含水零改、版本不前进（整笔回滚，无半写）
    assert after["water_pct"] == before["water_pct"] == 60.0
    assert int(after["water_rev"]) == 0
    # 凝乳详情留下缺刷码与拒因
    assert after["water_sync_code"] == CODE_MISSING
    assert after["water_sync_detail"] and "缺刷" in after["water_sync_detail"] or CODE_MISSING in (after["water_sync_detail"] or "")
    assert after["water_sync_at"]

    # 列表行与详情同码（列表无半改：列表读到的正式含水仍是旧值）
    from services import curds_svc

    rows = {r["id"]: r for r in curds_svc.list_items()}
    assert rows[cid]["water_pct"] == 60.0
    assert rows[cid]["water_sync_code"] == CODE_MISSING

    status = curds_svc.water_sync_status(cid)
    assert status["green"] is False
    assert status["code"] == CODE_MISSING

    # 审计/台账留下拒写痕迹
    assert lab.ledger_count(cid=cid, event_type="reject") >= 1 or lab.ledger_count(cid=cid) >= 1


def test_alpha_02_success_dual_write_updates_curd_and_every_linked_target(lab, ws):
    """正常改水：同事务双写，凝乳含水与全部联引压榨目标一起前进到同一 rev。"""
    chain = lab.linked_chain(curd_no="CURD-ALPHA-OK", press_no="PRES-ALPHA-OK",
                             curd_water=60.0, target_water=60.0, rev=0)
    cid, pid = chain["curd_id"], chain["press_id"]

    out = ws.change_curd_water(cid, 66.5, "dispatcher", base_rev=0)

    assert out["ok"] is True
    assert out["code"] == CODE_OK
    curd = lab.curd(cid)
    press = lab.press(pid)
    assert abs(curd["water_pct"] - 66.5) < 1e-9
    assert int(curd["water_rev"]) == 1
    assert abs(press["target_water_pct"] - 66.5) < 1e-9
    assert int(press["target_sync_rev"]) == 1
    assert press["target_sync_code"] == CODE_OK
    assert curd["water_sync_code"] == CODE_OK

    from services import cave_gate, curds_svc, presses_svc

    assert curds_svc.water_sync_status(cid)["green"] is True
    assert presses_svc.target_readiness(pid)["green"] is True
    gate = cave_gate.water_sync_gate()
    assert gate["green"] is True
    assert gate["counts"]["red"] == 0

    # 跨表双写台账：一条 dual_write 同时挂 curd_id 与 press_id
    assert lab.ledger_count(cid=cid, event_type="dual_write") >= 1


def test_alpha_03_refresh_step_failure_inside_tx_rolls_back_curd_update(lab, ws, monkeypatch):
    """故障注入：刷新步在事务内抛缺刷 → 凝乳已执行的 UPDATE 也必须回滚。"""
    chain = lab.linked_chain(curd_no="CURD-ALPHA-FAULT", press_no="PRES-ALPHA-FAULT")
    cid, pid = chain["curd_id"], chain["press_id"]

    def boom(tx, curd_row, new_pct, new_rev, actor):
        raise ws.WaterSyncError(CODE_MISSING, "注入：压榨目标刷新失败")

    monkeypatch.setattr(ws, "_refresh_targets_in_tx", boom)

    with pytest.raises(ws.WaterSyncError) as ei:
        ws.change_curd_water(cid, 70.0, "dispatcher", base_rev=0)
    assert ei.value.code == CODE_MISSING

    curd = lab.curd(cid)
    press = lab.press(pid)
    assert curd["water_pct"] == 60.0
    assert int(curd["water_rev"]) == 0
    assert press["target_water_pct"] == 60.0
    assert int(press["target_sync_rev"]) == 0


def test_alpha_04_reproduce_incident_new_curd_water_old_press_target_is_red(lab, ws):
    """失败测甲现场：直接构造「含水已改而压榨目标旧」的半写数据，三处核对必须判红。"""
    chain = lab.linked_chain(curd_no="CURD-ALPHA-HALF", press_no="PRES-ALPHA-HALF")
    cid, pid = chain["curd_id"], chain["press_id"]
    lab.half_write(cid, pid, curd_new=71.0, target_old=58.0)

    from services import cave_gate, curds_svc, presses_svc

    cs = curds_svc.water_sync_status(cid)
    ps = presses_svc.target_readiness(pid)
    gate = cave_gate.water_sync_gate()

    assert cs["green"] is False
    assert ps["green"] is False
    assert gate["green"] is False
    assert cs["code"] in (CODE_STALE, CODE_MISSING)
    assert ps["code"] in (CODE_STALE, CODE_MISSING)
    assert gate["code"] in (CODE_STALE, CODE_MISSING,)

    # 受保护的正式写口不允许产出这种状态：按当前 rev 走完整双写后即愈合
    curd_now = lab.curd(cid)
    healed = ws.change_curd_water(cid, 71.0, "dispatcher", base_rev=int(curd_now["water_rev"]))
    assert healed["code"] == CODE_OK
    assert lab.press(pid)["target_water_pct"] == 71.0
    assert curds_svc.water_sync_status(cid)["green"] is True
    assert presses_svc.target_readiness(pid)["green"] is True


def test_alpha_05_http_reject_payload_list_and_detail_share_same_code(lab):
    """HTTP 拒写载荷 / 列表 / 详情三处同码；只读账号不可写。"""
    cid = lab.add_curd("CURD-ALPHA-HTTP", water=60.0, rev=0)
    token = lab.login("dispatcher")

    resp = lab.http("POST", f"/api/curds/{cid}/water",
                    {"water_pct": 70.0, "base_rev": 0}, token=token)
    assert resp.status == 409, resp.raw
    assert resp.data["code"] == CODE_MISSING
    assert resp.data["reject_code"] == CODE_MISSING

    lst = lab.http("GET", "/api/curds", token=token)
    row = next(r for r in lst.data["items"] if r["id"] == cid)
    assert row["water_sync_code"] == CODE_MISSING
    assert row["water_pct"] == 60.0

    # observer 只读席：写口 403，且不会留下任何正式改动
    obs = lab.login("observer")
    forbidden = lab.http("POST", f"/api/curds/{cid}/water",
                         {"water_pct": 71.0, "base_rev": 0}, token=obs)
    assert forbidden.status == 403
    assert lab.curd(cid)["water_pct"] == 60.0


def test_alpha_06_ui_contract_code_shared_and_milks_has_no_water_badge():
    """前端契约：共用代码常量贯穿 curds 页；收奶台不得出现改水徽/写口。"""
    common = (FRONTEND / "js" / "common.js").read_text(encoding="utf-8")
    curds_js = (FRONTEND / "js" / "pages" / "curds.js").read_text(encoding="utf-8")
    curds_html = (FRONTEND / "curds.html").read_text(encoding="utf-8")
    milks_js = (FRONTEND / "js" / "pages" / "milks.js").read_text(encoding="utf-8")
    milks_html = (FRONTEND / "milks.html").read_text(encoding="utf-8")

    # 同码常量在前端有唯一来源
    assert "CC-WATER-REFRESH-MISSING" in common
    assert "CC_WATER_CODES" in common
    # 凝乳页调用含水写口并把 code 渲染到列表/详情/进度条
    assert "/water" in curds_js
    assert "code" in curds_js.lower()
    assert "water-progress" in curds_html or "water_progress" in curds_html
    assert "water-table" in curds_html
    assert "curd-detail" in curds_html

    # 收奶台无改水徽 / 无含水写口（改水只属于凝乳切割页）
    for blob in (milks_js, milks_html):
        assert "含水" not in blob
        assert "改水" not in blob
        assert "water_pct" not in blob
        assert "/water" not in blob
