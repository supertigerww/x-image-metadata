from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


@dataclass(slots=True)
class SyncState:
    """Serializable recovery state for interrupted sync runs."""

    status: str = "idle"
    updated_at: str | None = None
    run_started_at: str | None = None
    username_filter: str | None = None
    target_usernames: list[str] | None = None
    resumed_from_user_id: str | None = None
    current_user_id: str | None = None
    current_username: str | None = None
    current_tweet_id: str | None = None
    current_media_key: str | None = None
    phase: str | None = None
    users_processed: int = 0
    posts_seen: int = 0
    photos_downloaded: int = 0
    videos_downloaded: int = 0
    last_completed_user_id: str | None = None
    last_completed_username: str | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "status": self.status,
            "updated_at": self.updated_at,
            "run_started_at": self.run_started_at,
            "username_filter": self.username_filter,
            "target_usernames": self.target_usernames,
            "resumed_from_user_id": self.resumed_from_user_id,
            "current_user_id": self.current_user_id,
            "current_username": self.current_username,
            "current_tweet_id": self.current_tweet_id,
            "current_media_key": self.current_media_key,
            "phase": self.phase,
            "users_processed": self.users_processed,
            "posts_seen": self.posts_seen,
            "photos_downloaded": self.photos_downloaded,
            "videos_downloaded": self.videos_downloaded,
            "last_completed_user_id": self.last_completed_user_id,
            "last_completed_username": self.last_completed_username,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "SyncState":
        return cls(
            status=str(payload.get("status", "idle")),
            updated_at=payload.get("updated_at"),
            run_started_at=payload.get("run_started_at"),
            username_filter=payload.get("username_filter"),
            target_usernames=payload.get("target_usernames"),
            resumed_from_user_id=payload.get("resumed_from_user_id"),
            current_user_id=payload.get("current_user_id"),
            current_username=payload.get("current_username"),
            current_tweet_id=payload.get("current_tweet_id"),
            current_media_key=payload.get("current_media_key"),
            phase=payload.get("phase"),
            users_processed=int(payload.get("users_processed", 0) or 0),
            posts_seen=int(payload.get("posts_seen", 0) or 0),
            photos_downloaded=int(payload.get("photos_downloaded", 0) or 0),
            videos_downloaded=int(payload.get("videos_downloaded", 0) or 0),
            last_completed_user_id=payload.get("last_completed_user_id"),
            last_completed_username=payload.get("last_completed_username"),
            error=payload.get("error"),
        )


class SyncStateStore:
    """Manages the on-disk checkpoint file used for sync recovery."""

    def __init__(self, state_path: Path) -> None:
        self.state_path = state_path

    def load(self) -> SyncState:
        if not self.state_path.exists():
            return SyncState()
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return SyncState(status="invalid", error=str(exc))
        if not isinstance(payload, dict):
            return SyncState(status="invalid", error="State file was not an object.")
        return SyncState.from_dict(payload)

    def ensure_exists(self) -> None:
        if self.state_path.exists():
            return
        state = SyncState(status="idle", updated_at=_utc_now())
        self._write(state)

    def should_resume_from(
        self,
        *,
        username_filter: str | None,
        target_usernames: list[str] | None,
    ) -> str | None:
        state = self.load()
        if state.status not in {"running", "failed"}:
            return None
        if not state.current_user_id:
            return None
        normalized_targets = sorted(name.lower() for name in (target_usernames or []))
        state_targets = sorted(name.lower() for name in (state.target_usernames or []))
        if normalized_targets != state_targets:
            if normalized_targets or state_targets:
                return None
        if username_filter and state.current_username:
            if username_filter.lower() != str(state.current_username).lower():
                return None
        if state.username_filter and username_filter is None:
            return None
        return state.current_user_id

    def start_run(
        self,
        *,
        username_filter: str | None,
        target_usernames: list[str] | None,
        resumed_from_user_id: str | None,
    ) -> None:
        state = SyncState(
            status="running",
            updated_at=_utc_now(),
            run_started_at=_utc_now(),
            username_filter=username_filter,
            target_usernames=target_usernames or None,
            resumed_from_user_id=resumed_from_user_id,
            phase="starting",
        )
        self._write(state)

    def mark_user_started(
        self,
        *,
        user_id: str,
        username: str,
        users_processed: int,
        posts_seen: int,
        photos_downloaded: int,
        videos_downloaded: int,
    ) -> None:
        state = self.load()
        state.status = "running"
        state.updated_at = _utc_now()
        state.phase = "user"
        state.current_user_id = user_id
        state.current_username = username
        state.current_tweet_id = None
        state.current_media_key = None
        state.users_processed = users_processed
        state.posts_seen = posts_seen
        state.photos_downloaded = photos_downloaded
        state.videos_downloaded = videos_downloaded
        state.error = None
        self._write(state)

    def mark_tweet_started(self, *, tweet_id: str) -> None:
        state = self.load()
        state.updated_at = _utc_now()
        state.phase = "tweet"
        state.current_tweet_id = tweet_id
        state.current_media_key = None
        self._write(state)

    def mark_media_started(self, *, media_key: str) -> None:
        state = self.load()
        state.updated_at = _utc_now()
        state.phase = "media"
        state.current_media_key = media_key
        self._write(state)

    def mark_user_completed(
        self,
        *,
        user_id: str,
        username: str,
        users_processed: int,
        posts_seen: int,
        photos_downloaded: int,
        videos_downloaded: int,
    ) -> None:
        state = self.load()
        state.updated_at = _utc_now()
        state.phase = "user_complete"
        state.last_completed_user_id = user_id
        state.last_completed_username = username
        state.current_user_id = None
        state.current_username = None
        state.current_tweet_id = None
        state.current_media_key = None
        state.users_processed = users_processed
        state.posts_seen = posts_seen
        state.photos_downloaded = photos_downloaded
        state.videos_downloaded = videos_downloaded
        self._write(state)

    def finish_run(
        self,
        *,
        status: str,
        users_processed: int,
        posts_seen: int,
        photos_downloaded: int,
        videos_downloaded: int,
        error: str | None = None,
    ) -> None:
        state = self.load()
        state.status = status
        state.updated_at = _utc_now()
        state.phase = "finished"
        state.current_user_id = None
        state.current_username = None
        state.current_tweet_id = None
        state.current_media_key = None
        state.users_processed = users_processed
        state.posts_seen = posts_seen
        state.photos_downloaded = photos_downloaded
        state.videos_downloaded = videos_downloaded
        state.error = error
        self._write(state)

    def _write(self, state: SyncState) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(
            json.dumps(state.to_dict(), indent=2, sort_keys=True),
            encoding="utf-8",
        )
