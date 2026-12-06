# -*- coding: utf-8 -*-
"""test_cave_sync_beta.py — 乙案旁路凭证 + 「假绿」三红钉死。

失败测乙：presses 不得把「未刷目标」刷成可压绿。假绿判定分属三个面：
  - services/curds_svc.py   凝乳侧联引状态
  - services/presses_svc.py 压榨侧目标引用就绪度
  - services/cave_gate.py   联读门闩总闸
三者都必须从跨表实时对账得出红/绿，而不是靠某个单点标记；
半修只写 curds（凝乳侧单独改）时，presses 与 cave_gate 仍须红 —— 禁止单点救齐三红。

乙案契约：缺刷新时可把改水意图物化为 water_change_voucher 旁路凭证，
curd_cut 正式含水零改；升正(promote)时在一个事务内双写新目标集合，
旧目标快照进 press_target_archive 只读归档；严禁「含水新、目标旧」。

见红阶段：water_sync / 新核查函数尚不存在，本文件应红。
"""
from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"

CODE_MISSING = "CC-WATER-REFRESH-MISSING"
CODE_STALE = "CC-WATER-TARGET-STALE"
CODE_OK = "CC-WATER-SYNC-OK"
CODE_PENDING = "CC-WATER-VOUCHER-PENDING"


@pytest.fixture
def ws(lab):
    from services import water_sync

    return water_sync


def test_beta_01_half_written_target_is_fake_green_red_on_all_three_surfaces(lab, ws):
    """构造未刷目标的半写现场：curds / presses / cave_gate 三面同判红，同码族。"""
    chain = lab.linked_chain(curd_no="CURD-BETA-FAKE", press_no="PRES-BETA-FAKE")
    cid, pid = chain["curd_id"], chain["press_id"]
    lab.half_write(cid, pid, curd_new=68.0, target_old=58.0)

    from services import cave_gate, curds_svc, presses_svc

    cs = curds_svc.water_sync_status(cid)
    ps = presses_svc.target_readiness(pid)
    gate = cave_gate.water_sync_gate()

    assert cs["green"] is False
    assert ps["green"] is False
    assert gate["green"] is False

    assert cs["code"] == CODE_STALE
    assert ps["code"] == CODE_STALE
    assert gate["code"] == CODE_STALE

    surfaces = gate["surfaces"]
    assert set(surfaces) >= {"curds_svc", "presses_svc", "cave_gate"}
    assert surfaces["curds_svc"]["green"] is False
    assert surfaces["presses_svc"]["green"] is False
    assert surfaces["cave_gate"]["green"] is False

    # 关键：把压榨状态手工推到「已完成」这种看似可压/绿的状态，
    # 也绝不能把未刷目标的联引假绿刷绿。
    presses_svc.update_status(pid, "已完成", "dispatcher")
    again = presses_svc.target_readiness(pid)
    assert again["green"] is False
    assert again["code"] == CODE_STALE


def test_beta_02_curds_only_half_fix_keeps_presses_and_gate_red(lab, ws):
    """半修只写 curds：凝乳值再变，目标仍旧 → presses/gate 继续红；双写才愈合。"""
    chain = lab.linked_chain(curd_no="CURD-BETA-HALFIX", press_no="PRES-BETA-HALFIX")
    cid, pid = chain["curd_id"], chain["press_id"]
    lab.half_write(cid, pid, curd_new=71.0, target_old=58.0)

    from services import cave_gate, curds_svc, presses_svc

    # 模拟生产侧「只修凝乳写口」的半修：直接再改凝乳含水，不碰压榨目标
    lab.raw_curd_water(cid, 72.0)

    assert curds_svc.water_sync_status(cid)["green"] is False
    ps = presses_svc.target_readiness(pid)
    gate = cave_gate.water_sync_gate()
    assert ps["green"] is False
    assert gate["green"] is False
    assert ps["code"] == CODE_STALE

    # 唯一合法愈合：走凝乳改水正式写口（带当前 rev 乐观锁）同事务刷目标
    curd_now = lab.curd(cid)
    out = ws.change_curd_water(cid, 72.0, "dispatcher", base_rev=int(curd_now["water_rev"]))
    assert out["code"] == CODE_OK

    assert curds_svc.water_sync_status(cid)["green"] is True
    assert presses_svc.target_readiness(pid)["green"] is True
    assert cave_gate.water_sync_gate()["green"] is True
    assert lab.press(pid)["target_water_pct"] == 72.0
    assert abs(lab.curd(cid)["water_pct"] - 72.0) < 1e-9


def test_beta_03_voucher_bypass_formal_zero_then_promote_rewrites_targets_and_archives_old(lab, ws):
    """乙案全流程：凭证物化意图、正式零改；升正双写新目标，旧目标只读归档。"""
    chain = lab.linked_chain(curd_no="CURD-BETA-VOUCHER", press_no="PRES-BETA-VOUCHER",
                             curd_water=60.0, target_water=60.0, rev=0)
    cid, pid = chain["curd_id"], chain["press_id"]

    v = ws.create_water_voucher(cid, 65.0, "dispatcher", reason="缺刷旁路：意图先入凭证表")
    assert v["code"] == CODE_PENDING
    voucher = v["voucher"]
    assert voucher["status"] == "待升正"
    assert voucher["voucher_no"]
    assert abs(voucher["new_water_pct"] - 65.0) < 1e-9
    assert abs(voucher["old_water_pct"] - 60.0) < 1e-9

    # 正式含水与目标引用都零改
    assert lab.curd(cid)["water_pct"] == 60.0
    assert int(lab.curd(cid)["water_rev"]) == 0
    assert lab.press(pid)["target_water_pct"] == 60.0
    assert int(lab.press(pid)["target_sync_rev"]) == 0

    # 待升正凭证在册，门闩可见 pending
    pending = ws.list_vouchers(status="待升正")
    assert any(x["id"] == voucher["id"] for x in pending)
    gate_pending = cave_gate_water(lab)
    assert gate_pending["counts"]["vouchers_pending"] >= 1

    # 升正：同事务双写 + 旧目标归档
    promoted = ws.promote_voucher(voucher["id"], "dispatcher")
    assert promoted["code"] == CODE_OK
    assert promoted["voucher"]["status"] == "已升正"

    curd = lab.curd(cid)
    press = lab.press(pid)
    assert abs(curd["water_pct"] - 65.0) < 1e-9
    assert int(curd["water_rev"]) == 1
    assert abs(press["target_water_pct"] - 65.0) < 1e-9
    assert int(press["target_sync_rev"]) == 1

    archives = ws.list_archive(press_id=pid)
    assert archives, "旧目标必须进只读归档"
    arc = archives[0]
    assert abs(arc["archived_target_water_pct"] - 60.0) < 1e-9
    assert int(arc["read_only"]) == 1
    assert arc["press_id"] == pid

    from services import cave_gate, curds_svc, presses_svc

    assert curds_svc.water_sync_status(cid)["green"] is True
    assert presses_svc.target_readiness(pid)["green"] is True
    assert cave_gate.water_sync_gate()["green"] is True

    # 凭证不可重复升正
    with pytest.raises(ws.WaterSyncError):
        ws.promote_voucher(voucher["id"], "dispatcher")


def test_beta_04_voucher_promote_without_target_set_stays_pending_and_zero_change(lab, ws):
    """乙案也禁止含水新、目标旧：升正时若仍无目标集合可刷，整笔不升正。"""
    cid = lab.add_curd("CURD-BETA-NO-TARGET", water=60.0, rev=0)
    v = ws.create_water_voucher(cid, 66.0, "dispatcher")
    vid = v["voucher"]["id"]

    with pytest.raises(ws.WaterSyncError) as ei:
        ws.promote_voucher(vid, "dispatcher")
    assert ei.value.code == CODE_MISSING

    assert ws.list_vouchers(status="待升正")[0]["id"] == vid
    assert lab.curd(cid)["water_pct"] == 60.0
    assert int(lab.curd(cid)["water_rev"]) == 0


def test_beta_05_beta_http_surface_endpoints_and_no_naive_press_refresh(lab):
    """HTTP 面：凭证/升正/对账/压榨就绪度可用；不存在能把旧目标直接刷绿的 presses 写口。"""
    chain = lab.linked_chain(curd_no="CURD-BETA-HTTP", press_no="PRES-BETA-HTTP")
    cid, pid = chain["curd_id"], chain["press_id"]
    token = lab.login("dispatcher")

    rv = lab.http("POST", f"/api/curds/{cid}/water-voucher",
                 {"water_pct": 64.0, "reason": "乙案旁路"}, token=token)
    assert rv.status == 200, rv.raw
    assert rv.data["code"] == CODE_PENDING
    vid = rv.data["voucher"]["id"]

    rp = lab.http("POST", f"/api/curds/vouchers/{vid}/promote", {}, token=token)
    assert rp.status == 200, rp.raw
    assert rp.data["code"] == CODE_OK

    rg = lab.http("GET", "/api/gate/water-sync", token=token)
    assert rg.status == 200
    assert rg.data["green"] is True

    rr = lab.http("GET", "/api/presses/target-readiness", token=token)
    assert rr.status == 200
    assert any(x["press_id"] == pid and x["green"] is True for x in rr.data["items"])

    rc = lab.http("GET", "/api/curds/water-reconcile", token=token)
    assert rc.status == 200
    assert "findings" in rc.data

    # 假绿写口不得存在：压榨侧没有「把未刷目标刷成可压绿」的独立刷新端点
    fake = lab.http("POST", f"/api/presses/{pid}/refresh-target", {}, token=token)
    assert fake.status == 404

    # 未登录访问对账接口 → 401/302 之外的拒绝
    anon = lab.http("GET", "/api/gate/water-sync", token=None)
    assert anon.status == 401


def test_beta_06_review_appendix_page_exists_and_links_reconcile(lab):
    """复核附页：独立 review.html + review.js 核联引，导航可达。"""
    review_html = FRONTEND / "review.html"
    review_js = FRONTEND / "js" / "pages" / "review.js"
    assert review_html.is_file(), "缺少复核附页 review.html"
    assert review_js.is_file(), "缺少复核附页 review.js"
    html = review_html.read_text(encoding="utf-8")
    js = review_js.read_text(encoding="utf-8")
    assert "/api/gate/water-sync" in js or "/api/curds/water-reconcile" in js
    assert "voucher" in js.lower() or "凭证" in js
    # 主导航在凝乳页与压榨页都能到附页
    assert 'href="/review.html"' in (FRONTEND / "curds.html").read_text(encoding="utf-8")
    assert 'href="/review.html"' in (FRONTEND / "presses.html").read_text(encoding="utf-8")


def cave_gate_water(lab):
    from services import cave_gate

    return cave_gate.water_sync_gate()
