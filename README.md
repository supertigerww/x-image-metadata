# X Image Metadata Archive

Standalone Python 3.11+ project for archiving photo and video media from posts by accounts you follow on X, using the official X API only.

## Features

- Uses `GET /2/users/{id}/following` to discover followed accounts.
- Uses `GET /2/users/{id}/tweets` to fetch recent posts.
- Stores posts and media metadata in SQLite.
- Downloads photo and video media.
- Avoids duplicate downloads with SQLite uniqueness checks and incremental sync state.
- Survives transient failures with retries, backoff, and rate-limit handling.
- Keeps the code simple for future bot integrations that can query SQLite and send files by `local_path`.

## Project Layout

```text
.
|-- .env.example
|-- README.md
|-- pyproject.toml
|-- data/
|-- images/
|-- logs/
`-- src/
    |-- __init__.py
    |-- config.py
    |-- db.py
    |-- downloader.py
    |-- main.py
    |-- sync.py
    `-- x_api.py
```

## Setup

1. Create and activate a Python 3.11+ virtual environment.
2. Install dependencies:

```bash
pip install -e .
```

3. Copy `.env.example` to `.env` and fill in your values.

## Environment Variables

- `X_BEARER_TOKEN`: X API bearer token.
- `X_USER_ID`: Your X user ID. Required for full-following syncs, optional when you use `TARGET_USERNAMES` or `--account`.
- `OUT_DIR`: Output media directory. Defaults to `./images`.
- `DB_PATH`: SQLite path. Defaults to `./data/x_assets.db`.
- `STATE_PATH`: JSON checkpoint path. Defaults to `./data/sync_state.json`.
- `TARGET_USERNAMES`: Optional comma-separated usernames to sync directly, without scanning your full following list.
- `MAX_USERS_PER_RUN`: Optional cap for followed users per run.
- `MAX_POSTS_PER_USER`: Defaults to `100`.
- `SLEEP_BETWEEN_USERS_SECONDS`: Defaults to `1`.
- `DRY_RUN`: Optional `true` or `false`.

## Initialize The Database

```bash
python -m src.main init-db
```

This creates the SQLite database, tables, and indexes. If SQLite FTS5 is available, it also creates `media_search_fts`.

## Run A Sync

```bash
python -m src.main sync
```

Useful options:

```bash
python -m src.main sync --dry-run
python -m src.main sync --max-users 5
python -m src.main sync --username some_account
python -m src.main sync --account some_account --account another_account
```

Notes:

- `--dry-run` fetches and logs what would be processed, but does not download files or advance incremental sync state.
- `--account` or `TARGET_USERNAMES` lets you sync only specific usernames and skips the full following-list lookup.
- By default the sync excludes retweets and replies.
- Photos are saved as `.jpg`, and videos use the highest-bitrate downloadable `video/*` variant exposed by the X API response when available.
- A JSON state file tracks the current user, tweet, and media key so interrupted runs can resume from the in-progress user on the next sync.
- Protected accounts are logged and skipped.
- Accounts that fail API access do not stop the rest of the run.

## Show Stats

```bash
python -m src.main stats
```

This prints totals for followed users, posts, media rows, downloaded photos, downloaded videos, and the current database path.

It also shows the current recovery state file path and last known sync status.

## Docker Or Cron

Cron example:

```cron
0 * * * * cd /path/to/x-image-metadata && /path/to/venv/bin/python -m src.main sync >> logs/cron.log 2>&1
```

Build the image:

```bash
docker build -t x-image-metadata .
```

Run a sync in Docker:

```bash
docker run --rm \
  --env-file .env \
  -v "$(pwd)/data:/app/data" \
  -v "$(pwd)/images:/app/images" \
  -v "$(pwd)/logs:/app/logs" \
  x-image-metadata sync
```

Initialize the database in Docker:

```bash
docker run --rm \
  --env-file .env \
  -v "$(pwd)/data:/app/data" \
  -v "$(pwd)/images:/app/images" \
  -v "$(pwd)/logs:/app/logs" \
  x-image-metadata init-db
```

Or use Docker Compose:

```bash
docker compose run --rm x-image-metadata init-db
docker compose run --rm x-image-metadata sync
```

## Notes

- This project uses the official X API only. It does not use scraping, browser automation, Selenium, or Playwright.
- Do not redistribute downloaded images or videos without permission from the content owners.
- X API access, rate limits, and pricing vary by plan. Check the current X developer documentation for your account limits before large syncs.
