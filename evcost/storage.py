"""SQLite storage. Times are UTC epochs; deleting only hides a row."""
import glob
import os
import sqlite3
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS charges(
  id INTEGER PRIMARY KEY, source TEXT NOT NULL, kind TEXT NOT NULL,
  start REAL NOT NULL, end REAL NOT NULL, kwh REAL NOT NULL, cost REAL NOT NULL,
  place TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
  charging INTEGER NOT NULL DEFAULT 0, last_d REAL NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS odometer(
  id INTEGER PRIMARY KEY, ts REAL NOT NULL, km REAL NOT NULL, note TEXT NOT NULL DEFAULT '',
  deleted INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS expenses(
  id INTEGER PRIMARY KEY, ts REAL NOT NULL, category TEXT NOT NULL, amount REAL NOT NULL,
  note TEXT NOT NULL DEFAULT '', deleted INTEGER NOT NULL DEFAULT 0);
-- What the car reported: `value` held from ts to last_ts. kind is km or soc (battery %).
CREATE TABLE IF NOT EXISTS car(
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, ts REAL NOT NULL, last_ts REAL NOT NULL, value REAL NOT NULL);
CREATE INDEX IF NOT EXISTS car_kind ON car(kind, ts);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT NOT NULL);
"""


@contextmanager
def connect(path):
    """One transaction: commits on success, rolls back on error."""
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init(path):
    with connect(path) as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(SCHEMA)


def get(c, k, default=None):
    r = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return r["v"] if r else default


def put(c, k, v):
    c.execute("INSERT INTO kv VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))


def backup(path, backup_dir, day, keep):
    """One consistent copy per day; returns True if one was made."""
    os.makedirs(backup_dir, exist_ok=True)
    dst = os.path.join(backup_dir, f"ev-cost-{day}.db")
    if os.path.exists(dst):
        return False
    src, out = sqlite3.connect(path), sqlite3.connect(dst + ".tmp")
    try:
        src.backup(out)
    finally:
        out.close()
        src.close()
    os.replace(dst + ".tmp", dst)
    for old in sorted(glob.glob(os.path.join(backup_dir, "ev-cost-*.db")))[:-keep]:
        os.remove(old)
    return True
