from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    normalized = value.strip().lower()
    return normalized in {"1", "true", "yes", "on"}


def _parse_optional_int(value: str | None) -> int | None:
    if value is None or not value.strip():
        return None
    return int(value)


def _parse_csv_list(value: str | None) -> list[str]:
    if value is None or not value.strip():
        return []
    return [item.strip().lstrip("@") for item in value.split(",") if item.strip()]


def _load_dotenv_if_present(path: Path = Path(".env")) -> None:
    if not path.exists():
        return

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("'").strip('"')
        os.environ.setdefault(key, value)


@dataclass(slots=True, frozen=True)
class Settings:
    """Runtime configuration loaded from environment variables."""

    bearer_token: str
    x_user_id: str
    out_dir: Path
    db_path: Path
    state_path: Path
    target_usernames: tuple[str, ...]
    max_users_per_run: int | None
    max_posts_per_user: int
    sleep_between_users_seconds: float
    dry_run: bool
    request_timeout_seconds: float = 30.0
    download_timeout_seconds: float = 60.0
    overwrite_existing: bool = False
    log_dir: Path = Path("./logs")
    api_base_url: str = "https://api.x.com/2"
    user_agent: str = "x-image-metadata/0.1.0"

    @classmethod
    def from_env(
        cls,
        *,
        require_api_credentials: bool = True,
        dry_run_override: bool | None = None,
        max_users_override: int | None = None,
    ) -> "Settings":
        """Load settings from `.env` and the process environment."""

        _load_dotenv_if_present()

        bearer_token = os.getenv("X_BEARER_TOKEN", "").strip()
        x_user_id = os.getenv("X_USER_ID", "").strip()

        if require_api_credentials and not bearer_token:
            raise ValueError("X_BEARER_TOKEN is required.")

        out_dir = Path(os.getenv("OUT_DIR", "./images")).expanduser()
        db_path = Path(os.getenv("DB_PATH", "./data/x_assets.db")).expanduser()
        state_path = Path(os.getenv("STATE_PATH", "./data/sync_state.json")).expanduser()
        target_usernames = tuple(_parse_csv_list(os.getenv("TARGET_USERNAMES")))
        max_users_per_run = _parse_optional_int(os.getenv("MAX_USERS_PER_RUN"))
        max_posts_per_user = int(os.getenv("MAX_POSTS_PER_USER", "100"))
        sleep_between_users_seconds = float(
            os.getenv("SLEEP_BETWEEN_USERS_SECONDS", "1")
        )
        dry_run = _parse_bool(os.getenv("DRY_RUN"), default=False)

        if dry_run_override is not None:
            dry_run = dry_run_override
        if max_users_override is not None:
            max_users_per_run = max_users_override

        return cls(
            bearer_token=bearer_token,
            x_user_id=x_user_id,
            out_dir=out_dir,
            db_path=db_path,
            state_path=state_path,
            target_usernames=target_usernames,
            max_users_per_run=max_users_per_run,
            max_posts_per_user=max_posts_per_user,
            sleep_between_users_seconds=sleep_between_users_seconds,
            dry_run=dry_run,
        )

    def ensure_directories(self) -> None:
        """Create runtime directories if they do not already exist."""

        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
