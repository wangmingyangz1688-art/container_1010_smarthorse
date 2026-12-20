"""SQLite persistence for planning sessions, versions, and change requests."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Optional

from .planning_workflow_store import PlanningWorkflowStoreMixin
from app.domain.plan_identity import ensure_timeline_item_ids
from app.domain.planning_session import (
    ChangeRequest,
    PlanVersion,
    PlanningSession,
    new_identifier,
    utc_now_iso,
    validate_change_transition,
)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _loads(value: Optional[str], fallback: Any) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return fallback


class PlanningSessionNotFound(LookupError):
    pass


class ChangeRequestNotFound(LookupError):
    pass


class PlanVersionConflict(RuntimeError):
    pass


class PlanningSessionStore(PlanningWorkflowStoreMixin):
    """Small durable state store with optimistic plan-version checks."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._initialize()

        self.initialize_workflows()
    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS planning_sessions (
                    session_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    original_request_json TEXT NOT NULL,
                    confirmed_constraints_json TEXT NOT NULL,
                    locked_item_ids_json TEXT NOT NULL,
                    avoid_poi_ids_json TEXT NOT NULL,
                    pending_change_id TEXT,
                    current_plan_id TEXT,
                    current_plan_version_id TEXT,
                    current_plan_version INTEGER NOT NULL DEFAULT 0,
                    conversation_summary TEXT NOT NULL DEFAULT '',
                    recent_messages_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS plan_versions (
                    version_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    version_number INTEGER NOT NULL,
                    plan_id TEXT NOT NULL,
                    parent_version_id TEXT,
                    change_type TEXT NOT NULL,
                    change_reason TEXT NOT NULL DEFAULT '',
                    run_id TEXT,
                    plan_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(session_id, version_number),
                    FOREIGN KEY(session_id) REFERENCES planning_sessions(session_id),
                    FOREIGN KEY(parent_version_id) REFERENCES plan_versions(version_id)
                );

                CREATE TABLE IF NOT EXISTS change_requests (
                    change_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    base_plan_version_id TEXT,
                    operation TEXT NOT NULL,
                    target_item_id TEXT,
                    feedback_text TEXT NOT NULL DEFAULT '',
                    derived_constraints_json TEXT NOT NULL,
                    locked_item_ids_json TEXT NOT NULL,
                    avoid_poi_ids_json TEXT NOT NULL,
                    memory_policy TEXT NOT NULL,
                    requires_confirmation INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(session_id) REFERENCES planning_sessions(session_id),
                    FOREIGN KEY(base_plan_version_id) REFERENCES plan_versions(version_id)
                );

                CREATE INDEX IF NOT EXISTS idx_plan_versions_session
                    ON plan_versions(session_id, version_number DESC);
                CREATE INDEX IF NOT EXISTS idx_change_requests_session
                    ON change_requests(session_id, created_at DESC);
                """
            )

    def create_session(
        self,
        *,
        user_id: str,
        original_request: dict[str, Any],
        confirmed_constraints: Optional[dict[str, Any]] = None,
        session_id: Optional[str] = None,
    ) -> PlanningSession:
        now = utc_now_iso()
        session = PlanningSession(
            session_id=session_id or new_identifier("session"),
            user_id=user_id.strip() or "demo_user",
            status="collecting",
            original_request=dict(original_request),
            confirmed_constraints=dict(confirmed_constraints or {}),
            created_at=now,
            updated_at=now,
        )
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                INSERT INTO planning_sessions (
                    session_id, user_id, status, original_request_json,
                    confirmed_constraints_json, locked_item_ids_json,
                    avoid_poi_ids_json, pending_change_id, current_plan_id,
                    current_plan_version_id, current_plan_version,
                    conversation_summary, recent_messages_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session.session_id, session.user_id, session.status,
                    _json(session.original_request),
                    _json(session.confirmed_constraints), _json([]), _json([]),
                    None, None, None, 0, "", _json([]), now, now,
                ),
            )
        return session

    def get_session(self, session_id: str) -> PlanningSession:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM planning_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        if row is None:
            raise PlanningSessionNotFound(session_id)
        return self._session_from_row(row)
    def update_session_context(
        self,
        session_id: str,
        *,
        status: Optional[str] = None,
        confirmed_constraints: Optional[dict[str, Any]] = None,
        locked_item_ids: Optional[list[str]] = None,
        avoid_poi_ids: Optional[list[str]] = None,
        conversation_summary: Optional[str] = None,
        recent_messages: Optional[list[dict[str, Any]]] = None,
    ) -> PlanningSession:
        """Persist explicit conversation state without storing Agent history."""

        session = self.get_session(session_id)
        allowed_statuses = {"collecting", "planning", "reviewing", "confirmed", "closed"}
        if status is not None and status not in allowed_statuses:
            raise ValueError(f"unsupported session status: {status}")
        now = utc_now_iso()
        values = {
            "status": status or session.status,
            "confirmed_constraints": (
                confirmed_constraints
                if confirmed_constraints is not None
                else session.confirmed_constraints
            ),
            "locked_item_ids": (
                list(dict.fromkeys(locked_item_ids))
                if locked_item_ids is not None
                else session.locked_item_ids
            ),
            "avoid_poi_ids": (
                list(dict.fromkeys(avoid_poi_ids))
                if avoid_poi_ids is not None
                else session.avoid_poi_ids
            ),
            "conversation_summary": (
                conversation_summary.strip()
                if conversation_summary is not None
                else session.conversation_summary
            ),
            "recent_messages": (
                recent_messages[-50:]
                if recent_messages is not None
                else session.recent_messages
            ),
        }
        with self._lock, self._connect() as connection:
            connection.execute(
                """UPDATE planning_sessions SET status = ?,
                   confirmed_constraints_json = ?, locked_item_ids_json = ?,

                   avoid_poi_ids_json = ?, conversation_summary = ?,
                   recent_messages_json = ?, updated_at = ? WHERE session_id = ?""",
                (
                    values["status"],
                    _json(values["confirmed_constraints"]),
                    _json(values["locked_item_ids"]),
                    _json(values["avoid_poi_ids"]),
                    values["conversation_summary"],
                    _json(values["recent_messages"]),
                    now,
                    session_id,
                ),
            )
        return self.get_session(session_id)


    def create_change_request(
        self,
        *,
        session_id: str,
        operation: str,
        base_plan_version_id: Optional[str] = None,
        target_item_id: Optional[str] = None,
        feedback_text: str = "",
        derived_constraints: Optional[dict[str, Any]] = None,
        locked_item_ids: Optional[list[str]] = None,
        avoid_poi_ids: Optional[list[str]] = None,
        memory_policy: str = "session",
        requires_confirmation: bool = True,
        enforce_single_pending: bool = False,
        expected_requirement_revision: Optional[str] = None,
    ) -> ChangeRequest:
        session = self.get_session(session_id)
        base_plan_version_id = base_plan_version_id or session.current_plan_version_id
        if (
            base_plan_version_id is not None
            and session.current_plan_version_id is not None
            and base_plan_version_id != session.current_plan_version_id
        ):
            raise PlanVersionConflict("base plan version is not current")
        base_version = None
        if base_plan_version_id is not None:
            base_version = self.get_plan_version(base_plan_version_id)
            if base_version.session_id != session_id:
                raise PlanVersionConflict("base plan version belongs to another session")
        if operation == "replace_item":
            if not target_item_id:
                raise ValueError("replace_item requires target_item_id")
            timeline = base_version.plan.get("timeline", []) if base_version else []
            target_exists = any(
                isinstance(item, dict) and item.get("item_id") == target_item_id
                for item in timeline
            )
            if not target_exists:
                raise ValueError("target_item_id does not exist in base plan version")

        now = utc_now_iso()
        change = ChangeRequest(
            change_id=new_identifier("change"), session_id=session_id,
            operation=operation,  # type: ignore[arg-type]
            status=("pending_confirmation" if requires_confirmation else "confirmed"),
            base_plan_version_id=base_plan_version_id,
            target_item_id=target_item_id, feedback_text=feedback_text.strip(),
            derived_constraints=dict(derived_constraints or {}),
            locked_item_ids=list(dict.fromkeys(locked_item_ids or [])),
            avoid_poi_ids=list(dict.fromkeys(avoid_poi_ids or [])),
            memory_policy=memory_policy,  # type: ignore[arg-type]
            requires_confirmation=requires_confirmation,
            created_at=now, updated_at=now,
        )
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            latest = connection.execute(
                "SELECT * FROM planning_sessions WHERE session_id=?",
                (session_id,),
            ).fetchone()
            if expected_requirement_revision:
                self._check_requirement_revision(latest, expected_requirement_revision)
            if latest["current_plan_version_id"] != base_plan_version_id:
                raise PlanVersionConflict("base plan version is not current")
            if enforce_single_pending and latest["pending_change_id"]:
                pending = connection.execute(
                    "SELECT status FROM change_requests WHERE change_id=?", (latest["pending_change_id"],),
                ).fetchone()
                if pending and pending["status"] not in {"applied", "rejected", "cancelled"}:
                    raise PlanVersionConflict("请先处理当前待确认修改")
            connection.execute(
                """
                INSERT INTO change_requests (
                    change_id, session_id, base_plan_version_id, operation,
                    target_item_id, feedback_text, derived_constraints_json,
                    locked_item_ids_json, avoid_poi_ids_json, memory_policy,
                    requires_confirmation, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    change.change_id, session_id, base_plan_version_id, operation,
                    target_item_id, change.feedback_text,
                    _json(change.derived_constraints), _json(change.locked_item_ids),
                    _json(change.avoid_poi_ids), memory_policy,
                    int(requires_confirmation), change.status, now, now,
                ),
            )
            connection.execute(
                """UPDATE planning_sessions
                   SET pending_change_id = ?, status = ?, updated_at = ?
                   WHERE session_id = ?""",
                (change.change_id, "reviewing", now, session_id),
            )
            from app.models.requirement_snapshot import make_requirement_snapshot
            snapshot = make_requirement_snapshot(
                _loads(latest["original_request_json"], {}),
                _loads(latest["confirmed_constraints_json"], {}), change.derived_constraints,
            )
            connection.execute(
                "INSERT INTO planning_workflows(change_id,phase,checkpoint_json,updated_at) VALUES (?,?,?,?)",
                (change.change_id, "pending_confirmation", _json({"requirement_snapshot": snapshot}), now),
            )
        return change

    def get_change_request(self, change_id: str) -> ChangeRequest:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM change_requests WHERE change_id = ?",
                (change_id,),
            ).fetchone()
        if row is None:
            raise ChangeRequestNotFound(change_id)
        return self._change_from_row(row)

    def transition_change(self, change_id: str, target_status: str) -> ChangeRequest:
        now = utc_now_iso()
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM change_requests WHERE change_id=?", (change_id,)).fetchone()
            if row is None:
                raise ChangeRequestNotFound(change_id)
            current = self._change_from_row(row)
            validate_change_transition(current.status, target_status)
            connection.execute(
                "UPDATE change_requests SET status = ?, updated_at = ? WHERE change_id = ?",
                (target_status, now, change_id),
            )
            if target_status in {"applied", "rejected", "cancelled"}:
                connection.execute(
                    """UPDATE planning_sessions
                       SET pending_change_id = NULL, updated_at = ?
                       WHERE session_id = ? AND pending_change_id = ?""",
                    (now, current.session_id, change_id),
                )
        return self.get_change_request(change_id)

    def append_plan_version(
        self,
        *,
        session_id: str,
        plan: dict[str, Any],
        parent_version_id: Optional[str] = None,
        change_type: str = "initial_plan",
        change_reason: str = "",
        run_id: Optional[str] = None,
        expected_current_version_id: Optional[str] = None,
        expected_requirement_revision: Optional[str] = None,
    ) -> PlanVersion:
        plan_copy = json.loads(_json(plan))
        ensure_timeline_item_ids(plan_copy)
        now = utc_now_iso()
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """SELECT * FROM planning_sessions WHERE session_id = ?""",
                (session_id,),
            ).fetchone()
            if row is None:
                raise PlanningSessionNotFound(session_id)
            if expected_requirement_revision:
                self._check_requirement_revision(row, expected_requirement_revision)
            current_id = row["current_plan_version_id"]
            if expected_current_version_id == "__initial__":
                if current_id is not None:
                    raise PlanVersionConflict("首次规划已保存，请刷新查看当前方案")
                expected_current_version_id = None
            if expected_current_version_id is not None and current_id != expected_current_version_id:
                raise PlanVersionConflict("current plan changed before write")
            parent_version_id = parent_version_id or current_id
            version_number = int(row["current_plan_version"] or 0) + 1
            version = PlanVersion(
                version_id=new_identifier("version"), session_id=session_id,
                version_number=version_number,
                plan_id=str(plan_copy.get("plan_id") or ""), plan=plan_copy,
                parent_version_id=parent_version_id, change_type=change_type,
                change_reason=change_reason.strip(), run_id=run_id, created_at=now,
            )
            connection.execute(
                """
                INSERT INTO plan_versions (
                    version_id, session_id, version_number, plan_id,
                    parent_version_id, change_type, change_reason, run_id,
                    plan_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    version.version_id, session_id, version_number, version.plan_id,
                    parent_version_id, change_type, version.change_reason, run_id,
                    _json(plan_copy), now,
                ),
            )
            connection.execute(
                """UPDATE planning_sessions
                   SET current_plan_id = ?, current_plan_version_id = ?,
                       current_plan_version = ?, status = ?, updated_at = ?
                   WHERE session_id = ?""",
                (
                    version.plan_id, version.version_id, version_number,
                    "reviewing", now, session_id,
                ),
            )
        return version

    def get_plan_version(self, version_id: str) -> PlanVersion:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM plan_versions WHERE version_id = ?", (version_id,)
            ).fetchone()
        if row is None:
            raise PlanVersionConflict(f"unknown plan version: {version_id}")
        return self._version_from_row(row)

    def get_current_plan_version(self, session_id: str) -> Optional[PlanVersion]:
        session = self.get_session(session_id)
        if not session.current_plan_version_id:
            return None
        return self.get_plan_version(session.current_plan_version_id)

    def list_plan_versions(self, session_id: str) -> list[PlanVersion]:
        self.get_session(session_id)
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM plan_versions WHERE session_id = ? ORDER BY version_number ASC",
                (session_id,),
            ).fetchall()
        return [self._version_from_row(row) for row in rows]

    @staticmethod
    def _session_from_row(row: sqlite3.Row) -> PlanningSession:
        return PlanningSession(
            session_id=row["session_id"], user_id=row["user_id"], status=row["status"],
            original_request=_loads(row["original_request_json"], {}),
            confirmed_constraints=_loads(row["confirmed_constraints_json"], {}),
            locked_item_ids=_loads(row["locked_item_ids_json"], []),
            avoid_poi_ids=_loads(row["avoid_poi_ids_json"], []),
            pending_change_id=row["pending_change_id"], current_plan_id=row["current_plan_id"],
            current_plan_version_id=row["current_plan_version_id"],
            current_plan_version=int(row["current_plan_version"] or 0),
            conversation_summary=row["conversation_summary"],
            recent_messages=_loads(row["recent_messages_json"], []),
            created_at=row["created_at"], updated_at=row["updated_at"],
        )

    @staticmethod
    def _version_from_row(row: sqlite3.Row) -> PlanVersion:
        return PlanVersion(
            version_id=row["version_id"], session_id=row["session_id"],
            version_number=int(row["version_number"]), plan_id=row["plan_id"],
            plan=_loads(row["plan_json"], {}), parent_version_id=row["parent_version_id"],
            change_type=row["change_type"], change_reason=row["change_reason"],
            run_id=row["run_id"], created_at=row["created_at"],
        )

    @staticmethod
    def _change_from_row(row: sqlite3.Row) -> ChangeRequest:
        return ChangeRequest(
            change_id=row["change_id"], session_id=row["session_id"],
            operation=row["operation"], status=row["status"],
            base_plan_version_id=row["base_plan_version_id"],
            target_item_id=row["target_item_id"], feedback_text=row["feedback_text"],
            derived_constraints=_loads(row["derived_constraints_json"], {}),
            locked_item_ids=_loads(row["locked_item_ids_json"], []),
            avoid_poi_ids=_loads(row["avoid_poi_ids_json"], []),
            memory_policy=row["memory_policy"],
            requires_confirmation=bool(row["requires_confirmation"]),
            created_at=row["created_at"], updated_at=row["updated_at"],
        )


_store: Optional[PlanningSessionStore] = None
_store_lock = threading.Lock()


def _default_path() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "planning_sessions.sqlite3"


def get_planning_session_store() -> PlanningSessionStore:
    global _store
    if _store is None:
        with _store_lock:
            if _store is None:
                _store = PlanningSessionStore(_default_path())
    return _store


def shutdown_planning_session_store() -> None:
    global _store
    with _store_lock:
        _store = None
