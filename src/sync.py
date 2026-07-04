from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from .config import Settings
from .db import Database
from .downloader import (
    Downloader,
    build_destination_path,
    build_photo_url,
    infer_extension_from_url,
)
from .state import SyncStateStore
from .x_api import XApiClient, XApiError

LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class SyncSummary:
    """Counters for a single sync execution."""

    users_checked: int = 0
    posts_seen: int = 0
    photos_downloaded: int = 0
    videos_downloaded: int = 0
    errors: list[str] = field(default_factory=list)


class SyncService:
    """Coordinates syncing followings, posts, and media metadata."""

    def __init__(
        self,
        *,
        settings: Settings,
        db: Database,
        api_client: XApiClient,
        downloader: Downloader,
        state_store: SyncStateStore,
    ) -> None:
        self.settings = settings
        self.db = db
        self.api_client = api_client
        self.downloader = downloader
        self.state_store = state_store

    def run(self, *, target_usernames: list[str] | None = None) -> SyncSummary:
        """Run the archive sync and return aggregate counters."""

        summary = SyncSummary()
        run_id = self.db.start_sync_run()
        status = "success"
        resume_user_id = None
        normalized_targets = [name.strip().lstrip("@") for name in (target_usernames or []) if name.strip()]

        try:
            if not self.settings.dry_run:
                resume_user_id = self.state_store.should_resume_from(
                    username_filter=normalized_targets[0] if len(normalized_targets) == 1 else None,
                    target_usernames=normalized_targets or None,
                )
                self.state_store.start_run(
                    username_filter=normalized_targets[0] if len(normalized_targets) == 1 else None,
                    target_usernames=normalized_targets or None,
                    resumed_from_user_id=resume_user_id,
                )

            users_to_process = self._load_users_to_process(normalized_targets or None)
            LOGGER.info("Loaded %s account(s) for sync", len(users_to_process))
            if resume_user_id:
                LOGGER.info("Resuming interrupted sync from user id %s", resume_user_id)

            should_skip_until_resume = resume_user_id is not None
            for user in users_to_process:
                username = user.get("username", "")
                if should_skip_until_resume:
                    if str(user.get("id")) != resume_user_id:
                        continue
                    should_skip_until_resume = False

                try:
                    self._process_user(user, summary)
                except Exception as exc:  # noqa: BLE001
                    message = f"{username or user.get('id', 'unknown')}: {exc}"
                    LOGGER.exception("Failed while processing user %s", username or user.get("id"))
                    summary.errors.append(message)
                    status = "partial_success"

                if self.settings.sleep_between_users_seconds > 0:
                    time.sleep(self.settings.sleep_between_users_seconds)
        except XApiError as exc:
            status = "failed"
            summary.errors.append(str(exc))
            if not self.settings.dry_run:
                self.state_store.finish_run(
                    status="failed",
                    users_processed=summary.users_checked,
                    posts_seen=summary.posts_seen,
                    photos_downloaded=summary.photos_downloaded,
                    videos_downloaded=summary.videos_downloaded,
                    error=str(exc),
                )
            raise
        except KeyboardInterrupt as exc:
            status = "failed"
            summary.errors.append("Interrupted by user.")
            if not self.settings.dry_run:
                self.state_store.finish_run(
                    status="failed",
                    users_processed=summary.users_checked,
                    posts_seen=summary.posts_seen,
                    photos_downloaded=summary.photos_downloaded,
                    videos_downloaded=summary.videos_downloaded,
                    error=str(exc) or "Interrupted by user.",
                )
            raise
        finally:
            if not self.settings.dry_run and status != "failed":
                self.state_store.finish_run(
                    status=status,
                    users_processed=summary.users_checked,
                    posts_seen=summary.posts_seen,
                    photos_downloaded=summary.photos_downloaded,
                    videos_downloaded=summary.videos_downloaded,
                    error=summary.errors[-1] if summary.errors else None,
                )
            self.db.finish_sync_run(
                run_id,
                status=status,
                users_checked=summary.users_checked,
                posts_seen=summary.posts_seen,
                photos_downloaded=summary.photos_downloaded,
                videos_downloaded=summary.videos_downloaded,
                errors=summary.errors,
            )

        return summary

    def _load_users_to_process(self, target_usernames: list[str] | None) -> list[dict[str, Any]]:
        if target_usernames:
            users = self.api_client.get_users_by_usernames(target_usernames)
            requested = {username.lower() for username in target_usernames}
            resolved = {str(user.get("username", "")).lower() for user in users}
            missing = sorted(requested - resolved)
            if missing:
                raise XApiError(
                    "Could not resolve these target usernames: " + ", ".join(missing)
                )
            return sorted(users, key=lambda item: str(item.get("username", "")).lower())

        if not self.settings.x_user_id:
            raise XApiError(
                "X_USER_ID is required when syncing the full following list. "
                "Set X_USER_ID or use TARGET_USERNAMES/--account."
            )

        return self.api_client.get_following(
            self.settings.x_user_id,
            max_users=self.settings.max_users_per_run,
        )

    def _process_user(self, user: dict[str, Any], summary: SyncSummary) -> None:
        user_id = str(user["id"])
        username = str(user.get("username") or user_id)
        display_name = user.get("name")
        protected = bool(user.get("protected", False))

        if not self.settings.dry_run:
            summary.users_checked += 1
            self.state_store.mark_user_started(
                user_id=user_id,
                username=username,
                users_processed=summary.users_checked,
                posts_seen=summary.posts_seen,
                photos_downloaded=summary.photos_downloaded,
                videos_downloaded=summary.videos_downloaded,
            )
            self.db.upsert_followed_user(
                x_user_id=user_id,
                username=username,
                display_name=display_name,
                protected=protected,
            )
        else:
            summary.users_checked += 1

        if protected:
            LOGGER.info("Skipping protected account: %s", username)
            if not self.settings.dry_run:
                self.db.mark_user_checked(user_id)
                self.state_store.mark_user_completed(
                    user_id=user_id,
                    username=username,
                    users_processed=summary.users_checked,
                    posts_seen=summary.posts_seen,
                    photos_downloaded=summary.photos_downloaded,
                    videos_downloaded=summary.videos_downloaded,
                )
            return

        state = self.db.get_followed_user_state(user_id)
        since_id = state.last_seen_tweet_id if state else None
        tweets = self.api_client.get_user_tweets(
            user_id,
            since_id=since_id,
            max_posts=self.settings.max_posts_per_user,
        )
        summary.posts_seen += len(tweets)

        if not tweets:
            LOGGER.info("No new posts for %s", username)
            if not self.settings.dry_run:
                self.db.mark_user_checked(user_id)
                self.state_store.mark_user_completed(
                    user_id=user_id,
                    username=username,
                    users_processed=summary.users_checked,
                    posts_seen=summary.posts_seen,
                    photos_downloaded=summary.photos_downloaded,
                    videos_downloaded=summary.videos_downloaded,
                )
            return

        newest_tweet_id = max(tweets, key=lambda item: int(item["id"]))["id"]
        ordered_tweets = sorted(tweets, key=lambda item: int(item["id"]))

        for tweet in ordered_tweets:
            downloadable_media = tweet.get("_downloadable_media", [])
            if not downloadable_media:
                continue

            photo_count = sum(1 for item in downloadable_media if item.get("type") == "photo")
            video_count = sum(1 for item in downloadable_media if item.get("type") == "video")
            LOGGER.info(
                "Processing %s photo(s) and %s video(s) from @%s tweet %s",
                photo_count,
                video_count,
                username,
                tweet["id"],
            )

            if self.settings.dry_run:
                continue

            self.state_store.mark_tweet_started(tweet_id=str(tweet["id"]))

            post_id = self.db.upsert_post(
                tweet_id=tweet["id"],
                author_x_user_id=str(tweet["author_id"]),
                username=username,
                created_at=tweet.get("created_at"),
                tweet_url=self._tweet_url(username, tweet["id"]),
                text=tweet.get("text", ""),
                lang=tweet.get("lang"),
                raw_json=tweet,
            )

            for index, media_item in enumerate(downloadable_media, start=1):
                media_key = str(media_item["media_key"])
                if self.db.media_exists(media_key):
                    LOGGER.info("Skipping duplicate media_key %s", media_key)
                    continue
                self.state_store.mark_media_started(media_key=media_key)

                media_type = str(media_item.get("type", ""))
                original_url = self._resolve_media_url(media_item)
                if not original_url:
                    LOGGER.warning(
                        "Downloadable media missing a usable URL for media_key %s",
                        media_key,
                    )
                    continue

                extension = self._resolve_media_extension(media_item, original_url)
                destination = build_destination_path(
                    self.settings.out_dir,
                    username,
                    tweet["id"],
                    index,
                    extension,
                )
                download_result = self.downloader.download_media(original_url, destination)
                if download_result.downloaded:
                    if media_type == "photo":
                        summary.photos_downloaded += 1
                    elif media_type == "video":
                        summary.videos_downloaded += 1

                media_payload = {
                    **media_item,
                    "tweet_id": tweet["id"],
                    "post_text": tweet.get("text", ""),
                }
                self.db.insert_media(
                    post_id=post_id,
                    media_key=media_key,
                    media_type=media_type or "unknown",
                    local_path=str(download_result.local_path),
                    original_url=original_url,
                    alt_text=media_item.get("alt_text"),
                    width=media_item.get("width"),
                    height=media_item.get("height"),
                    image_description=None,
                    tags=None,
                    file_sha256=download_result.sha256,
                    file_size_bytes=download_result.file_size_bytes,
                    raw_json=media_payload,
                )

        if not self.settings.dry_run:
            self.db.mark_user_checked(user_id, last_seen_tweet_id=str(newest_tweet_id))
            self.state_store.mark_user_completed(
                user_id=user_id,
                username=username,
                users_processed=summary.users_checked,
                posts_seen=summary.posts_seen,
                photos_downloaded=summary.photos_downloaded,
                videos_downloaded=summary.videos_downloaded,
            )

    @staticmethod
    def _tweet_url(username: str, tweet_id: str) -> str:
        return f"https://x.com/{username}/status/{tweet_id}"

    @staticmethod
    def _resolve_media_url(media_item: dict[str, Any]) -> str | None:
        media_type = media_item.get("type")
        if media_type == "photo":
            return build_photo_url(media_item.get("url"))
        if media_type == "video":
            return SyncService._best_video_variant_url(media_item.get("variants", []))
        return None

    @staticmethod
    def _resolve_media_extension(media_item: dict[str, Any], media_url: str) -> str:
        media_type = media_item.get("type")
        if media_type == "photo":
            return ".jpg"
        if media_type == "video":
            return infer_extension_from_url(media_url, ".mp4")
        return infer_extension_from_url(media_url, ".bin")

    @staticmethod
    def _best_video_variant_url(variants: list[dict[str, Any]] | Any) -> str | None:
        if not isinstance(variants, list):
            return None

        valid_variants = [
            variant
            for variant in variants
            if isinstance(variant, dict)
            and variant.get("url")
            and str(variant.get("content_type", "")).startswith("video/")
        ]
        if not valid_variants:
            return None

        best_variant = max(valid_variants, key=lambda item: int(item.get("bit_rate", 0) or 0))
        return str(best_variant["url"])
