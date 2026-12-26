"""Local identities and revocable sessions. No password, session or invitation is stored verbatim."""

import hashlib
import re
import secrets
import time

from cryptography.exceptions import InvalidKey
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from fastapi import HTTPException

from cloudops.store import encode

from . import scope, work
from .scope import ROLES

IDLE = 30 * 60
LIFETIME = 8 * 3600
SETUP_TTL = 20 * 60
INVITE_TTL = 24 * 3600
WINDOW = 300
DDL = """
CREATE TABLE IF NOT EXISTS pc_users (
    name TEXT PRIMARY KEY,
    role TEXT NOT NULL CHECK (role IN ('admin','ops','finance','viewer')),
    accounts_json TEXT NOT NULL DEFAULT '[]',
    modules_json TEXT NOT NULL DEFAULT '[]',
    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
    revision INTEGER NOT NULL DEFAULT 1,
    created INTEGER NOT NULL,
    last_login INTEGER NOT NULL DEFAULT 0,
    password TEXT,
    invitation TEXT,
    expires INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS pc_sessions (
    digest TEXT PRIMARY KEY,
    tag TEXT NOT NULL,
    name TEXT NOT NULL REFERENCES pc_users(name) ON DELETE CASCADE,
    host TEXT NOT NULL,
    issued INTEGER NOT NULL,
    seen INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS pc_session_owner ON pc_sessions(name);
CREATE TABLE IF NOT EXISTS pc_failures (subject TEXT NOT NULL, at INTEGER NOT NULL);
"""


def setup(store):
    with store.tx() as db:
        db.executescript("BEGIN IMMEDIATE;\n" + DDL)
        columns = {row["name"] for row in db.execute("PRAGMA table_info(pc_users)")}
        missing = {"accounts_json", "modules_json"} - columns
        for column in sorted(missing):
            db.execute(f"ALTER TABLE pc_users ADD COLUMN {column} TEXT NOT NULL DEFAULT '[]'")
        if missing:
            for role in ROLES:
                initial = scope.defaults(role)
                for column in missing:
                    db.execute(
                        f"UPDATE pc_users SET {column}=? WHERE role=?",
                        (encode(initial[column.removesuffix("_json")]), role),
                    )
            db.execute("DELETE FROM pc_sessions")


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def hash_password(raw):
    return Argon2id(
        salt=secrets.token_bytes(16), length=32, iterations=3, lanes=1, memory_cost=32768
    ).derive_phc_encoded(raw)


# Do comparable work for unknown, invited and disabled accounts.
DUMMY = hash_password(secrets.token_bytes(32))


def verify(raw, encoded):
    try:
        Argon2id.verify_phc_encoded(raw, encoded or DUMMY)
        return bool(encoded)
    except (InvalidKey, ValueError):
        return False


def password(value):
    if not isinstance(value, str) or not 15 <= len(value) <= 128 or not value.strip():
        raise HTTPException(400, "密码需要 15 至 128 个字符")
    try:
        return value.encode("utf-8")
    except UnicodeError:
        raise HTTPException(400, "密码格式无效") from None


def username(name):
    if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_.-]{2,31}", name):
        raise HTTPException(400, "用户名须以英文字母开头，共 3 至 32 位，可包含数字和 . _ -")
    return name.lower()


def _ticket(db, name, now, ttl):
    code = secrets.token_urlsafe(24)
    db.execute(
        """UPDATE pc_users SET password=NULL, invitation=?, expires=?, revision=revision+1
           WHERE name=?""",
        (digest(code), now + ttl, name),
    )
    db.execute("DELETE FROM pc_sessions WHERE name=?", (name,))
    db.execute("DELETE FROM pc_failures WHERE subject=?", (digest(name),))
    return {"name": name, "code": code, "expires": now + ttl}


def issue_local(store, recovery=None):
    """Only available from the Docker CLI, never registered as a web endpoint."""
    now = int(time.time())
    with store.tx() as db:
        if recovery is not None:
            name = username(recovery)
            if not db.execute(
                "SELECT 1 FROM pc_users WHERE name=? AND enabled=1 AND role='admin'", (name,)
            ).fetchone():
                raise HTTPException(409, "仅可恢复启用的管理员")
            event = "管理员本机恢复，旧密码及会话已撤销"
        else:
            if db.execute("SELECT 1 FROM pc_users WHERE last_login>0").fetchone():
                raise HTTPException(409, "已完成初始化，无法再次创建首位管理员")
            name = "admin"
            initial = scope.defaults("admin")
            db.execute(
                """INSERT OR IGNORE INTO pc_users(name,role,enabled,created,accounts_json,modules_json)
                   VALUES(?,'admin',1,?,?,?)""",
                (name, now, encode(initial["accounts"]), encode(initial["modules"])),
            )
            event = "签发初始管理员激活码"
        work.log(db, event, ref=name, actor="本机 Docker")
        return _ticket(db, name, now, SETUP_TTL)


def _limit(db, name, now):
    db.execute("DELETE FROM pc_failures WHERE at<=?", (now - WINDOW,))
    total, personal = db.execute(
        "SELECT COUNT(*), SUM(subject=?) FROM pc_failures", (digest(name),)
    ).fetchone()
    if total >= 40 or (personal or 0) >= 5:
        raise HTTPException(429, "尝试次数过多，请在 5 分钟后重试")


def _fail(db, name, now):
    db.execute("INSERT INTO pc_failures VALUES(?,?)", (digest(name), now))
    work.log(db, "身份验证未通过", actor="登录验证")


def authenticate(store, host, data, *, activate=False, previous=""):
    if set(data) != ({"name", "password", "code"} if activate else {"name", "password"}):
        raise HTTPException(400, "请检查登录信息")
    name = username(data["name"])
    raw = password(data["password"])
    code = data.get("code", "")
    if not isinstance(code, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{0,64}", code):
        raise HTTPException(400, "请检查激活码")
    now = int(time.time())
    with store.tx() as db:
        _limit(db, name, now)
        row = db.execute("SELECT * FROM pc_users WHERE name=? AND enabled=1", (name,)).fetchone()
        if activate:
            ok = (
                row
                and row["expires"] > now
                and row["invitation"]
                and secrets.compare_digest(row["invitation"], digest(code))
            )
        else:
            ok = verify(raw, row["password"] if row else None)
        if ok:
            if activate:
                db.execute(
                    """UPDATE pc_users SET password=?,invitation=NULL,expires=0,revision=revision+1
                    WHERE name=?""",
                    (hash_password(raw), name),
                )
                db.execute("DELETE FROM pc_sessions WHERE name=?", (name,))
            db.execute("UPDATE pc_users SET last_login=? WHERE name=?", (now, name))
            db.execute("DELETE FROM pc_failures WHERE subject=?", (digest(name),))
            db.execute(
                "DELETE FROM pc_sessions WHERE digest=? OR seen<=? OR issued<=?",
                (digest(previous), now - IDLE, now - LIFETIME),
            )
            db.execute(
                """DELETE FROM pc_sessions WHERE name=? AND digest NOT IN
                (SELECT digest FROM pc_sessions WHERE name=? ORDER BY issued DESC,rowid DESC LIMIT 4)""",
                (name, name),
            )
            token = secrets.token_urlsafe(32)
            db.execute(
                "INSERT INTO pc_sessions VALUES(?,?,?,?,?,?)",
                (digest(token), secrets.token_urlsafe(16), name, host, now, now),
            )
            work.log(db, "完成激活并登录" if activate else "登录后台", actor=name)
            return token
        _fail(db, name, now)
    raise HTTPException(401, "激活码无效或已过期" if activate else "用户名或密码错误，或账号不可用")


def session(store, host, token):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{43}", token):
        return None
    now = int(time.time())
    with store.tx() as db:
        row = db.execute(
            """SELECT s.name,role,accounts_json,modules_json,tag,issued,seen FROM pc_sessions s JOIN pc_users u ON u.name=s.name
            WHERE s.digest=? AND s.host=? AND u.enabled=1 AND u.password IS NOT NULL
            AND s.issued>? AND s.seen>?""",
            (digest(token), host, now - LIFETIME, now - IDLE),
        ).fetchone()
    if row:
        return {
            "name": row["name"],
            "role": row["role"],
            "tag": row["tag"],
            **scope.principal(row),
            "expires": min(row["issued"] + LIFETIME, row["seen"] + IDLE),
        }
    return None


def initialized(store):
    with store.tx() as db:
        return bool(db.execute("SELECT 1 FROM pc_users WHERE last_login>0").fetchone())


def change_password(store, name, data):
    if set(data) != {"current", "password"}:
        raise HTTPException(400)
    raw = password(data["current"])
    new = password(data["password"])
    if new == raw:
        raise HTTPException(400, "新密码须与当前密码不同")
    with store.tx() as db:
        now = int(time.time())
        _limit(db, name, now)
        row = db.execute(
            "SELECT password FROM pc_users WHERE name=? AND enabled=1", (name,)
        ).fetchone()
        if row and verify(raw, row["password"]):
            db.execute(
                """UPDATE pc_users SET password=?,invitation=NULL,expires=0,revision=revision+1
                WHERE name=?""",
                (hash_password(new), name),
            )
            db.execute("DELETE FROM pc_sessions WHERE name=?", (name,))
            db.execute("DELETE FROM pc_failures WHERE subject=?", (digest(name),))
            work.log(db, "修改密码，所有会话已退出", actor=name)
            return
        _fail(db, name, now)
    raise HTTPException(400, "当前密码错误")


def members(store):
    now = int(time.time())
    with store.tx() as db:
        rows = db.execute(
            """SELECT u.name,role,accounts_json,modules_json,enabled,revision,created,last_login,expires,password IS NOT NULL AS enrolled,
            (SELECT COUNT(*) FROM pc_sessions s WHERE s.name=u.name AND s.seen>? AND s.issued>?) AS sessions
            FROM pc_users u ORDER BY created,name""",
            (now - IDLE, now - LIFETIME),
        )
        users = [
            {**{k: r[k] for k in r.keys() if not k.endswith("_json")}, **scope.stored(r)}
            for r in rows
        ]
        return {
            "users": users,
            "roles": {k: sorted(v) for k, v in ROLES.items()},
            "choices": {role: scope.defaults(role) for role in ROLES},
        }


def describe(assignment):
    return f"账号 {','.join(assignment['accounts']) or '无'} · 模块 {','.join(assignment['modules']) or '无'}"


def manage(store, actor, op, data):
    expected = {
        "create": {"name", "role", "accounts", "modules"},
        "scope": {"name", "revision", "role", "accounts", "modules"},
        "role": {"name", "revision", "role"},
        "enable": {"name", "revision"},
        "disable": {"name", "revision"},
        "reset": {"name", "revision"},
        "revoke": {"name", "revision"},
    }
    if op == "create" and set(data) == {"name", "role"}:
        data = {**data, "accounts": [], "modules": []}
    if set(data) != expected.get(op):
        raise HTTPException(400, "参数无效")
    name = username(data["name"])
    if name == actor:
        raise HTTPException(409, "不能修改自己的管理员权限，请使用个人设置修改密码")
    role = data.get("role", "viewer")
    if not isinstance(role, str) or role not in ROLES:
        raise HTTPException(400, "请选择有效角色")
    now = int(time.time())
    with store.tx() as db:
        manager = db.execute(
            "SELECT * FROM pc_users WHERE name=? AND role='admin' AND enabled=1 AND password IS NOT NULL",
            (actor,),
        ).fetchone()
        if not manager or "members" not in scope.principal(manager)["permissions"]:
            raise HTTPException(403)
        if op in {"create", "scope"}:
            assignment = scope.grants(role, data["accounts"], data["modules"])
        row = db.execute("SELECT * FROM pc_users WHERE name=?", (name,)).fetchone()
        if op == "create":
            if row:
                raise HTTPException(409, "用户名已存在")
            db.execute(
                """INSERT INTO pc_users(name,role,enabled,created,accounts_json,modules_json)
                VALUES(?,?,1,?,?,?)""",
                (name, role, now, encode(assignment["accounts"]), encode(assignment["modules"])),
            )
            work.log(db, "添加成员 · " + role + " · " + describe(assignment), ref=name, actor=actor)
            return _ticket(db, name, now, INVITE_TTL)
        if not row or type(data["revision"]) is not int or data["revision"] != row["revision"]:
            raise HTTPException(409, "成员信息已变更，请刷新重试")
        if op == "reset":
            if not row["enabled"]:
                raise HTTPException(409, "请先启用账号")
            work.log(db, "重新签发激活码，旧密码及会话已撤销", ref=name, actor=actor)
            return _ticket(db, name, now, INVITE_TTL)
        if op in {"scope", "role"}:
            old = scope.stored(row)
            if op == "role":
                # A legacy role-only request can never silently add a module.
                allowed = scope.defaults(role)["modules"]
                assignment = scope.grants(
                    role, old["accounts"], [m for m in old["modules"] if m in allowed]
                )
            if role == row["role"] and assignment == old:
                raise HTTPException(409, "角色和授权范围未发生变化")
            event = f"变更角色与权限 · {row['role']} → {role} · " + describe(assignment)
            db.execute(
                """UPDATE pc_users SET role=?,accounts_json=?,modules_json=?,invitation=NULL,expires=0
                WHERE name=?""",
                (role, encode(assignment["accounts"]), encode(assignment["modules"]), name),
            )
        elif op in {"enable", "disable"}:
            enabled = op == "enable"
            if bool(row["enabled"]) == enabled:
                raise HTTPException(409, "账号状态未发生变化")
            event = "启用账号" if enabled else "停用账号"
            db.execute(
                "UPDATE pc_users SET enabled=?,invitation=NULL,expires=0 WHERE name=?",
                (int(enabled), name),
            )
        else:
            event = "撤销所有会话"
        db.execute("UPDATE pc_users SET revision=revision+1 WHERE name=?", (name,))
        db.execute("DELETE FROM pc_sessions WHERE name=?", (name,))
        work.log(db, event, ref=name, actor=actor)
        return {"ok": True}
