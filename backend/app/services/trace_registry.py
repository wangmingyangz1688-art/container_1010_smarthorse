"""Request-scoped Trace registry and privacy-safe persistence.

设计边界（与项目既有观测契约一致）：

- 只接收 ``RunTrace.emit`` 已经脱敏后的事件，不参与节点编排；
- 落盘走独立 SQLite 文件与独立写线程，绝不阻塞 Planner 的 LLM/工具调用；
- 队列写满时只丢弃中间态事件，失败与终态事件永不丢弃；
- 对外投影只保留身份自由的标量字段（不含用户消息、POI 身份、地址、坐标）；
- 默认关闭；未显式注入 sink 的 RunTrace（评测、probe）不进入本注册表。
"""

from __future__ import annotations

import json
import queue
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

# 事件族：只有这些值可以进入注册表。
# 前四类是既有事件，viewer 事件是本次新增的、仍然不改变
# observability_summary() 的 node/llm/tool 计数口径。
STORED_EVENT_NAMES = frozenset(
    {
        # 既有：route 层
        "run_started",
        "run_completed",
        "run_exception",
        "planner_progress",
        # 既有：span 与节点诊断
        "span_started",
        "span_completed",
        "planning_context_evidence_collected",
        "constraint_shadow_completed",
        "planner_quality_checked",
        "repair_completed",
        "run_control_stopped",
        # 新增：viewer 事件族
        "node_started",
        "node_completed",
        "node_rejected",
        "run_state_changed",
        "planner_degraded",
        "run_finalized",
    }
)

# 摘要行专用事件名：由 RunTrace.finalize() 发出，标识一次运行的终态。
RUN_SUMMARY_EVENT = "run_finalized"

# 可以进入注册表 metadata 的键。任何不在此处的键都会被丢弃，
# 因此未来新增 trace 字段不会自动获得持久化权限。
STORED_METADATA_KEYS = frozenset(
    {
        "active_node",
        "attempt",
        "candidate_count",
        "completed_nodes",
        "duration_ms",
        "elapsed_ms",
        "error_category",
        "error_code",
        "error_codes",
        "event_type",
        "evidence_status",
        "execution_mode",
        "grounded_count",
        "invalid_coordinates_count",
        "issue_count",
        "kind",
        "llm_quality_enabled",
        "mapping_issue_codes",
        "mode",
        "node",
        "node_index",
        "node_name",
        "node_total",
        "observed_retries",
        "operation",
        "outcome",
        "parent_span_id",
        "parsed_count",
        "passed",
        "percent",
        "policy_version",
        "provider",
        "reason_code",
        "requirement_count",
        "retryable",
        "score",
        "scope",
        "selection_comparison_code",
        "selection_count",
        "selection_matches",
        "skipped_nodes",
        "solve_status",
        "source_counts",
        "span_id",
        "status",
        "step",
        "strategy",
        "timeout_seconds",
        "tool_error_code",
        "tool_error_detail",
        "total",
        "transport",
        "violation_codes",
        "warning_count",
    }
)

# 事件下允许出现的标识键：字符串且长度受限。
_STORED_IDENTIFIER_KEYS = frozenset({"run_id", "plan_id", "error_code", "component"})
_STRING_LIMIT = 120
_MAX_LIST_ITEMS = 30


class TraceRegistryError(RuntimeError):
    """注册表拒绝非法事件来源。"""


def _clip_string(value: str) -> Optional[str]:
    """只保留短字符串；超长或含控制字符的字符串直接丢弃。

    控制字符（含 NUL）通常意味着上游拼接了非结构化文本或供应商原始响应，
    这类内容不允许进入存储。
    """
    trimmed = value.strip()
    if not trimmed or len(trimmed) > _STRING_LIMIT:
        return None
    if any(ord(character) < 32 or ord(character) == 127 for character in trimmed):
        return None
    return trimmed


def _project_scalar(value: Any, *, depth: int) -> Any:
    """把标量投影为可存储值；容器只递归一层。"""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        return _clip_string(value)
    if depth >= 2:
        return None
    if isinstance(value, dict):
        return _project_mapping(value, depth=depth + 1)
    if isinstance(value, (list, tuple)):
        projected = [
            item
            for item in (
                _project_scalar(entry, depth=depth + 1)
                for entry in value[:_MAX_LIST_ITEMS]
            )
            if item is not None
        ]
        return projected or None
    return None


def _project_mapping(value: Dict[Any, Any], *, depth: int) -> Optional[dict]:
    """键名必须显式允许，值必须是安全标量；否则整块丢弃。"""
    projected: Dict[str, Any] = {}
    for raw_key, raw_value in value.items():
        key = str(raw_key)
        if key not in STORED_METADATA_KEYS:
            continue
        scalar = _project_scalar(raw_value, depth=depth)
        if scalar is not None:
            projected[key] = scalar
    return projected or None


def project_event(event: dict) -> Optional[dict]:
    """把一个已脱敏的 trace 事件投影为身份自由的存储行。

    返回 None 表示该事件不允许进入注册表。
    """
    event_name = event.get("event")
    if event_name not in STORED_EVENT_NAMES:
        return None

    stored: Dict[str, Any] = {
        "event": str(event_name),
        "component": _clip_string(str(event.get("component", ""))) or "unknown",
        "status": _clip_string(str(event.get("status", ""))) or "ok",
    }
    run_id = _clip_string(str(event.get("run_id", "")))
    if run_id:
        stored["run_id"] = run_id
    plan_id = _clip_string(str(event.get("plan_id", "")))
    if plan_id:
        stored["plan_id"] = plan_id
    error_code = _clip_string(str(event.get("error_code", "")))
    if error_code:
        stored["error_code"] = error_code

    for key in ("sequence",):
        value = event.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            stored[key] = value
    for key in ("timestamp",):
        value = event.get(key)
        if isinstance(value, str):
            clipped = _clip_string(value)
            if clipped:
                stored[key] = clipped
    for key in ("elapsed_ms", "duration_ms"):
        value = event.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            stored[key] = float(value)

    metadata = event.get("metadata")
    if isinstance(metadata, dict):
        projected = _project_mapping(metadata, depth=0)
        if projected:
            stored["metadata"] = projected
    return stored


@dataclass
class _RunAggregate:
    """一次运行的可查询摘要，落成一行而不是每次重新折叠事件。"""

    run_id: str
    started_at: str
    execution_mode: str = ""
    status: str = "running"
    final_event: str = ""
    error_code: str = ""
    plan_id: str = ""
    event_count: int = 0
    error_count: int = 0
    duration_ms: Optional[float] = None
    completed_nodes: List[str] = field(default_factory=list)
    updated_ms: float = 0.0


class TraceStore:
    """独立 SQLite 存储；单写线程批量落盘，读写互不阻塞。"""

    def __init__(
        self,
        db_path: Path,
        *,
        max_runs: int = 200,
        max_events_per_run: int = 2000,
        queue_size: int = 4096,
        auto_archive_enabled: bool = True,
        archive_export_enabled: bool = True,
        archive_path: Optional[Path] = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.max_runs = max(1, int(max_runs))
        self.max_events_per_run = max(1, int(max_events_per_run))
        # 两个开关刻意分开，避免"关掉导出"被误解为"关掉保留策略"：
        # - auto_archive_enabled：收尾后是否自动检查保留上限（测试与手动管理时关闭）
        # - archive_export_enabled：归档前是否先把整段运行导出为 JSONL
        self.auto_archive_enabled = bool(auto_archive_enabled)
        self.archive_export_enabled = bool(archive_export_enabled)
        # 归档默认与被观测的数据库同目录，便于一起备份与迁移。
        self.archive_path = Path(archive_path) if archive_path else (
            self.db_path.parent / "trace-archive.jsonl"
        )
        self._archive_lock = threading.Lock()
        self._queue: "queue.Queue[Optional[Tuple[str, Optional[dict]]]]" = (
            queue.Queue(maxsize=max(64, int(queue_size)))
        )
        self._dropped_events = 0
        self._dropped_lock = threading.Lock()
        self._counter_lock = threading.Lock()
        self._enqueued = 0
        self._processed = 0
        self._closed = threading.Event()
        self._writer: Optional[threading.Thread] = None
        self._writer_lock = threading.Lock()
        self._init_db()

    # -- 生命周期 ---------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        """WAL + busy_timeout：与 activity_memory.db 的默认连接方式隔离。"""
        connection = sqlite3.connect(
            self.db_path,
            timeout=1.0,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=NORMAL")
        connection.execute("PRAGMA busy_timeout=1000")
        return connection

    def _init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS trace_runs (
                    run_id TEXT PRIMARY KEY,
                    started_at TEXT NOT NULL,
                    execution_mode TEXT DEFAULT '',
                    status TEXT DEFAULT 'running',
                    final_event TEXT DEFAULT '',
                    error_code TEXT DEFAULT '',
                    plan_id TEXT DEFAULT '',
                    event_count INTEGER DEFAULT 0,
                    error_count INTEGER DEFAULT 0,
                    duration_ms REAL,
                    completed_nodes_json TEXT DEFAULT '[]',
                    updated_ms REAL DEFAULT 0,
                    archived_at TEXT DEFAULT NULL
                );
                CREATE TABLE IF NOT EXISTS trace_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    sequence INTEGER,
                    timestamp TEXT DEFAULT '',
                    elapsed_ms REAL,
                    event TEXT NOT NULL,
                    component TEXT DEFAULT '',
                    status TEXT DEFAULT 'ok',
                    error_code TEXT DEFAULT '',
                    duration_ms REAL,
                    metadata_json TEXT DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS idx_trace_events_run
                    ON trace_events(run_id, sequence);
                CREATE INDEX IF NOT EXISTS idx_trace_runs_started
                    ON trace_runs(started_at DESC);
                """
            )
            self._migrate_schema(connection)

    def _migrate_schema(self, connection: sqlite3.Connection) -> None:
        """把既有库升级到当前 schema。

        观测存储必须容忍"先有旧库、后有新列"：`CREATE TABLE IF NOT EXISTS`
        不会给已存在的表补列，于是运行到新代码时 `SELECT ... archived_at`
        会直接抛 `OperationalError`，整个只读接口变成 500。这里用幂等迁移
        处理，保证老库能继续用而无需人工删库（项目对删除有明确约束）。
        """
        columns = {
            str(row["name"])
            for row in connection.execute("PRAGMA table_info(trace_runs)")
        }
        if columns and "archived_at" not in columns:
            connection.execute(
                "ALTER TABLE trace_runs ADD COLUMN archived_at TEXT DEFAULT NULL"
            )
        events_columns = {
            str(row["name"])
            for row in connection.execute("PRAGMA table_info(trace_events)")
        }
        if events_columns and "duration_ms" not in events_columns:
            connection.execute(
                "ALTER TABLE trace_events ADD COLUMN duration_ms REAL"
            )
        # 归档列可能是刚补上的，索引要在这之后建
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_trace_runs_archived "
            "ON trace_runs(archived_at)"
        )

    def _ensure_writer(self) -> None:
        if self._writer is not None and self._writer.is_alive():
            return
        with self._writer_lock:
            if self._writer is not None and self._writer.is_alive():
                return
            self._writer = threading.Thread(
                target=self._drain_forever,
                name="smart-horse-trace-writer",
                daemon=True,
            )
            self._writer.start()

    # -- 写入 -------------------------------------------------------------

    def publish(self, event: dict) -> bool:
        """RunTrace sink：只做投影与入队，不做磁盘 I/O。

        既接受单条事件，也接受 ``RunTrace.finalize()`` 的摘要行。
        队列写满时中间态事件被丢弃并计数；失败与终态事件改为同步补写，
        保证“为排查而存的存储”不会丢掉排查所需的事件。
        """
        if isinstance(event, dict) and event.get("kind") == "run_summary":
            self.publish_summary(event)
            return True
        stored = project_event(event)
        if stored is None:
            return False
        self._ensure_writer()
        try:
            self._queue.put_nowait(("event", stored))
            with self._counter_lock:
                self._enqueued += 1
            return True
        except queue.Full:
            if _is_critical(stored):
                self._write_direct(stored)
                return True
            with self._dropped_lock:
                self._dropped_events += 1
            return False

    def publish_summary(self, summary: Any) -> None:
        """写入一次运行的摘要行；接受 ``_RunAggregate`` 或 summary dict。"""
        row = (
            _aggregate_to_row(summary)
            if isinstance(summary, _RunAggregate)
            else dict(summary)
        )
        self._ensure_writer()
        try:
            self._queue.put_nowait(("run", row))
            with self._counter_lock:
                self._enqueued += 1
        except queue.Full:
            self._write_direct_run(row)
        self.request_archive()

    def request_archive(self) -> None:
        """运行收尾后请求一次保留检查；实际归档在写线程内完成，不阻塞请求。"""
        if not self.auto_archive_enabled:
            return
        self._ensure_writer()
        try:
            self._queue.put_nowait(("archive", None))
            with self._counter_lock:
                self._enqueued += 1
        except queue.Full:
            pass

    def flush(self, timeout: float = 5.0) -> bool:
        """等待所有已入队项真正落盘。

        不能只看 ``unfinished_tasks``：写线程以 ``get(timeout=...)`` 阻塞取队列，
        元素被取走但尚未执行 ``task_done()`` 时该计数仍为 0，会造成"跑完立刻查"
        的误判。因此以已入队总数与已处理总数对齐为准。
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._counter_lock:
                settled = self._processed == self._enqueued
            if settled:
                return True
            time.sleep(0.005)
        with self._counter_lock:
            return self._processed == self._enqueued

    def close(self, timeout: float = 5.0) -> None:
        if self._closed.is_set():
            return
        self.flush(timeout=timeout)
        self._closed.set()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        writer = self._writer
        if writer is not None and writer.is_alive():
            writer.join(timeout=timeout)

    @property
    def dropped_event_count(self) -> int:
        with self._dropped_lock:
            return self._dropped_events

    # -- 写线程 -----------------------------------------------------------

    def _drain_forever(self) -> None:
        while True:
            try:
                item = self._queue.get(timeout=0.5)
            except queue.Empty:
                if self._closed.is_set():
                    return
                continue
            try:
                if item is None:
                    return
                kind, payload = item
                if kind == "event":
                    self._write_batch([payload])
                elif kind == "run":
                    self._write_direct_run(payload)
                elif kind == "archive":
                    self._run_archive(export=self.archive_export_enabled)
            except Exception:
                # 观测通道不得影响规划：落盘失败只放弃该批。
                pass
            finally:
                with self._counter_lock:
                    self._processed += 1
                self._queue.task_done()

    def _write_batch(self, rows: Iterable[dict]) -> None:
        rows = [row for row in rows if row]
        if not rows:
            return
        with self._connect() as connection:
            connection.execute("BEGIN")
            for row in rows:
                if self._exceeds_event_limit(connection, row):
                    continue
                self._apply_event(connection, row)
            connection.execute("COMMIT")

    def _exceeds_event_limit(
        self,
        connection: sqlite3.Connection,
        row: dict,
    ) -> bool:
        """单次运行的事件上限。

        上限只约束中间态事件：失败与终态事件永远写入，因为"为排查而存的
        存储"丢掉排查所需的事件就失去意义。被丢弃的中间态在这里计数，
        与队列压力导致的丢弃分开统计。
        """
        if _is_critical(row) or _is_terminal_event(row.get("event")):
            return False
        run_id = row.get("run_id")
        if not run_id:
            return False
        stored = connection.execute(
            "SELECT event_count FROM trace_runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        if stored is None:
            return False
        if int(stored["event_count"] or 0) < self.max_events_per_run:
            return False
        with self._dropped_lock:
            self._dropped_events += 1
        return True

    def _write_direct(self, row: dict) -> None:
        try:
            self._write_batch([row])
        except Exception:
            pass

    def _apply_event(self, connection: sqlite3.Connection, row: dict) -> None:
        run_id = row.get("run_id") or "unknown"
        sequence = row.get("sequence")
        connection.execute(
            """
            INSERT INTO trace_events (
                run_id, sequence, timestamp, elapsed_ms,
                event, component, status, error_code, duration_ms, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                sequence if isinstance(sequence, int) else None,
                row.get("timestamp", ""),
                row.get("elapsed_ms"),
                row.get("event", ""),
                row.get("component", ""),
                row.get("status", "ok"),
                row.get("error_code", ""),
                row.get("duration_ms"),
                json.dumps(row.get("metadata") or {}, ensure_ascii=False),
            ),
        )
        existing = connection.execute(
            "SELECT event_count, error_count, started_at, completed_nodes_json, "
            "execution_mode, plan_id FROM trace_runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        is_error = row.get("status") in {"error", "degraded"} and not _is_terminal_event(
            row.get("event")
        )
        if existing is None:
            connection.execute(
                """
                INSERT INTO trace_runs (
                    run_id, started_at, execution_mode, status, final_event,
                    error_code, plan_id, event_count, error_count, duration_ms,
                    completed_nodes_json, updated_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    row.get("timestamp", "") or _now_iso(),
                    _mode_of(row),
                    _status_of(row.get("event", ""), row.get("status", "")),
                    row.get("event", ""),
                    row.get("error_code", ""),
                    row.get("plan_id", ""),
                    1,
                    1 if is_error else 0,
                    row.get("duration_ms"),
                    json.dumps(_completed_nodes_of(row), ensure_ascii=False),
                    time.time(),
                ),
            )
            return

        completed_nodes = _completed_nodes_of(row) or _load_nodes(existing)
        connection.execute(
            """
            UPDATE trace_runs SET
                execution_mode = COALESCE(NULLIF(?, ''), execution_mode),
                status = ?,
                final_event = ?,
                error_code = ?,
                plan_id = COALESCE(NULLIF(?, ''), plan_id),
                event_count = event_count + 1,
                error_count = error_count + ?,
                duration_ms = COALESCE(?, duration_ms),
                completed_nodes_json = ?,
                updated_ms = ?
            WHERE run_id = ?
            """,
            (
                _mode_of(row),
                _status_of(row.get("event", ""), row.get("status", "")),
                row.get("event", ""),
                row.get("error_code", ""),
                row.get("plan_id", ""),
                1 if is_error else 0,
                row.get("duration_ms"),
                json.dumps(completed_nodes, ensure_ascii=False),
                time.time(),
                run_id,
            ),
        )

    def _write_direct_run(self, row: dict) -> None:
        try:
            with self._connect() as connection:
                existing = connection.execute(
                    "SELECT run_id FROM trace_runs WHERE run_id = ?",
                    (row["run_id"],),
                ).fetchone()
                if existing is None:
                    connection.execute(
                        """
                        INSERT INTO trace_runs (
                            run_id, started_at, execution_mode, status,
                            final_event, error_code, plan_id, event_count,
                            error_count, duration_ms, completed_nodes_json, updated_ms
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            row["run_id"],
                            row.get("started_at") or _now_iso(),
                            row.get("execution_mode", ""),
                            row.get("status", "running"),
                            row.get("final_event", ""),
                            row.get("error_code", ""),
                            row.get("plan_id", ""),
                            row.get("event_count", 0),
                            row.get("error_count", 0),
                            row.get("duration_ms"),
                            json.dumps(row.get("completed_nodes") or [], ensure_ascii=False),
                            time.time(),
                        ),
                    )
                else:
                    connection.execute(
                        """
                        UPDATE trace_runs SET
                            execution_mode = COALESCE(NULLIF(?, ''), execution_mode),
                            status = ?, final_event = ?, error_code = ?,
                            plan_id = COALESCE(NULLIF(?, ''), plan_id),
                            duration_ms = COALESCE(?, duration_ms),
                            completed_nodes_json = ?, updated_ms = ?
                        WHERE run_id = ?
                        """,
                        (
                            row.get("execution_mode", ""),
                            row.get("status", "running"),
                            row.get("final_event", ""),
                            row.get("error_code", ""),
                            row.get("plan_id", ""),
                            row.get("duration_ms"),
                            json.dumps(row.get("completed_nodes") or [], ensure_ascii=False),
                            time.time(),
                            row["run_id"],
                        ),
                    )
        except Exception:
            pass

    # -- 读取（供只读 API 使用） ------------------------------------------

    def list_runs(
        self,
        limit: int = 50,
        offset: int = 0,
        *,
        include_archived: bool = False,
    ) -> List[dict]:
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        archived_clause = "" if include_archived else "WHERE archived_at IS NULL"
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT run_id, started_at, execution_mode, status, final_event,
                       error_code, plan_id, event_count, error_count, duration_ms,
                       completed_nodes_json, archived_at
                FROM trace_runs
                {archived_clause}
                ORDER BY started_at DESC, updated_ms DESC
                LIMIT ? OFFSET ?
                """,
                (limit, offset),
            ).fetchall()
        return [_run_row_to_dict(row) for row in rows]

    def get_run(self, run_id: str) -> Optional[dict]:
        with self._connect() as connection:
            run_row = connection.execute(
                "SELECT * FROM trace_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if run_row is None:
                return None
            event_rows = connection.execute(
                """
                SELECT sequence, timestamp, elapsed_ms, event, component,
                       status, error_code, duration_ms, metadata_json
                FROM trace_events
                WHERE run_id = ?
                ORDER BY COALESCE(sequence, 0) ASC, id ASC
                """,
                (run_id,),
            ).fetchall()
        payload = _run_row_to_dict(run_row)
        payload["events"] = [_event_row_to_dict(row) for row in event_rows]
        return payload

    def get_events_after(self, run_id: str, after_sequence: int = 0) -> List[dict]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT sequence, timestamp, elapsed_ms, event, component,
                       status, error_code, duration_ms, metadata_json
                FROM trace_events
                WHERE run_id = ? AND COALESCE(sequence, 0) > ?
                ORDER BY COALESCE(sequence, 0) ASC, id ASC
                """,
                (run_id, max(0, int(after_sequence))),
            ).fetchall()
        return [_event_row_to_dict(row) for row in rows]

    def apply_run_limit(self) -> int:
        """兼容入口：只标记归档，不导出。"""
        with self._archive_lock:
            return self._run_archive(export=False)

    def archive_runs(self, *, export: Optional[bool] = None) -> int:
        """超出保留上限时归档最老的运行：可选先导出为 JSONL，再标记 archived_at。

        任何情况下都不执行 DELETE，原始事件始终留在库里，审计与人工清理
        由管理员显式决定。
        """
        with self._archive_lock:
            return self._run_archive(
                export=(
                    self.archive_export_enabled if export is None else bool(export)
                )
            )

    def _run_archive(self, *, export: bool) -> int:
        with self._connect() as connection:
            total = connection.execute(
                "SELECT COUNT(*) FROM trace_runs WHERE archived_at IS NULL"
            ).fetchone()[0]
            excess = int(total) - self.max_runs
            if excess <= 0:
                return 0
            stale = connection.execute(
                """
                SELECT run_id FROM trace_runs
                WHERE archived_at IS NULL
                ORDER BY started_at ASC, updated_ms ASC
                LIMIT ?
                """,
                (excess,),
            ).fetchall()
            run_ids = [row["run_id"] for row in stale]

        exported = 0
        if export and run_ids:
            exported = self._export_runs(run_ids)
            if exported < len(run_ids):
                # 导出未完整成功：只归档已成功落盘的那些，避免留下"已归档但没归档文件"的空洞。
                run_ids = run_ids[:exported]

        if not run_ids:
            return 0

        with self._connect() as connection:
            connection.execute("BEGIN")
            for run_id in run_ids:
                connection.execute(
                    "UPDATE trace_runs SET archived_at = ? WHERE run_id = ?",
                    (_now_iso(), run_id),
                )
            connection.execute("COMMIT")
        return len(run_ids)

    def _export_runs(self, run_ids: List[str]) -> int:
        """把整段运行（摘要 + 全部事件）以一行一个 JSON 追加到归档文件。"""
        try:
            self.archive_path.parent.mkdir(parents=True, exist_ok=True)
            with self.archive_path.open("a", encoding="utf-8") as handle:
                exported = 0
                for run_id in run_ids:
                    payload = self.get_run(run_id)
                    if payload is None:
                        continue
                    payload["archived_at"] = _now_iso()
                    handle.write(
                        json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n"
                    )
                    exported += 1
                handle.flush()
            return exported
        except OSError:
            return 0

    def purge_archived_runs(self) -> int:
        """显式清理：删除已归档的运行及其事件。仅供管理员手动调用。

        这是本模块唯一会删除数据的入口，且只作用于已导出归档的运行。
        """
        with self._archive_lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT run_id FROM trace_runs WHERE archived_at IS NOT NULL"
            ).fetchall()
            run_ids = [row["run_id"] for row in rows]
            if not run_ids:
                return 0
            connection.execute("BEGIN")
            for run_id in run_ids:
                connection.execute(
                    "DELETE FROM trace_events WHERE run_id = ?", (run_id,)
                )
                connection.execute(
                    "DELETE FROM trace_runs WHERE run_id = ?", (run_id,)
                )
            connection.execute("COMMIT")
        return len(run_ids)

    def delete_runs(self, run_ids: Iterable[str]) -> int:
        """按 run_id 精确删除运行及其事件。

        只用于显式、指定目标的清理（例如移除测试产生的伪造运行），
        **不参与任何自动轮转**——自动路径只做归档标记，永不删除。
        返回真正删掉的运行数。
        """
        targets = [str(run_id) for run_id in run_ids if str(run_id).strip()]
        if not targets:
            return 0
        deleted = 0
        with self._archive_lock, self._connect() as connection:
            connection.execute("BEGIN")
            for run_id in targets:
                existing = connection.execute(
                    "SELECT run_id FROM trace_runs WHERE run_id = ?",
                    (run_id,),
                ).fetchone()
                if existing is None:
                    continue
                connection.execute(
                    "DELETE FROM trace_events WHERE run_id = ?", (run_id,)
                )
                connection.execute(
                    "DELETE FROM trace_runs WHERE run_id = ?", (run_id,)
                )
                deleted += 1
            connection.execute("COMMIT")
        return deleted


def _is_terminal_event(event_name: Any) -> bool:
    """终态事件描述"这次运行结束了"，不是"又发生了一个错误"。"""
    return event_name in {
        "run_started",
        "run_completed",
        "run_finalized",
    }


def _is_critical(row: dict) -> bool:
    """失败与终态事件不允许因为队列压力消失。"""
    if row.get("status") in {"error", "degraded"}:
        return True
    return row.get("event") in {
        "run_completed",
        "run_exception",
        "run_control_stopped",
        "run_finalized",
        "planner_degraded",
    }


def _mode_of(row: dict) -> str:
    metadata = row.get("metadata") or {}
    mode = metadata.get("execution_mode") or metadata.get("mode")
    return mode if isinstance(mode, str) else ""


def _completed_nodes_of(row: dict) -> List[str]:
    metadata = row.get("metadata") or {}
    nodes = metadata.get("completed_nodes")
    if isinstance(nodes, list):
        return [str(node) for node in nodes if isinstance(node, str)]
    return []


def _load_nodes(existing: sqlite3.Row) -> List[str]:
    try:
        stored = json.loads(existing["completed_nodes_json"] or "[]")
    except (TypeError, ValueError):
        return []
    return [str(node) for node in stored if isinstance(node, str)]


def _status_of(event_name: str, status: str) -> str:
    if event_name == "run_exception" or status == "error":
        return "error"
    if event_name == "run_completed":
        return "degraded" if status == "degraded" else "success"
    if event_name == "run_control_stopped":
        return "degraded"
    if event_name == "run_finalized":
        return status or "success"
    return "running"


def _run_row_to_dict(row: sqlite3.Row) -> dict:
    try:
        completed_nodes = json.loads(row["completed_nodes_json"] or "[]")
    except (TypeError, ValueError):
        completed_nodes = []
    try:
        archived_at = row["archived_at"] or ""
    except (IndexError, KeyError):
        archived_at = ""
    return {
        "run_id": row["run_id"],
        "started_at": row["started_at"],
        "execution_mode": row["execution_mode"] or "",
        "status": row["status"] or "running",
        "final_event": row["final_event"] or "",
        "error_code": row["error_code"] or "",
        "plan_id": row["plan_id"] or "",
        "event_count": int(row["event_count"] or 0),
        "error_count": int(row["error_count"] or 0),
        "duration_ms": row["duration_ms"],
        "completed_nodes": completed_nodes,
        "archived": bool(archived_at),
        "archived_at": archived_at,
    }


def _event_row_to_dict(row: sqlite3.Row) -> dict:
    try:
        metadata = json.loads(row["metadata_json"] or "{}")
    except (TypeError, ValueError):
        metadata = {}
    return {
        "sequence": row["sequence"],
        "timestamp": row["timestamp"] or "",
        "elapsed_ms": row["elapsed_ms"],
        "event": row["event"],
        "component": row["component"] or "",
        "status": row["status"] or "ok",
        "error_code": row["error_code"] or "",
        "duration_ms": row["duration_ms"],
        "metadata": metadata,
    }


def _aggregate_to_row(aggregate: _RunAggregate) -> dict:
    return {
        "run_id": aggregate.run_id,
        "started_at": aggregate.started_at,
        "execution_mode": aggregate.execution_mode,
        "status": aggregate.status,
        "final_event": aggregate.final_event,
        "error_code": aggregate.error_code,
        "plan_id": aggregate.plan_id,
        "event_count": aggregate.event_count,
        "error_count": aggregate.error_count,
        "duration_ms": aggregate.duration_ms,
        "completed_nodes": list(aggregate.completed_nodes),
    }


def _now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


_store: Optional[TraceStore] = None
_store_lock = threading.Lock()


def get_trace_store() -> TraceStore:
    """进程级单例；由 FastAPI shutdown 显式关闭。"""
    global _store
    with _store_lock:
        if _store is None:
            from ..config import get_settings

            settings = get_settings()
            _store = TraceStore(
                _default_db_path(),
                max_runs=settings.trace_viewer_max_runs,
                max_events_per_run=settings.trace_viewer_max_events_per_run,
                archive_export_enabled=settings.trace_viewer_archive_enabled,
            )
        return _store


def _default_db_path() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "trace_viewer.db"


def shutdown_trace_store() -> None:
    global _store
    with _store_lock:
        store, _store = _store, None
    if store is not None:
        store.close()


def reset_trace_store_for_tests() -> None:
    global _store
    with _store_lock:
        store, _store = _store, None
    if store is not None:
        store.close()
