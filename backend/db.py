# -*- coding: utf-8 -*-
from __future__ import annotations
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DATA = Path(os.environ.get("CHEESECAVE_DATA") or "/data")
DB_PATH = DATA / "cheesecave.sqlite3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS milk_tank(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tank_no TEXT NOT NULL,
  farm TEXT NOT NULL,
  liters REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS curd_cut(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  curd_no TEXT NOT NULL,
  tank_no TEXT NOT NULL,
  cut_min REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT,
  water_pct REAL,
  water_rev INTEGER NOT NULL DEFAULT 0,
  water_sync_code TEXT,
  water_sync_detail TEXT,
  water_sync_at TEXT,
  water_actor TEXT,
  water_updated_at TEXT
);
CREATE TABLE IF NOT EXISTS press_form(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  press_no TEXT NOT NULL,
  curd_no TEXT NOT NULL,
  press_bar REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT,
  target_water_pct REAL,
  target_sync_rev INTEGER NOT NULL DEFAULT 0,
  target_sync_code TEXT,
  target_updated_at TEXT,
  target_actor TEXT,
  target_archived INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS brine_bath(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  brine_no TEXT NOT NULL,
  press_no TEXT NOT NULL,
  salt_pct REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS cave_rack(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  rack_no TEXT NOT NULL,
  brine_no TEXT NOT NULL,
  shelf TEXT NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS flip_patrol(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  flip_no TEXT NOT NULL,
  rack_no TEXT NOT NULL,
  flip_n REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS ripen_judge(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ripen_no TEXT NOT NULL,
  rack_no TEXT NOT NULL,
  days REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS crate_seal(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  crate_no TEXT NOT NULL,
  ripen_no TEXT NOT NULL,
  box_code TEXT NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,
  password TEXT NOT NULL,
  role TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  table_name TEXT, row_id INTEGER, action TEXT, detail TEXT, actor TEXT, created_at TEXT
);
-- cheesecave-12 · 乙案：改水意图旁路凭证（正式含水零改，升正后才双写）
CREATE TABLE IF NOT EXISTS water_change_voucher(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  voucher_no TEXT UNIQUE NOT NULL,
  curd_id INTEGER NOT NULL,
  curd_no TEXT NOT NULL,
  old_water_pct REAL,
  new_water_pct REAL NOT NULL,
  reject_code TEXT,
  reason TEXT,
  status TEXT NOT NULL DEFAULT '待升正',
  idempotency_key TEXT UNIQUE,
  actor TEXT,
  created_at TEXT,
  promoted_at TEXT,
  promoted_by TEXT
);
-- cheesecave-12 · 旧压榨目标只读归档（升正双写前把旧引用快照落此表）
CREATE TABLE IF NOT EXISTS press_target_archive(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  press_id INTEGER NOT NULL,
  press_no TEXT,
  curd_no TEXT,
  archived_target_water_pct REAL,
  source_sync_rev INTEGER NOT NULL DEFAULT 0,
  reason TEXT,
  read_only INTEGER NOT NULL DEFAULT 1,
  actor TEXT,
  created_at TEXT
);
-- cheesecave-12 · 含水目标账实对账台账（每次双写/拒写/凭证/升正留痕，跨表联引）
CREATE TABLE IF NOT EXISTS water_sync_ledger(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  event_no TEXT UNIQUE,
  event_type TEXT NOT NULL,
  code TEXT,
  curd_id INTEGER,
  curd_no TEXT,
  press_id INTEGER,
  press_no TEXT,
  curd_before REAL,
  curd_after REAL,
  target_before REAL,
  target_after REAL,
  rev INTEGER,
  actor TEXT,
  detail TEXT,
  created_at TEXT
);
"""

# 旧库（cheesecave-12 之前的卷）增量补列；新库由上面的 CREATE 直接带齐。
COLUMN_MIGRATIONS: dict[str, list[tuple[str, str]]] = {
    "curd_cut": [
        ("water_pct", "REAL"),
        ("water_rev", "INTEGER NOT NULL DEFAULT 0"),
        ("water_sync_code", "TEXT"),
        ("water_sync_detail", "TEXT"),
        ("water_sync_at", "TEXT"),
        ("water_actor", "TEXT"),
        ("water_updated_at", "TEXT"),
    ],
    "press_form": [
        ("target_water_pct", "REAL"),
        ("target_sync_rev", "INTEGER NOT NULL DEFAULT 0"),
        ("target_sync_code", "TEXT"),
        ("target_updated_at", "TEXT"),
        ("target_actor", "TEXT"),
        ("target_archived", "INTEGER NOT NULL DEFAULT 0"),
    ],
}


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    DATA.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _migrate_columns(conn: sqlite3.Connection) -> None:
    for table, columns in COLUMN_MIGRATIONS.items():
        try:
            existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        except sqlite3.Error:
            continue
        for name, decl in columns:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def ensure_db() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.executescript(SCHEMA)
        _migrate_columns(conn)
        conn.commit()


def audit(table: str, row_id: int, action: str, detail: str, actor: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO audit_log(table_name, row_id, action, detail, actor, created_at) VALUES (?,?,?,?,?,?)",
            (table, row_id, action, detail, actor, now_iso()),
        )
        conn.commit()
