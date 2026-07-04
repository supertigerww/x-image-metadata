from __future__ import annotations

import hashlib
import logging
import os
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import requests

LOGGER = logging.getLogger(__name__)
SAFE_NAME_RE: Final[re.Pattern[str]] = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(slots=True)
class DownloadResult:
    """Result of a downloaded or reused file."""

    local_path: Path
    sha256: str
    file_size_bytes: int
    downloaded: bool


def sanitize_component(value: str, fallback: str = "unknown") -> str:
    """Return a filesystem-safe path component."""

    sanitized = SAFE_NAME_RE.sub("_", value).strip("._")
    return sanitized or fallback


def build_photo_url(url: str | None) -> str | None:
    """Normalize a photo URL to request the original size when possible."""

    if not url:
        return None

    parsed = urlparse(url)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query.setdefault("name", "orig")
    return urlunparse(parsed._replace(query=urlencode(query)))


def infer_extension_from_url(url: str, fallback: str) -> str:
    """Infer a filename extension from a URL, falling back when necessary."""

    suffix = Path(urlparse(url).path).suffix.lower()
    if suffix and len(suffix) <= 8:
        return suffix
    return fallback


def build_destination_path(
    out_dir: Path,
    username: str,
    tweet_id: str,
    index: int,
    extension: str,
) -> Path:
    """Construct the canonical local path for a downloaded media file."""

    safe_username = sanitize_component(username)
    normalized_extension = extension if extension.startswith(".") else f".{extension}"
    filename = f"{tweet_id}_{index}{normalized_extension}"
    safe_filename = sanitize_component(
        filename,
        fallback=f"{tweet_id}_{index}{normalized_extension}",
    )
    return out_dir / safe_username / safe_filename


def compute_file_metadata(path: Path) -> tuple[str, int]:
    """Compute SHA256 and file size for an existing file."""

    hasher = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
            size += len(chunk)
    return hasher.hexdigest(), size


class Downloader:
    """Streaming downloader with retry and rate-limit handling."""

    def __init__(
        self,
        *,
        timeout_seconds: float,
        user_agent: str,
        overwrite_existing: bool = False,
        max_retries: int = 4,
        backoff_base_seconds: float = 2.0,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.overwrite_existing = overwrite_existing
        self.max_retries = max_retries
        self.backoff_base_seconds = backoff_base_seconds
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": user_agent})

    def download_media(self, url: str, destination: Path) -> DownloadResult:
        """Download a media file to disk or reuse an existing file."""

        destination.parent.mkdir(parents=True, exist_ok=True)

        if destination.exists() and not self.overwrite_existing:
            sha256, file_size_bytes = compute_file_metadata(destination)
            LOGGER.info("Reusing existing file without overwrite: %s", destination)
            return DownloadResult(
                local_path=destination,
                sha256=sha256,
                file_size_bytes=file_size_bytes,
                downloaded=False,
            )

        for attempt in range(1, self.max_retries + 1):
            response: requests.Response | None = None
            temp_path: Path | None = None
            try:
                response = self.session.get(url, stream=True, timeout=self.timeout_seconds)
                if response.status_code == 429:
                    self._sleep_for_rate_limit(response)
                    continue
                if 500 <= response.status_code < 600:
                    self._sleep_for_retry(attempt)
                    continue
                response.raise_for_status()

                with tempfile.NamedTemporaryFile(
                    prefix="ximg_",
                    suffix=".tmp",
                    dir=str(destination.parent),
                    delete=False,
                ) as tmp:
                    temp_path = Path(tmp.name)
                    hasher = hashlib.sha256()
                    size = 0
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        if not chunk:
                            continue
                        tmp.write(chunk)
                        hasher.update(chunk)
                        size += len(chunk)

                if destination.exists() and self.overwrite_existing:
                    destination.unlink()
                os.replace(temp_path, destination)
                return DownloadResult(
                    local_path=destination,
                    sha256=hasher.hexdigest(),
                    file_size_bytes=size,
                    downloaded=True,
                )
            except requests.RequestException as exc:
                LOGGER.warning(
                    "Media download failed on attempt %s/%s for %s: %s",
                    attempt,
                    self.max_retries,
                    url,
                    exc,
                )
                if attempt >= self.max_retries:
                    raise
                self._sleep_for_retry(attempt)
            finally:
                if temp_path is not None and temp_path.exists():
                    try:
                        temp_path.unlink()
                    except OSError:
                        LOGGER.warning("Failed to remove temporary file: %s", temp_path)
                if response is not None:
                    response.close()

        raise RuntimeError(f"Failed to download media after retries: {url}")

    def download_photo(self, url: str, destination: Path) -> DownloadResult:
        """Backward-compatible photo download wrapper."""

        return self.download_media(url, destination)

    def _sleep_for_rate_limit(self, response: requests.Response) -> None:
        retry_after = response.headers.get("retry-after")
        sleep_seconds = 60.0
        if retry_after:
            try:
                sleep_seconds = max(float(retry_after), 1.0)
            except ValueError:
                sleep_seconds = 60.0
        LOGGER.warning("Rate limited while downloading media; sleeping %.1f seconds", sleep_seconds)
        time.sleep(sleep_seconds)

    def _sleep_for_retry(self, attempt: int) -> None:
        sleep_seconds = self.backoff_base_seconds ** attempt
        LOGGER.info("Sleeping %.1f seconds before retry", sleep_seconds)
        time.sleep(sleep_seconds)
