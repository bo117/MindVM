"""SQLite 持久化：页面存储、步骤 DAG、分支、事件日志与锦标赛记录。

并发模型：
- 进程内所有线程共享一个连接 + 可重入锁（避免每请求建连 / PRAGMA 锁竞争）
- 跨进程通过 WAL + busy_timeout + 内容哈希去重冲突重试协作
"""

from __future__ import annotations

import functools
import hashlib
import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .tokens import count_tokens

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS branches (
    id TEXT PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    parent_id TEXT,
    fork_step_id INTEGER,
    head_step_id INTEGER,
    status TEXT NOT NULL DEFAULT 'active',
    score REAL,
    created_at REAL NOT NULL,
    meta TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    branch_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    parent_id INTEGER,
    type TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at REAL NOT NULL,
    meta TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_steps_branch ON steps(branch_id, seq);
CREATE TABLE IF NOT EXISTS pages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    tokens INTEGER NOT NULL,
    importance REAL NOT NULL DEFAULT 0.5,
    pinned INTEGER NOT NULL DEFAULT 0,
    hash TEXT UNIQUE NOT NULL,
    alive INTEGER NOT NULL DEFAULT 1,
    merged_into INTEGER,
    created_at REAL NOT NULL,
    origin_branch TEXT,
    origin_step INTEGER,
    access_count INTEGER NOT NULL DEFAULT 0,
    last_access REAL,
    meta TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_pages_kind ON pages(kind, alive);
CREATE TABLE IF NOT EXISTS links (
    src INTEGER NOT NULL,
    dst INTEGER NOT NULL,
    rel TEXT NOT NULL,
    PRIMARY KEY (src, dst, rel)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    branch_id TEXT,
    step_id INTEGER,
    type TEXT NOT NULL,
    data TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS tournaments (
    id TEXT PRIMARY KEY,
    task TEXT NOT NULL,
    base_branch TEXT,
    base_step_id INTEGER,
    created_at REAL NOT NULL,
    winner_branch TEXT,
    candidates TEXT NOT NULL DEFAULT '[]'
);
"""


def synchronized(method):
    """在可重入锁内执行 Store 方法（支持嵌套调用）。"""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper


class Store:
    """线程安全的 SQLite 存储（进程内共享连接 + 可重入锁；跨进程 WAL）。"""

    def __init__(self, db_path):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._tx_depth = 0
        self._conn_obj = sqlite3.connect(
            self.db_path, timeout=15.0, isolation_level=None, check_same_thread=False
        )
        self._conn_obj.row_factory = sqlite3.Row
        self._init_schema()
        self.ensure_branch("main")

    @contextmanager
    def transaction(self):
        """把一组读写合并为一次提交（可嵌套，仅最外层真正 BEGIN/COMMIT）。"""
        with self._lock:
            outer = self._tx_depth == 0
            if outer:
                self._conn_obj.execute("BEGIN IMMEDIATE")
            self._tx_depth += 1
            try:
                yield
            except BaseException:
                self._tx_depth -= 1
                if outer:
                    try:
                        self._conn_obj.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                raise
            else:
                self._tx_depth -= 1
                if outer:
                    self._conn_obj.execute("COMMIT")

    @synchronized
    def _init_schema(self) -> None:
        deadline = time.time() + 15.0
        while True:
            try:
                self._conn_obj.execute("PRAGMA busy_timeout=15000")
                self._conn_obj.execute("PRAGMA journal_mode=WAL")
                self._conn_obj.execute("PRAGMA synchronous=NORMAL")
                self._conn_obj.executescript(SCHEMA)
                return
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc) and "busy" not in str(exc):
                    raise
                if time.time() > deadline:
                    raise
                time.sleep(0.05)

    def _conn(self) -> sqlite3.Connection:
        return self._conn_obj

    @synchronized
    def close(self) -> None:
        try:
            self._conn_obj.close()
        except sqlite3.Error:
            pass

    @staticmethod
    def _decode(row, json_cols=("meta",)):
        if row is None:
            return None
        d = dict(row)
        for col in json_cols:
            if col in d and isinstance(d[col], str):
                try:
                    d[col] = json.loads(d[col] or "{}")
                except json.JSONDecodeError:
                    d[col] = {}
        return d

    # ------------------------------------------------------------------ meta
    @synchronized
    def meta_get(self, key: str, default=None):
        row = self._conn().execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row["value"])
        except json.JSONDecodeError:
            return row["value"]

    @synchronized
    def meta_set(self, key: str, value) -> None:
        self._conn().execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )

    # ---------------------------------------------------------------- events
    @synchronized
    def log_event(self, type: str, branch_id=None, step_id=None, **data) -> None:
        self._conn().execute(
            "INSERT INTO events(ts, branch_id, step_id, type, data) VALUES(?,?,?,?,?)",
            (time.time(), branch_id, step_id, type, json.dumps(data, ensure_ascii=False, default=str)),
        )

    @synchronized
    def recent_events(self, limit: int = 40) -> list[dict]:
        rows = self._conn().execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
        out = []
        for row in rows:
            d = dict(row)
            try:
                d["data"] = json.loads(d["data"] or "{}")
            except json.JSONDecodeError:
                d["data"] = {}
            out.append(d)
        return out

    @synchronized
    def count_events(self, type: str) -> int:
        row = self._conn().execute("SELECT COUNT(*) AS n FROM events WHERE type=?", (type,)).fetchone()
        return int(row["n"])

    # ----------------------------------------------------------------- pages
    @synchronized
    def add_page(
        self,
        kind: str,
        title: str,
        content: str,
        importance: float = 0.5,
        pinned: bool = False,
        origin_branch=None,
        origin_step=None,
        meta=None,
    ) -> dict:
        """写入页面；内容哈希相同的页面会被去重复用（并发冲突时重试复用）。"""
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        conn = self._conn()
        row = conn.execute("SELECT * FROM pages WHERE hash=?", (digest,)).fetchone()
        now = time.time()
        if row is not None:
            pid = row["id"]
            revived = bool(row["alive"] == 0)
            if revived:
                conn.execute(
                    "UPDATE pages SET alive=1, merged_into=NULL, importance=?, last_access=? WHERE id=?",
                    (max(float(importance), row["importance"]), now, pid),
                )
            elif float(importance) > row["importance"]:
                conn.execute("UPDATE pages SET importance=? WHERE id=?", (float(importance), pid))
            return {"id": pid, "created": False, "revived": revived, "tokens": row["tokens"]}
        tokens = count_tokens(content)
        for attempt in range(30):
            try:
                cur = conn.execute(
                    "INSERT INTO pages(kind,title,content,tokens,importance,pinned,hash,alive,created_at,"
                    "origin_branch,origin_step,meta) VALUES(?,?,?,?,?,?,?,1,?,?,?,?)",
                    (
                        kind,
                        title,
                        content,
                        tokens,
                        float(importance),
                        1 if pinned else 0,
                        digest,
                        now,
                        origin_branch,
                        origin_step,
                        json.dumps(meta or {}, ensure_ascii=False),
                    ),
                )
                return {"id": cur.lastrowid, "created": True, "revived": False, "tokens": tokens}
            except sqlite3.IntegrityError:
                # 另一线程/进程先插入了相同内容哈希：复用既有页面
                row = conn.execute("SELECT * FROM pages WHERE hash=?", (digest,)).fetchone()
                if row is not None:
                    return {"id": row["id"], "created": False, "revived": False, "tokens": row["tokens"]}
                time.sleep(0.02)
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc) and "busy" not in str(exc):
                    raise
                time.sleep(0.03 * (attempt + 1))
        raise sqlite3.OperationalError("add_page: 并发写入重试耗尽")

    @synchronized
    def get_page(self, page_id: int):
        row = self._conn().execute("SELECT * FROM pages WHERE id=?", (int(page_id),)).fetchone()
        return self._decode(row)

    @synchronized
    def get_page_by_hash(self, digest: str):
        row = self._conn().execute("SELECT * FROM pages WHERE hash=?", (digest,)).fetchone()
        return self._decode(row)

    @synchronized
    def list_pages(self, kind=None, alive: bool = True) -> list[dict]:
        sql = "SELECT * FROM pages"
        clauses, args = [], []
        if alive is not None:
            clauses.append("alive=?")
            args.append(1 if alive else 0)
        if kind is not None:
            clauses.append("kind=?")
            args.append(kind)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id ASC"
        rows = self._conn().execute(sql, args).fetchall()
        return [self._decode(r) for r in rows]

    @synchronized
    def touch_page(self, page_id: int) -> None:
        self._conn().execute(
            "UPDATE pages SET access_count = access_count + 1, last_access=? WHERE id=?",
            (time.time(), int(page_id)),
        )

    @synchronized
    def set_page_flags(
        self,
        page_id: int,
        importance=None,
        pinned=None,
        alive=None,
        merged_into=None,
        meta_extra=None,
    ) -> None:
        sets, args = [], []
        if importance is not None:
            sets.append("importance=?")
            args.append(float(importance))
        if pinned is not None:
            sets.append("pinned=?")
            args.append(1 if pinned else 0)
        if alive is not None:
            sets.append("alive=?")
            args.append(1 if alive else 0)
        if merged_into is not None:
            sets.append("merged_into=?")
            args.append(int(merged_into))
        if meta_extra is not None:
            page = self.get_page(page_id)
            meta = dict(page["meta"]) if page else {}
            meta.update(meta_extra)
            sets.append("meta=?")
            args.append(json.dumps(meta, ensure_ascii=False))
        if not sets:
            return
        args.append(int(page_id))
        self._conn().execute(f"UPDATE pages SET {', '.join(sets)} WHERE id=?", args)

    @synchronized
    def merge_page(self, page_id: int, into_id: int) -> None:
        conn = self._conn()
        conn.execute("UPDATE pages SET alive=0, merged_into=? WHERE id=?", (int(into_id), int(page_id)))
        conn.execute("INSERT OR IGNORE INTO links(src,dst,rel) VALUES(?,?,?)", (int(into_id), int(page_id), "absorbed"))

    @synchronized
    def add_link(self, src: int, dst: int, rel: str) -> None:
        self._conn().execute("INSERT OR IGNORE INTO links(src,dst,rel) VALUES(?,?,?)", (int(src), int(dst), rel))

    @synchronized
    def list_links(self, src: int) -> list[dict]:
        rows = self._conn().execute("SELECT src, dst, rel FROM links WHERE src=? ORDER BY dst", (int(src),)).fetchall()
        return [dict(r) for r in rows]

    @synchronized
    def page_counts(self) -> list[dict]:
        rows = self._conn().execute(
            "SELECT kind, COUNT(*) AS n, COALESCE(SUM(tokens), 0) AS tokens FROM pages "
            "WHERE alive=1 GROUP BY kind ORDER BY n DESC"
        ).fetchall()
        return [{"kind": r["kind"], "count": r["n"], "tokens": r["tokens"]} for r in rows]

    # --------------------------------------------------------------- branches
    def _create_branch(self, name, parent_id, fork_step_id, head_step_id, meta=None, status="active") -> dict:
        bid = "b" + uuid.uuid4().hex[:8]
        self._conn().execute(
            "INSERT INTO branches(id,name,parent_id,fork_step_id,head_step_id,status,created_at,meta) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                bid,
                name,
                parent_id,
                fork_step_id,
                head_step_id,
                status,
                time.time(),
                json.dumps(meta or {}, ensure_ascii=False),
            ),
        )
        return self.branch(bid)

    @synchronized
    def ensure_branch(self, name: str, parent_id=None, meta=None) -> dict:
        row = self._conn().execute("SELECT * FROM branches WHERE name=?", (name,)).fetchone()
        if row is not None:
            return self._decode(row)
        try:
            return self._create_branch(name, parent_id, None, None, meta=meta)
        except sqlite3.IntegrityError:
            row = self._conn().execute("SELECT * FROM branches WHERE name=?", (name,)).fetchone()
            if row is None:
                raise
            return self._decode(row)

    @synchronized
    def branch(self, branch_id):
        row = self._conn().execute("SELECT * FROM branches WHERE id=?", (branch_id,)).fetchone()
        return self._decode(row)

    @synchronized
    def branch_by_name(self, name: str):
        row = self._conn().execute("SELECT * FROM branches WHERE name=?", (name,)).fetchone()
        return self._decode(row)

    def resolve_branch(self, ref):
        if ref is None:
            return None
        b = self.branch(ref)
        return b or self.branch_by_name(ref)

    @synchronized
    def list_branches(self) -> list[dict]:
        rows = self._conn().execute("SELECT * FROM branches ORDER BY created_at ASC, rowid ASC").fetchall()
        return [self._decode(r) for r in rows]

    @synchronized
    def unique_branch_name(self, base: str) -> str:
        existing = {b["name"] for b in self.list_branches()}
        if base not in existing:
            return base
        i = 2
        while f"{base}-{i}" in existing:
            i += 1
        return f"{base}-{i}"

    @synchronized
    def update_branch(self, branch_id, status=None, score=None, meta_update=None, head_step_id=None) -> dict:
        b = self.branch(branch_id)
        if b is None:
            raise KeyError(f"branch not found: {branch_id}")
        sets, args = [], []
        if status is not None:
            sets.append("status=?")
            args.append(status)
        if score is not None:
            sets.append("score=?")
            args.append(float(score))
        if head_step_id is not None:
            sets.append("head_step_id=?")
            args.append(int(head_step_id))
        if meta_update:
            meta = dict(b["meta"] or {})
            meta.update(meta_update)
            sets.append("meta=?")
            args.append(json.dumps(meta, ensure_ascii=False))
        if sets:
            args.append(branch_id)
            self._conn().execute(f"UPDATE branches SET {', '.join(sets)} WHERE id=?", args)
        return self.branch(branch_id)

    @synchronized
    def fork_branch(self, parent_branch_id, name=None, at_step_id=None, meta=None) -> dict:
        parent = self.branch(parent_branch_id)
        if parent is None:
            raise KeyError(f"branch not found: {parent_branch_id}")
        head_id = parent["head_step_id"]
        target = int(at_step_id) if at_step_id is not None else head_id
        if target is not None:
            if self.get_step(target) is None:
                raise ValueError(f"step not found: {target}")
            if target != head_id and (head_id is None or not self.is_ancestor(target, head_id)):
                raise ValueError(f"步骤 {target} 不在分支 {parent['name']} 的历史上")
        name = name or self.unique_branch_name(f"{parent['name']}~fork")
        if self.branch_by_name(name) is not None:
            raise ValueError(f"分支名已存在: {name}")
        meta2 = {"origin": "fork", "forked_from": parent["id"], "forked_at": target}
        if meta:
            meta2.update(meta)
        return self._create_branch(name, parent_id=parent["id"], fork_step_id=target, head_step_id=target, meta=meta2)

    @synchronized
    def rewind_branch(self, branch_id, step_id) -> dict:
        b = self.branch(branch_id)
        if b is None:
            raise KeyError(f"branch not found: {branch_id}")
        if b["head_step_id"] is None:
            raise ValueError("分支尚无步骤")
        if not self.is_ancestor(int(step_id), b["head_step_id"]):
            raise ValueError(f"步骤 {step_id} 不在分支 {b['name']} 的历史上，无法回退")
        self._conn().execute("UPDATE branches SET head_step_id=? WHERE id=?", (int(step_id), branch_id))
        return self.branch(branch_id)

    # ------------------------------------------------------------------ steps
    @synchronized
    def get_step(self, step_id: int):
        row = self._conn().execute("SELECT * FROM steps WHERE id=?", (int(step_id),)).fetchone()
        return self._decode(row)

    def head_step(self, branch_id):
        b = self.branch(branch_id)
        if not b or b["head_step_id"] is None:
            return None
        return self.get_step(b["head_step_id"])

    @synchronized
    def add_step(self, branch_id, type: str, content: str, meta=None) -> dict:
        head = self.head_step(branch_id)
        seq = (head["seq"] + 1) if head else 1
        parent_id = head["id"] if head else None
        cur = self._conn().execute(
            "INSERT INTO steps(branch_id,seq,parent_id,type,content,created_at,meta) VALUES(?,?,?,?,?,?,?)",
            (branch_id, seq, parent_id, type, content, time.time(), json.dumps(meta or {}, ensure_ascii=False)),
        )
        sid = cur.lastrowid
        self._conn().execute("UPDATE branches SET head_step_id=? WHERE id=?", (sid, branch_id))
        return self.get_step(sid)

    @synchronized
    def ancestors(self, step_id, inclusive: bool = True) -> list[dict]:
        out, seen = [], set()
        cur = self.get_step(step_id) if step_id is not None else None
        while cur is not None and cur["id"] not in seen:
            seen.add(cur["id"])
            out.append(cur)
            pid = cur["parent_id"]
            cur = self.get_step(pid) if pid is not None else None
        out.reverse()
        if not inclusive and out:
            out = out[:-1]
        return out

    def branch_chain(self, branch_id) -> list[dict]:
        b = self.branch(branch_id)
        if not b or b["head_step_id"] is None:
            return []
        return self.ancestors(b["head_step_id"])

    @synchronized
    def is_ancestor(self, ancestor_step_id: int, step_id: int) -> bool:
        """轻量祖先判断：只沿 parent_id 链查询，不反序列化步骤 meta。"""
        want = int(ancestor_step_id)
        cur = int(step_id)
        seen = set()
        conn = self._conn()
        while cur is not None and cur not in seen:
            seen.add(cur)
            row = conn.execute("SELECT id, parent_id FROM steps WHERE id=?", (cur,)).fetchone()
            if row is None:
                return False
            if row["id"] == want:
                return True
            cur = row["parent_id"]
        return False

    def lineage_branches(self, branch_id) -> list[str]:
        out, seen = [], set()
        cur = self.branch(branch_id)
        while cur is not None and cur["id"] not in seen:
            seen.add(cur["id"])
            out.append(cur["id"])
            cur = self.branch(cur["parent_id"]) if cur["parent_id"] else None
        return out

    # ------------------------------------------------------------ tournaments
    @synchronized
    def add_tournament(self, tournament: dict) -> None:
        self._conn().execute(
            "INSERT INTO tournaments(id,task,base_branch,base_step_id,created_at,winner_branch,candidates) "
            "VALUES(?,?,?,?,?,?,?)",
            (
                tournament["id"],
                tournament["task"],
                tournament.get("base_branch"),
                tournament.get("base_step_id"),
                time.time(),
                tournament.get("winner_branch"),
                json.dumps(tournament.get("candidates", []), ensure_ascii=False, default=str),
            ),
        )

    @synchronized
    def list_tournaments(self) -> list[dict]:
        rows = self._conn().execute("SELECT * FROM tournaments ORDER BY created_at DESC").fetchall()
        out = []
        for row in rows:
            d = dict(row)
            try:
                d["candidates"] = json.loads(d["candidates"] or "[]")
            except json.JSONDecodeError:
                d["candidates"] = []
            out.append(d)
        return out
