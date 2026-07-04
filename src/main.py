from __future__ import annotations

import argparse
import logging
from pathlib import Path

from .config import Settings
from .db import Database
from .state import SyncStateStore


def configure_logging(log_dir: Path) -> None:
    """Set up console and file logging."""

    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "x_image_metadata.log"

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler(log_path, encoding="utf-8"),
        ],
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser."""

    parser = argparse.ArgumentParser(description="Archive X photo and video media metadata.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("init-db", help="Create SQLite tables and indexes.")

    sync_parser = subparsers.add_parser("sync", help="Run an incremental sync.")
    sync_parser.add_argument("--dry-run", action="store_true", help="Do not download or persist sync state.")
    sync_parser.add_argument("--max-users", type=int, help="Override MAX_USERS_PER_RUN for this run.")
    sync_parser.add_argument(
        "--username",
        type=str,
        help="Process only one username. Kept for convenience; --account can be repeated.",
    )
    sync_parser.add_argument(
        "--account",
        dest="accounts",
        action="append",
        help="Specify one target username to sync. Repeat for multiple accounts.",
    )

    subparsers.add_parser("stats", help="Print archive statistics.")
    return parser


def main() -> None:
    """CLI entry point."""

    parser = build_parser()
    args = parser.parse_args()

    cli_accounts = [account.strip().lstrip("@") for account in getattr(args, "accounts", []) or []]
    selected_usernames = cli_accounts or (
        [args.username.strip().lstrip("@")] if getattr(args, "username", None) else []
    )

    require_api_credentials = args.command == "sync"
    dry_run_override = args.dry_run if getattr(args, "dry_run", False) else None
    max_users_override = getattr(args, "max_users", None)
    settings = Settings.from_env(
        require_api_credentials=require_api_credentials,
        dry_run_override=dry_run_override,
        max_users_override=max_users_override,
    )
    settings.ensure_directories()
    configure_logging(settings.log_dir)

    db = Database(settings.db_path)
    state_store = SyncStateStore(settings.state_path)
    state_store.ensure_exists()

    if args.command == "init-db":
        db.initialize()
        print(f"Initialized database at {settings.db_path}")
        return

    db.initialize()

    if args.command == "stats":
        stats = db.get_stats()
        state = state_store.load()
        print(f"Database: {stats['db_path']}")
        print(f"State file: {settings.state_path}")
        print(f"State status: {state.status}")
        if state.current_username:
            print(f"Current recovery user: {state.current_username}")
        elif state.last_completed_username:
            print(f"Last completed user: {state.last_completed_username}")
        print(f"Followed users: {stats['followed_users']}")
        print(f"Posts: {stats['posts']}")
        print(f"Media rows: {stats['media']}")
        print(f"Downloaded photos: {stats['downloaded_photos']}")
        print(f"Downloaded videos: {stats['downloaded_videos']}")
        return

    from .downloader import Downloader
    from .sync import SyncService
    from .x_api import XApiClient

    api_client = XApiClient(
        bearer_token=settings.bearer_token,
        base_url=settings.api_base_url,
        timeout_seconds=settings.request_timeout_seconds,
        user_agent=settings.user_agent,
    )
    downloader = Downloader(
        timeout_seconds=settings.download_timeout_seconds,
        user_agent=settings.user_agent,
        overwrite_existing=settings.overwrite_existing,
    )
    sync_service = SyncService(
        settings=settings,
        db=db,
        api_client=api_client,
        downloader=downloader,
        state_store=state_store,
    )
    if not selected_usernames:
        selected_usernames = list(settings.target_usernames)
    summary = sync_service.run(target_usernames=selected_usernames or None)
    print(f"Users checked: {summary.users_checked}")
    print(f"Posts seen: {summary.posts_seen}")
    print(f"Photos downloaded: {summary.photos_downloaded}")
    print(f"Videos downloaded: {summary.videos_downloaded}")
    print(f"Errors: {len(summary.errors or [])}")


if __name__ == "__main__":
    main()
