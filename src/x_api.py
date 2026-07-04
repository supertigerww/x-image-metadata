from __future__ import annotations

import logging
import time
from typing import Any

import requests

LOGGER = logging.getLogger(__name__)


class XApiError(RuntimeError):
    """Raised when the X API returns a non-recoverable error."""


class XApiClient:
    """Minimal X API v2 client for followed users and user timelines."""

    FOLLOWING_FIELDS = ["id", "name", "username", "protected"]
    USER_FIELDS = ["id", "name", "username", "protected"]
    TWEET_FIELDS = ["id", "text", "created_at", "author_id", "attachments", "lang"]
    EXPANSIONS = ["attachments.media_keys"]
    MEDIA_FIELDS = [
        "media_key",
        "type",
        "url",
        "alt_text",
        "width",
        "height",
        "preview_image_url",
        "duration_ms",
        "variants",
    ]

    def __init__(
        self,
        *,
        bearer_token: str,
        base_url: str,
        timeout_seconds: float,
        user_agent: str,
        max_retries: int = 5,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {bearer_token}",
                "User-Agent": user_agent,
                "Accept": "application/json",
            }
        )

    def get_following(
        self,
        user_id: str,
        *,
        max_users: int | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch followed accounts for the authenticated user's account id."""

        users: list[dict[str, Any]] = []
        pagination_token: str | None = None

        while True:
            remaining = None if max_users is None else max(max_users - len(users), 0)
            if remaining == 0:
                break

            params = {
                "max_results": min(remaining or 1000, 1000),
                "user.fields": ",".join(self.FOLLOWING_FIELDS),
            }
            if pagination_token:
                params["pagination_token"] = pagination_token

            payload = self._request_json("GET", f"/users/{user_id}/following", params=params)
            batch = payload.get("data", [])
            users.extend(batch)

            meta = payload.get("meta", {})
            pagination_token = meta.get("next_token")
            if not pagination_token or not batch:
                break

        return users[:max_users] if max_users is not None else users

    def get_users_by_usernames(self, usernames: list[str]) -> list[dict[str, Any]]:
        """Resolve one or more usernames to user objects."""

        if not usernames:
            return []

        users: list[dict[str, Any]] = []
        for start in range(0, len(usernames), 100):
            chunk = usernames[start : start + 100]
            payload = self._request_json(
                "GET",
                "/users/by",
                params={
                    "usernames": ",".join(chunk),
                    "user.fields": ",".join(self.USER_FIELDS),
                },
            )
            users.extend(payload.get("data", []))

            errors = payload.get("errors", [])
            if errors:
                missing = ", ".join(
                    str(error.get("value") or error.get("detail") or "unknown")
                    for error in errors
                )
                LOGGER.warning("Some target usernames could not be resolved: %s", missing)

        return users

    def get_user_tweets(
        self,
        user_id: str,
        *,
        since_id: str | None = None,
        max_posts: int = 100,
    ) -> list[dict[str, Any]]:
        """Fetch recent posts for a single X user, including media expansions."""

        tweets: list[dict[str, Any]] = []
        includes_media: dict[str, dict[str, Any]] = {}
        pagination_token: str | None = None

        while len(tweets) < max_posts:
            params: dict[str, Any] = {
                "exclude": "replies,retweets",
                "tweet.fields": ",".join(self.TWEET_FIELDS),
                "expansions": ",".join(self.EXPANSIONS),
                "media.fields": ",".join(self.MEDIA_FIELDS),
                "max_results": min(max_posts - len(tweets), 100),
            }
            if since_id:
                params["since_id"] = since_id
            if pagination_token:
                params["pagination_token"] = pagination_token

            payload = self._request_json("GET", f"/users/{user_id}/tweets", params=params)
            batch = payload.get("data", [])
            tweets.extend(batch)

            for media_item in payload.get("includes", {}).get("media", []):
                media_key = media_item.get("media_key")
                if media_key:
                    includes_media[media_key] = media_item

            meta = payload.get("meta", {})
            pagination_token = meta.get("next_token")
            if not pagination_token or not batch:
                break

        for tweet in tweets:
            attachments = tweet.get("attachments", {})
            media_keys = attachments.get("media_keys", [])
            tweet["_downloadable_media"] = [
                includes_media[key]
                for key in media_keys
                if key in includes_media and includes_media[key].get("type") in {"photo", "video"}
            ]

        return tweets[:max_posts]

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"

        for attempt in range(1, self.max_retries + 1):
            response: requests.Response | None = None
            try:
                response = self.session.request(
                    method,
                    url,
                    params=params,
                    timeout=self.timeout_seconds,
                )

                if response.status_code == 429:
                    self._sleep_for_rate_limit(response)
                    continue
                if 500 <= response.status_code < 600:
                    self._sleep_for_retry(attempt)
                    continue
                if response.status_code >= 400:
                    raise XApiError(
                        f"X API request failed ({response.status_code}) for {path}: {response.text}"
                    )

                return response.json()
            except requests.RequestException as exc:
                LOGGER.warning(
                    "Transient X API error on attempt %s/%s for %s: %s",
                    attempt,
                    self.max_retries,
                    path,
                    exc,
                )
                if attempt >= self.max_retries:
                    raise XApiError(f"X API request failed after retries for {path}") from exc
                self._sleep_for_retry(attempt)
            finally:
                if response is not None:
                    response.close()

        raise XApiError(f"X API request exhausted retries for {path}")

    def _sleep_for_rate_limit(self, response: requests.Response) -> None:
        retry_after = response.headers.get("retry-after")
        rate_limit_reset = response.headers.get("x-rate-limit-reset")
        sleep_seconds = 60.0

        if retry_after:
            try:
                sleep_seconds = max(float(retry_after), 1.0)
            except ValueError:
                sleep_seconds = 60.0
        elif rate_limit_reset:
            try:
                sleep_seconds = max(float(rate_limit_reset) - time.time(), 1.0)
            except ValueError:
                sleep_seconds = 60.0

        LOGGER.warning("X API rate limited; sleeping %.1f seconds", sleep_seconds)
        time.sleep(sleep_seconds)

    def _sleep_for_retry(self, attempt: int) -> None:
        sleep_seconds = min(2**attempt, 60)
        LOGGER.info("Sleeping %.1f seconds before X API retry", sleep_seconds)
        time.sleep(sleep_seconds)
