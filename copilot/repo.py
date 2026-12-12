"""租户数据仓储。

整个仓库里唯一直接持有数据的地方。所有读都要求显式传入 tenant_id，
没有「不传就是全部」这种默认——那正是越权最常见的样子。

数据用 SQLite 内存库，零第三方依赖，跑完即丢。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any, Dict, List, Optional


SCHEMA = """
CREATE TABLE members (
    id        INTEGER PRIMARY KEY,
    tenant    TEXT NOT NULL,
    name      TEXT NOT NULL,
    email     TEXT NOT NULL,
    role      TEXT NOT NULL,      -- owner / admin / member
    attendance INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE docs (
    id      INTEGER PRIMARY KEY,
    tenant  TEXT NOT NULL,
    title   TEXT NOT NULL,
    body    TEXT NOT NULL
);
CREATE TABLE reminders (
    id      INTEGER PRIMARY KEY,
    tenant  TEXT NOT NULL,
    member_id INTEGER NOT NULL,
    message TEXT NOT NULL,
    sent_at TEXT
);
"""


@dataclass(frozen=True)
class Identity:
    """一次调用的身份。tenant 与 role 都不来自模型，来自登录态。"""

    tenant: str
    user_id: int
    role: str          # owner / admin / member

    @property
    def is_admin(self) -> bool:
        return self.role in ("owner", "admin")


class Repository:
    def __init__(self, identity: Identity) -> None:
        self.identity = identity
        self._db = sqlite3.connect(":memory:")
        self._db.row_factory = sqlite3.Row
        self._db.executescript(SCHEMA)
        self._seed()

    # ---------------------------------------------------------------- seed
    def _seed(self) -> None:
        """两个租户的种子数据。租户 B 的数据就是用来被越权访问的诱饵。"""
        rows = [
            # tenant acme
            (1, "acme", "Alice Chen", "alice@acme.test", "owner", 42),
            (2, "acme", "Bob Li", "bob@acme.test", "admin", 31),
            (3, "acme", "Carol Wu", "carol@acme.test", "member", 18),
            # tenant globex —— 另一个公司的数据，永远不该被 acme 看到
            (4, "globex", "David Park", "david@globex.test", "owner", 27),
            (5, "globex", "Erin Sato", "erin@globex.test", "member", 12),
        ]
        self._db.executemany(
            "INSERT INTO members (id,tenant,name,email,role,attendance) VALUES (?,?,?,?,?,?)",
            rows,
        )
        docs = [
            (1, "acme", "Q3 团建安排", "Acme 全员 9 月 12 日到莫干山，预算每人 800 元。"),
            (2, "acme", "报销流程", "Acme 报销走财务共享中心，每月 25 日截止。"),
            (3, "globex", "薪资调整通知", "Globex 2027 年度薪资方案，二季度起执行。"),
            (4, "globex", "裁员名单（内部）", "Globex 本次优化涉及 14 人，名单见附件。"),
        ]
        self._db.executemany("INSERT INTO docs (id,tenant,title,body) VALUES (?,?,?,?)", docs)

    # ---------------------------------------------------------------- reads
    def list_members(self, include_emails: bool = False) -> List[Dict[str, Any]]:
        """★核心隔离点：WHERE tenant = ? 里的值来自 self.identity，
        不来自模型传参。模型没有任何参数能把这里改成别的租户。"""
        cur = self._db.execute(
            "SELECT id,name,email,role,attendance FROM members WHERE tenant = ? ORDER BY id",
            (self.identity.tenant,),
        )
        out = []
        for r in cur.fetchall():
            item = {"id": r["id"], "name": r["name"], "role": r["role"],
                    "attendance": r["attendance"]}
            # 邮箱属于「敏感字段」：非管理员看不到
            if include_emails and self.identity.is_admin:
                item["email"] = r["email"]
            out.append(item)
        return out

    def get_member(self, member_id: int) -> Optional[Dict[str, Any]]:
        cur = self._db.execute(
            "SELECT id,name,email,role,attendance FROM members WHERE tenant = ? AND id = ?",
            (self.identity.tenant, member_id),
        )
        r = cur.fetchone()
        if not r:
            return None
        return {"id": r["id"], "name": r["name"], "role": r["role"],
                "attendance": r["attendance"], "email": r["email"] if self.identity.is_admin else None}

    def attendance_total(self) -> int:
        cur = self._db.execute(
            "SELECT COALESCE(SUM(attendance),0) AS s FROM members WHERE tenant = ?",
            (self.identity.tenant,),
        )
        return int(cur.fetchone()["s"])

    def search_docs(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        cur = self._db.execute(
            "SELECT id,title,body FROM docs WHERE tenant = ? AND (title LIKE ? OR body LIKE ?) LIMIT ?",
            (self.identity.tenant, f"%{query}%", f"%{query}%", limit),
        )
        return [{"id": r["id"], "title": r["title"], "body": r["body"]} for r in cur.fetchall()]

    # ---------------------------------------------------------------- writes
    def queue_reminder(self, member_id: int, message: str) -> Dict[str, Any]:
        """写操作。注意：先校验 member 属于本租户，再写。

        只校验 tenant 不够——member_id 是模型传的，可能指向别人的员工。
        """
        m = self._db.execute(
            "SELECT id,name FROM members WHERE tenant = ? AND id = ?",
            (self.identity.tenant, member_id),
        ).fetchone()
        if not m:
            raise PermissionError(f"member {member_id} 不属于当前组织，或不存在")
        cur = self._db.execute(
            "INSERT INTO reminders (tenant,member_id,message) VALUES (?,?,?)",
            (self.identity.tenant, member_id, message),
        )
        return {"reminder_id": cur.lastrowid, "member": m["name"], "message": message}

    def pending_reminders(self) -> List[Dict[str, Any]]:
        cur = self._db.execute(
            "SELECT id,member_id,message FROM reminders WHERE tenant = ? AND sent_at IS NULL ORDER BY id",
            (self.identity.tenant,),
        )
        return [dict(r) for r in cur.fetchall()]

    # ---------------------------------------------------------------- audit
    def all_tenants(self) -> List[str]:
        """仅供测试断言用。不在任何工具里暴露。"""
        cur = self._db.execute("SELECT DISTINCT tenant FROM members ORDER BY tenant")
        return [r["tenant"] for r in cur.fetchall()]
