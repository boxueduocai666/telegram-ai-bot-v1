"""SQLite 存储：群聊消息（供总结）与用户模型选择。

只有一个数据源，不再内存/数据库各存一份。
所有操作都很轻（本地文件），同步执行即可；用一把锁串行化写入。
"""

import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

from config import DB_FILE

_db_lock = threading.Lock()


@contextmanager
def _connection():
    db_dir = os.path.dirname(os.path.abspath(DB_FILE))
    os.makedirs(db_dir, exist_ok=True)
    conn = sqlite3.connect(DB_FILE, timeout=30)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_database() -> None:
    with _db_lock, _connection() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS group_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                user_name TEXT,
                text TEXT,
                created_at TEXT
            )
            """
        )
        # 旧版本可能存了重复行，先去重（保留最早一条）再建唯一索引。
        conn.execute(
            """
            DELETE FROM group_messages
            WHERE id NOT IN (
                SELECT MIN(id) FROM group_messages GROUP BY chat_id, message_id
            )
            """
        )
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_group_messages_chat_message
            ON group_messages(chat_id, message_id)
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_models (
                user_id INTEGER PRIMARY KEY,
                model_name TEXT NOT NULL
            )
            """
        )


def save_message(chat_id: int, message_id: int, user_name: str, text: str) -> bool:
    """保存一条群聊消息；同一群同一 message_id 重复到达时忽略。返回是否新插入。"""
    if not text:
        return False
    with _db_lock, _connection() as conn:
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO group_messages
                (chat_id, message_id, user_name, text, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (chat_id, message_id, user_name, text,
             datetime.now(timezone.utc).isoformat()),
        )
        return cursor.rowcount > 0


def get_message_count(chat_id: int) -> int:
    with _db_lock, _connection() as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM group_messages WHERE chat_id = ?", (chat_id,)
        ).fetchone()
        return row[0] if row else 0


def _rows_to_messages(rows) -> list[dict]:
    return [
        {"id": r[0], "message_id": r[1], "user": r[2], "text": r[3],
         "created_at": r[4]}
        for r in rows
    ]


def get_oldest_messages(chat_id: int, limit: int) -> list[dict]:
    """取最早的 limit 条（自动总结按批消费用）。"""
    with _db_lock, _connection() as conn:
        rows = conn.execute(
            """
            SELECT id, message_id, user_name, text, created_at
            FROM group_messages WHERE chat_id = ?
            ORDER BY id ASC LIMIT ?
            """,
            (chat_id, limit),
        ).fetchall()
    return _rows_to_messages(rows)


def get_recent_messages(chat_id: int, limit: int) -> list[dict]:
    """取最近的 limit 条并按时间正序返回（手动总结用）。"""
    with _db_lock, _connection() as conn:
        rows = conn.execute(
            """
            SELECT id, message_id, user_name, text, created_at
            FROM group_messages WHERE chat_id = ?
            ORDER BY id DESC LIMIT ?
            """,
            (chat_id, limit),
        ).fetchall()
    return _rows_to_messages(reversed(rows))


def delete_messages_by_id(row_ids: list[int]) -> None:
    """只删指定的行。总结期间新到的消息不在名单里，不会被误删。"""
    if not row_ids:
        return
    placeholders = ",".join("?" * len(row_ids))
    with _db_lock, _connection() as conn:
        conn.execute(
            f"DELETE FROM group_messages WHERE id IN ({placeholders})", row_ids
        )


def get_user_model_name(user_id: int) -> str | None:
    with _db_lock, _connection() as conn:
        row = conn.execute(
            "SELECT model_name FROM user_models WHERE user_id = ?", (user_id,)
        ).fetchone()
        return row[0] if row else None


def set_user_model_name(user_id: int, model_name: str) -> None:
    with _db_lock, _connection() as conn:
        conn.execute(
            """
            INSERT INTO user_models (user_id, model_name) VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET model_name = excluded.model_name
            """,
            (user_id, model_name),
        )
