"""Durable single-writer case journal and transactional DingTalk outbox."""

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .evidence import Check
from .report import render
from .signals import Signal
from .transport import RemoteError

DAY = 86400


@dataclass
class Case:
    signal: Signal
    ref: str
    opened: int
    first: int
    phase: str
    initial: Check = field(default_factory=lambda: Check("待复测", code="pending"))
    latest: Check = field(default_factory=lambda: Check("待复测"))
    ai: str = ""
    checked: int = 0
    verified: int = 0
    proof: int = 0
    absent: int = 0
    reported: bool = False
    escalated: bool = False
    execution: str = ""
    execution_time: int = 0
    last_seen: int = 0
    ended: int = 0

    @classmethod
    def load(cls, data):
        row = json.loads(data)
        row["signal"] = Signal(**row["signal"])
        for key in ("initial", "latest"):
            row[key] = Check(**row[key])
        return cls(**row)


class Journal:
    def __init__(self, path):
        self.db = db = sqlite3.connect(path, timeout=5)
        db.row_factory = sqlite3.Row
        db.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=FULL;
        CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS cases (
          key TEXT PRIMARY KEY, source TEXT NOT NULL, phase TEXT NOT NULL, updated INTEGER NOT NULL,
          data TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS outbox (
          id INTEGER PRIMARY KEY, ref TEXT, kind TEXT, level INTEGER, created INTEGER,
          heading TEXT NOT NULL, body TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
          next INTEGER DEFAULT 0, tries INTEGER DEFAULT 0, last INTEGER DEFAULT 0, code TEXT DEFAULT '',
          UNIQUE(ref,kind)
        );
        CREATE INDEX IF NOT EXISTS waiting ON outbox (state,next);
        """)
        # A crash after a POST can leave an indeterminate result. Do not
        # duplicate a possibly accepted message on restart.
        with db:
            # Additive migration preserves old baselines and pending notices.
            if "cohort" not in {r["name"] for r in db.execute("PRAGMA table_info(outbox)")}:
                db.execute("ALTER TABLE outbox ADD COLUMN cohort TEXT DEFAULT ''")
                self.put(
                    "acked_cards",
                    db.execute("SELECT COUNT(*) FROM outbox WHERE state='sent'").fetchone()[0],
                )
            db.execute("UPDATE outbox SET state='unknown',code='interrupted' WHERE state='sending'")

    def value(self, name):
        row = self.db.execute("SELECT value FROM meta WHERE name=?", (name,)).fetchone()
        return row[0] if row else 0

    def put(self, name, value):
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (name, value))

    def cases(self, source):
        return {
            r["key"]: Case.load(r["data"])
            for r in self.db.execute("SELECT key,data FROM cases WHERE source=?", (source,))
        }

    def save(self, case, now):
        self.db.execute(
            "INSERT OR REPLACE INTO cases VALUES (?,?,?,?,?)",
            (
                case.signal.key,
                case.signal.source,
                case.phase,
                now,
                json.dumps(asdict(case), ensure_ascii=False),
            ),
        )

    def queue(self, case, kind, now):
        heading, body = render(case, kind, now)
        code = kind + ("-" + case.execution if kind == "executor" else "")
        s = case.signal
        grouped = s.event and s.hint and s.level > 1 and kind in ("analysis", "result", "recovered")
        cohort = s.title if grouped else ""
        # One short window for probe bursts. No hold for critical incidents.
        due = now + 30 if grouped else now
        self.db.execute(
            "INSERT OR IGNORE INTO outbox(ref,kind,level,created,heading,body,cohort,next) VALUES (?,?,?,?,?,?,?,?)",
            (case.ref, code, s.level, now, heading, body, cohort, due),
        )

    def combine(self, row):
        """Keep the per-resource journal while reducing simultaneous group messages."""
        ids = [row["id"]]
        heading, body = row["heading"], row["body"]
        if row["cohort"] and not row["tries"]:
            for other in self.db.execute(
                """SELECT * FROM outbox o WHERE cohort=? AND level=? AND kind=?
                AND id>? AND created<=? AND state='pending' AND tries=0
                AND NOT EXISTS (SELECT 1 FROM outbox p WHERE p.ref=o.ref AND p.id<o.id AND p.state='pending')
                ORDER BY id LIMIT 4""",
                (row["cohort"], row["level"], row["kind"], row["id"], row["created"] + 60),
            ):
                if len(body.encode()) + len(other["body"].encode()) > 4800:
                    break
                ids.append(other["id"])
                body += "\n\n---\n\n" + other["body"]
            if len(ids) > 1:
                heading += f"（同期探针 {len(ids)} 项）"
        return ids, heading, body

    def cancel(self, case, results_only=False):
        extra = " AND kind IN ('result','escalation')" if results_only else ""
        self.db.execute(
            "UPDATE outbox SET state='superseded' WHERE ref=? AND state='pending'" + extra,
            (case.ref,),
        )

    def cleanup(self, now):
        with self.db:
            self.db.execute(
                "UPDATE outbox SET state='expired' WHERE state='pending' AND created<?",
                (now - 1800,),
            )
            self.db.execute("DELETE FROM outbox WHERE created<?", (now - 30 * DAY,))
            self.db.execute(
                "DELETE FROM cases WHERE phase='closed' AND updated<?", (now - 7 * DAY,)
            )

    def dispatch(self, send, now, healthy):
        """Only explicit business success counts. One process owns this database."""
        if self.value("hold_until") > now:
            return 0
        attempted = 0
        for _ in range(3):
            with self.db:
                if (
                    self.db.execute(
                        "SELECT COUNT(*) FROM outbox WHERE last>? AND tries>0", (now - 60,)
                    ).fetchone()[0]
                    >= 6
                ):
                    break
                row = self.db.execute(
                    """SELECT * FROM outbox o WHERE state='pending' AND next<=?
                    AND NOT EXISTS (SELECT 1 FROM outbox p WHERE p.ref=o.ref AND p.id<o.id AND p.state='pending')
                    ORDER BY level,id LIMIT 1""",
                    (now,),
                ).fetchone()
                if row is None:
                    break
                if row["ref"][0] not in healthy:
                    self.db.execute("UPDATE outbox SET next=? WHERE id=?", (now + 30, row["id"]))
                    continue
                ids, heading, body = self.combine(row)
                self.db.executemany(
                    "UPDATE outbox SET state='sending',last=?,tries=tries+1 WHERE id=?",
                    [(now, i) for i in ids],
                )
            state, code, delay = "sent", "ok", 0
            try:
                send(heading, body)
            except RemoteError as error:
                code = error.code
                if code == "transport":
                    state = "unknown"
                elif code in ("ding_310000", "HTTP_401", "HTTP_403", "ding_invalid"):
                    state, delay = "blocked", 900
                elif row["tries"] >= 4:
                    state = "failed"
                else:
                    state, delay = "pending", min(60 * 2 ** row["tries"], 600)
            except Exception:
                state, code, delay = "blocked", "delivery_config", 900
            with self.db:
                self.db.executemany(
                    "UPDATE outbox SET state=?,next=?,code=? WHERE id=?",
                    [(state, now + delay, code, i) for i in ids],
                )
                if delay:
                    self.put("hold_until", now + min(900, delay))
                if state == "sent":
                    self.put("last_ack", now)
                    self.put("acked_cards", self.value("acked_cards") + 1)
            attempted += 1
            if state != "sent":
                break
        return attempted


def status(path):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        result = {
            "checks": dict(db.execute("SELECT name,value FROM meta")),
            "cases": dict(db.execute("SELECT phase,count(*) FROM cases GROUP BY phase")),
            "messages": dict(db.execute("SELECT state,count(*) FROM outbox GROUP BY state")),
            "delivery": db.execute(
                "SELECT state,code,last FROM outbox WHERE tries>0 ORDER BY last DESC,id DESC LIMIT 1"
            ).fetchone(),
        }
        result["recent"] = [
            {"ref": r[0], "kind": r[1], "created": r[2], "state": r[3]}
            for r in db.execute(
                "SELECT ref,kind,created,state FROM outbox ORDER BY id DESC LIMIT 12"
            )
        ]
        return result
