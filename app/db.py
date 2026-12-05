"""SQLite 持久层：测站 / 自然年年总量区间 / 逐日输沙量区间 / 账面版本与批次审计。

设计要点
--------
* 所有数值均为整吨闭区间（``*_min <= *_max``），日量下限非负，年量下限为正。
* 每次成功的“首报”或“同批更正”在一个事务内提交，并分配单调递增的
  ``ledger_version``；查询始终在只读快照事务中读取某一份已提交账面。
* 更正批次先做整批可行性校验，不通过则只记录 rejected 审计、不改动任何账面行。
* SQLite 开 WAL，单进程内用一把写锁串行化批次提交；容器以单 worker 运行。
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable

from .config import get_db_path

WRITE_LOCK = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stations (
    station_code TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    region       TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS annual_ledgers (
    station_code   TEXT NOT NULL REFERENCES stations(station_code),
    year           INTEGER NOT NULL CHECK (year BETWEEN 1900 AND 2100),
    total_min      INTEGER NOT NULL CHECK (total_min > 0),
    total_max      INTEGER NOT NULL CHECK (total_max >= total_min),
    ledger_version INTEGER NOT NULL,
    committed_at   TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (station_code, year)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS daily_ledgers (
    station_code   TEXT NOT NULL,
    year           INTEGER NOT NULL,
    date           TEXT NOT NULL,
    day_index      INTEGER NOT NULL CHECK (day_index BETWEEN 1 AND 366),
    is_missing     INTEGER NOT NULL DEFAULT 0 CHECK (is_missing IN (0,1)),
    value_min      INTEGER NOT NULL CHECK (value_min >= 0),
    value_max      INTEGER NOT NULL CHECK (value_max >= value_min),
    ledger_version INTEGER NOT NULL,
    updated_at     TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (station_code, year, date)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_daily_lookup
    ON daily_ledgers(station_code, year, day_index);

CREATE TABLE IF NOT EXISTS ledger_versions (
    version      INTEGER PRIMARY KEY AUTOINCREMENT,
    station_code TEXT NOT NULL,
    year         INTEGER NOT NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('initial_report','correction')),
    note         TEXT NOT NULL DEFAULT '',
    detail       TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS batch_submissions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    station_code TEXT NOT NULL,
    year         INTEGER,
    kind         TEXT NOT NULL CHECK (kind IN ('initial_report','correction')),
    status       TEXT NOT NULL CHECK (status IN ('committed','rejected')),
    reason       TEXT NOT NULL DEFAULT '',
    request_json TEXT NOT NULL,
    created_at   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
"""


def connect(db_path: str | None = None) -> sqlite3.Connection:
    """打开一个开启 WAL/外键/忙等的连接（autocommit 模式，事务显式管理）。"""
    path = db_path or get_db_path()
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init_db(db_path: str | None = None) -> None:
    """建表并初始化 meta（幂等）。"""
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA)
        conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES('current_version','0')")
    finally:
        conn.close()


def reset_db(db_path: str | None = None) -> None:
    """删除数据库文件（含 WAL/SHM）并重新建表，仅供试跑/自测脚本使用。"""
    path = db_path or get_db_path()
    for suffix in ("", "-wal", "-shm"):
        p = Path(path + suffix)
        if p.exists():
            p.unlink()
    init_db(path)


def current_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT value FROM meta WHERE key='current_version'").fetchone()
    return int(row["value"]) if row else 0


def station_exists(conn: sqlite3.Connection, station_code: str) -> bool:
    return conn.execute("SELECT 1 FROM stations WHERE station_code=?",
                        (station_code,)).fetchone() is not None


def book_exists(conn: sqlite3.Connection, station_code: str, year: int) -> bool:
    return conn.execute(
        "SELECT 1 FROM annual_ledgers WHERE station_code=? AND year=?",
        (station_code, year)).fetchone() is not None


def fetch_book(conn: sqlite3.Connection, station_code: str, year: int) -> dict[str, Any] | None:
    """在调用方开启的快照事务内读取整份账面（年总量 + 全部逐日）。"""
    annual = conn.execute(
        "SELECT * FROM annual_ledgers WHERE station_code=? AND year=?",
        (station_code, year)).fetchone()
    if annual is None:
        return None
    station = conn.execute(
        "SELECT station_code,name,region FROM stations WHERE station_code=?",
        (station_code,)).fetchone()
    daily_rows = conn.execute(
        "SELECT * FROM daily_ledgers WHERE station_code=? AND year=? "
        "ORDER BY day_index ASC", (station_code, year)).fetchall()
    return {
        "station_code": station["station_code"],
        "name": station["name"] if station else station_code,
        "region": station["region"] if station else "",
        "year": year,
        "ledger_version": int(annual["ledger_version"]),
        "committed_at": annual["committed_at"],
        "annual_total": {
            "min": int(annual["total_min"]),
            "max": int(annual["total_max"]),
            "unit": "t",
        },
        "daily": [
            {
                "date": r["date"],
                "day_index": int(r["day_index"]),
                "is_missing": bool(r["is_missing"]),
                "value_min": int(r["value_min"]),
                "value_max": int(r["value_max"]),
                "unit": "t",
            }
            for r in daily_rows
        ],
    }


def list_station_books(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    stations = conn.execute(
        "SELECT station_code,name,region,created_at FROM stations ORDER BY station_code"
    ).fetchall()
    result: list[dict[str, Any]] = []
    for st in stations:
        years = conn.execute(
            "SELECT year,total_min,total_max,ledger_version,committed_at "
            "FROM annual_ledgers WHERE station_code=? ORDER BY year",
            (st["station_code"],)).fetchall()
        year_items = []
        for y in years:
            counts = conn.execute(
                "SELECT COUNT(*) AS n, SUM(is_missing) AS m FROM daily_ledgers "
                "WHERE station_code=? AND year=?", (st["station_code"], y["year"])).fetchone()
            year_items.append({
                "year": int(y["year"]),
                "annual_total": {"min": int(y["total_min"]), "max": int(y["total_max"]), "unit": "t"},
                "ledger_version": int(y["ledger_version"]),
                "committed_at": y["committed_at"],
                "daily_count": int(counts["n"]),
                "missing_count": int(counts["m"] or 0),
            })
        result.append({
            "station_code": st["station_code"],
            "name": st["name"],
            "region": st["region"],
            "created_at": st["created_at"],
            "years": year_items,
        })
    return result


def list_versions(conn: sqlite3.Connection,
                  station_code: str | None = None,
                  year: int | None = None,
                  limit: int = 50) -> list[dict[str, Any]]:
    sql = ("SELECT version,station_code,year,kind,note,detail,created_at "
           "FROM ledger_versions WHERE 1=1")
    args: list[Any] = []
    if station_code:
        sql += " AND station_code=?"
        args.append(station_code)
    if year is not None:
        sql += " AND year=?"
        args.append(year)
    sql += " ORDER BY version DESC LIMIT ?"
    args.append(limit)
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def insert_batch_audit(conn: sqlite3.Connection, *, station_code: str, year: int | None,
                       kind: str, status: str, reason: str, request_json: str) -> int:
    cur = conn.execute(
        "INSERT INTO batch_submissions(station_code,year,kind,status,reason,request_json) "
        "VALUES(?,?,?,?,?,?)",
        (station_code, year, kind, status, reason, request_json))
    return int(cur.lastrowid)


def next_version(conn: sqlite3.Connection, station_code: str, year: int,
                 kind: str, note: str, detail: str) -> int:
    cur = conn.execute(
        "INSERT INTO ledger_versions(station_code,year,kind,note,detail) "
        "VALUES(?,?,?,?,?)", (station_code, year, kind, note, detail))
    version = int(cur.lastrowid)
    conn.execute("UPDATE meta SET value=? WHERE key='current_version'", (str(version),))
    return version


def upsert_station(conn: sqlite3.Connection, code: str, name: str, region: str) -> None:
    conn.execute(
        "INSERT INTO stations(station_code,name,region) VALUES(?,?,?) "
        "ON CONFLICT(station_code) DO UPDATE SET name=excluded.name, region=excluded.region",
        (code, name, region))


def upsert_annual(conn: sqlite3.Connection, code: str, year: int,
                  lo: int, hi: int, version: int) -> None:
    conn.execute(
        "INSERT INTO annual_ledgers(station_code,year,total_min,total_max,ledger_version) "
        "VALUES(?,?,?,?,?) "
        "ON CONFLICT(station_code,year) DO UPDATE SET "
        "total_min=excluded.total_min,total_max=excluded.total_max,"
        "ledger_version=excluded.ledger_version,"
        "committed_at=datetime('now','localtime')",
        (code, year, lo, hi, version))


def upsert_daily(conn: sqlite3.Connection, code: str, year: int, date_str: str,
                 day_index: int, is_missing: bool, lo: int, hi: int,
                 version: int) -> None:
    conn.execute(
        "INSERT INTO daily_ledgers(station_code,year,date,day_index,is_missing,"
        "value_min,value_max,ledger_version) VALUES(?,?,?,?,?,?,?,?) "
        "ON CONFLICT(station_code,year,date) DO UPDATE SET "
        "day_index=excluded.day_index,is_missing=excluded.is_missing,"
        "value_min=excluded.value_min,value_max=excluded.value_max,"
        "ledger_version=excluded.ledger_version,"
        "updated_at=datetime('now','localtime')",
        (code, year, date_str, day_index, 1 if is_missing else 0, lo, hi, version))
