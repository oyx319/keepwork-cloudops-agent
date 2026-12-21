"""SQLite is the durable boundary between approvals and external effects."""

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path


def encode(value):
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.tx() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS incidents(
              id TEXT PRIMARY KEY, account TEXT, env TEXT, resource TEXT, rule TEXT,
              category TEXT, state TEXT, detail TEXT, opened INTEGER, updated INTEGER,
              repeats INTEGER DEFAULT 1, owner TEXT DEFAULT '', diagnosis TEXT DEFAULT '');
            CREATE UNIQUE INDEX IF NOT EXISTS active ON incidents(account,env,resource,rule)
              WHERE state='open';
            CREATE TABLE IF NOT EXISTS actions(
              id TEXT PRIMARY KEY, incident TEXT REFERENCES incidents(id), account TEXT,
              plan TEXT, cost INTEGER, month TEXT, state TEXT, deadline INTEGER,
              operator TEXT DEFAULT '', finance TEXT DEFAULT '', result TEXT DEFAULT '');
            CREATE UNIQUE INDEX IF NOT EXISTS pending ON actions(incident)
              WHERE state NOT IN ('rejected','expired','failed','cancelled');
            CREATE TABLE IF NOT EXISTS audit(
              seq INTEGER PRIMARY KEY, at INTEGER, actor TEXT, ref TEXT, event TEXT, details TEXT);
            CREATE TABLE IF NOT EXISTS samples(
              account TEXT, source TEXT, checked INTEGER, success INTEGER, status TEXT,
              payload TEXT, PRIMARY KEY(account,source));
            CREATE TABLE IF NOT EXISTS history(
              account TEXT, period TEXT, value INTEGER, PRIMARY KEY(account,period));
            CREATE TABLE IF NOT EXISTS notices(
              id INTEGER PRIMARY KEY, ref TEXT, kind TEXT, category TEXT,
              sent INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0, next_try INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS receipts(id TEXT PRIMARY KEY,at INTEGER);
            """)

    @contextmanager
    def tx(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()


def audit(db, actor, ref, event, details="", at=None):
    db.execute(
        "INSERT INTO audit(at,actor,ref,event,details) VALUES(?,?,?,?,?)",
        (int(time.time()) if at is None else at, actor, ref, event, details),
    )


def notice(db, ref, kind, category):
    db.execute("INSERT INTO notices(ref,kind,category) VALUES(?,?,?)", (ref, kind, category))


def one(db, table, ref):
    if table not in {"incidents", "actions"}:
        raise ValueError("unknown table")
    row = db.execute(f"SELECT * FROM {table} WHERE id=?", (ref,)).fetchone()
    if not row:
        raise LookupError("record unavailable")
    return dict(row)
