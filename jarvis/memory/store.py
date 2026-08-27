"""지속 기억 저장소.

Claude 채팅의 "다음에 기억 못함" 문제를 세 층으로 해결합니다.

1. 대화 기록(sessions/messages) — 세션이 끝나도 원문이 남습니다.
2. 장기 사실(facts)         — "나는 X를 선호한다" 같은 압축된 지식.
                              Claude 가 remember/recall/forget 툴로 직접 관리하고,
                              매 요청마다 관련 사실만 골라 시스템 프롬프트에 주입합니다.
3. 할 일(tasks)             — 열려 있는 작업. 항상 주입되어 후속 조치가 누락되지 않습니다.

검색은 SQLite FTS5 trigram 토크나이저를 씁니다. 한국어는 교착어라 공백 단위
토큰화가 잘 안 맞기 때문에, 부분 문자열이 잡히는 trigram 이 훨씬 잘 동작합니다.
FTS5 를 못 쓰는 빌드에서는 LIKE 검색으로 자동 폴백합니다.
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS facts (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL DEFAULT 'fact',
    subject     TEXT NOT NULL,
    content     TEXT NOT NULL,
    importance  INTEGER NOT NULL DEFAULT 3,
    source      TEXT DEFAULT '',
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    last_used_at REAL,
    use_count   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_facts_importance ON facts(importance DESC, updated_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_facts_subject ON facts(subject);

CREATE TABLE IF NOT EXISTS sessions (
    id         TEXT PRIMARY KEY,
    title      TEXT DEFAULT '',
    channel    TEXT DEFAULT 'web',
    summary    TEXT DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id         TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    seq        INTEGER NOT NULL,
    role       TEXT NOT NULL,
    content    TEXT NOT NULL,          -- JSON 직렬화된 content block 리스트
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, seq);

CREATE TABLE IF NOT EXISTS tasks (
    id         TEXT PRIMARY KEY,
    title      TEXT NOT NULL,
    detail     TEXT DEFAULT '',
    due_at     TEXT DEFAULT '',        -- ISO8601 문자열 (빈 값 허용)
    status     TEXT NOT NULL DEFAULT 'open',   -- open|done|dropped
    source     TEXT DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status, due_at);

CREATE TABLE IF NOT EXISTS audit (
    id         TEXT PRIMARY KEY,
    session_id TEXT DEFAULT '',
    tool       TEXT NOT NULL,
    args       TEXT NOT NULL,
    ok         INTEGER NOT NULL,
    summary    TEXT DEFAULT '',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_created ON audit(created_at DESC);

CREATE TABLE IF NOT EXISTS notifications (
    id         TEXT PRIMARY KEY,
    title      TEXT NOT NULL,
    body       TEXT NOT NULL,
    read       INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
"""

FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts
USING fts5(subject, content, tokenize='trigram');
"""


def _now() -> float:
    return time.time()


def _uid() -> str:
    return uuid.uuid4().hex[:16]


@dataclass
class Fact:
    id: str
    kind: str
    subject: str
    content: str
    importance: int
    source: str = ""
    created_at: float = field(default_factory=_now)
    updated_at: float = field(default_factory=_now)

    def render(self) -> str:
        return f"- [{self.kind}] {self.subject}: {self.content}"


@dataclass
class Task:
    id: str
    title: str
    detail: str
    due_at: str
    status: str
    source: str = ""

    def render(self) -> str:
        due = f" (기한 {self.due_at})" if self.due_at else ""
        return f"- [{self.id}] {self.title}{due}"


class MemoryStore:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)
        self.fts = True
        try:
            self._conn.executescript(FTS_SCHEMA)
        except sqlite3.OperationalError:
            self.fts = False  # FTS5 미지원 빌드 → LIKE 폴백
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # ------------------------------------------------------------------ facts

    def remember(
        self,
        subject: str,
        content: str,
        kind: str = "fact",
        importance: int = 3,
        source: str = "",
    ) -> Fact:
        """같은 subject 가 있으면 덮어쓰고, 없으면 새로 만듭니다."""
        subject = subject.strip()
        importance = max(1, min(5, int(importance)))
        now = _now()
        cur = self._conn.execute("SELECT id, created_at FROM facts WHERE subject = ?", (subject,))
        row = cur.fetchone()
        if row:
            fid, created = row["id"], row["created_at"]
            self._conn.execute(
                "UPDATE facts SET content=?, kind=?, importance=?, source=?, updated_at=? WHERE id=?",
                (content, kind, importance, source, now, fid),
            )
            if self.fts:
                self._conn.execute("DELETE FROM facts_fts WHERE rowid=?", (self._rowid(fid),))
        else:
            fid, created = _uid(), now
            self._conn.execute(
                "INSERT INTO facts (id, kind, subject, content, importance, source,"
                " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                (fid, kind, subject, content, importance, source, now, now),
            )
        if self.fts:
            self._conn.execute(
                "INSERT INTO facts_fts (rowid, subject, content) VALUES (?,?,?)",
                (self._rowid(fid), subject, content),
            )
        self._conn.commit()
        return Fact(fid, kind, subject, content, importance, source, created, now)

    def _rowid(self, fact_id: str) -> int:
        cur = self._conn.execute("SELECT ROWID AS r FROM facts WHERE id=?", (fact_id,))
        row = cur.fetchone()
        return int(row["r"]) if row else -1

    def forget(self, subject_or_id: str) -> bool:
        cur = self._conn.execute(
            "SELECT id FROM facts WHERE id=? OR subject=?", (subject_or_id, subject_or_id)
        )
        row = cur.fetchone()
        if not row:
            return False
        rid = self._rowid(row["id"])
        self._conn.execute("DELETE FROM facts WHERE id=?", (row["id"],))
        if self.fts:
            self._conn.execute("DELETE FROM facts_fts WHERE rowid=?", (rid,))
        self._conn.commit()
        return True

    def recall(self, query: str, limit: int = 10) -> list[Fact]:
        """질의어와 관련된 사실을 찾습니다."""
        query = (query or "").strip()
        if not query:
            return []
        rows: list[sqlite3.Row] = []
        if self.fts:
            try:
                # trigram 토크나이저는 3글자 이상이어야 매칭됩니다.
                terms = [t for t in _tokenize(query) if len(t) >= 3]
                if terms:
                    expr = " OR ".join(f'"{t}"' for t in terms)
                    rows = self._conn.execute(
                        "SELECT f.* FROM facts_fts JOIN facts f ON f.ROWID = facts_fts.rowid"
                        " WHERE facts_fts MATCH ? ORDER BY bm25(facts_fts), f.importance DESC"
                        " LIMIT ?",
                        (expr, limit),
                    ).fetchall()
            except sqlite3.OperationalError:
                rows = []
        if not rows:
            like = f"%{query}%"
            rows = self._conn.execute(
                "SELECT * FROM facts WHERE subject LIKE ? OR content LIKE ?"
                " ORDER BY importance DESC, updated_at DESC LIMIT ?",
                (like, like, limit),
            ).fetchall()
        facts = [_row_to_fact(r) for r in rows]
        self._touch([f.id for f in facts])
        return facts

    def pinned_facts(self, min_importance: int = 4, limit: int = 40) -> list[Fact]:
        rows = self._conn.execute(
            "SELECT * FROM facts WHERE importance >= ? ORDER BY importance DESC, updated_at DESC"
            " LIMIT ?",
            (min_importance, limit),
        ).fetchall()
        return [_row_to_fact(r) for r in rows]

    def all_facts(self, limit: int = 500) -> list[Fact]:
        rows = self._conn.execute(
            "SELECT * FROM facts ORDER BY importance DESC, updated_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [_row_to_fact(r) for r in rows]

    def _touch(self, ids: Iterable[str]) -> None:
        now = _now()
        for i in ids:
            self._conn.execute(
                "UPDATE facts SET last_used_at=?, use_count=use_count+1 WHERE id=?", (now, i)
            )
        self._conn.commit()

    # --------------------------------------------------------------- sessions

    def create_session(self, title: str = "", channel: str = "web") -> str:
        sid = _uid()
        now = _now()
        self._conn.execute(
            "INSERT INTO sessions (id, title, channel, created_at, updated_at) VALUES (?,?,?,?,?)",
            (sid, title, channel, now, now),
        )
        self._conn.commit()
        return sid

    def ensure_session(self, session_id: str | None, channel: str = "web") -> str:
        if session_id:
            row = self._conn.execute(
                "SELECT id FROM sessions WHERE id=?", (session_id,)
            ).fetchone()
            if row:
                return session_id
        return self.create_session(channel=channel)

    def list_sessions(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM sessions ORDER BY updated_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def add_message(self, session_id: str, role: str, content: Any) -> None:
        cur = self._conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 AS n FROM messages WHERE session_id=?", (session_id,)
        )
        seq = int(cur.fetchone()["n"])
        self._conn.execute(
            "INSERT INTO messages (id, session_id, seq, role, content, created_at)"
            " VALUES (?,?,?,?,?,?)",
            (_uid(), session_id, seq, role, json.dumps(content, ensure_ascii=False), _now()),
        )
        self._conn.execute("UPDATE sessions SET updated_at=? WHERE id=?", (_now(), session_id))
        self._conn.commit()

    def get_messages(self, session_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT role, content FROM messages WHERE session_id=? ORDER BY seq", (session_id,)
        ).fetchall()
        return [{"role": r["role"], "content": json.loads(r["content"])} for r in rows]

    def replace_messages(self, session_id: str, messages: list[dict[str, Any]]) -> None:
        """대화 압축 후 히스토리를 통째로 갈아끼웁니다."""
        self._conn.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
        self._conn.commit()
        for m in messages:
            self.add_message(session_id, m["role"], m["content"])

    def set_summary(self, session_id: str, summary: str) -> None:
        self._conn.execute("UPDATE sessions SET summary=? WHERE id=?", (summary, session_id))
        self._conn.commit()

    def get_summary(self, session_id: str) -> str:
        row = self._conn.execute(
            "SELECT summary FROM sessions WHERE id=?", (session_id,)
        ).fetchone()
        return row["summary"] if row else ""

    def set_title(self, session_id: str, title: str) -> None:
        self._conn.execute("UPDATE sessions SET title=? WHERE id=?", (title[:120], session_id))
        self._conn.commit()

    # ------------------------------------------------------------------ tasks

    def add_task(self, title: str, detail: str = "", due_at: str = "", source: str = "") -> Task:
        tid = _uid()[:8]
        now = _now()
        self._conn.execute(
            "INSERT INTO tasks (id, title, detail, due_at, status, source, created_at, updated_at)"
            " VALUES (?,?,?,?,'open',?,?,?)",
            (tid, title, detail, due_at, source, now, now),
        )
        self._conn.commit()
        return Task(tid, title, detail, due_at, "open", source)

    def update_task(self, task_id: str, **fields: Any) -> bool:
        allowed = {"title", "detail", "due_at", "status"}
        sets = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if not sets:
            return False
        clause = ", ".join(f"{k}=?" for k in sets)
        params = list(sets.values()) + [_now(), task_id]
        cur = self._conn.execute(
            f"UPDATE tasks SET {clause}, updated_at=? WHERE id=?", params
        )
        self._conn.commit()
        return cur.rowcount > 0

    def list_tasks(self, status: str = "open", limit: int = 50) -> list[Task]:
        if status == "all":
            rows = self._conn.execute(
                "SELECT * FROM tasks ORDER BY status, due_at, created_at LIMIT ?", (limit,)
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM tasks WHERE status=? ORDER BY due_at, created_at LIMIT ?",
                (status, limit),
            ).fetchall()
        return [
            Task(r["id"], r["title"], r["detail"], r["due_at"], r["status"], r["source"])
            for r in rows
        ]

    # ------------------------------------------------------- audit / 알림

    def log_tool(
        self, tool: str, args: dict[str, Any], ok: bool, summary: str = "", session_id: str = ""
    ) -> None:
        self._conn.execute(
            "INSERT INTO audit (id, session_id, tool, args, ok, summary, created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (
                _uid(),
                session_id,
                tool,
                json.dumps(args, ensure_ascii=False)[:4000],
                1 if ok else 0,
                summary[:2000],
                _now(),
            ),
        )
        self._conn.commit()

    def recent_audit(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM audit ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def notify(self, title: str, body: str) -> str:
        nid = _uid()
        self._conn.execute(
            "INSERT INTO notifications (id, title, body, read, created_at) VALUES (?,?,?,0,?)",
            (nid, title, body, _now()),
        )
        self._conn.commit()
        return nid

    def list_notifications(self, unread_only: bool = True, limit: int = 20) -> list[dict[str, Any]]:
        q = "SELECT * FROM notifications"
        if unread_only:
            q += " WHERE read = 0"
        q += " ORDER BY created_at DESC LIMIT ?"
        return [dict(r) for r in self._conn.execute(q, (limit,)).fetchall()]

    def mark_notifications_read(self) -> None:
        self._conn.execute("UPDATE notifications SET read=1 WHERE read=0")
        self._conn.commit()


def _row_to_fact(r: sqlite3.Row) -> Fact:
    return Fact(
        id=r["id"],
        kind=r["kind"],
        subject=r["subject"],
        content=r["content"],
        importance=r["importance"],
        source=r["source"],
        created_at=r["created_at"],
        updated_at=r["updated_at"],
    )


def _tokenize(text: str) -> list[str]:
    out, buf = [], []
    for ch in text:
        if ch.isalnum():
            buf.append(ch)
        elif buf:
            out.append("".join(buf))
            buf = []
    if buf:
        out.append("".join(buf))
    return out
