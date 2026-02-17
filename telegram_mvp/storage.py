import sqlite3
from contextlib import contextmanager
from datetime import datetime
from typing import Iterable


class Storage:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self.init_db()

    @contextmanager
    def conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def init_db(self):
        with self.conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT,
                    first_name TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS admins (
                    user_id INTEGER PRIMARY KEY
                );

                CREATE TABLE IF NOT EXISTS campaigns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    description TEXT,
                    material_text TEXT,
                    drive_link TEXT,
                    created_by INTEGER NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS campaign_channels (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    campaign_id INTEGER NOT NULL,
                    channel_ref TEXT NOT NULL,
                    FOREIGN KEY(campaign_id) REFERENCES campaigns(id)
                );

                CREATE TABLE IF NOT EXISTS campaign_completions (
                    user_id INTEGER NOT NULL,
                    campaign_id INTEGER NOT NULL,
                    completed_at TEXT NOT NULL,
                    PRIMARY KEY(user_id, campaign_id),
                    FOREIGN KEY(campaign_id) REFERENCES campaigns(id)
                );

                CREATE TABLE IF NOT EXISTS scheduled_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    campaign_id INTEGER,
                    target_type TEXT NOT NULL,
                    text_content TEXT NOT NULL,
                    run_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_by INTEGER NOT NULL,
                    FOREIGN KEY(campaign_id) REFERENCES campaigns(id)
                );
                """
            )

    def save_user(self, user_id: int, username: str | None, first_name: str | None):
        with self.conn() as conn:
            conn.execute(
                """
                INSERT INTO users(user_id, username, first_name, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id)
                DO UPDATE SET username=excluded.username, first_name=excluded.first_name
                """,
                (user_id, username, first_name, datetime.utcnow().isoformat()),
            )

    def set_admins(self, admin_ids: Iterable[int]):
        with self.conn() as conn:
            conn.execute("DELETE FROM admins")
            conn.executemany("INSERT INTO admins(user_id) VALUES (?)", [(aid,) for aid in admin_ids])

    def is_admin(self, user_id: int) -> bool:
        with self.conn() as conn:
            row = conn.execute("SELECT 1 FROM admins WHERE user_id = ?", (user_id,)).fetchone()
            return row is not None

    def create_campaign(self, name: str, description: str, material_text: str, drive_link: str, created_by: int, channels: list[str]) -> int:
        with self.conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO campaigns(name, description, material_text, drive_link, created_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (name, description, material_text, drive_link, created_by, datetime.utcnow().isoformat()),
            )
            campaign_id = cur.lastrowid
            conn.executemany(
                "INSERT INTO campaign_channels(campaign_id, channel_ref) VALUES (?, ?)",
                [(campaign_id, ch.strip()) for ch in channels if ch.strip()],
            )
            return campaign_id

    def list_active_campaigns(self):
        with self.conn() as conn:
            return conn.execute("SELECT * FROM campaigns WHERE is_active = 1 ORDER BY id DESC").fetchall()

    def get_campaign(self, campaign_id: int):
        with self.conn() as conn:
            return conn.execute("SELECT * FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()

    def get_campaign_channels(self, campaign_id: int):
        with self.conn() as conn:
            rows = conn.execute("SELECT channel_ref FROM campaign_channels WHERE campaign_id = ?", (campaign_id,)).fetchall()
            return [r["channel_ref"] for r in rows]

    def complete_campaign(self, user_id: int, campaign_id: int):
        with self.conn() as conn:
            conn.execute(
                """
                INSERT INTO campaign_completions(user_id, campaign_id, completed_at)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id, campaign_id) DO NOTHING
                """,
                (user_id, campaign_id, datetime.utcnow().isoformat()),
            )

    def get_all_user_ids(self):
        with self.conn() as conn:
            rows = conn.execute("SELECT user_id FROM users").fetchall()
            return [r["user_id"] for r in rows]

    def get_completed_user_ids(self, campaign_id: int):
        with self.conn() as conn:
            rows = conn.execute(
                "SELECT user_id FROM campaign_completions WHERE campaign_id = ?",
                (campaign_id,),
            ).fetchall()
            return [r["user_id"] for r in rows]

    def add_scheduled_message(self, campaign_id: int | None, target_type: str, text_content: str, run_at: str, created_by: int):
        with self.conn() as conn:
            conn.execute(
                """
                INSERT INTO scheduled_messages(campaign_id, target_type, text_content, run_at, created_by)
                VALUES (?, ?, ?, ?, ?)
                """,
                (campaign_id, target_type, text_content, run_at, created_by),
            )

    def get_due_scheduled_messages(self, now_iso: str):
        with self.conn() as conn:
            return conn.execute(
                """
                SELECT * FROM scheduled_messages
                WHERE status = 'pending' AND run_at <= ?
                ORDER BY run_at ASC
                """,
                (now_iso,),
            ).fetchall()

    def mark_scheduled_done(self, message_id: int):
        with self.conn() as conn:
            conn.execute("UPDATE scheduled_messages SET status = 'sent' WHERE id = ?", (message_id,))
