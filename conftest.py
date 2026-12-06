# -*- coding: utf-8 -*-
"""cheesecave-12 · 含水联引（curd_cut ↔ press_form）测试夹具。

职责：
1. 把 backend/ 放进 sys.path，使 `import db / services.*` 在任意调用目录下可用；
2. 在导入业务模块前把 CHEESECAVE_DATA 指向会话临时目录，绝不污染 /data；
3. 提供函数级隔离的 Lab：每个用例一个临时 sqlite 库，结束后还原 db 模块路径全局，
   避免与 tests/test_seed.py、tests/test_main_chain.py 互相串库。

红线流程：先写 tests/test_cave_sync_{alpha,beta,race}.py 并跑出红，
才允许实现 services/water_sync.py 与各写口。
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

# 业务模块在首次 import db 时读取该环境变量；conftest 顶层先钉死到会话临时目录。
_SESSION_DATA = Path(tempfile.mkdtemp(prefix="cc-pytest-data-"))
os.environ.setdefault("CHEESECAVE_DATA", str(_SESSION_DATA))
os.environ.setdefault("LAB_FRONTEND", str(ROOT / "frontend"))

COOKIE_NAME = "cheesecave_session"


def _fast_tmp_base() -> Path:
    """测试库优先放 tmpfs（/dev/shm），规避 9p/沙箱下 sqlite 提交 fsync 抖动。"""
    for base in ("/dev/shm", tempfile.gettempdir()):
        try:
            p = Path(base)
            if p.is_dir() and os.access(p, os.W_OK):
                probe = p / f".cc-conftest-probe-{os.getpid()}"
                probe.write_text("ok", encoding="utf-8")
                probe.unlink()
                return p
        except OSError:
            continue
    return Path(tempfile.gettempdir())


FAST_TMP_BASE = _fast_tmp_base()


class Lab:
    """每个测试用例独立的奶酪窖库 + 行级构造/HTTP 直调助手。"""

    def __init__(self, tmp_path: Path):
        import db

        self.db = db
        # 用 tmpfs 上的独立目录做函数级隔离库；tmp_path 参数仅保留 pytest 夹具契约。
        self.tmp = Path(tempfile.mkdtemp(prefix="cc-lab-", dir=str(FAST_TMP_BASE)))
        self._saved = (db.DATA, db.DB_PATH)
        db.DATA = self.tmp
        db.DB_PATH = self.tmp / "cheesecave.sqlite3"
        db.ensure_db()

        from auth import ensure_users

        ensure_users()
        with db.connect() as conn:
            for username in ("seat_a", "seat_b"):
                conn.execute(
                    "INSERT OR IGNORE INTO users(username, password, role) VALUES (?, ?, 'dispatcher')",
                    (username, "cheesecave"),
                )
            conn.commit()

    def restore(self) -> None:
        self.db.DATA, self.db.DB_PATH = self._saved

    def cleanup(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---------- 行构造 ----------
    def add_curd(
        self,
        curd_no: str = "CURD-LAB",
        *,
        water: float | None = None,
        rev: int = 0,
        sync_code: str | None = None,
        sync_detail: str | None = None,
        status: str = "正式",
        tank_no: str = "TANK-LAB",
        cut_min: float = 12.0,
        actor: str = "lab",
    ) -> int:
        from db import now_iso

        with self.db.connect() as conn:
            cur = conn.execute(
                """INSERT INTO curd_cut
                   (curd_no, tank_no, cut_min, status, note, actor, created_at, updated_at,
                    water_pct, water_rev, water_sync_code, water_sync_detail, water_actor, water_updated_at)
                   VALUES (?, ?, ?, ?, 'lab-curd', ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    curd_no,
                    tank_no,
                    cut_min,
                    status,
                    actor,
                    now_iso(),
                    now_iso(),
                    water,
                    rev,
                    sync_code,
                    sync_detail,
                    actor if water is not None else None,
                    now_iso() if water is not None else None,
                ),
            )
            conn.commit()
            return int(cur.lastrowid)

    def add_press(
        self,
        curd_no: str = "CURD-LAB",
        press_no: str = "PRES-LAB",
        *,
        target: float | None = None,
        sync_rev: int = 0,
        sync_code: str | None = None,
        archived: int = 0,
        status: str = "待压",
        press_bar: float = 13.0,
        actor: str = "lab",
    ) -> int:
        from db import now_iso

        with self.db.connect() as conn:
            cur = conn.execute(
                """INSERT INTO press_form
                   (press_no, curd_no, press_bar, status, note, actor, created_at, updated_at,
                    target_water_pct, target_sync_rev, target_sync_code, target_updated_at, target_actor, target_archived)
                   VALUES (?, ?, ?, ?, 'lab-press', ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    press_no,
                    curd_no,
                    press_bar,
                    status,
                    actor,
                    now_iso(),
                    now_iso(),
                    target,
                    sync_rev,
                    sync_code,
                    now_iso() if target is not None else None,
                    actor if target is not None else None,
                    archived,
                ),
            )
            conn.commit()
            return int(cur.lastrowid)

    def linked_chain(
        self,
        *,
        curd_no: str = "CURD-SYNC",
        press_no: str = "PRES-SYNC",
        curd_water: float = 60.0,
        target_water: float = 60.0,
        rev: int = 0,
        curd_status: str = "正式",
        press_status: str = "待压",
    ) -> dict:
        cid = self.add_curd(
            curd_no,
            water=curd_water,
            rev=rev,
            sync_code="CC-WATER-SYNC-OK",
            sync_detail="基线已联引",
            status=curd_status,
        )
        pid = self.add_press(
            curd_no,
            press_no,
            target=target_water,
            sync_rev=rev,
            sync_code="CC-WATER-SYNC-OK",
            status=press_status,
        )
        return {"curd_id": cid, "press_id": pid, "curd_no": curd_no, "press_no": press_no}

    def half_write(self, cid: int, pid: int, *, curd_new: float = 71.0, target_old: float = 58.0) -> None:
        """复现投产事故：只写凝乳含水（并推版本），压榨目标引用仍旧。"""
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE curd_cut SET water_pct=?, water_rev=water_rev+1, updated_at=? WHERE id=?",
                (curd_new, self._now(), cid),
            )
            conn.execute(
                "UPDATE press_form SET target_water_pct=?, target_sync_code='CC-WATER-TARGET-STALE' WHERE id=?",
                (target_old, pid),
            )
            conn.commit()

    def raw_curd_water(self, cid: int, value: float) -> None:
        with self.db.connect() as conn:
            conn.execute("UPDATE curd_cut SET water_pct=? WHERE id=?", (value, cid))
            conn.commit()

    # ---------- 读取 ----------
    def curd(self, cid: int) -> dict:
        with self.db.connect() as conn:
            r = conn.execute("SELECT * FROM curd_cut WHERE id=?", (cid,)).fetchone()
        return dict(r) if r else {}

    def press(self, pid: int) -> dict:
        with self.db.connect() as conn:
            r = conn.execute("SELECT * FROM press_form WHERE id=?", (pid,)).fetchone()
        return dict(r) if r else {}

    def ledger_count(self, cid: int | None = None, event_type: str | None = None) -> int:
        sql = "SELECT COUNT(*) AS c FROM water_sync_ledger WHERE 1=1"
        args: list = []
        if cid is not None:
            sql += " AND curd_id=?"
            args.append(cid)
        if event_type:
            sql += " AND event_type=?"
            args.append(event_type)
        with self.db.connect() as conn:
            return int(conn.execute(sql, args).fetchone()["c"])

    def _now(self) -> str:
        from db import now_iso

        return now_iso()

    # ---------- 认证 / HTTP 直调 ----------
    def login(self, username: str = "dispatcher", password: str = "cheesecave") -> str:
        import auth

        token = auth.login(username, password)
        assert token, f"登录失败: {username}"
        return token

    def http(self, method: str, path: str, body: dict | None = None, token: str | None = None):
        import json

        import http_core

        cookies = {COOKIE_NAME: token} if token else {}
        st, raw, ct, _set_c, _del_c, _redir = http_core.handle(
            method, path, body if body is not None else {}, cookies, {}
        )
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            data = None
        return _HttpResp(st, data, raw, ct)


class _HttpResp:
    def __init__(self, status: int, data, raw: bytes, ct: str):
        self.status = status
        self.data = data
        self.raw = raw
        self.content_type = ct

    def json(self):
        return self.data


@pytest.fixture
def lab(tmp_path):
    harness = Lab(tmp_path)
    try:
        yield harness
    finally:
        harness.restore()
        harness.cleanup()
