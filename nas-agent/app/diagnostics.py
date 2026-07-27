from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class DiagnosticsStore:
    """Small, thread-safe SQLite event store for NAS-side troubleshooting."""

    def __init__(self, data_dir: Path, retention_days: int = 14):
        data_dir.mkdir(parents=True, exist_ok=True)
        self.path = data_dir / "diagnostics.sqlite3"
        self.retention_days = retention_days
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._create_schema()
        self.prune()

    def _create_schema(self) -> None:
        with self._lock, self._db:
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    connected_at TEXT NOT NULL,
                    disconnected_at TEXT,
                    client_ip TEXT NOT NULL DEFAULT '',
                    user_agent TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'esp',
                    display_name TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'connected',
                    utterance_count INTEGER NOT NULL DEFAULT 0,
                    audio_bytes INTEGER NOT NULL DEFAULT 0,
                    last_latency_ms INTEGER,
                    last_error TEXT
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    session_id TEXT,
                    level TEXT NOT NULL,
                    category TEXT NOT NULL,
                    message TEXT NOT NULL,
                    details_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS idx_events_timestamp
                    ON events(timestamp DESC);
                CREATE INDEX IF NOT EXISTS idx_events_session
                    ON events(session_id, timestamp DESC);
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'completed',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    FOREIGN KEY(session_id) REFERENCES sessions(id)
                );
                CREATE INDEX IF NOT EXISTS idx_messages_session
                    ON messages(session_id, id ASC);
                """
            )
            # Existing installations predate source/display_name. SQLite has no
            # ADD COLUMN IF NOT EXISTS, so migrate by inspecting the table.
            columns = {
                row["name"]
                for row in self._db.execute("PRAGMA table_info(sessions)").fetchall()
            }
            if "source" not in columns:
                self._db.execute(
                    "ALTER TABLE sessions ADD COLUMN source TEXT NOT NULL DEFAULT 'esp'"
                )
            if "display_name" not in columns:
                self._db.execute(
                    "ALTER TABLE sessions ADD COLUMN display_name TEXT NOT NULL DEFAULT ''"
                )

    def start_session(
        self,
        session_id: str,
        client_ip: str = "",
        user_agent: str = "",
        source: str = "esp",
        display_name: str = "",
    ) -> None:
        source = source if source in {"esp", "admin_simulator"} else "unknown"
        with self._lock, self._db:
            self._db.execute(
                """
                INSERT OR REPLACE INTO sessions
                    (
                        id, connected_at, client_ip, user_agent,
                        source, display_name, status
                    )
                VALUES (?, ?, ?, ?, ?, ?, 'connected')
                """,
                (
                    session_id,
                    _now(),
                    client_ip,
                    user_agent[:300],
                    source,
                    display_name[:160],
                ),
            )
        message = "后台模拟会话已创建" if source == "admin_simulator" else "设备已连接"
        self.record_event(session_id, "info", "connection", message)

    def finish_session(self, session_id: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                """
                UPDATE sessions
                SET disconnected_at = ?, status = 'disconnected'
                WHERE id = ?
                """,
                (_now(), session_id),
            )
        self.record_event(session_id, "info", "connection", "设备已断开")

    def record_message(
        self,
        session_id: str,
        role: str,
        content: str,
        *,
        status: str = "completed",
        metadata: dict[str, Any] | None = None,
    ) -> int:
        if role not in {"user", "assistant", "system", "tool"}:
            raise ValueError(f"Unsupported conversation role: {role}")
        content = content.strip()
        if not content:
            raise ValueError("Conversation message cannot be empty")
        payload = json.dumps(metadata or {}, ensure_ascii=False, default=str)
        with self._lock, self._db:
            session_exists = self._db.execute(
                "SELECT 1 FROM sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
            if session_exists is None:
                raise KeyError(f"Unknown session: {session_id}")
            cursor = self._db.execute(
                """
                INSERT INTO messages
                    (session_id, timestamp, role, content, status, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    _now(),
                    role,
                    content,
                    status[:40],
                    payload,
                ),
            )
            return int(cursor.lastrowid)

    def record_utterance(
        self,
        session_id: str,
        audio_bytes: int,
        latency_ms: int,
        transcript: str | None = None,
        answer: str | None = None,
    ) -> None:
        with self._lock, self._db:
            self._db.execute(
                """
                UPDATE sessions
                SET utterance_count = utterance_count + 1,
                    audio_bytes = audio_bytes + ?,
                    last_latency_ms = ?
                WHERE id = ?
                """,
                (audio_bytes, latency_ms, session_id),
            )
        details: dict[str, Any] = {
            "audio_bytes": audio_bytes,
            "latency_ms": latency_ms,
        }
        if transcript is not None:
            details["transcript"] = transcript
        if answer is not None:
            details["answer"] = answer
        self.record_event(
            session_id,
            "info",
            "response",
            "语音响应已完成",
            details,
        )

    def record_error(self, session_id: str | None, message: str) -> None:
        safe_message = message[:1000]
        if session_id:
            with self._lock, self._db:
                self._db.execute(
                    "UPDATE sessions SET last_error = ? WHERE id = ?",
                    (safe_message, session_id),
                )
        self.record_event(session_id, "error", "runtime", safe_message)

    def record_event(
        self,
        session_id: str | None,
        level: str,
        category: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        payload = json.dumps(details or {}, ensure_ascii=False, default=str)
        with self._lock, self._db:
            self._db.execute(
                """
                INSERT INTO events
                    (timestamp, session_id, level, category, message, details_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (_now(), session_id, level, category, message[:1000], payload),
            )

    def overview(self) -> dict[str, int]:
        with self._lock:
            row = self._db.execute(
                """
                SELECT
                    COUNT(*) AS total_sessions,
                    COALESCE(
                        SUM(CASE WHEN status = 'connected' THEN 1 ELSE 0 END),
                        0
                    )
                        AS active_sessions,
                    COALESCE(SUM(utterance_count), 0) AS total_utterances,
                    COALESCE(SUM(audio_bytes), 0) AS total_audio_bytes
                FROM sessions
                """
            ).fetchone()
            errors = self._db.execute(
                "SELECT COUNT(*) FROM events WHERE level = 'error'"
            ).fetchone()[0]
        return {
            "total_sessions": row["total_sessions"],
            "active_sessions": row["active_sessions"],
            "total_utterances": row["total_utterances"],
            "total_audio_bytes": row["total_audio_bytes"],
            "total_errors": errors,
        }

    def sessions(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                """
                SELECT
                    sessions.*,
                    (
                        SELECT COUNT(*)
                        FROM messages
                        WHERE messages.session_id = sessions.id
                    ) AS message_count,
                    (
                        SELECT content
                        FROM messages
                        WHERE messages.session_id = sessions.id
                        ORDER BY messages.id DESC
                        LIMIT 1
                    ) AS last_message,
                    (
                        SELECT timestamp
                        FROM messages
                        WHERE messages.session_id = sessions.id
                        ORDER BY messages.id DESC
                        LIMIT 1
                    ) AS last_message_at
                FROM sessions
                ORDER BY COALESCE(last_message_at, connected_at) DESC
                LIMIT ?
                """,
                (min(max(limit, 1), 200),),
            ).fetchall()
        return [dict(row) for row in rows]

    def messages(
        self,
        session_id: str,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                """
                SELECT *
                FROM messages
                WHERE session_id = ?
                ORDER BY id ASC
                LIMIT ?
                """,
                (session_id, min(max(limit, 1), 1000)),
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["metadata"] = json.loads(item.pop("metadata_json"))
            result.append(item)
        return result

    def session(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
        return dict(row) if row else None

    def events(
        self,
        limit: int = 100,
        level: str | None = None,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM events"
        params: list[Any] = []
        if level:
            query += " WHERE level = ?"
            params.append(level)
        query += " ORDER BY timestamp DESC LIMIT ?"
        params.append(min(max(limit, 1), 500))
        with self._lock:
            rows = self._db.execute(query, params).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["details"] = json.loads(item.pop("details_json"))
            result.append(item)
        return result

    def prune(self) -> None:
        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=max(self.retention_days, 1))
        ).isoformat()
        with self._lock, self._db:
            self._db.execute("DELETE FROM events WHERE timestamp < ?", (cutoff,))
            expired = [
                row[0]
                for row in self._db.execute(
                    """
                    SELECT id FROM sessions
                    WHERE connected_at < ? AND status != 'connected'
                    """,
                    (cutoff,),
                ).fetchall()
            ]
            if expired:
                placeholders = ",".join("?" for _ in expired)
                self._db.execute(
                    f"DELETE FROM messages WHERE session_id IN ({placeholders})",
                    expired,
                )
            self._db.execute(
                """
                DELETE FROM sessions
                WHERE connected_at < ? AND status != 'connected'
                """,
                (cutoff,),
            )

    def close(self) -> None:
        with self._lock:
            self._db.close()
