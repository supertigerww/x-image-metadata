from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class FollowedUserState:
    """Persisted sync state for a followed user."""

    x_user_id: str
    username: str
    last_seen_tweet_id: str | None


class Database:
    """SQLite database wrapper for archive state and metadata."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._fts_enabled = False

    def connect(self) -> sqlite3.Connection:
        """Open a SQLite connection configured for row access."""

        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def initialize(self) -> None:
        """Create required tables and indexes."""

        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS followed_users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    x_user_id TEXT UNIQUE NOT NULL,
                    username TEXT NOT NULL,
                    display_name TEXT,
                    protected INTEGER DEFAULT 0,
                    last_seen_tweet_id TEXT,
                    last_checked_at TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS posts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tweet_id TEXT UNIQUE NOT NULL,
                    author_x_user_id TEXT NOT NULL,
                    username TEXT NOT NULL,
                    created_at TEXT,
                    tweet_url TEXT,
                    text TEXT,
                    lang TEXT,
                    raw_json TEXT,
                    inserted_at TEXT DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS media (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    post_id INTEGER NOT NULL,
                    media_key TEXT UNIQUE NOT NULL,
                    type TEXT NOT NULL,
                    local_path TEXT NOT NULL,
                    original_url TEXT,
                    alt_text TEXT,
                    width INTEGER,
                    height INTEGER,
                    image_description TEXT,
                    tags TEXT,
                    file_sha256 TEXT,
                    file_size_bytes INTEGER,
                    downloaded_at TEXT,
                    raw_json TEXT,
                    FOREIGN KEY(post_id) REFERENCES posts(id)
                );

                CREATE TABLE IF NOT EXISTS sync_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    finished_at TEXT,
                    status TEXT,
                    users_checked INTEGER DEFAULT 0,
                    posts_seen INTEGER DEFAULT 0,
                    photos_downloaded INTEGER DEFAULT 0,
                    videos_downloaded INTEGER DEFAULT 0,
                    errors TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_followed_users_username
                    ON followed_users(username);
                CREATE INDEX IF NOT EXISTS idx_posts_author_x_user_id
                    ON posts(author_x_user_id);
                CREATE INDEX IF NOT EXISTS idx_media_post_id
                    ON media(post_id);
                """
            )
            self._ensure_column(
                conn,
                table_name="sync_runs",
                column_name="videos_downloaded",
                definition="INTEGER DEFAULT 0",
            )
            self._create_fts_if_available(conn)

    def _ensure_column(
        self,
        conn: sqlite3.Connection,
        *,
        table_name: str,
        column_name: str,
        definition: str,
    ) -> None:
        columns = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
        if any(column["name"] == column_name for column in columns):
            return
        conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {definition}")

    def _create_fts_if_available(self, conn: sqlite3.Connection) -> None:
        try:
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS media_search_fts
                USING fts5(
                    tweet_id UNINDEXED,
                    post_text,
                    alt_text,
                    image_description,
                    tags
                )
                """
            )
            self._fts_enabled = True
        except sqlite3.OperationalError as exc:
            self._fts_enabled = False
            LOGGER.info("FTS5 unavailable; continuing without full-text search: %s", exc)

    def start_sync_run(self) -> int:
        """Insert a sync run row and return its id."""

        with self.connect() as conn:
            cursor = conn.execute(
                "INSERT INTO sync_runs (status) VALUES (?)",
                ("running",),
            )
            return int(cursor.lastrowid)

    def finish_sync_run(
        self,
        run_id: int,
        *,
        status: str,
        users_checked: int,
        posts_seen: int,
        photos_downloaded: int,
        videos_downloaded: int,
        errors: list[str],
    ) -> None:
        """Finalize sync run counters and status."""

        errors_json = json.dumps(errors) if errors else None
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE sync_runs
                SET finished_at = CURRENT_TIMESTAMP,
                    status = ?,
                    users_checked = ?,
                    posts_seen = ?,
                    photos_downloaded = ?,
                    videos_downloaded = ?,
                    errors = ?
                WHERE id = ?
                """,
                (
                    status,
                    users_checked,
                    posts_seen,
                    photos_downloaded,
                    videos_downloaded,
                    errors_json,
                    run_id,
                ),
            )

    def upsert_followed_user(
        self,
        *,
        x_user_id: str,
        username: str,
        display_name: str | None,
        protected: bool,
    ) -> None:
        """Insert or update followed-user metadata without resetting sync state."""

        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO followed_users (
                    x_user_id,
                    username,
                    display_name,
                    protected
                )
                VALUES (?, ?, ?, ?)
                ON CONFLICT(x_user_id) DO UPDATE SET
                    username = excluded.username,
                    display_name = excluded.display_name,
                    protected = excluded.protected,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (x_user_id, username, display_name, int(protected)),
            )

    def get_followed_user_state(self, x_user_id: str) -> FollowedUserState | None:
        """Return sync state for a followed user, if present."""

        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT x_user_id, username, last_seen_tweet_id
                FROM followed_users
                WHERE x_user_id = ?
                """,
                (x_user_id,),
            ).fetchone()

        if row is None:
            return None

        return FollowedUserState(
            x_user_id=row["x_user_id"],
            username=row["username"],
            last_seen_tweet_id=row["last_seen_tweet_id"],
        )

    def mark_user_checked(
        self,
        x_user_id: str,
        *,
        last_seen_tweet_id: str | None = None,
    ) -> None:
        """Update a user's check timestamp and optionally advance sync state."""

        with self.connect() as conn:
            if last_seen_tweet_id is None:
                conn.execute(
                    """
                    UPDATE followed_users
                    SET last_checked_at = CURRENT_TIMESTAMP,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE x_user_id = ?
                    """,
                    (x_user_id,),
                )
            else:
                conn.execute(
                    """
                    UPDATE followed_users
                    SET last_seen_tweet_id = ?,
                        last_checked_at = CURRENT_TIMESTAMP,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE x_user_id = ?
                    """,
                    (last_seen_tweet_id, x_user_id),
                )

    def upsert_post(
        self,
        *,
        tweet_id: str,
        author_x_user_id: str,
        username: str,
        created_at: str | None,
        tweet_url: str,
        text: str,
        lang: str | None,
        raw_json: dict[str, Any],
    ) -> int:
        """Insert or update a post row and return its primary key."""

        payload = json.dumps(raw_json, ensure_ascii=False)

        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO posts (
                    tweet_id,
                    author_x_user_id,
                    username,
                    created_at,
                    tweet_url,
                    text,
                    lang,
                    raw_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(tweet_id) DO UPDATE SET
                    author_x_user_id = excluded.author_x_user_id,
                    username = excluded.username,
                    created_at = excluded.created_at,
                    tweet_url = excluded.tweet_url,
                    text = excluded.text,
                    lang = excluded.lang,
                    raw_json = excluded.raw_json
                """,
                (
                    tweet_id,
                    author_x_user_id,
                    username,
                    created_at,
                    tweet_url,
                    text,
                    lang,
                    payload,
                ),
            )
            row = conn.execute(
                "SELECT id FROM posts WHERE tweet_id = ?",
                (tweet_id,),
            ).fetchone()

        if row is None:
            raise RuntimeError(f"Failed to load post row for tweet {tweet_id}.")
        return int(row["id"])

    def media_exists(self, media_key: str) -> bool:
        """Return whether a media row already exists."""

        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM media WHERE media_key = ?",
                (media_key,),
            ).fetchone()
        return row is not None

    def insert_media(
        self,
        *,
        post_id: int,
        media_key: str,
        media_type: str,
        local_path: str,
        original_url: str | None,
        alt_text: str | None,
        width: int | None,
        height: int | None,
        image_description: str | None,
        tags: str | None,
        file_sha256: str | None,
        file_size_bytes: int | None,
        raw_json: dict[str, Any],
    ) -> int:
        """Insert a media row and return its primary key."""

        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO media (
                    post_id,
                    media_key,
                    type,
                    local_path,
                    original_url,
                    alt_text,
                    width,
                    height,
                    image_description,
                    tags,
                    file_sha256,
                    file_size_bytes,
                    downloaded_at,
                    raw_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?)
                """,
                (
                    post_id,
                    media_key,
                    media_type,
                    local_path,
                    original_url,
                    alt_text,
                    width,
                    height,
                    image_description,
                    tags,
                    file_sha256,
                    file_size_bytes,
                    json.dumps(raw_json, ensure_ascii=False),
                ),
            )
            media_id = int(cursor.lastrowid)
            self._upsert_fts_locked(
                conn,
                media_id=media_id,
                tweet_id=raw_json.get("tweet_id", ""),
                post_text=raw_json.get("post_text", ""),
                alt_text=alt_text or "",
                image_description=image_description or "",
                tags=tags or "",
            )
            return media_id

    def _upsert_fts_locked(
        self,
        conn: sqlite3.Connection,
        *,
        media_id: int,
        tweet_id: str,
        post_text: str,
        alt_text: str,
        image_description: str,
        tags: str,
    ) -> None:
        if not self._fts_enabled:
            return

        try:
            conn.execute(
                "DELETE FROM media_search_fts WHERE rowid = ?",
                (media_id,),
            )
            conn.execute(
                """
                INSERT INTO media_search_fts (
                    rowid,
                    tweet_id,
                    post_text,
                    alt_text,
                    image_description,
                    tags
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (media_id, tweet_id, post_text, alt_text, image_description, tags),
            )
        except sqlite3.OperationalError as exc:
            LOGGER.warning("Failed to update FTS index: %s", exc)

    def get_stats(self) -> dict[str, Any]:
        """Return archive summary counts."""

        with self.connect() as conn:
            followed_users = conn.execute(
                "SELECT COUNT(*) AS count FROM followed_users"
            ).fetchone()["count"]
            posts = conn.execute("SELECT COUNT(*) AS count FROM posts").fetchone()["count"]
            media = conn.execute("SELECT COUNT(*) AS count FROM media").fetchone()["count"]
            downloaded_photos = conn.execute(
                "SELECT COUNT(*) AS count FROM media WHERE type = 'photo'"
            ).fetchone()["count"]
            downloaded_videos = conn.execute(
                "SELECT COUNT(*) AS count FROM media WHERE type = 'video'"
            ).fetchone()["count"]

        return {
            "db_path": str(self.db_path),
            "followed_users": int(followed_users),
            "posts": int(posts),
            "media": int(media),
            "downloaded_photos": int(downloaded_photos),
            "downloaded_videos": int(downloaded_videos),
        }
