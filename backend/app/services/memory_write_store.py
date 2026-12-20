"""Versioned, evidence-backed memory writes. No keyword extraction or graph writes.

Legacy tables remain untouched. Candidate and legacy_unverified records are never
returned by active_preferences. Model/network work always occurs outside a DB transaction.
"""
from __future__ import annotations

import hashlib
import os
import threading
import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from app.models.memory_write import MemoryExtraction


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def identifier(prefix):
    return prefix + "_" + uuid.uuid4().hex


class MemoryWriteStore:
    def __init__(self, path=None):
        self.path = Path(path or os.environ.get("MEMORY_WRITE_DB_PATH")) if path or os.environ.get("MEMORY_WRITE_DB_PATH") else Path(__file__).resolve().parents[3] / "data" / "activity_memory.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=2)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def initialize(self):
        with self.connect() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS memory_write_migrations(version INTEGER PRIMARY KEY, applied_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS memory_v2_events(
              id TEXT PRIMARY KEY, user_id TEXT NOT NULL, session_id TEXT NOT NULL,
              source_key TEXT NOT NULL, payload_hash TEXT NOT NULL, scenario TEXT NOT NULL,
              source TEXT NOT NULL, text TEXT NOT NULL, context_json TEXT NOT NULL,
              parent_id TEXT REFERENCES memory_v2_events(id), created_at REAL NOT NULL,
              UNIQUE(user_id, session_id, source_key));
            CREATE TABLE IF NOT EXISTS memory_v2_preferences(
              id TEXT PRIMARY KEY, user_id TEXT NOT NULL, scope TEXT NOT NULL,
              scenario TEXT NOT NULL, subject TEXT NOT NULL, dimension TEXT NOT NULL,
              value TEXT NOT NULL, relation TEXT NOT NULL, condition TEXT NOT NULL,
              description TEXT NOT NULL, status TEXT NOT NULL, origin TEXT NOT NULL,
              conflicts_json TEXT NOT NULL DEFAULT '[]', created_at REAL NOT NULL, updated_at REAL NOT NULL,
              superseded_by TEXT, expires_at REAL);
            CREATE TABLE IF NOT EXISTS memory_v2_evidence(
              preference_id TEXT NOT NULL REFERENCES memory_v2_preferences(id),
              event_id TEXT NOT NULL REFERENCES memory_v2_events(id), quote TEXT NOT NULL,
              PRIMARY KEY(preference_id,event_id));
            CREATE TABLE IF NOT EXISTS memory_v2_derivations(
              parent_id TEXT NOT NULL REFERENCES memory_v2_preferences(id),
              child_id TEXT NOT NULL REFERENCES memory_v2_preferences(id), PRIMARY KEY(parent_id,child_id));
            CREATE TABLE IF NOT EXISTS memory_v2_jobs(
              event_id TEXT PRIMARY KEY REFERENCES memory_v2_events(id), status TEXT NOT NULL,
              attempts INTEGER NOT NULL DEFAULT 0, available_at REAL NOT NULL,
              lease_until REAL, token TEXT, error_code TEXT NOT NULL DEFAULT '');
            CREATE TABLE IF NOT EXISTS memory_v2_event_scenes(
              event_id TEXT PRIMARY KEY REFERENCES memory_v2_events(id), scenario TEXT NOT NULL, resolved_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS memory_v2_decisions(
              id TEXT PRIMARY KEY, user_id TEXT NOT NULL, preference_id TEXT NOT NULL,
              action TEXT NOT NULL, created_at REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS memory_v2_lookup ON memory_v2_preferences(user_id,status,scope,scenario);
            CREATE INDEX IF NOT EXISTS memory_v2_queue ON memory_v2_jobs(status,available_at);
            """)
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM memory_write_migrations WHERE version=1").fetchone():
                # Preserve old profiles as review-only records, never silently bless old keyword output.
                for table, scope in (("user_profile_memory", "user"), ("scenario_memory", "scene"), ("object_memory", "scene")):
                    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                        continue
                    for row in db.execute("SELECT * FROM " + table).fetchall():
                        old = dict(row)
                        db.execute("""INSERT INTO memory_v2_preferences
                          (id,user_id,scope,scenario,subject,dimension,value,relation,condition,description,status,origin,created_at,updated_at)
                          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                            "legacy_" + table + "_" + old["id"], old["user_id"], scope, old.get("scenario", ""),
                            old.get("object_type") or "unknown", old.get("key", "place"), old.get("value", old.get("object_name", "")),
                            "avoid" if old.get("relation", old.get("preference", "")) in {"AVOIDS", "DISLIKES_PLACE"} else "prefer",
                            "", old.get("value", old.get("object_name", "")), "legacy_unverified", "legacy", time.time(), time.time()))
                db.execute("INSERT INTO memory_write_migrations VALUES(1,?)", (time.time(),))

    def record(self, *, user_id, session_id="", source_key=None, scenario="unknown", source="chat", text="", context=None, parent_id=None):
        if not user_id or not isinstance(text, str) or len(text) > 8000:
            raise ValueError("无效的反馈身份或文本")
        payload = {"scenario": scenario or "unknown", "source": source, "text": text, "context": context or {}, "parent_id": parent_id}
        fingerprint = hashlib.sha256(encode(payload).encode()).hexdigest()
        key = source_key or identifier("request")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT id,payload_hash FROM memory_v2_events WHERE user_id=? AND session_id=? AND source_key=?", (user_id, session_id, key)).fetchone()
            if old:
                if old["payload_hash"] != fingerprint:
                    raise ValueError("同一反馈提交标识不能用于不同内容")
                return {"event_id": old["id"], "recorded": True, "duplicate": True, "message": "反馈已收到"}
            if parent_id:
                parent = db.execute("SELECT user_id,session_id FROM memory_v2_events WHERE id=?", (parent_id,)).fetchone()
                if not parent or parent["user_id"] != user_id or parent["session_id"] != session_id:
                    raise ValueError("反馈上下文不属于当前会话")
            event_id = identifier("feedback")
            now = time.time()
            db.execute("INSERT INTO memory_v2_events VALUES(?,?,?,?,?,?,?,?,?,?,?)", (event_id,user_id,session_id,key,fingerprint,payload["scenario"],source,text,encode(context or {}),parent_id,now))
            # A click without a reason is an event, not evidence of a general preference.
            db.execute("INSERT INTO memory_v2_jobs(event_id,status,available_at) VALUES(?,?,?)", (event_id,("waiting_context" if source == "chat" and payload["scenario"] == "unknown" else "queued") if text.strip() and (context or {}).get("reuse") != "once" else "done",now))
            return {"event_id": event_id, "recorded": True, "duplicate": False, "message": "反馈已收到", "extracted_count": 0}

    def event(self, event_id, user_id, session_id=None):
        with self.connect() as db:
            row = db.execute("SELECT * FROM memory_v2_events WHERE id=? AND user_id=?", (event_id,user_id)).fetchone()
            if not row or (session_id is not None and row["session_id"] != session_id):
                raise ValueError("反馈不存在或不属于当前会话")
            result = dict(row)
            result["context"] = json.loads(result.pop("context_json"))
            return result

    def preferences(self, user_id, statuses=("active", "candidate")):
        with self.connect() as db:
            self._expire(db)
            rows = db.execute("SELECT * FROM memory_v2_preferences WHERE user_id=? AND status IN (" + ",".join("?" for _ in statuses) + ") ORDER BY updated_at DESC LIMIT 100", (user_id,*statuses)).fetchall()
            return [self._preference(db, row) for row in rows]

    @staticmethod
    def _preference(db, row):
        result = dict(row)
        result["conflicts_with"] = json.loads(result.pop("conflicts_json"))
        result["evidence_ids"] = [x[0] for x in db.execute("SELECT event_id FROM memory_v2_evidence WHERE preference_id=?", (row["id"],))]
        result["derived_from"] = [x[0] for x in db.execute("SELECT child_id FROM memory_v2_derivations WHERE parent_id=?", (row["id"],))]
        return result

    def event_status(self, event_id, user_id, session_id):
        event = self.event(event_id,user_id,session_id)
        with self.connect() as db:
            self._expire(db)
            job = dict(db.execute("SELECT status,attempts,error_code FROM memory_v2_jobs WHERE event_id=?", (event_id,)).fetchone())
            rows = db.execute("SELECT p.* FROM memory_v2_preferences p JOIN memory_v2_evidence e ON p.id=e.preference_id WHERE e.event_id=? AND p.status IN ('active','candidate')", (event_id,)).fetchall()
            return {"event_id":event_id, "recorded":True, "job":job, "preferences":[self._preference(db,r) for r in rows], "context":event["context"]}

    @staticmethod
    def _expire(db):
        db.execute("UPDATE memory_v2_preferences SET status='expired',updated_at=? WHERE status='candidate' AND expires_at<?", (time.time(),time.time()))

    def bind_session_scene(self, user_id, session_id, scenario):
        """Resolve only unclassified chat events, without rewriting original evidence."""
        if not session_id or scenario in {"", "unknown", None}:
            return
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("""SELECT e.id FROM memory_v2_events e JOIN memory_v2_jobs j ON j.event_id=e.id
                WHERE e.user_id=? AND e.session_id=? AND e.source='chat' AND j.status='waiting_context'""",
                (user_id,session_id)).fetchall()
            for row in rows:
                db.execute("INSERT OR IGNORE INTO memory_v2_event_scenes VALUES(?,?,?)",(row[0],scenario,time.time()))
                db.execute("UPDATE memory_v2_jobs SET status='queued',available_at=? WHERE event_id=?",(time.time(),row[0]))

    def claim(self):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            db.execute("UPDATE memory_v2_jobs SET status=CASE WHEN attempts>=3 THEN 'failed' ELSE 'queued' END, token=NULL, error_code='worker_interrupted' WHERE status='running' AND lease_until<?", (now,))
            row = db.execute("SELECT event_id FROM memory_v2_jobs WHERE status='queued' AND available_at<=? ORDER BY available_at LIMIT 1", (now,)).fetchone()
            if not row:
                return None
            token = identifier("lease")
            db.execute("UPDATE memory_v2_jobs SET status='running',attempts=attempts+1,lease_until=?,token=? WHERE event_id=?", (now+60,token,row[0]))
            event = dict(db.execute("SELECT * FROM memory_v2_events WHERE id=?", (row[0],)).fetchone())
            event["context"] = json.loads(event.pop("context_json"))
            resolved = db.execute("SELECT scenario FROM memory_v2_event_scenes WHERE event_id=?", (row[0],)).fetchone()
            if resolved:
                event["scenario"] = resolved[0]
            event["token"] = token
            return event

    def fail(self, event, code):
        with self.connect() as db:
            db.execute("""UPDATE memory_v2_jobs SET status=CASE WHEN attempts>=3 THEN 'failed' ELSE 'queued' END,
              available_at=?,lease_until=NULL,token=NULL,error_code=? WHERE event_id=? AND token=? AND status='running'""", (time.time()+30,code,event["id"],event["token"]))

    def finish(self, event, output):
        extraction = MemoryExtraction.model_validate(output)
        # Validate the entire output before applying any of it.
        for p in extraction.proposals:
            if p.source_quote not in event["text"] or any(q and q not in event["text"] for q in (p.durability_quote,p.scope_quote)):
                raise ValueError("记忆必须引用本条用户原话，不能引用助手或上下文的推测")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            job = db.execute("SELECT * FROM memory_v2_jobs WHERE event_id=? AND token=? AND status='running' AND lease_until>?", (event["id"],event["token"],time.time())).fetchone()
            if not job:
                return False
            for p in extraction.proposals:
                if p.lifetime == "temporary" or event["context"].get("reuse") == "once":
                    continue
                # Scope cannot silently broaden from the current scene to all scenes.
                scope = p.scope if p.scope_quote else "scene"
                scene = event["scenario"] if scope == "scene" else ""
                values = (event["user_id"],scope,scene,p.subject,p.dimension,p.value,p.relation,p.condition)
                old = db.execute("""SELECT * FROM memory_v2_preferences WHERE user_id=? AND scope=? AND scenario=?
                  AND subject=? AND dimension=? AND value=? AND relation=? AND condition=?
                  AND status IN ('active','candidate','rejected','deleted') ORDER BY created_at DESC LIMIT 1""", values).fetchone()
                if old and old["status"] in {"rejected","deleted"}:
                    continue
                conflicts = set(p.conflicts_with)
                conflicts.update(r[0] for r in db.execute("""SELECT id FROM memory_v2_preferences WHERE user_id=? AND scope=? AND scenario=? AND subject=? AND dimension=? AND value=? AND relation<>? AND condition=? AND status='active'""", values))
                conflicts = [r[0] for r in db.execute("SELECT id FROM memory_v2_preferences WHERE user_id=? AND scope=? AND scenario=? AND status='active'", (event["user_id"],scope,scene)) if r[0] in conflicts]
                explicit = p.lifetime == "stable" and bool(p.durability_quote)
                active = explicit and not conflicts and (scope == "user" or scene not in {"", "unknown"})
                now = time.time()
                if old:
                    pref_id = old["id"]
                    # New examples cannot silently alter an already accepted record.
                    if old["status"] == "candidate":
                        db.execute("UPDATE memory_v2_preferences SET status=?,conflicts_json=?,updated_at=? WHERE id=?", ("active" if active else "candidate",encode(conflicts),now,pref_id))
                else:
                    pref_id = identifier("memory")
                    db.execute("""INSERT INTO memory_v2_preferences
                     (id,user_id,scope,scenario,subject,dimension,value,relation,condition,description,status,origin,conflicts_json,created_at,updated_at,expires_at)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (pref_id,*values,p.description,"active" if active else "candidate","extracted",encode(conflicts),now,now,now+90*86400))
                db.execute("INSERT OR IGNORE INTO memory_v2_evidence VALUES(?,?,?)", (pref_id,event["id"],p.source_quote))
                if active or (old and old["status"] == "active"):
                    self._promote(db,pref_id)
            db.execute("UPDATE memory_v2_jobs SET status='done',token=NULL,lease_until=NULL,error_code='' WHERE event_id=?", (event["id"],))
            return True

    def _promote(self, db, pref_id):
        base = db.execute("SELECT * FROM memory_v2_preferences WHERE id=?", (pref_id,)).fetchone()
        if base["scope"] != "scene" or base["status"] != "active" or base["condition"]:
            return
        args = (base["user_id"],base["subject"],base["dimension"],base["value"],base["relation"])
        rows = db.execute("""SELECT * FROM memory_v2_preferences WHERE user_id=? AND subject=? AND dimension=? AND value=? AND relation=? AND condition='' AND scope='scene' AND status='active'""", args).fetchall()
        if len({r["scenario"] for r in rows}) < 2:
            return
        # Two scopes are only a trigger for a review candidate, never automatic activation.
        if db.execute("""SELECT 1 FROM memory_v2_preferences WHERE user_id=? AND subject=? AND dimension=? AND value=? AND relation=? AND scope='user' AND condition='' AND status IN ('active','candidate','rejected','deleted')""", args).fetchone():
            return
        evidence = db.execute("""SELECT DISTINCT e.event_id,v.session_id FROM memory_v2_evidence e JOIN memory_v2_events v ON e.event_id=v.id WHERE e.preference_id IN (""" + ",".join("?" for _ in rows) + ")", tuple(r["id"] for r in rows)).fetchall()
        if len({r["event_id"] for r in evidence}) < 2 or len({r["session_id"] or r["event_id"] for r in evidence}) < 2:
            return
        now = time.time(); parent = identifier("memory")
        db.execute("""INSERT INTO memory_v2_preferences(id,user_id,scope,scenario,subject,dimension,value,relation,condition,description,status,origin,created_at,updated_at,expires_at)
          VALUES(?,?,'user','',?,?,?,?,? ,?,'candidate','cross_scene',?,?,?)""", (parent,base["user_id"],base["subject"],base["dimension"],base["value"],base["relation"],"",base["description"],now,now,now+90*86400))
        for row in rows:
            db.execute("INSERT INTO memory_v2_derivations VALUES(?,?)", (parent,row["id"]))
            db.execute("INSERT OR IGNORE INTO memory_v2_evidence SELECT ?,event_id,quote FROM memory_v2_evidence WHERE preference_id=?", (parent,row["id"]))

    def decide(self, user_id, pref_id, action, replace_ids=()):
        if action not in {"confirm","reject","delete"}:
            raise ValueError("未知的记忆操作")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire(db)
            row = db.execute("SELECT * FROM memory_v2_preferences WHERE id=? AND user_id=?", (pref_id,user_id)).fetchone()
            if not row:
                raise ValueError("记忆不存在")
            if action == "confirm":
                if row["status"] not in {"candidate","active"} or (row["scope"] == "scene" and row["scenario"] in {"unknown",""}):
                    raise ValueError("该记忆缺少明确场景或已失效，不能直接采纳")
                conflicts = set(json.loads(row["conflicts_json"]))
                conflicts.update(r[0] for r in db.execute("""SELECT id FROM memory_v2_preferences WHERE user_id=? AND scope=? AND scenario=? AND subject=? AND dimension=? AND value=? AND relation<>? AND condition=? AND status='active'""", (user_id,row["scope"],row["scenario"],row["subject"],row["dimension"],row["value"],row["relation"],row["condition"])))
                active_ids = {r[0] for r in db.execute("SELECT id FROM memory_v2_preferences WHERE user_id=? AND scope=? AND scenario=? AND status='active'", (user_id,row["scope"],row["scenario"]))}
                conflicts &= active_ids
                if conflicts - set(replace_ids):
                    raise ValueError("存在有效偏好冲突，请明确确认要替代的旧记忆")
                if set(replace_ids) - conflicts:
                    raise ValueError("不能替代未关联或其他用户的记忆")
                for old_id in conflicts:
                    db.execute("UPDATE memory_v2_preferences SET status='superseded',superseded_by=?,updated_at=? WHERE id=?", (pref_id,time.time(),old_id))
                    self._invalidate_parents(db,old_id)
                db.execute("UPDATE memory_v2_preferences SET status='active',expires_at=NULL,updated_at=? WHERE id=?", (time.time(),pref_id))
                self._promote(db,pref_id)
            else:
                db.execute("UPDATE memory_v2_preferences SET status=?,updated_at=? WHERE id=?", ("deleted" if action == "delete" else "rejected",time.time(),pref_id))
                self._invalidate_parents(db,pref_id)
            db.execute("INSERT INTO memory_v2_decisions VALUES(?,?,?,?,?)", (identifier("decision"),user_id,pref_id,action,time.time()))
            return {"memory_id":pref_id, "status":"active" if action == "confirm" else "deleted" if action == "delete" else "rejected"}

    @staticmethod
    def _invalidate_parents(db, child):
        db.execute("""UPDATE memory_v2_preferences SET status='needs_review',updated_at=? WHERE id IN
         (SELECT parent_id FROM memory_v2_derivations WHERE child_id=?) AND status IN ('candidate','active')""", (time.time(),child))

    def active_preferences(self, user_id, scenario):
        # Filter scope before budgeting: another scene cannot crowd out older relevant memories.
        with self.connect() as db:
            self._expire(db)
            rows = db.execute("SELECT * FROM memory_v2_preferences WHERE user_id=? AND status='active' AND superseded_by IS NULL AND (scope='user' OR (scope='scene' AND scenario=? AND scenario!='unknown')) ORDER BY id", (user_id, scenario)).fetchall()
            return [self._preference(db, row) for row in rows]


_store = None
_store_lock = threading.Lock()


def get_memory_write_store():
    global _store
    if _store is None:
        with _store_lock:
            if _store is None:
                _store = MemoryWriteStore()
    return _store
