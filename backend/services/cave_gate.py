# -*- coding: utf-8 -*-
"""联读门闩 · 奶酪成熟窖。"""
from __future__ import annotations
from typing import Any
from db import connect
from services import water_sync


def snapshot(ref: str = "") -> dict[str, Any]:
    with connect() as conn:
        packs = {
        "milks": conn.execute("SELECT * FROM milk_tank ORDER BY id DESC LIMIT 8").fetchall(),
        "curds": conn.execute("SELECT * FROM curd_cut ORDER BY id DESC LIMIT 8").fetchall(),
        "presses": conn.execute("SELECT * FROM press_form ORDER BY id DESC LIMIT 8").fetchall(),
        "brines": conn.execute("SELECT * FROM brine_bath ORDER BY id DESC LIMIT 8").fetchall(),
        "racks": conn.execute("SELECT * FROM cave_rack ORDER BY id DESC LIMIT 8").fetchall(),
        "flips": conn.execute("SELECT * FROM flip_patrol ORDER BY id DESC LIMIT 8").fetchall(),
        "ripenings": conn.execute("SELECT * FROM ripen_judge ORDER BY id DESC LIMIT 8").fetchall(),
        "crates": conn.execute("SELECT * FROM crate_seal ORDER BY id DESC LIMIT 8").fetchall(),
        }
    out = {k: [dict(r) for r in rows] for k, rows in packs.items()}
    checks = []
    for k, rows in out.items():
        ok = bool(rows)
        checks.append({
            "title": k,
            "ok": ok,
            "detail": ("已有记录" if ok else "尚无记录") + (f" · 引用={ref}" if ref else ""),
        })
    from services.rules import rules_bundle
    return {
        "ref": ref,
        "pages": out,
        "rules": rules_bundle(),
        "water_sync": water_sync_gate(),
        "readiness": {
            "summary_zh": "联读齐套概览（基线占位，功能题再钉门闩）",
            "checks": checks,
        },
    }


def water_sync_gate() -> dict[str, Any]:
    """含水联引门闩总闸：汇总 curds_svc / presses_svc / cave_gate 三面实时判定。

    三个面各自从 curd_cut↔press_form 跨表对账，不存在单点绿色标记；
    只半修 curds 时 presses_svc 与本闸仍为红。
    """
    rep = water_sync.reconcile_all()
    return {
        "green": rep["green"],
        "ok": rep["ok"],
        "code": rep["code"],
        "generated_at": rep["generated_at"],
        "summary_zh": (
            f"含水目标账实对账：红项 {rep['counts']['red']}"
            f"（缺刷 {rep['counts']['missing_refresh']} / 目标旧 {rep['counts']['target_stale']}）；"
            f"待升正改水凭证 {rep['counts']['vouchers_pending']} 张"
        ),
        "counts": rep["counts"],
        "surfaces": rep["surfaces"],
        "findings": rep["findings"],
        "curds": rep["curds"],
        "presses": rep["presses"],
        "vouchers_pending": rep["vouchers_pending"],
    }


def triage() -> dict[str, Any]:
    items = []
    snap = snapshot()
    for c in snap["readiness"]["checks"]:
        if not c["ok"]:
            items.append({"kind": "缺册", "ref": c["title"], "text": c["detail"]})
    from services.rules import all_rule_entries
    for e in all_rule_entries():
        if e.get("status") in {"草稿", "试焙", "试煮", "试凝", "试拆", "试配", "失败"}:
            items.append({"kind": "规则提示", "ref": e["slug"], "text": e["hint"]})
    # 含水联引红项与待升正凭证进全站阻断队列（只读提示，不提供改水写口）
    ws_gate = snap.get("water_sync") or {}
    for f in ws_gate.get("findings", []):
        items.append({
            "kind": "含水联引",
            "ref": str(f.get("ref") or f.get("curd_no") or ""),
            "text": f"[{f.get('code')}] {f.get('detail')}",
        })
    for v in ws_gate.get("vouchers_pending", []):
        items.append({
            "kind": "改水凭证",
            "ref": str(v.get("voucher_no") or ""),
            "text": (
                f"[{water_sync.CODE_VOUCHER_PENDING}] 凝乳 {v.get('curd_no')} 改水意图 "
                f"{v.get('old_water_pct')}→{v.get('new_water_pct')}% 待升正（正式零改）"
            ),
        })
    return {"count": len(items), "items": items}


def board() -> dict[str, Any]:
    t = triage()
    from services.rules import rules_bundle
    return {"title": '奶酪成熟窖', "triage": t, "chain": '鲜奶收罐 → 凝乳切割 → 压榨成型 → 盐渍 → 上架入窖 → 翻转巡检 → 成熟终点 → 出窖封箱', "rules": rules_bundle()}
