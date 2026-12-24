"""One local SQLite connection on the ELS event loop. Transactions never span awaits."""

import json
import re
import sqlite3
from datetime import datetime, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from .settings import CAT, CFG, DEVICES, ELS, PROFILE, encode, grants, principal


def now():
    return datetime.now(timezone.utc).isoformat()


def query_ranges(recipes):
    """Only project known display names and validated times, never the SQL or raw recipe."""
    ranges = []
    zone = ZoneInfo(ELS["timezone"])
    for recipe in recipes:
        if recipe.get("catalog_version") != PROFILE:
            continue
        try:
            tables = list(
                dict.fromkeys(
                    CAT[name]["title"] for name in re.findall(r"\{\{(\w+)\}\}", recipe["sql"])
                )
            )
            targets = [
                "".join(
                    DEVICES[k][t[k]]
                    for k in ("workshop", "productionLine", "equipment", "point")
                    if t.get(k)
                )
                for t in recipe["scope"]["targets"]
            ]
            start, end = (
                datetime.fromisoformat(recipe["time_range"][k]).astimezone(zone)
                for k in ("start", "end")
            )
            if tables and targets and all(targets) and start < end:
                ranges.append(
                    dict(
                        tables=tables,
                        targets=targets,
                        start=start.isoformat(),
                        end=end.isoformat(),
                    )
                )
        except (KeyError, ValueError, TypeError):
            continue
    return ranges


def public(row):
    result = {
        key: row[key]
        for key in (
            "request_id",
            "question",
            "answer",
            "created_at",
            "status",
            "query_status",
            "elapsed_ms",
        )
    }
    for key in ("error", "context_usage"):
        if row[key]:
            result[key] = json.loads(row[key])
    # Earlier sessions stored only an array of stage names.
    saved = json.loads(row["steps"] or "[]")
    if isinstance(saved, list):
        result["steps"] = saved
    else:
        result.update(steps=saved["steps"], step_details=saved["step_details"])
    result["ranges"] = query_ranges(json.loads(row["recipes"]))
    return result


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA foreign_keys=ON;
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS agent_session (
                session_id TEXT PRIMARY KEY, owner TEXT NOT NULL,
                title TEXT NOT NULL, updated_at TEXT NOT NULL,
                summary TEXT NOT NULL DEFAULT '', through_seq INTEGER NOT NULL DEFAULT 0,
                recent TEXT NOT NULL DEFAULT '[]', used_bytes INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS by_owner ON agent_session(owner,updated_at);
            CREATE TABLE IF NOT EXISTS agent_turn (
                seq INTEGER PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
                session_id TEXT NOT NULL REFERENCES agent_session ON DELETE CASCADE,
                question TEXT NOT NULL, created_at TEXT NOT NULL, asked_at TEXT NOT NULL,
                answer TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'running',
                query_status TEXT NOT NULL DEFAULT 'not_queried', elapsed_ms INTEGER DEFAULT 0,
                steps TEXT DEFAULT '[]', error TEXT, recipes TEXT NOT NULL DEFAULT '[]',
                context_usage TEXT
            );
            CREATE INDEX IF NOT EXISTS by_session ON agent_turn(session_id,seq);
            CREATE UNIQUE INDEX IF NOT EXISTS one_running ON agent_turn(session_id) WHERE status='running';
        """)
        with self.db:
            self.db.execute(
                "UPDATE agent_turn SET status='error',error=? WHERE status='running'",
                (encode(dict(error_code="INTERRUPTED", message="执行中断，请重试。")),),
            )

    def create(self, account):
        session = dict(session_id=uuid4().hex, title="新对话", updated_at=now())
        with self.db:
            self.db.execute(
                "INSERT INTO agent_session(session_id,title,updated_at,owner) VALUES (?,?,?,?)",
                (*session.values(), principal(account)),
            )
        return session

    def sessions(self, account):
        return [
            dict(r)
            for r in self.db.execute(
                "SELECT session_id,title,updated_at FROM agent_session WHERE owner=? ORDER BY updated_at DESC",
                (principal(account),),
            )
        ]

    def owned(self, account, sid):
        row = self.db.execute(
            "SELECT * FROM agent_session WHERE session_id=? AND owner=?",
            (sid, principal(account)),
        ).fetchone()
        if not row:
            raise HTTPException(404, "会话不存在")
        return row

    def rename(self, account, sid, title):
        self.owned(account, sid)
        with self.db:
            self.db.execute("UPDATE agent_session SET title=? WHERE session_id=?", (title, sid))

    def delete(self, account, sid):
        self.owned(account, sid)
        with self.db:
            if self.running(sid):
                raise HTTPException(409, "请先停止当前回答")
            self.db.execute("DELETE FROM agent_session WHERE session_id=?", (sid,))

    def running(self, sid):
        return self.db.execute(
            "SELECT request_id FROM agent_turn WHERE session_id=? AND status='running'", (sid,)
        ).fetchone()

    def turns(self, account, sid):
        self.owned(account, sid)
        return [
            public(r)
            for r in self.db.execute(
                "SELECT * FROM agent_turn WHERE session_id=? ORDER BY seq", (sid,)
            )
        ]

    def begin(self, account, sid, rid, question):
        session = self.owned(account, sid)
        prev = self.db.execute("SELECT * FROM agent_turn WHERE request_id=?", (rid,)).fetchone()
        if prev:
            if (
                prev["session_id"] != sid
                or prev["question"] != question
                or prev["status"] == "running"
            ):
                raise HTTPException(409, "请求重复或正在执行")
            return None, public(prev)
        if self.running(sid):
            raise HTTPException(409, "当前会话正在执行")
        if (
            session["used_bytes"] + len(question.encode())
            >= CFG["context"]["session_max_bytes"]
        ):
            raise HTTPException(413, "会话已满，请新建对话")
        history = [
            dict(
                turn_id=r["request_id"],
                asked_at=r["asked_at"],
                user=r["question"],
                assistant=r["answer"],
                recipes=json.loads(r["recipes"]),
            )
            for r in self.db.execute(
                """SELECT * FROM agent_turn WHERE session_id=? AND seq>?
                AND status IN ('answered','unverified') ORDER BY seq""",
                (sid, session["through_seq"]),
            )
        ]
        body = dict(
            request_id=rid,
            question=question,
            as_of=ELS["as_of"],
            timezone=ELS["timezone"],
            access=dict(grants=grants(account)),
            history=history,
            summary=session["summary"],
            recent_first_call_ms=json.loads(session["recent"]),
        )
        created = now()
        with self.db:
            self.db.execute(
                """UPDATE agent_session SET updated_at=?, title=CASE
                WHEN title='新对话' AND NOT EXISTS(SELECT 1 FROM agent_turn WHERE session_id=?)
                THEN ? ELSE title END WHERE session_id=?""",
                (created, sid, " ".join(question.split())[:38], sid),
            )
            self.db.execute(
                """INSERT INTO agent_turn(request_id,session_id,question,created_at,asked_at)
                VALUES (?,?,?,?,?)""",
                (rid, sid, question, created, body["as_of"]),
            )
        return body, None

    def finish(self, body, sid, data, internal):
        rid = body["request_id"]
        update = internal.get("summary_update")
        through = None
        if update:
            through = self.db.execute(
                """SELECT seq FROM agent_turn WHERE session_id=? AND request_id=?
                    AND status IN ('answered','unverified')""",
                (sid, update["through_turn_id"]),
            ).fetchone()
        recent = []
        ms = internal.get("first_call_ms")
        delay = CFG["context"]["latency"]
        if delay["enabled"] and not update and type(ms) is int and ms >= 0:
            recent = (body["recent_first_call_ms"] + [ms])[-delay["consecutive"] :]
        size = len(encode([body["question"], data.get("answer", "")]).encode())
        with self.db:
            modified = self.db.execute(
                """UPDATE agent_turn SET status=?,query_status=?,answer=?,
                error=?,steps=?,context_usage=?,elapsed_ms=?,recipes=?
                WHERE request_id=? AND session_id=? AND status='running'""",
                (
                    data["status"],
                    data["query_status"],
                    data.get("answer", ""),
                    encode(data["error"]) if data.get("error") else None,
                    encode(
                        dict(steps=data["steps"], step_details=data.get("step_details", []))
                    ),
                    encode(data["context_usage"]) if data.get("context_usage") else None,
                    data["elapsed_ms"],
                    encode(internal.get("recipes", [])),
                    rid,
                    sid,
                ),
            )
            if not modified.rowcount:
                return
            if through:
                self.db.execute(
                    "UPDATE agent_session SET summary=?, through_seq=? WHERE session_id=?",
                    (update["text"], through[0], sid),
                )
            self.db.execute(
                """UPDATE agent_session SET recent=?,used_bytes=used_bytes+?,updated_at=?
                               WHERE session_id=?""",
                (encode(recent), size, now(), sid),
            )
