"""SQLite-backed storage and retrieval for TopPet long-term memory."""

from __future__ import annotations

import json
import math
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


SCHEMA_VERSION = 2
GLOBAL_SCOPE = "user_global"
_TYPE_TOPIC_HINTS: dict[str, tuple[str, ...]] = {
    "preference": ("吃", "喝", "食物", "饮料", "菜", "饭", "推荐", "喜欢", "讨厌"),
    "interest": ("爱好", "兴趣", "喜欢", "玩", "周末"),
    "habit": ("习惯", "每天", "平时", "通常", "总是", "作息"),
    "profile_trait": ("性格", "脾气", "我是怎样", "了解我"),
    "event": ("最近", "上次", "昨天", "今天", "发生", "进展", "怎么样"),
    "relationship": ("我们", "你记得", "还记得", "内部梗", "以前"),
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_value(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("summary", "")
    text = str(value or "").strip().casefold()
    return re.sub(r"[\s，。！？、；：,.!?;:'\"“”‘’（）()\[\]【】_-]+", "", text)


@dataclass(frozen=True)
class MemoryItem:
    id: int
    scope: str
    memory_type: str
    memory_key: str
    value: Any
    summary: str
    confidence: float
    importance: float
    evidence_text: str
    source_turn_id: str
    created_at: str
    updated_at: str
    last_confirmed_at: str
    expires_at: str | None
    access_count: int
    last_accessed_at: str | None
    sensitive: bool = False


class MemoryStore:
    """Small local memory database using one connection per operation."""

    def __init__(self, database_path: str | Path):
        self.database_path = str(Path(database_path))
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self.fts_enabled = False
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=3.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 3000")
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS memory_metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS memory_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL,
                    memory_type TEXT NOT NULL,
                    memory_key TEXT NOT NULL,
                    value_json TEXT NOT NULL,
                    normalized_value TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    confidence REAL NOT NULL DEFAULT 1.0,
                    importance REAL NOT NULL DEFAULT 0.5,
                    status TEXT NOT NULL DEFAULT 'active',
                    evidence_text TEXT NOT NULL DEFAULT '',
                    source_turn_id TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_confirmed_at TEXT NOT NULL,
                    expires_at TEXT,
                    access_count INTEGER NOT NULL DEFAULT 0,
                    last_accessed_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_memory_active_scope
                    ON memory_items(status, scope, memory_type, memory_key);
                CREATE INDEX IF NOT EXISTS idx_memory_normalized
                    ON memory_items(scope, memory_key, normalized_value, status);

                CREATE TABLE IF NOT EXISTS memory_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    memory_id INTEGER,
                    action TEXT NOT NULL,
                    old_value_json TEXT,
                    new_value_json TEXT,
                    evidence_text TEXT NOT NULL DEFAULT '',
                    source_turn_id TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(memory_id) REFERENCES memory_items(id)
                );

                CREATE TABLE IF NOT EXISTS legacy_memory_imports (
                    source_path TEXT NOT NULL,
                    character_id TEXT NOT NULL,
                    imported_at TEXT NOT NULL,
                    PRIMARY KEY(source_path, character_id)
                );

                CREATE TABLE IF NOT EXISTS pending_memory_turns (
                    id TEXT PRIMARY KEY,
                    character_scope TEXT NOT NULL,
                    user_text TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_pending_memory_turns
                    ON pending_memory_turns(character_scope, status, created_at);
                """
            )
            columns = {row[1] for row in connection.execute("PRAGMA table_info(memory_items)")}
            if "sensitive" not in columns:
                connection.execute("ALTER TABLE memory_items ADD COLUMN sensitive INTEGER NOT NULL DEFAULT 0")
            pending_columns = {row[1] for row in connection.execute("PRAGMA table_info(pending_memory_turns)")}
            if "memory_revision" not in pending_columns:
                connection.execute("ALTER TABLE pending_memory_turns ADD COLUMN memory_revision INTEGER NOT NULL DEFAULT 0")
            connection.execute("INSERT OR IGNORE INTO memory_metadata(key,value) VALUES('memory_revision','0')")
            connection.execute("CREATE TABLE IF NOT EXISTS memory_revisions(old_id INTEGER NOT NULL, new_id INTEGER NOT NULL, PRIMARY KEY(old_id,new_id))")
            connection.execute(
                "INSERT INTO memory_metadata(key, value) VALUES('schema_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(SCHEMA_VERSION),),
            )
            connection.execute(
                "DELETE FROM pending_memory_turns WHERE status='complete'"
            )
            try:
                connection.executescript(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS memory_items_fts USING fts5(
                        summary,
                        evidence_text,
                        tokenize='unicode61'
                    );

                    CREATE TRIGGER IF NOT EXISTS memory_items_fts_insert
                    AFTER INSERT ON memory_items BEGIN
                        INSERT INTO memory_items_fts(rowid, summary, evidence_text)
                        VALUES (new.id, new.summary, new.evidence_text);
                    END;

                    CREATE TRIGGER IF NOT EXISTS memory_items_fts_delete
                    AFTER DELETE ON memory_items BEGIN
                        DELETE FROM memory_items_fts WHERE rowid = old.id;
                    END;

                    CREATE TRIGGER IF NOT EXISTS memory_items_fts_update
                    AFTER UPDATE OF summary, evidence_text ON memory_items BEGIN
                        DELETE FROM memory_items_fts WHERE rowid = old.id;
                        INSERT INTO memory_items_fts(rowid, summary, evidence_text)
                        VALUES (new.id, new.summary, new.evidence_text);
                    END;
                    """
                )
                connection.execute(
                    "INSERT OR REPLACE INTO memory_items_fts(rowid, summary, evidence_text) "
                    "SELECT id, summary, evidence_text FROM memory_items"
                )
                self.fts_enabled = True
            except sqlite3.OperationalError:
                self.fts_enabled = False

    @staticmethod
    def _audit(
        connection: sqlite3.Connection,
        memory_id: int | None,
        action: str,
        old_value_json: str | None,
        new_value_json: str | None,
        evidence_text: str,
        source_turn_id: str,
        now: str,
    ) -> None:
        connection.execute(
            """
            INSERT INTO memory_audit(
                memory_id, action, old_value_json, new_value_json,
                evidence_text, source_turn_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                memory_id,
                action,
                old_value_json,
                new_value_json,
                evidence_text,
                source_turn_id,
                now,
            ),
        )

    def upsert(
        self,
        *,
        scope: str,
        memory_type: str,
        memory_key: str,
        value: Any,
        summary: str,
        confidence: float,
        importance: float,
        evidence_text: str = "",
        source_turn_id: str = "",
        supersede_key: bool = False,
        expires_at: str | None = None,
    ) -> int:
        """Insert, reconfirm, or replace one active memory."""
        value_json = json.dumps(value, ensure_ascii=False, sort_keys=True)
        normalized = normalize_value(value)
        if not normalized:
            raise ValueError("memory value cannot be empty")
        confidence = max(0.0, min(1.0, float(confidence)))
        importance = max(0.0, min(1.0, float(importance)))
        now = utc_now()

        with self._connection() as connection:
            same = connection.execute(
                """
                SELECT * FROM memory_items
                WHERE scope=? AND memory_type=? AND memory_key=?
                  AND normalized_value=? AND status='active'
                ORDER BY id DESC LIMIT 1
                """,
                (scope, memory_type, memory_key, normalized),
            ).fetchone()
            if same is not None:
                connection.execute(
                    """
                    UPDATE memory_items
                    SET value_json=?, summary=?, confidence=MAX(confidence, ?),
                        importance=MAX(importance, ?), evidence_text=?,
                        source_turn_id=?, updated_at=?, last_confirmed_at=?,
                        expires_at=?
                    WHERE id=?
                    """,
                    (
                        value_json,
                        summary,
                        confidence,
                        importance,
                        evidence_text or same["evidence_text"],
                        source_turn_id or same["source_turn_id"],
                        now,
                        now,
                        expires_at,
                        same["id"],
                    ),
                )
                self._audit(
                    connection,
                    same["id"],
                    "confirm",
                    same["value_json"],
                    value_json,
                    evidence_text,
                    source_turn_id,
                    now,
                )
                return int(same["id"])

            if supersede_key:
                previous = connection.execute(
                    """
                    SELECT * FROM memory_items
                    WHERE scope=? AND memory_type=? AND memory_key=?
                      AND status='active'
                    """,
                    (scope, memory_type, memory_key),
                ).fetchall()
                for row in previous:
                    connection.execute(
                        "UPDATE memory_items SET status='superseded', updated_at=? WHERE id=?",
                        (now, row["id"]),
                    )
                    self._audit(
                        connection,
                        row["id"],
                        "supersede",
                        row["value_json"],
                        value_json,
                        evidence_text,
                        source_turn_id,
                        now,
                    )

            cursor = connection.execute(
                """
                INSERT INTO memory_items(
                    scope, memory_type, memory_key, value_json, normalized_value,
                    summary, confidence, importance, status, evidence_text,
                    source_turn_id, created_at, updated_at, last_confirmed_at,
                    expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?)
                """,
                (
                    scope,
                    memory_type,
                    memory_key,
                    value_json,
                    normalized,
                    summary,
                    confidence,
                    importance,
                    evidence_text,
                    source_turn_id,
                    now,
                    now,
                    now,
                    expires_at,
                ),
            )
            memory_id = int(cursor.lastrowid)
            self._audit(
                connection,
                memory_id,
                "insert",
                None,
                value_json,
                evidence_text,
                source_turn_id,
                now,
            )
            return memory_id

    def retract(
        self,
        *,
        scopes: Iterable[str],
        memory_key: str,
        value: Any | None = None,
        evidence_text: str = "",
        source_turn_id: str = "",
        action: str = "retract",
    ) -> int:
        scope_values = tuple(dict.fromkeys(scopes))
        if not scope_values:
            return 0
        placeholders = ",".join("?" for _ in scope_values)
        params: list[Any] = [*scope_values, memory_key]
        predicate = ""
        if value is not None and normalize_value(value):
            predicate = " AND normalized_value=?"
            params.append(normalize_value(value))
        now = utc_now()
        with self._connection() as connection:
            rows = connection.execute(
                f"""
                SELECT * FROM memory_items
                WHERE scope IN ({placeholders}) AND memory_key=?
                  AND status='active'{predicate}
                """,
                params,
            ).fetchall()
            for row in rows:
                connection.execute(
                    "UPDATE memory_items SET status=?, updated_at=? WHERE id=?",
                    ("superseded" if action == "supersede" else "retracted", now, row["id"]),
                )
                self._audit(
                    connection,
                    row["id"],
                    action,
                    row["value_json"],
                    None,
                    evidence_text,
                    source_turn_id,
                    now,
                )
            return len(rows)

    def fetch_active(self, scopes: Iterable[str], limit: int = 250, *, include_sensitive: bool = False) -> list[MemoryItem]:
        scope_values = tuple(dict.fromkeys(scopes))
        if not scope_values:
            return []
        placeholders = ",".join("?" for _ in scope_values)
        now = utc_now()
        with self._connection() as connection:
            rows = connection.execute(
                f"""
                SELECT * FROM memory_items
                WHERE scope IN ({placeholders}) AND status='active'
                  AND (sensitive=0 OR ?)
                  AND (expires_at IS NULL OR expires_at > ?)
                ORDER BY importance DESC, updated_at DESC
                LIMIT ?
                """,
                (*scope_values, int(include_sensitive), now, int(limit)),
            ).fetchall()
        return [self._row_to_item(row) for row in rows]

    def fts_ids(self, query_text: str, limit: int = 80) -> set[int]:
        if not self.fts_enabled:
            return set()
        terms = self._search_terms(query_text)
        if not terms:
            return set()
        expression = " OR ".join(f'"{term.replace(chr(34), chr(34) * 2)}"' for term in terms)
        try:
            with self._connection() as connection:
                rows = connection.execute(
                    "SELECT rowid FROM memory_items_fts WHERE memory_items_fts MATCH ? LIMIT ?",
                    (expression, int(limit)),
                ).fetchall()
            return {int(row[0]) for row in rows}
        except sqlite3.OperationalError:
            return set()

    @staticmethod
    def _search_terms(text: str) -> list[str]:
        normalized = str(text or "").strip().casefold()
        ascii_words = re.findall(r"[a-z0-9_]{2,}", normalized)
        cjk_runs = re.findall(r"[\u3400-\u9fff]{2,}", normalized)
        terms: list[str] = list(ascii_words)
        for run in cjk_runs:
            terms.append(run)
            terms.extend(run[index:index + 2] for index in range(len(run) - 1))
        return list(dict.fromkeys(terms))[:24]

    def retrieve(
        self,
        *,
        scopes: Iterable[str],
        query_text: str = "",
        character_scope: str = "",
        limit: int = 6,
        exclude_keys: Iterable[str] = (),
    ) -> list[MemoryItem]:
        items = self.fetch_active(scopes)
        excluded = set(exclude_keys)
        fts_hits = self.fts_ids(query_text)
        query_bigrams = self._bigrams(query_text)
        now = datetime.now(timezone.utc)

        def score(item: MemoryItem) -> tuple[float, float]:
            item_bigrams = self._bigrams(f"{item.summary} {item.evidence_text}")
            overlap = len(query_bigrams & item_bigrams)
            relevance = overlap / max(1, min(len(query_bigrams), 8))
            if item.id in fts_hits:
                relevance = min(1.0, relevance + 0.35)
            if any(
                hint in query_text
                for hint in _TYPE_TOPIC_HINTS.get(item.memory_type, ())
            ):
                relevance = min(1.0, relevance + 0.35)
            try:
                updated = datetime.fromisoformat(item.updated_at)
                if updated.tzinfo is None:
                    updated = updated.replace(tzinfo=timezone.utc)
                age_days = max(0.0, (now - updated).total_seconds() / 86400)
            except ValueError:
                age_days = 365.0
            recency = math.exp(-age_days / 90.0)
            scope_match = 1.0 if item.scope == character_scope else 0.65
            total = (
                0.35 * relevance
                + 0.25 * item.importance
                + 0.15 * item.confidence
                + 0.15 * recency
                + 0.10 * scope_match
            )
            return total, relevance

        candidates = []
        for item in items:
            if item.memory_key in excluded:
                continue
            total, relevance = score(item)
            if query_text.strip() and relevance < 0.12:
                continue
            candidates.append((item, total))
        candidates.sort(key=lambda pair: (pair[1], pair[0].updated_at), reverse=True)
        selected: list[MemoryItem] = []
        type_counts: dict[str, int] = {}
        for item, _score in candidates:
            if type_counts.get(item.memory_type, 0) >= 2:
                continue
            selected.append(item)
            type_counts[item.memory_type] = type_counts.get(item.memory_type, 0) + 1
            if len(selected) >= limit:
                break
        return selected

    @staticmethod
    def _bigrams(text: str) -> set[str]:
        normalized = normalize_value(text)
        if not normalized:
            return set()
        if len(normalized) == 1:
            return {normalized}
        return {normalized[index:index + 2] for index in range(len(normalized) - 1)}

    def mark_accessed(self, memory_ids: Iterable[int]) -> None:
        ids = tuple(dict.fromkeys(int(item_id) for item_id in memory_ids))
        if not ids:
            return
        placeholders = ",".join("?" for _ in ids)
        with self._connection() as connection:
            connection.execute(
                f"""
                UPDATE memory_items
                SET access_count=access_count+1, last_accessed_at=?
                WHERE id IN ({placeholders})
                """,
                (utc_now(), *ids),
            )

    def clear_scopes(self, scopes: Iterable[str]) -> None:
        scope_values = tuple(dict.fromkeys(scopes))
        if not scope_values:
            return
        placeholders = ",".join("?" for _ in scope_values)
        now = utc_now()
        with self._connection() as connection:
            rows = connection.execute(
                f"SELECT * FROM memory_items WHERE scope IN ({placeholders}) AND status='active'",
                scope_values,
            ).fetchall()
            for row in rows:
                connection.execute(
                    "UPDATE memory_items SET status='retracted', updated_at=? WHERE id=?",
                    (now, row["id"]),
                )
                self._audit(
                    connection,
                    row["id"],
                    "clear",
                    row["value_json"],
                    None,
                    "",
                    "",
                    now,
                )

    def has_legacy_import(self, source_path: str | Path, character_id: str) -> bool:
        source = str(Path(source_path).resolve())
        with self._connection() as connection:
            row = connection.execute(
                "SELECT 1 FROM legacy_memory_imports WHERE source_path=? AND character_id=?",
                (source, character_id),
            ).fetchone()
        return row is not None

    def mark_legacy_import(self, source_path: str | Path, character_id: str) -> None:
        source = str(Path(source_path).resolve())
        with self._connection() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO legacy_memory_imports(source_path, character_id, imported_at)
                VALUES (?, ?, ?)
                """,
                (source, character_id, utc_now()),
            )

    def audit_rows(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM memory_audit ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [dict(row) for row in rows]

    def enqueue_turn(self, turn_id: str, character_scope: str, user_text: str) -> None:
        now = utc_now()
        with self._connection() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO pending_memory_turns(
                    id, character_scope, user_text, status, attempts,
                    last_error, created_at, updated_at, memory_revision
                ) VALUES (?, ?, ?, 'pending', 0, '', ?, ?,
                    (SELECT CAST(value AS INTEGER) FROM memory_metadata WHERE key='memory_revision'))
                """,
                (turn_id, character_scope, user_text, now, now),
            )

    def pending_turn_ids(self, character_scope: str, limit: int = 100) -> list[str]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT id FROM pending_memory_turns
                WHERE character_scope=? AND status='pending'
                ORDER BY created_at ASC LIMIT ?
                """,
                (character_scope, int(limit)),
            ).fetchall()
        return [str(row["id"]) for row in rows]

    def get_pending_turn(self, turn_id: str) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM pending_memory_turns WHERE id=? AND status='pending'",
                (turn_id,),
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                """
                UPDATE pending_memory_turns
                SET attempts=attempts+1, updated_at=? WHERE id=?
                """,
                (utc_now(), turn_id),
            )
        return dict(row)

    def finish_pending_turn(self, turn_id: str) -> None:
        with self._connection() as connection:
            connection.execute(
                "DELETE FROM pending_memory_turns WHERE id=?",
                (turn_id,),
            )

    def fail_pending_turn(self, turn_id: str, error: str) -> None:
        with self._connection() as connection:
            connection.execute(
                """
                UPDATE pending_memory_turns
                SET status='pending', updated_at=?, last_error=? WHERE id=?
                """,
                (utc_now(), str(error)[:500], turn_id),
            )

    @staticmethod
    def _row_to_item(row: sqlite3.Row) -> MemoryItem:
        try:
            value = json.loads(row["value_json"])
        except json.JSONDecodeError:
            value = row["value_json"]
        return MemoryItem(
            id=int(row["id"]),
            scope=str(row["scope"]),
            memory_type=str(row["memory_type"]),
            memory_key=str(row["memory_key"]),
            value=value,
            summary=str(row["summary"]),
            confidence=float(row["confidence"]),
            importance=float(row["importance"]),
            evidence_text=str(row["evidence_text"]),
            source_turn_id=str(row["source_turn_id"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            last_confirmed_at=str(row["last_confirmed_at"]),
            expires_at=row["expires_at"],
            access_count=int(row["access_count"]),
            last_accessed_at=row["last_accessed_at"],
            sensitive=bool(row["sensitive"]),
        )

    def memory_revision(self) -> int:
        with self._connection() as connection:
            return int(connection.execute("SELECT value FROM memory_metadata WHERE key='memory_revision'").fetchone()[0])

    @staticmethod
    def _invalidate_pending(connection: sqlite3.Connection) -> None:
        connection.execute("UPDATE memory_metadata SET value=CAST(value AS INTEGER)+1 WHERE key='memory_revision'")
        connection.execute("DELETE FROM pending_memory_turns")

    def invalidate_pending(self) -> None:
        with self._connection() as connection:
            self._invalidate_pending(connection)

    def set_sensitive(self, memory_id: int, sensitive: bool) -> None:
        with self._connection() as connection:
            connection.execute("UPDATE memory_items SET sensitive=? WHERE id=?", (int(sensitive), memory_id))

    def delete_item(self, memory_id: int, scopes: Iterable[str]) -> bool:
        """Remove content and its audits/FTS entry, retaining only a blank tombstone."""
        scope_values = tuple(scopes)
        if not scope_values:
            return False
        placeholders = ','.join('?' for _ in scope_values)
        with self._connection() as connection:
            row = connection.execute(f"SELECT id FROM memory_items WHERE id=? AND scope IN ({placeholders})", (memory_id, *scope_values)).fetchone()
            if row is None:
                return False
            ids = {memory_id}
            while True:
                previous = set(ids)
                for old_id, new_id in connection.execute("SELECT old_id,new_id FROM memory_revisions"):
                    if old_id in ids or new_id in ids:
                        ids.update((old_id, new_id))
                if ids == previous:
                    break
            # Scope-check the complete revision chain before deletion.
            permitted = {row[0] for row in connection.execute(f"SELECT id FROM memory_items WHERE scope IN ({placeholders})", scope_values)}
            ids &= permitted
            self._invalidate_pending(connection)
            for ident in ids:
                connection.execute("DELETE FROM memory_audit WHERE memory_id=?", (ident,))
                connection.execute("DELETE FROM memory_items WHERE id=?", (ident,))
                connection.execute("DELETE FROM memory_revisions WHERE old_id=? OR new_id=?", (ident, ident))
            self._audit(connection, None, 'delete', None, None, '', 'manual', utc_now())
            return True

    def link_revision(self, old_id: int, new_id: int) -> None:
        if old_id != new_id:
            with self._connection() as connection:
                connection.execute("INSERT OR IGNORE INTO memory_revisions(old_id,new_id) VALUES(?,?)", (old_id, new_id))
