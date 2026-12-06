# -*- coding: utf-8 -*-
"""奶酪成熟窖 · 含水联引核心（cheesecave-12）。

事故：投产只改了 curd_cut.water_pct（凝乳含水），press_form.target_water_pct
（压榨成型的目标含水引用）没有同事务刷新，导致「含水新、目标旧」两边对不上，
并在 curds_svc / presses_svc / cave_gate 三处出现假绿。

本模块钉死的契约：
* 改水唯一正式写口 ``change_curd_water`` 在单个 ``BEGIN IMMEDIATE`` 事务内
  先写凝乳含水与 water_rev，再按 curd_no 联引刷新全部在役压榨目标引用；
* 刷新缺失（无联引目标 / 刷新步抛错）→ 事务整笔回滚（甲案），凝乳正式含水
  与版本零改；缺刷码 CC-WATER-REFRESH-MISSING 由独立短事务落到
  curd_cut.water_sync_code/water_sync_detail 与台账/审计（详情留缺刷拒因）；
* 乙案 ``create_water_voucher`` 把改水意图物化进 water_change_voucher，
  正式表零改；``promote_voucher`` 升正时重复同一套事务双写，并把旧目标快照
  写入 press_target_archive（read_only=1 只读归档）；
* ``evaluate / reconcile_curd / reconcile_all`` 只从跨表实时数据判红绿，
  curds_svc、presses_svc、cave_gate 三个面各自投影同一判定，单点半修
  （只写 curds）不可能把 presses / gate 刷绿；
* 并发以 ``BEGIN IMMEDIATE`` + ``water_rev`` 条件更新串行化，
  带 base_rev 的抢改恰好一个成功，负方收 CC-WATER-REV-CONFLICT，绝不互相覆盖。

代码常量与 frontend/js/common.js 的 CC_WATER_CODES 同值，列表/详情/进度条同码。
"""
from __future__ import annotations

import sqlite3
import uuid
from typing import Any

import db
from db import audit, now_iso

# ---- 统一拒写/对账代码（前后端共享同一字符串） ----
CODE_OK = "CC-WATER-SYNC-OK"                 # 凝乳含水与压榨目标引用一致
CODE_UNSET = "CC-WATER-UNSET"                 # 凝乳尚未登记含水（中性，不判红）
CODE_REFRESH_MISSING = "CC-WATER-REFRESH-MISSING"  # 缺刷：无可刷新目标/刷新失败（甲案拒写码）
CODE_TARGET_STALE = "CC-WATER-TARGET-STALE"  # 目标旧：值不一致或同步版本落后（假绿现场）
CODE_REV_CONFLICT = "CC-WATER-REV-CONFLICT"  # 两席争用：版本过期，防互相覆盖
CODE_VOUCHER_PENDING = "CC-WATER-VOUCHER-PENDING"  # 乙案凭证待升正
CODE_VOUCHER_CLOSED = "CC-WATER-VOUCHER-CLOSED"    # 凭证已升正/不可重复操作

VOUCHER_PENDING = "待升正"
VOUCHER_PROMOTED = "已升正"
VOUCHER_REJECTED = "已驳回"

WATER_MIN = 0.0
WATER_MAX = 100.0
_TOL = 1e-6


class WaterSyncError(ValueError):
    """含水联引拒写；code 是跨列表/详情/进度条/HTTP 共用的稳定代码。"""

    def __init__(self, code: str, message: str, http_status: int = 409, extra: dict | None = None):
        super().__init__(message)
        self.code = code
        self.http_status = http_status
        self.extra = extra or {}

    def payload(self) -> dict[str, Any]:
        return {"error": str(self), "code": self.code, "reject_code": self.code, **self.extra}


# ============================ 基础工具 ============================

def coerce_water(value: Any) -> float:
    if value is None or value == "":
        raise WaterSyncError(CODE_REFRESH_MISSING, "含水值不能为空", 400)
    try:
        pct = float(value)
    except (TypeError, ValueError):
        raise WaterSyncError(CODE_REFRESH_MISSING, f"含水值不是数字: {value!r}", 400)
    if not (WATER_MIN <= pct <= WATER_MAX):
        raise WaterSyncError(
            CODE_REFRESH_MISSING, f"含水百分比须在 {WATER_MIN:g}~{WATER_MAX:g} 之间", 400
        )
    return round(pct, 4)


def _same(a: Any, b: Any) -> bool:
    try:
        return abs(float(a) - float(b)) <= _TOL
    except (TypeError, ValueError):
        return False


def _event_no(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:16]}"


def _tx_conn() -> sqlite3.Connection:
    """显式事务连接（autocommit 模式 + 手工 BEGIN/COMMIT/ROLLBACK），带写锁等待。"""
    conn = sqlite3.connect(db.DB_PATH, isolation_level=None, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def get_curd_row(curd_id: int) -> dict[str, Any] | None:
    with db.connect() as conn:
        r = conn.execute("SELECT * FROM curd_cut WHERE id=?", (curd_id,)).fetchone()
    return dict(r) if r else None


def get_curd_by_no(curd_no: str) -> dict[str, Any] | None:
    with db.connect() as conn:
        r = conn.execute(
            "SELECT * FROM curd_cut WHERE curd_no=? ORDER BY id DESC LIMIT 1", (curd_no,)
        ).fetchone()
    return dict(r) if r else None


def get_press_row(press_id: int) -> dict[str, Any] | None:
    with db.connect() as conn:
        r = conn.execute("SELECT * FROM press_form WHERE id=?", (press_id,)).fetchone()
    return dict(r) if r else None


def presses_for_curd_no(curd_no: str) -> list[dict[str, Any]]:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM press_form WHERE curd_no=? AND COALESCE(target_archived,0)=0 ORDER BY id",
            (curd_no,),
        ).fetchall()
    return [dict(r) for r in rows]


def _get_voucher(voucher_id: int) -> dict[str, Any] | None:
    with db.connect() as conn:
        r = conn.execute("SELECT * FROM water_change_voucher WHERE id=?", (voucher_id,)).fetchone()
    return dict(r) if r else None


def list_vouchers(status: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    sql = "SELECT * FROM water_change_voucher"
    args: list[Any] = []
    if status:
        sql += " WHERE status=?"
        args.append(status)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]


def list_archive(press_id: int | None = None, limit: int = 200) -> list[dict[str, Any]]:
    sql = "SELECT * FROM press_target_archive WHERE read_only=1"
    args: list[Any] = []
    if press_id is not None:
        sql += " AND press_id=?"
        args.append(press_id)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]


# ============================ 纯对账判定（三面共用） ============================

def _target_view(p: dict[str, Any], curd_water: Any, curd_rev: int) -> dict[str, Any]:
    tv = p.get("target_water_pct")
    trev = int(p.get("target_sync_rev") or 0)
    if tv is None:
        code, ok, reason = CODE_REFRESH_MISSING, False, f"压榨 {p.get('press_no')} 目标含水引用为空（未刷）"
    elif not _same(tv, curd_water):
        code, ok = CODE_TARGET_STALE, False
        reason = (
            f"压榨 {p.get('press_no')} 目标含水 {tv}% 仍旧，凝乳含水 {curd_water}% 已新"
            f"（含水新、目标旧，缺同事务刷新）"
        )
    elif trev != curd_rev:
        code, ok = CODE_TARGET_STALE, False
        reason = f"压榨 {p.get('press_no')} 目标值相同但同步版本 rev={trev} 落后凝乳 rev={curd_rev}"
    else:
        code, ok, reason = CODE_OK, True, "目标引用与凝乳含水同值同版本"
    return {
        "press_id": p.get("id"),
        "press_no": p.get("press_no"),
        "curd_no": p.get("curd_no"),
        "target_water_pct": tv,
        "target_sync_rev": trev,
        "target_sync_code": p.get("target_sync_code"),
        "archived": int(p.get("target_archived") or 0),
        "ok": ok,
        "green": ok,
        "code": code,
        "reason": reason,
    }


def evaluate(curd: dict[str, Any] | None, presses: list[dict[str, Any]]) -> dict[str, Any]:
    """对一条凝乳批与其联引压榨目标做账实核对（不写库，可被任意面重复调用）。"""
    curd = curd or {}
    curd_water = curd.get("water_pct")
    curd_rev = int(curd.get("water_rev") or 0)
    live = [p for p in presses if not int(p.get("target_archived") or 0)]

    if curd_water is None:
        return {
            "green": True, "ok": True, "code": CODE_UNSET, "state": "unset",
            "reason": "凝乳尚未登记含水，暂无联引义务",
            "curd_water_pct": None, "water_rev": curd_rev,
            "targets": [_target_view(p, None, curd_rev) for p in live],
        }

    if not live:
        return {
            "green": False, "ok": False, "code": CODE_REFRESH_MISSING, "state": "no_target",
            "reason": (
                f"凝乳 {curd.get('curd_no')} 已登记含水 {curd_water}%，"
                "但没有按 curd_no 联引到任何在役压榨目标（缺刷）"
            ),
            "curd_water_pct": float(curd_water), "water_rev": curd_rev, "targets": [],
        }

    views = [_target_view(p, curd_water, curd_rev) for p in live]
    bad = [t for t in views if not t["ok"]]
    if not bad:
        return {
            "green": True, "ok": True, "code": CODE_OK, "state": "synced",
            "reason": "凝乳含水与全部压榨目标引用同值同版本",
            "curd_water_pct": float(curd_water), "water_rev": curd_rev, "targets": views,
        }
    # 只要有一个目标是「引用为空/无刷新」就归缺刷；否则归目标旧（假绿现场）
    code = CODE_REFRESH_MISSING if any(t["code"] == CODE_REFRESH_MISSING for t in bad) else CODE_TARGET_STALE
    return {
        "green": False, "ok": False, "code": code, "state": "stale",
        "reason": "；".join(t["reason"] for t in bad),
        "curd_water_pct": float(curd_water), "water_rev": curd_rev, "targets": views,
    }


def reconcile_curd(curd_id: int) -> dict[str, Any]:
    """凝乳详情侧判定（curds_svc.water_sync_status 的实现）。"""
    curd = get_curd_row(curd_id)
    if not curd:
        raise WaterSyncError(CODE_REFRESH_MISSING, f"凝乳记录不存在: {curd_id}", 404)
    verdict = evaluate(curd, presses_for_curd_no(str(curd.get("curd_no") or "")))
    verdict.update({
        "curd_id": curd_id,
        "curd_no": curd.get("curd_no"),
        "reject_code": curd.get("water_sync_code"),
        "reject_detail": curd.get("water_sync_detail"),
        "reject_at": curd.get("water_sync_at"),
    })
    return verdict


def reconcile_all() -> dict[str, Any]:
    """跨表账实对账：凝乳 ↔ 压榨目标 ↔ 凭证；产出三面独立判定与复核 findings。"""
    with db.connect() as conn:
        curds = [dict(r) for r in conn.execute("SELECT * FROM curd_cut ORDER BY id").fetchall()]
        presses = [dict(r) for r in conn.execute("SELECT * FROM press_form ORDER BY id").fetchall()]
        vouchers = [dict(r) for r in conn.execute("SELECT * FROM water_change_voucher ORDER BY id").fetchall()]

    press_by_no: dict[str, list[dict[str, Any]]] = {}
    for p in presses:
        press_by_no.setdefault(str(p.get("curd_no") or ""), []).append(p)
    curd_nos = {str(c.get("curd_no") or "") for c in curds}

    findings: list[dict[str, Any]] = []
    curd_verdicts: list[dict[str, Any]] = []
    red = missing = stale = curd_surface_red = press_surface_red = 0
    curd_codes: list[str] = []
    press_codes: list[str] = []

    for c in curds:
        v = evaluate(c, press_by_no.get(str(c.get("curd_no") or ""), []))
        v["curd_id"] = c["id"]
        v["curd_no"] = c.get("curd_no")
        curd_verdicts.append(v)
        if c.get("water_pct") is not None and not v["green"]:
            red += 1
            curd_surface_red += 1
            curd_codes.append(v["code"])
            if v["code"] == CODE_REFRESH_MISSING:
                missing += 1
            else:
                stale += 1
            findings.append({
                "code": v["code"], "surface": "curds_svc", "ref": c.get("curd_no"),
                "curd_id": c["id"], "detail": v["reason"],
            })
            for t in v["targets"]:
                if not t["ok"]:
                    press_surface_red += 1
                    press_codes.append(t["code"])
                    findings.append({
                        "code": t["code"], "surface": "presses_svc", "ref": t.get("press_no"),
                        "press_id": t.get("press_id"), "curd_no": c.get("curd_no"),
                        "detail": t["reason"],
                    })

    # 孤儿压榨目标：引用的 curd_no 在凝乳表根本不存在（联引断裂）
    for p in presses:
        if str(p.get("curd_no") or "") not in curd_nos and not int(p.get("target_archived") or 0):
            red += 1
            missing += 1
            press_surface_red += 1
            press_codes.append(CODE_REFRESH_MISSING)
            findings.append({
                "code": CODE_REFRESH_MISSING, "surface": "presses_svc", "ref": p.get("press_no"),
                "press_id": p["id"], "curd_no": p.get("curd_no"),
                "detail": f"压榨 {p.get('press_no')} 联引的凝乳批号 {p.get('curd_no')} 在凝乳切割表不存在（联引缺失）",
            })

    pending = [v for v in vouchers if v.get("status") == VOUCHER_PENDING]
    overall_code = CODE_OK if red == 0 else (CODE_REFRESH_MISSING if missing and not stale else CODE_TARGET_STALE)

    def _surface(codes: list[str], red_n: int) -> dict[str, Any]:
        code = CODE_OK
        if codes:
            code = CODE_REFRESH_MISSING if CODE_REFRESH_MISSING in codes else CODE_TARGET_STALE
        return {"green": red_n == 0, "code": code if red_n else CODE_OK, "red": red_n}

    surfaces = {
        "curds_svc": _surface(curd_codes, curd_surface_red),
        "presses_svc": _surface(press_codes, press_surface_red),
        "cave_gate": {"green": red == 0, "code": overall_code if red else CODE_OK, "red": red},
    }

    press_views = []
    for p in presses:
        c = get_curd_by_no(str(p.get("curd_no") or ""))
        press_views.append(_target_view(p, (c or {}).get("water_pct"), int((c or {}).get("water_rev") or 0)))

    return {
        "ok": red == 0,
        "green": red == 0,
        "code": overall_code,
        "generated_at": now_iso(),
        "curds": curd_verdicts,
        "presses": press_views,
        "findings": findings,
        "vouchers_pending": pending,
        "surfaces": surfaces,
        "counts": {
            "curds": len(curds),
            "presses": len(presses),
            "red": red,
            "missing_refresh": missing,
            "target_stale": stale,
            "vouchers_pending": len(pending),
            "vouchers_total": len(vouchers),
        },
    }


# ============================ 事务内双写（甲案核心） ============================

def _refresh_targets_in_tx(
    tx: sqlite3.Connection,
    curd_row: dict[str, Any],
    new_pct: float,
    new_rev: int,
    actor: str,
) -> tuple[int, list[dict[str, Any]]]:
    """在调用方事务内刷新该凝乳批的全部在役压榨目标引用，并归档旧目标、写台账。

    返回 (刷新条数, 明细)。返回 0 表示「缺刷」，调用方必须抛错回滚整笔。
    单独成函数是为了让故障注入测试能 monkeypatch 刷新步。
    """
    curd_no = str(curd_row.get("curd_no") or "")
    rows = tx.execute(
        "SELECT * FROM press_form WHERE curd_no=? AND COALESCE(target_archived,0)=0 ORDER BY id",
        (curd_no,),
    ).fetchall()
    refreshed: list[dict[str, Any]] = []
    ts = now_iso()
    for r in rows:
        p = dict(r)
        old_target = p.get("target_water_pct")
        if old_target is not None and not _same(old_target, new_pct):
            # 旧目标快照进只读归档（乙案升正与甲案双写替换都留痕）
            tx.execute(
                """INSERT INTO press_target_archive
                   (press_id, press_no, curd_no, archived_target_water_pct, source_sync_rev,
                    reason, read_only, actor, created_at)
                   VALUES (?, ?, ?, ?, ?, 'WATER_TARGET_REPLACED', 1, ?, ?)""",
                (
                    p["id"], p.get("press_no"), curd_no, float(old_target),
                    int(p.get("target_sync_rev") or 0), actor, ts,
                ),
            )
        tx.execute(
            """UPDATE press_form
               SET target_water_pct=?, target_sync_rev=?, target_sync_code=?,
                   target_updated_at=?, target_actor=?, updated_at=?
               WHERE id=?""",
            (new_pct, new_rev, CODE_OK, ts, actor, ts, p["id"]),
        )
        tx.execute(
            """INSERT INTO water_sync_ledger
               (event_no, event_type, code, curd_id, curd_no, press_id, press_no,
                curd_before, curd_after, target_before, target_after, rev, actor, detail, created_at)
               VALUES (?, 'dual_write', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                _event_no("LDG"), CODE_OK, curd_row["id"], curd_no, p["id"], p.get("press_no"),
                curd_row.get("water_pct"), new_pct, old_target, new_pct, new_rev, actor,
                "同事务双写：凝乳含水与压榨目标引用一起刷新", ts,
            ),
        )
        refreshed.append({
            "press_id": p["id"], "press_no": p.get("press_no"),
            "target_water_pct": new_pct, "archived_old": old_target,
        })
    return len(refreshed), refreshed


def _record_rejection(
    curd_id: int, code: str, detail: str, actor: str, *, attempted: float | None = None,
    event_type: str = "reject",
) -> None:
    """缺刷拒因独立短事务落库（业务事务已回滚）：详情留码 + 台账 + 审计。"""
    curd = get_curd_row(curd_id) or {}
    text = detail + (f"；尝试改水={attempted}%" if attempted is not None else "")
    with db.connect() as conn:
        conn.execute(
            "UPDATE curd_cut SET water_sync_code=?, water_sync_detail=?, water_sync_at=? WHERE id=?",
            (code, text, now_iso(), curd_id),
        )
        conn.execute(
            """INSERT INTO water_sync_ledger
               (event_no, event_type, code, curd_id, curd_no, actor, detail, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (_event_no("LDG"), event_type, code, curd_id, curd.get("curd_no"), actor, text, now_iso()),
        )
        conn.commit()
    audit("curd_cut", curd_id, "water_reject", f"{code} {text}", actor)


def _record_conflict(curd_id: int, err: WaterSyncError, actor: str) -> None:
    curd = get_curd_row(curd_id) or {}
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO water_sync_ledger
               (event_no, event_type, code, curd_id, curd_no, actor, detail, created_at)
               VALUES (?, 'rev_conflict', ?, ?, ?, ?, ?, ?)""",
            (_event_no("LDG"), CODE_REV_CONFLICT, curd_id, curd.get("curd_no"), actor, str(err), now_iso()),
        )
        conn.commit()
    audit("curd_cut", curd_id, "water_rev_conflict", f"{CODE_REV_CONFLICT} {err}", actor)


def change_curd_water(
    curd_id: int,
    new_water: Any,
    actor: str,
    *,
    base_rev: Any = None,
    mode: str = "atomic",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """凝乳改水正式写口（甲案默认）。

    mode='voucher' 时转乙案旁路凭证；其余一律原子双写。
    成功返回 {ok, code, curd, refreshed_targets...}；拒写抛 WaterSyncError。
    """
    pct = coerce_water(new_water)
    actor = actor or "system"
    if mode == "voucher":
        return create_water_voucher(curd_id, pct, actor, idempotency_key=idempotency_key)

    expected_rev: int | None
    if base_rev is None or base_rev == "":
        expected_rev = None
    else:
        try:
            expected_rev = int(base_rev)
        except (TypeError, ValueError):
            raise WaterSyncError(CODE_REV_CONFLICT, f"base_rev 不是整数: {base_rev!r}", 400)

    tx = _tx_conn()
    count = 0
    refreshed: list[dict[str, Any]] = []
    old_pct: Any = None
    current_rev = 0
    new_rev = 0
    try:
        tx.execute("BEGIN IMMEDIATE")
        row = tx.execute("SELECT * FROM curd_cut WHERE id=?", (curd_id,)).fetchone()
        if row is None:
            raise WaterSyncError(CODE_REFRESH_MISSING, f"凝乳记录不存在: {curd_id}", 404)
        curd = dict(row)
        old_pct = curd.get("water_pct")
        current_rev = int(curd.get("water_rev") or 0)
        if expected_rev is not None and expected_rev != current_rev:
            raise WaterSyncError(
                CODE_REV_CONFLICT,
                f"两席抢改水：基线 rev={expected_rev} 已过期（当前 rev={current_rev}），"
                "本次改水拒写，防止同批双改互相覆盖",
                409,
                {"current_rev": current_rev, "base_rev": expected_rev},
            )

        new_rev = current_rev + 1
        upd = tx.execute(
            """UPDATE curd_cut
               SET water_pct=?, water_rev=?, water_actor=?, water_updated_at=?, updated_at=?
               WHERE id=? AND water_rev=?""",
            (pct, new_rev, actor, now_iso(), now_iso(), curd_id, current_rev),
        )
        if upd.rowcount != 1:
            raise WaterSyncError(
                CODE_REV_CONFLICT, "凝乳含水版本条件更新未命中，疑似并发争用", 409,
                {"current_rev": current_rev},
            )

        # 关键：刷新压榨目标引用与凝乳含水在同一事务；缺刷即抛错回滚上面的 UPDATE。
        count, refreshed = _refresh_targets_in_tx(tx, curd, pct, new_rev, actor)
        if count == 0:
            raise WaterSyncError(
                CODE_REFRESH_MISSING,
                f"凝乳 {curd.get('curd_no')} 改水 {old_pct}→{pct}% 时未刷新到任何在役压榨目标引用"
                "（缺刷）；甲案整笔回滚，凝乳含水正式零改",
                409,
            )

        tx.execute(
            "UPDATE curd_cut SET water_sync_code=?, water_sync_detail=?, water_sync_at=? WHERE id=?",
            (
                CODE_OK,
                f"同事务双写完成：凝乳含水与 {count} 条压榨目标引用同步至 rev={new_rev}",
                now_iso(),
                curd_id,
            ),
        )
        tx.commit()
    except WaterSyncError as e:
        try:
            tx.rollback()
        except sqlite3.Error:
            pass
        tx.close()
        if e.code == CODE_REFRESH_MISSING:
            _record_rejection(curd_id, CODE_REFRESH_MISSING, str(e), actor, attempted=pct)
        elif e.code == CODE_REV_CONFLICT:
            _record_conflict(curd_id, e, actor)
        raise
    except Exception:
        try:
            tx.rollback()
        except sqlite3.Error:
            pass
        tx.close()
        raise
    else:
        tx.close()

    audit(
        "curd_cut", curd_id, "water_change",
        f"含水 {old_pct} -> {pct}%；同事务刷新压榨目标 {count} 条；rev {current_rev}->{new_rev}",
        actor,
    )
    return {
        "ok": True,
        "code": CODE_OK,
        "mode": "atomic",
        "curd": get_curd_row(curd_id),
        "refreshed_count": count,
        "refreshed_targets": refreshed,
    }


# ============================ 乙案：旁路凭证 / 升正 / 归档 ============================

def create_water_voucher(
    curd_id: int,
    new_water: Any,
    actor: str,
    *,
    reason: str = "",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """乙案：把改水意图物化为凭证；curd_cut 正式含水零改，凭证待升正。"""
    pct = coerce_water(new_water)
    actor = actor or "system"
    curd = get_curd_row(curd_id)
    if not curd:
        raise WaterSyncError(CODE_REFRESH_MISSING, f"凝乳记录不存在: {curd_id}", 404)

    if idempotency_key:
        with db.connect() as conn:
            existing = conn.execute(
                "SELECT * FROM water_change_voucher WHERE idempotency_key=?", (idempotency_key,)
            ).fetchone()
        if existing:
            return {
                "ok": True, "code": CODE_VOUCHER_PENDING, "mode": "voucher",
                "voucher": dict(existing), "curd": curd, "idempotent": True,
            }

    voucher_no = f"VW-{now_iso().replace('-', '').replace(':', '').replace('+', '')[:14]}-{uuid.uuid4().hex[:6]}"
    ts = now_iso()
    with db.connect() as conn:
        cur = conn.execute(
            """INSERT INTO water_change_voucher
               (voucher_no, curd_id, curd_no, old_water_pct, new_water_pct, reject_code,
                reason, status, idempotency_key, actor, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                voucher_no, curd_id, curd.get("curd_no"), curd.get("water_pct"), pct,
                CODE_REFRESH_MISSING,
                reason or "缺刷旁路：改水意图物化凭证，正式零改；升正时同事务刷新新目标集合，旧目标归档",
                VOUCHER_PENDING, idempotency_key, actor, ts,
            ),
        )
        voucher_id = int(cur.lastrowid)
        conn.execute(
            "UPDATE curd_cut SET water_sync_code=?, water_sync_detail=?, water_sync_at=? WHERE id=?",
            (
                CODE_VOUCHER_PENDING,
                f"改水意图 {curd.get('water_pct')}→{pct}% 已入旁路凭证 {voucher_no}，"
                "正式含水未改，待升正后双写压榨目标",
                ts,
                curd_id,
            ),
        )
        conn.execute(
            """INSERT INTO water_sync_ledger
               (event_no, event_type, code, curd_id, curd_no, actor, detail, created_at)
               VALUES (?, 'voucher_create', ?, ?, ?, ?, ?, ?)""",
            (_event_no("LDG"), CODE_VOUCHER_PENDING, curd_id, curd.get("curd_no"), actor,
             f"旁路凭证 {voucher_no}：{curd.get('water_pct')}->{pct}%（正式零改）", ts),
        )
        conn.commit()

    audit("water_change_voucher", voucher_id, "voucher_create",
          f"{voucher_no} 待升正：凝乳 {curd.get('curd_no')} 意图含水 {pct}%", actor)
    return {"ok": True, "code": CODE_VOUCHER_PENDING, "mode": "voucher",
            "voucher": _get_voucher(voucher_id), "curd": curd}


def promote_voucher(voucher_id: int, actor: str) -> dict[str, Any]:
    """乙案升正：凭证意图在一个事务内变成「凝乳新含水 + 新目标集合」，旧目标归档。"""
    actor = actor or "system"
    voucher = _get_voucher(voucher_id)
    if not voucher:
        raise WaterSyncError(CODE_VOUCHER_CLOSED, f"改水凭证不存在: {voucher_id}", 404)
    if voucher.get("status") != VOUCHER_PENDING:
        raise WaterSyncError(
            CODE_VOUCHER_CLOSED,
            f"凭证 {voucher.get('voucher_no')} 当前状态为 {voucher.get('status')}，不可重复升正",
            409,
        )

    curd_id = int(voucher["curd_id"])
    pct = float(voucher["new_water_pct"])
    tx = _tx_conn()
    count = 0
    refreshed: list[dict[str, Any]] = []
    new_rev = 0
    try:
        tx.execute("BEGIN IMMEDIATE")
        row = tx.execute("SELECT * FROM curd_cut WHERE id=?", (curd_id,)).fetchone()
        if row is None:
            raise WaterSyncError(CODE_REFRESH_MISSING, f"凭证关联凝乳不存在: {curd_id}", 404)
        curd = dict(row)
        current_rev = int(curd.get("water_rev") or 0)
        new_rev = current_rev + 1
        ts = now_iso()

        tx.execute(
            """UPDATE curd_cut SET water_pct=?, water_rev=?, water_actor=?, water_updated_at=?, updated_at=?
               WHERE id=?""",
            (pct, new_rev, actor, ts, ts, curd_id),
        )
        count, refreshed = _refresh_targets_in_tx(tx, curd, pct, new_rev, actor)
        if count == 0:
            raise WaterSyncError(
                CODE_REFRESH_MISSING,
                f"凭证 {voucher.get('voucher_no')} 升正时仍无在役压榨目标集合可刷新（缺刷）；"
                "凭证保持待升正、正式零改，禁止含水新、目标旧",
                409,
            )

        tx.execute(
            "UPDATE water_change_voucher SET status=?, promoted_at=?, promoted_by=? WHERE id=?",
            (VOUCHER_PROMOTED, ts, actor, voucher_id),
        )
        tx.execute(
            "UPDATE curd_cut SET water_sync_code=?, water_sync_detail=?, water_sync_at=? WHERE id=?",
            (
                CODE_OK,
                f"旁路凭证 {voucher.get('voucher_no')} 已升正：双写 {count} 条压榨目标至 rev={new_rev}，"
                "旧目标快照已进只读归档",
                ts,
                curd_id,
            ),
        )
        tx.execute(
            """INSERT INTO water_sync_ledger
               (event_no, event_type, code, curd_id, curd_no, actor, detail, created_at)
               VALUES (?, 'voucher_promote', ?, ?, ?, ?, ?, ?)""",
            (_event_no("LDG"), CODE_OK, curd_id, curd.get("curd_no"), actor,
             f"凭证 {voucher.get('voucher_no')} 升正，刷新目标 {count} 条，rev={new_rev}", ts),
        )
        tx.commit()
    except WaterSyncError as e:
        try:
            tx.rollback()
        except sqlite3.Error:
            pass
        tx.close()
        if e.code == CODE_REFRESH_MISSING:
            _record_rejection(curd_id, CODE_REFRESH_MISSING, str(e), actor, attempted=pct,
                              event_type="reject")
        raise
    except Exception:
        try:
            tx.rollback()
        except sqlite3.Error:
            pass
        tx.close()
        raise
    else:
        tx.close()

    audit("water_change_voucher", voucher_id, "voucher_promote",
          f"{voucher.get('voucher_no')} -> {VOUCHER_PROMOTED}；凝乳含水 {pct}%；刷新目标 {count} 条", actor)
    return {
        "ok": True,
        "code": CODE_OK,
        "mode": "voucher_promote",
        "voucher": _get_voucher(voucher_id),
        "curd": get_curd_row(curd_id),
        "refreshed_count": count,
        "refreshed_targets": refreshed,
    }
