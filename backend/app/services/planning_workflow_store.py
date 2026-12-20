"""Atomic workflow checkpoints, human approval and version commits."""
from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path

from app.domain.planning_session import new_identifier, utc_now_iso


def encoded(value):
    return json.dumps(value, ensure_ascii=False)


def process_identity(pid):
    """PID reuse after a service/container restart must not strand a job."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip() + ":" + stat[19]
    except (OSError, IndexError):
        return ""


class PlanningWorkflowStoreMixin:
    def merge_requirement_updates(self, session_id, updates, expected_revision=None):
        from app.models.planning_constraints import merge_constraints, validate_constraints
        from app.models.planning_requirements import merge_requirement_patches
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM planning_sessions WHERE session_id=?", (session_id,)).fetchone()
            if row is None:
                raise ValueError("规划会话不存在")
            if row["pending_change_id"]:
                raise ValueError("请先处理当前修改，再更新需求")
            if expected_revision:
                self._check_requirement_revision(row, expected_revision)
            current = json.loads(row["confirmed_constraints_json"])
            effective = merge_constraints(json.loads(row["original_request_json"]), current)
            checked = {"requirements": merge_requirement_patches(effective.get("requirements", {}), updates)}
            for key, entry in checked["requirements"].items():
                previous = current.get("requirements", {}).get(key, {})
                if entry.get("withdrawn") and not entry.get("values"):
                    entry["values"] = previous.get("values", [])
            merged = merge_constraints(current, checked)
            db.execute("UPDATE planning_sessions SET confirmed_constraints_json=?,updated_at=? WHERE session_id=?",
                       (encoded(merged), utc_now_iso(), session_id))

    @staticmethod
    def _check_requirement_revision(session_row, expected):
        from app.models.requirement_snapshot import make_requirement_snapshot
        from .planning_session_store import PlanVersionConflict
        actual = make_requirement_snapshot(json.loads(session_row["original_request_json"]),
                                           json.loads(session_row["confirmed_constraints_json"]))
        if actual["revision"] != expected:
            raise PlanVersionConflict("需求已经更新，请根据最新需求重新提出修改；原方案已保留")

    def clarification(self, session_id):
        with self._connect() as db:
            row = db.execute("SELECT payload_json FROM planning_clarifications WHERE session_id=?", (session_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def save_clarification(self, session_id, payload):
        with self._lock, self._connect() as db:
            if payload is None:
                db.execute("DELETE FROM planning_clarifications WHERE session_id=?", (session_id,))
            else:
                db.execute("""INSERT INTO planning_clarifications(session_id,payload_json) VALUES (?,?)
                    ON CONFLICT(session_id) DO UPDATE SET payload_json=excluded.payload_json""", (session_id, encoded(payload)))

    def initialize_workflows(self):
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS planning_clarifications (
                session_id TEXT PRIMARY KEY, payload_json TEXT NOT NULL,
                FOREIGN KEY(session_id) REFERENCES planning_sessions(session_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS planning_workflows (
                change_id TEXT PRIMARY KEY, phase TEXT NOT NULL,
                checkpoint_json TEXT NOT NULL DEFAULT '{}',
                error TEXT NOT NULL DEFAULT '', owner_pid INTEGER,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(change_id) REFERENCES change_requests(change_id))""")
            columns = {row[1] for row in db.execute("PRAGMA table_info(planning_workflows)")}
            if "owner_identity" not in columns:
                db.execute("ALTER TABLE planning_workflows ADD COLUMN owner_identity TEXT NOT NULL DEFAULT ''")

    def workflow(self, change_id):
        with self._connect() as db:
            row = db.execute("SELECT * FROM planning_workflows WHERE change_id=?", (change_id,)).fetchone()
        if not row:
            return {"phase": "pending_confirmation", "checkpoint": {}, "error": ""}
        result = dict(row)
        result["checkpoint"] = json.loads(result.pop("checkpoint_json"))
        return result

    def claim_change(self, change_id):
        """CAS claim: duplicate clicks never start another running worker."""
        from .planning_session_store import PlanVersionConflict
        now = utc_now_iso()
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM change_requests WHERE change_id=?", (change_id,)).fetchone()
            session = db.execute("SELECT * FROM planning_sessions WHERE session_id=?", (row["session_id"],)).fetchone()
            if row["base_plan_version_id"] != session["current_plan_version_id"]:
                raise PlanVersionConflict("方案已经更新，请基于当前版本重新提出修改")
            checkpoint_row = db.execute("SELECT checkpoint_json FROM planning_workflows WHERE change_id=?", (change_id,)).fetchone()
            snapshot = json.loads(checkpoint_row[0]).get("requirement_snapshot") if checkpoint_row else None
            if snapshot:
                self._check_requirement_revision(session, snapshot["base_revision"])
            if row["status"] == "executing":
                return False
            if row["status"] not in {"pending_confirmation", "confirmed", "failed"}:
                raise ValueError("此修改已经结束，不能重复执行")
            other = db.execute("SELECT change_id FROM change_requests WHERE session_id=? AND status='executing' AND change_id<>?", (row["session_id"], change_id)).fetchone()
            if other:
                raise PlanVersionConflict("当前会话还有修改正在执行或等待采纳")
            db.execute("UPDATE change_requests SET status='executing',updated_at=? WHERE change_id=?", (now, change_id))
            db.execute("""INSERT INTO planning_workflows(change_id,phase,owner_pid,updated_at)
                VALUES (?,'running',?,?) ON CONFLICT(change_id) DO UPDATE SET
                phase='running',error='',owner_pid=excluded.owner_pid,updated_at=excluded.updated_at""", (change_id, os.getpid(), now))
            db.execute("UPDATE planning_workflows SET owner_identity=? WHERE change_id=?", (process_identity(os.getpid()), change_id))
            db.execute("UPDATE planning_sessions SET pending_change_id=?,updated_at=? WHERE session_id=?", (change_id, now, row["session_id"]))
        return True

    def save_checkpoint(self, change_id, checkpoint, phase="running", error=""):
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM change_requests WHERE change_id=?", (change_id,)).fetchone()
            if row["status"] != "executing":
                return False
            saved = db.execute("SELECT checkpoint_json FROM planning_workflows WHERE change_id=?", (change_id,)).fetchone()
            frozen = json.loads(saved[0]).get("requirement_snapshot") if saved else None
            if frozen:
                if checkpoint.get("requirement_snapshot", frozen) != frozen:
                    raise ValueError("执行中的需求快照不能被修改")
                checkpoint = {**checkpoint, "requirement_snapshot": frozen}
            db.execute("UPDATE planning_workflows SET phase=?,checkpoint_json=?,error=?,updated_at=? WHERE change_id=?", (phase, encoded(checkpoint), error, utc_now_iso(), change_id))
            if phase in {"failed", "waiting_input"}:
                db.execute("UPDATE change_requests SET status=?,updated_at=? WHERE change_id=?", (phase, utc_now_iso(), change_id))
        return True

    def supply_route_input(self, change_id, choices):
        from .planning_session_store import PlanVersionConflict
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM change_requests WHERE change_id=?", (change_id,)).fetchone()
            session = db.execute("SELECT current_plan_version_id FROM planning_sessions WHERE session_id=?", (row["session_id"],)).fetchone()
            if session[0] != row["base_plan_version_id"]:
                raise PlanVersionConflict("方案已更新，请重新提出修改")
            if row["status"] != "waiting_input":
                raise PlanVersionConflict("当前修改不在等待补充状态，请刷新")
            workflow = db.execute("SELECT checkpoint_json FROM planning_workflows WHERE change_id=?", (change_id,)).fetchone()
            checkpoint = json.loads(workflow[0])
            previous = checkpoint.get("route_input", {})
            for side in ("departure", "return"):
                if side + "_address" in choices:
                    previous.pop(side + "_location", None)
            previous.update(choices)
            checkpoint["route_input"] = previous
            checkpoint.pop("input_required", None)
            checkpoint.pop("failure", None)
            for key in ("route_-1", "route_1"):
                checkpoint.pop(key, None)
            db.execute("UPDATE planning_workflows SET phase='pending_confirmation',checkpoint_json=?,error='',updated_at=? WHERE change_id=?", (encoded(checkpoint), utc_now_iso(), change_id))
            db.execute("UPDATE change_requests SET status='confirmed',updated_at=? WHERE change_id=?", (utc_now_iso(), change_id))

    def recover_interrupted_change(self, change_id):
        """A dead worker is retryable; persisted search/preview work is retained."""
        state = self.workflow(change_id)
        if state["phase"] != "running" or not state.get("owner_pid"):
            return state
        try:
            os.kill(state["owner_pid"], 0)
            if state.get("owner_identity") and state["owner_identity"] != process_identity(state["owner_pid"]):
                raise ProcessLookupError("worker process restarted")
        except ProcessLookupError:
            self.save_checkpoint(change_id, state["checkpoint"], "failed", "服务中断，可从已保存的检查点重试")
        return self.workflow(change_id)

    def cancel_workflow(self, change_id):
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT session_id,status FROM change_requests WHERE change_id=?", (change_id,)).fetchone()
            if row["status"] in {"applied", "rejected", "cancelled"}:
                return
            now = utc_now_iso()
            db.execute("UPDATE change_requests SET status='cancelled',updated_at=? WHERE change_id=?", (now, change_id))
            db.execute("UPDATE planning_workflows SET phase='cancelled',updated_at=? WHERE change_id=?", (now, change_id))
            db.execute("UPDATE planning_sessions SET pending_change_id=NULL,updated_at=? WHERE session_id=? AND pending_change_id=?", (now, row["session_id"], change_id))

    def commit_change(self, change_id):
        """Commit the approved preview, constraints and change status atomically."""
        from .planning_session_store import PlanVersionConflict
        now = utc_now_iso()
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            change = db.execute("SELECT * FROM change_requests WHERE change_id=?", (change_id,)).fetchone()
            workflow = db.execute("SELECT * FROM planning_workflows WHERE change_id=?", (change_id,)).fetchone()
            if not workflow:
                raise ValueError("请先生成修改预览")
            checkpoint = json.loads(workflow["checkpoint_json"])
            if change["status"] == "applied":
                return checkpoint.get("applied_version_id")
            if workflow["phase"] != "preview" or change["status"] != "executing":
                raise ValueError("修改尚未完成，无法采纳")
            session = db.execute("SELECT * FROM planning_sessions WHERE session_id=?", (change["session_id"],)).fetchone()
            if session["current_plan_version_id"] != change["base_plan_version_id"]:
                raise PlanVersionConflict("当前方案版本已变化，预览不能覆盖新版本")
            snapshot = checkpoint.get("requirement_snapshot")
            if snapshot:
                self._check_requirement_revision(session, snapshot["base_revision"])
            version_id = session["current_plan_version_id"]
            if change["operation"] != "accept_plan":
                plan = deepcopy(checkpoint["preview_plan"])
                version_id = new_identifier("version")
                number = session["current_plan_version"] + 1
                plan.update(session_id=change["session_id"], plan_version_id=version_id, plan_version=number)
                db.execute("""INSERT INTO plan_versions(version_id,session_id,version_number,plan_id,
                    parent_version_id,change_type,change_reason,run_id,plan_json,created_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?)""", (version_id, change["session_id"], number, plan["plan_id"], session["current_plan_version_id"], change["operation"], change["feedback_text"], plan.get("run_id"), encoded(plan), now))
                constraints = json.loads(session["confirmed_constraints_json"])
                from app.models.planning_constraints import merge_constraints
                constraints = merge_constraints(constraints, checkpoint.get("constraint_updates", {}))
                db.execute("""UPDATE planning_sessions SET current_plan_id=?,current_plan_version_id=?,
                    current_plan_version=?,confirmed_constraints_json=?,status='reviewing' WHERE session_id=?""", (plan["plan_id"], version_id, number, encoded(constraints), change["session_id"]))
            else:
                db.execute("UPDATE planning_sessions SET status='confirmed' WHERE session_id=?", (change["session_id"],))
            checkpoint["applied_version_id"] = version_id
            db.execute("UPDATE planning_workflows SET phase='applied',checkpoint_json=?,updated_at=? WHERE change_id=?", (encoded(checkpoint), now, change_id))
            db.execute("UPDATE change_requests SET status='applied',updated_at=? WHERE change_id=?", (now, change_id))
            db.execute("UPDATE planning_sessions SET pending_change_id=NULL,updated_at=? WHERE session_id=? AND pending_change_id=?", (now, change["session_id"], change_id))
        return version_id

    def append_messages(self, session_id, messages):
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT recent_messages_json,conversation_summary FROM planning_sessions WHERE session_id=?", (session_id,)).fetchone()
            history = json.loads(row[0]) + messages
            summary = row[1]
            if len(history) > 16:
                older = "\n".join(f"{m.get('role')}: {str(m.get('content', ''))[:400]}" for m in history[:-12])
                summary = (summary + "\n" + older)[-6000:]
                history = history[-12:]
            db.execute("UPDATE planning_sessions SET recent_messages_json=?,conversation_summary=?,updated_at=? WHERE session_id=?", (encoded(history), summary, utc_now_iso(), session_id))
