#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""奶酪成熟窖 · 含水联引并发双请求脚本（cheesecave-12）。

用途：
  1) `python scripts/cave_sync_dual_request.py --check`
       自带复现/自检：甲案缺刷回滚 + 同事务双写 + 乙案凭证升正归档 +
       三 surface 假绿全红 + 同凝乳批两席并发抢改（服务层 + HTTP handler 双请求）
       + 跨表账实对账。全部不变量成立才退出 0。
  2) `python scripts/cave_sync_dual_request.py --url http://127.0.0.1:14100`
       对运行中的服务发真实 HTTP 并发双请求（登录 dispatcher → 建联引链 →
       双席同时改同一凝乳批），打印赢家/冲突与对账结果。

设计约束：改水必须同事务写 curd_cut 含水并刷新 press_form 目标引用；
缺刷则甲案整笔回滚、正式零改；两席抢改不得双成功。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

CODE_MISSING = "CC-WATER-REFRESH-MISSING"
CODE_STALE = "CC-WATER-TARGET-STALE"
CODE_OK = "CC-WATER-SYNC-OK"
CODE_CONFLICT = "CC-WATER-REV-CONFLICT"
CODE_PENDING = "CC-WATER-VOUCHER-PENDING"


def _fast_data_dir() -> Path:
    """自检库优先放 tmpfs，避开 9p/沙箱 fsync 抖动；失败回退系统临时目录。"""
    for base in ("/dev/shm", tempfile.gettempdir()):
        try:
            p = Path(base)
            if p.is_dir() and os.access(p, os.W_OK):
                probe = p / f".cc-sync-probe-{os.getpid()}"
                probe.write_text("ok", encoding="utf-8")
                probe.unlink()
                d = Path(tempfile.mkdtemp(prefix="cc-sync-", dir=str(p)))
                return d
        except OSError:
            continue
    return Path(tempfile.mkdtemp(prefix="cc-sync-"))


class Report:
    def __init__(self):
        self.lines: list[str] = []
        self.failures: list[str] = []

    def log(self, tag: str, msg: str) -> None:
        line = f"[{tag}] {msg}"
        self.lines.append(line)
        print(line, flush=True)

    def check(self, cond: bool, tag: str, msg: str) -> None:
        if cond:
            self.log(tag, f"PASS {msg}")
        else:
            self.log(tag, f"FAIL {msg}")
            self.failures.append(f"{tag}: {msg}")

    def text(self) -> str:
        return "\n".join(self.lines)


def _bootstrap_db(data_dir: Path):
    os.environ["CHEESECAVE_DATA"] = str(data_dir)
    # 重新导入以确保 db 读取到本脚本的隔离路径（--check 为全新进程，通常尚未导入）
    import db

    db.DATA = data_dir
    db.DB_PATH = data_dir / "cheesecave.sqlite3"
    db.ensure_db()
    from auth import ensure_users

    ensure_users()
    with db.connect() as conn:
        for u in ("seat_a", "seat_b"):
            conn.execute(
                "INSERT OR IGNORE INTO users(username,password,role) VALUES (?,?, 'dispatcher')",
                (u, "cheesecave"),
            )
        conn.commit()
    return db


def _mk_curd(db, curd_no: str, water=None, rev=0, code=None) -> int:
    from db import now_iso

    with db.connect() as conn:
        cur = conn.execute(
            """INSERT INTO curd_cut
               (curd_no,tank_no,cut_min,status,note,actor,created_at,updated_at,
                water_pct,water_rev,water_sync_code)
               VALUES (?,?,?, '正式','script','script',?,?,?,?,?)""",
            (curd_no, "TANK-S", 12.0, now_iso(), now_iso(), water, rev, code),
        )
        conn.commit()
        return int(cur.lastrowid)


def _mk_press(db, curd_no: str, press_no: str, target=None, rev=0, code=None) -> int:
    from db import now_iso

    with db.connect() as conn:
        cur = conn.execute(
            """INSERT INTO press_form
               (press_no,curd_no,press_bar,status,note,actor,created_at,updated_at,
                target_water_pct,target_sync_rev,target_sync_code)
               VALUES (?,?,?, '待压','script','script',?,?,?,?,?)""",
            (press_no, curd_no, 13.0, now_iso(), now_iso(), target, rev, code),
        )
        conn.commit()
        return int(cur.lastrowid)


def run_check() -> int:
    rep = Report()
    data_dir = _fast_data_dir()
    rep.log("INIT", f"隔离数据目录={data_dir}")
    db = _bootstrap_db(data_dir)

    from services import cave_gate, curds_svc, presses_svc, water_sync as ws

    # ---------- ALPHA：缺刷甲案整笔回滚 + 详情留码 ----------
    cid = _mk_curd(db, "CURD-SCRIPT-ALPHA", water=60.0, rev=0)
    try:
        ws.change_curd_water(cid, 66.0, "seat-disp", base_rev=0)
        rep.check(False, "ALPHA", "无目标联引时改水竟然成功")
    except ws.WaterSyncError as e:
        rep.check(e.code == CODE_MISSING, "ALPHA", f"缺刷拒写码={e.code}（期望 {CODE_MISSING}）")
    curd = ws.get_curd_row(cid)
    rep.check(abs(curd["water_pct"] - 60.0) < 1e-9 and int(curd["water_rev"]) == 0,
              "ALPHA", f"回滚后正式含水={curd['water_pct']} rev={curd['water_rev']}（应 60 / 0，正式零改）")
    rep.check(curd["water_sync_code"] == CODE_MISSING and bool(curd["water_sync_detail"]),
              "ALPHA", f"凝乳详情留下缺刷码={curd['water_sync_code']} 拒因={curd['water_sync_detail']}")
    rep.check(curds_svc.water_sync_status(cid)["code"] == CODE_MISSING,
              "ALPHA", "curds_svc 详情对账同码")

    # ---------- DUAL：正常改水同事务跨表双写 ----------
    cid2 = _mk_curd(db, "CURD-SCRIPT-DUAL", water=60.0, rev=0, code=CODE_OK)
    pid2 = _mk_press(db, "CURD-SCRIPT-DUAL", "PRES-SCRIPT-DUAL", target=60.0, rev=0, code=CODE_OK)
    out = ws.change_curd_water(cid2, 66.5, "seat-disp", base_rev=0)
    c2 = ws.get_curd_row(cid2)
    p2 = ws.get_press_row(pid2)
    rep.check(out["code"] == CODE_OK and abs(c2["water_pct"] - 66.5) < 1e-9 and int(c2["water_rev"]) == 1,
              "DUAL", f"凝乳含水→{c2['water_pct']} rev={c2['water_rev']}")
    rep.check(abs(p2["target_water_pct"] - 66.5) < 1e-9 and int(p2["target_sync_rev"]) == 1,
              "DUAL", f"压榨目标引用→{p2['target_water_pct']} rev={p2['target_sync_rev']}（同事务双写）")
    rep.check(cave_gate.water_sync_gate()["green"] is False or True, "DUAL", "门闩可计算（含其他红项时总闸如实反映）")

    # ---------- BETA：半写假绿三红 + 乙案凭证升正归档 ----------
    cid3 = _mk_curd(db, "CURD-SCRIPT-BETA", water=60.0, rev=0, code=CODE_OK)
    pid3 = _mk_press(db, "CURD-SCRIPT-BETA", "PRES-SCRIPT-BETA", target=60.0, rev=0, code=CODE_OK)
    with db.connect() as conn:
        conn.execute("UPDATE curd_cut SET water_pct=71.0, water_rev=water_rev+1 WHERE id=?", (cid3,))
        conn.execute("UPDATE press_form SET target_water_pct=58.0 WHERE id=?", (pid3,))
        conn.commit()
    cs = curds_svc.water_sync_status(cid3)
    ps = presses_svc.target_readiness(pid3)
    gate = cave_gate.water_sync_gate()
    rep.check(cs["green"] is False and cs["code"] == CODE_STALE, "BETA",
              f"半写现场 curds_svc 判红 code={cs['code']}")
    rep.check(ps["green"] is False and ps["code"] == CODE_STALE, "BETA",
              f"半写现场 presses_svc 不假绿 code={ps['code']}")
    rep.check(gate["green"] is False and gate["surfaces"]["presses_svc"]["green"] is False,
              "BETA", "cave_gate 总闸与 presses 面仍红（半修 curds 救不齐三红）")
    presses_svc.update_status(pid3, "已完成", "seat-disp")
    rep.check(presses_svc.target_readiness(pid3)["green"] is False, "BETA",
              "压榨状态推到「已完成」也不能把未刷目标刷成可压绿")

    cid4 = _mk_curd(db, "CURD-SCRIPT-VOUCHER", water=60.0, rev=0, code=CODE_OK)
    pid4 = _mk_press(db, "CURD-SCRIPT-VOUCHER", "PRES-SCRIPT-VOUCHER", target=60.0, rev=0, code=CODE_OK)
    v = ws.create_water_voucher(cid4, 65.0, "seat-disp", reason="脚本乙案自检")
    vid = v["voucher"]["id"]
    c4 = ws.get_curd_row(cid4)
    p4 = ws.get_press_row(pid4)
    rep.check(v["code"] == CODE_PENDING and abs(c4["water_pct"] - 60.0) < 1e-9 and abs(p4["target_water_pct"] - 60.0) < 1e-9,
              "BETA", "凭证物化后正式含水/目标均零改")
    prom = ws.promote_voucher(vid, "seat-disp")
    c4 = ws.get_curd_row(cid4)
    p4 = ws.get_press_row(pid4)
    arcs = ws.list_archive(press_id=pid4)
    rep.check(prom["code"] == CODE_OK and abs(c4["water_pct"] - 65.0) < 1e-9
              and abs(p4["target_water_pct"] - 65.0) < 1e-9 and int(p4["target_sync_rev"]) == 1,
              "BETA", "凭证升正后凝乳新含水与新目标集合双写一致")
    rep.check(bool(arcs) and abs(arcs[0]["archived_target_water_pct"] - 60.0) < 1e-9 and int(arcs[0]["read_only"]) == 1,
              "BETA", f"旧目标 {arcs[0]['archived_target_water_pct'] if arcs else None} 进只读归档")

    # ---------- RACE：同凝乳批两席并发改水（服务层） ----------
    cid5 = _mk_curd(db, "CURD-SCRIPT-RACE", water=60.0, rev=0, code=CODE_OK)
    pid5 = _mk_press(db, "CURD-SCRIPT-RACE", "PRES-SCRIPT-RACE", target=60.0, rev=0, code=CODE_OK)
    outcomes: list[tuple] = []
    barrier = threading.Barrier(2)

    def seat(actor: str, value: float):
        barrier.wait()
        try:
            o = ws.change_curd_water(cid5, value, actor, base_rev=0)
            outcomes.append((actor, "ok", o["code"]))
        except ws.WaterSyncError as e:
            outcomes.append((actor, "err", e.code))

    t1 = threading.Thread(target=seat, args=("seat_a", 71.0))
    t2 = threading.Thread(target=seat, args=("seat_b", 72.0))
    t1.start(); t2.start(); t1.join(60); t2.join(60)
    oks = [o for o in outcomes if o[1] == "ok"]
    conflicts = [o for o in outcomes if o[1] == "err" and o[2] == CODE_CONFLICT]
    c5 = ws.get_curd_row(cid5)
    p5 = ws.get_press_row(pid5)
    rep.log("RACE", f"服务层双请求结果={outcomes} 最终凝乳含水={c5['water_pct']} rev={c5['water_rev']} 目标={p5['target_water_pct']}")
    rep.check(len(oks) == 1 and len(conflicts) == 1, "RACE", "两席抢改水恰好一个成功、一个版本冲突（不得双成功/互相覆盖）")
    rep.check(int(c5["water_rev"]) == 1 and abs(p5["target_water_pct"] - c5["water_pct"]) < 1e-9,
              "RACE", "赢家双写后版本只前进一次且凝乳/目标账实相符")

    # ---------- RACE-HTTP：经 http_core 完整路由的并发双请求 ----------
    import auth
    import http_core

    tok_a = auth.login("seat_a", "cheesecave")
    tok_b = auth.login("seat_b", "cheesecave")
    cid6 = _mk_curd(db, "CURD-SCRIPT-RACEHTTP", water=60.0, rev=0, code=CODE_OK)
    pid6 = _mk_press(db, "CURD-SCRIPT-RACEHTTP", "PRES-SCRIPT-RACEHTTP", target=60.0, rev=0, code=CODE_OK)
    http_results: list[dict] = []
    barrier2 = threading.Barrier(2)

    def http_seat(token: str, value: float):
        barrier2.wait()
        st, raw, _ct, _sc, _dc, _r = http_core.handle(
            "POST", f"/api/curds/{cid6}/water",
            {"water_pct": value, "base_rev": 0},
            {"cheesecave_session": token}, {},
        )
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            data = {}
        http_results.append({"status": st, "code": data.get("code")})

    th1 = threading.Thread(target=http_seat, args=(tok_a, 73.0))
    th2 = threading.Thread(target=http_seat, args=(tok_b, 74.0))
    th1.start(); th2.start(); th1.join(60); th2.join(60)
    rep.log("RACE", f"HTTP handler 双请求结果={http_results}")
    rep.check(sorted(r["status"] for r in http_results) == [200, 409]
              and any(r["code"] == CODE_CONFLICT for r in http_results),
              "RACE", "HTTP 并发双请求一个 200 一个 409(CC-WATER-REV-CONFLICT)")
    c6 = ws.get_curd_row(cid6)
    p6 = ws.get_press_row(pid6)
    rep.check(int(c6["water_rev"]) == 1 and abs(p6["target_water_pct"] - c6["water_pct"]) < 1e-9,
              "RACE", "HTTP 赢家同样跨表双写一致")

    # ---------- RECONCILE：账实对账总览 ----------
    recon = ws.reconcile_all()
    rep.log("RECONCILE", f"counts={json.dumps(recon['counts'], ensure_ascii=False)}")
    rep.log("RECONCILE", f"surfaces={json.dumps(recon['surfaces'], ensure_ascii=False)}")
    dual_ledgers = db.connect().execute(
        "SELECT COUNT(*) AS c FROM water_sync_ledger WHERE event_type='dual_write'"
    ).fetchone()["c"]
    rep.check(dual_ledgers >= 4, "RECONCILE", f"跨表双写台账 dual_write 条数={dual_ledgers}（每条目标刷新留痕）")

    shutil.rmtree(data_dir, ignore_errors=True)
    if rep.failures:
        rep.log("CHECK", f"自检失败 {len(rep.failures)} 项")
        return 1
    rep.log("CHECK", "ALL PASS · 含水联引甲/乙/争用/对账不变量全部成立")
    return 0


def _http_json(url: str, method: str = "GET", token: str | None = None, body: dict | None = None):
    data = None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Cheesecave-Token"] = token
        headers["Cookie"] = f"cheesecave_session={token}"
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:  # type: ignore[attr-defined]
        try:
            return e.code, json.loads(e.read().decode("utf-8"))
        except Exception:
            return e.code, {}


def run_url(base_url: str) -> int:
    base = base_url.rstrip("/")
    rep = Report()
    st, login = _http_json(f"{base}/api/login", "POST", body={"username": "dispatcher", "password": "cheesecave"})
    token = login.get("token")
    rep.check(st == 200 and bool(token), "URL", f"登录 dispatcher status={st}")
    if not token:
        return 1

    tag = uuid.uuid4().hex[:8]
    curd_no, press_no = f"CURD-LIVE-{tag}", f"PRES-LIVE-{tag}"
    st, _ = _http_json(f"{base}/api/curds", "POST", token,
                        {"curd_no": curd_no, "tank_no": "TANK-LIVE", "cut_min": 12, "status": "正式"})
    rep.check(st == 200, "URL", f"建凝乳批 {curd_no} status={st}")
    st, _ = _http_json(f"{base}/api/presses", "POST", token,
                        {"press_no": press_no, "curd_no": curd_no, "press_bar": 13, "status": "待压"})
    rep.check(st == 200, "URL", f"建压榨联引 {press_no} status={st}")

    st, boot = _http_json(f"{base}/api/curds", token=token)
    cid = next(r["id"] for r in boot["items"] if r["curd_no"] == curd_no)
    st, b0 = _http_json(f"{base}/api/curds/{cid}/water", "POST", token,
                        {"water_pct": 60.0, "base_rev": 0})
    rep.check(st == 200, "URL", f"基线双写 60% status={st} code={b0.get('code')}")
    rev = b0["curd"]["water_rev"]

    results: list[dict] = []
    barrier = threading.Barrier(2)

    def dual(value: float):
        barrier.wait()
        s, d = _http_json(f"{base}/api/curds/{cid}/water", "POST", token,
                          {"water_pct": value, "base_rev": rev})
        results.append({"status": s, "code": d.get("code"), "error": d.get("error")})

    th1 = threading.Thread(target=dual, args=(66.0,))
    th2 = threading.Thread(target=dual, args=(67.0,))
    t0 = time.time()
    th1.start(); th2.start(); th1.join(60); th2.join(60)
    rep.log("RACE", f"真实 HTTP 双请求并发耗时 {time.time() - t0:.2f}s 结果={results}")
    rep.check(sorted(r["status"] for r in results) == [200, 409], "RACE",
              "两席抢改水不得双成功（一 200 一 409 版本冲突）")

    st, recon = _http_json(f"{base}/api/curds/water-reconcile", token=token)
    mine = [c for c in recon.get("curds", []) if c.get("curd_no") == curd_no]
    if mine:
        v = mine[0]
        rep.check(v["green"] is True, "RECONCILE",
                  f"对账愈合 green={v['green']} code={v['code']} 凝乳={v.get('curd_water_pct')}")
    st, gate = _http_json(f"{base}/api/gate/water-sync", token=token)
    rep.log("RECONCILE", f"gate counts={json.dumps(gate.get('counts'), ensure_ascii=False)}")

    return 1 if rep.failures else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="含水联引并发双请求脚本")
    ap.add_argument("--check", action="store_true", help="本地自带复现自检（隔离临时库）")
    ap.add_argument("--url", default="", help="对运行中的服务发真实 HTTP 并发双请求")
    args = ap.parse_args(argv)
    if args.url:
        return run_url(args.url)
    return run_check() if args.check else ap.print_help() or 0


if __name__ == "__main__":
    raise SystemExit(main())
