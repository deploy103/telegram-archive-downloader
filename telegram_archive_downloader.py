#!/usr/bin/env python3
"""Telegram channel media archiver.

This CLI keeps user credentials, target channel, session, output directory, and
test limits configurable so the same code can be reused for different channels.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
import mimetypes
import os
import re
import sqlite3
import sys
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - optional dependency guard
    load_dotenv = None

from telethon import TelegramClient, utils
from telethon.errors import FloodWaitError, RPCError


WINDOWS_FORBIDDEN = '<>:"/\\|?*'
WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

RUN_LOG_HANDLE: Any = None


class TeeStream:
    """Mirror console output to a durable UTF-8 log file."""

    def __init__(self, primary: Any, log_file: Any) -> None:
        self.primary = primary
        self.log_file = log_file

    def write(self, text: str) -> int:
        if self.primary is not None:
            self.primary.write(text)
        self.log_file.write(text)
        return len(text)

    def flush(self) -> None:
        if self.primary is not None:
            self.primary.flush()
        self.log_file.flush()


def configure_run_log(output_dir: Path) -> Path:
    """Persist stdout/stderr so interrupted jobs retain their history."""
    global RUN_LOG_HANDLE
    if RUN_LOG_HANDLE is not None:
        return output_dir / "telegram_downloader.log"
    output_dir.mkdir(parents=True, exist_ok=True)
    log_path = output_dir / "telegram_downloader.log"
    RUN_LOG_HANDLE = log_path.open("a", encoding="utf-8", buffering=1)
    sys.stdout = TeeStream(sys.stdout, RUN_LOG_HANDLE)
    sys.stderr = TeeStream(sys.stderr, RUN_LOG_HANDLE)
    print(f"\n=== run started {datetime.now().astimezone().isoformat(timespec='seconds')} ===", flush=True)
    return log_path


@dataclass(frozen=True)
class RuntimeConfig:
    api_id: int
    api_hash: str
    channel: str | None
    session: Path | str
    output_dir: Path
    manifest_path: Path
    profile: str
    name_source: str
    flat_output: bool


def load_environment() -> None:
    if load_dotenv is not None:
        load_dotenv()


def env_first(*names: str) -> str | None:
    for name in names:
        value = os.getenv(name)
        if value:
            return value
    return None


def positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be 1 or greater")
    return parsed


def resolve_config(
    args: argparse.Namespace,
    *,
    require_channel: bool,
    require_api: bool = True,
) -> RuntimeConfig:
    api_id_raw = args.api_id or env_first("TELEGRAM_API_ID")
    api_hash = args.api_hash or env_first("TELEGRAM_API_HASH")
    channel = args.channel or env_first("TELEGRAM_CHANNEL", "CHANNEL")

    missing = []
    if require_api and not api_id_raw:
        missing.append("TELEGRAM_API_ID or --api-id")
    if require_api and not api_hash:
        missing.append("TELEGRAM_API_HASH or --api-hash")
    if require_channel and not channel:
        missing.append("TELEGRAM_CHANNEL/CHANNEL or --channel")
    if missing:
        raise ValueError("Missing required config: " + ", ".join(missing))

    if require_api:
        try:
            api_id = int(api_id_raw)
        except (TypeError, ValueError) as exc:
            raise ValueError("TELEGRAM_API_ID/--api-id must be an integer") from exc
    else:
        api_id = int(api_id_raw) if api_id_raw else 0

    profile = args.profile or env_first("TELEGRAM_PROFILE") or "default"
    session = args.session or env_first("TELEGRAM_SESSION")
    if not session:
        session_dir = Path(args.session_dir or env_first("TELEGRAM_SESSION_DIR") or ".telegram_sessions")
        session = session_dir / sanitize_path_part(profile)

    output_dir = Path(args.output or env_first("DOWNLOAD_DIR") or "downloads").expanduser()
    manifest_path = Path(args.manifest).expanduser() if args.manifest else output_dir / "archive_manifest.sqlite3"

    return RuntimeConfig(
        api_id=api_id,
        api_hash=str(api_hash or ""),
        channel=channel,
        session=Path(session).expanduser() if isinstance(session, str) else session,
        output_dir=output_dir,
        manifest_path=manifest_path,
        profile=profile,
        name_source=args.name_source,
        flat_output=bool(getattr(args, "flat", False)),
    )


def sanitize_path_part(value: str) -> str:
    value = sanitize_filename(value, default="default")
    return re.sub(r"[^A-Za-z0-9._ -]+", "_", value).strip(" ._") or "default"


def sanitize_filename(value: str, *, default: str = "file") -> str:
    value = unicodedata.normalize("NFC", value or "").strip()
    cleaned = []
    for char in value:
        if char in WINDOWS_FORBIDDEN or ord(char) < 32:
            cleaned.append("_")
        else:
            cleaned.append(char)
    value = "".join(cleaned)
    value = re.sub(r"\s+", " ", value).strip(" .")
    if not value:
        value = default

    stem = value.split(".", 1)[0].upper()
    if stem in WINDOWS_RESERVED_NAMES:
        value = f"_{value}"

    if len(value) > 180:
        suffix = Path(value).suffix
        stem = value[: 180 - len(suffix)].rstrip(" .")
        value = f"{stem}{suffix}"
    return value


def first_non_empty_line(text: str | None) -> str | None:
    if not text:
        return None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return None


def get_file_extension(message: Any, telegram_filename: str | None, mime_type: str | None) -> str:
    if telegram_filename:
        suffix = Path(telegram_filename).suffix
        if suffix:
            return suffix

    file_obj = getattr(message, "file", None)
    ext = getattr(file_obj, "ext", None)
    if ext:
        return ext if ext.startswith(".") else f".{ext}"

    if mime_type:
        guessed = mimetypes.guess_extension(mime_type)
        if guessed:
            return guessed
    return ""


def build_filename(record: dict[str, Any], *, name_source: str) -> str:
    telegram_filename = record.get("telegram_filename")
    post_title = record.get("post_title")
    ext = record.get("extension") or ""

    if name_source == "telegram" and telegram_filename:
        base = Path(telegram_filename).stem
    elif name_source == "message-id":
        base = f"message_{record['message_id']}"
    else:
        base = post_title or (Path(telegram_filename).stem if telegram_filename else None)
        if not base:
            base = f"message_{record['message_id']}"

    filename = sanitize_filename(base, default=f"message_{record['message_id']}")
    if ext and not filename.lower().endswith(ext.lower()):
        filename = f"{filename}{ext}"
    return sanitize_filename(filename, default=f"message_{record['message_id']}{ext}")


def dedupe_path(path: Path, message_id: int) -> Path:
    if not path.exists():
        return path

    suffix = path.suffix
    stem = path.stem
    candidate = path.with_name(f"{stem} [{message_id}]{suffix}")
    index = 2
    while candidate.exists():
        candidate = path.with_name(f"{stem} [{message_id}-{index}]{suffix}")
        index += 1
    return candidate


def dedupe_reserved_path(path: Path, message_id: int, reserved: set[Path]) -> Path:
    """Choose a path that is unique against files and concurrent reservations."""
    candidate = dedupe_path(path, message_id)
    if candidate not in reserved:
        return candidate
    suffix = path.suffix
    stem = path.stem
    candidate = path.with_name(f"{stem} [{message_id}]{suffix}")
    index = 2
    while candidate.exists() or candidate in reserved:
        candidate = path.with_name(f"{stem} [{message_id}-{index}]{suffix}")
        index += 1
    return candidate


def channel_candidates(channel: str) -> Iterable[str | int]:
    raw = channel.strip()
    yielded: list[str | int] = [raw]
    if raw.lstrip("-").isdigit():
        numeric = int(raw)
        yielded.insert(0, numeric)
        if raw.isdigit():
            yielded.insert(1, int(f"-100{raw}"))
    return yielded


async def resolve_channel(client: TelegramClient, channel: str) -> Any:
    last_error: Exception | None = None
    for candidate in channel_candidates(channel):
        try:
            return await client.get_entity(candidate)
        except Exception as exc:  # Telethon raises several entity-specific errors.
            last_error = exc
    raise RuntimeError(f"Could not resolve channel {channel!r}: {last_error}") from last_error


def channel_slug(entity: Any) -> str:
    username = getattr(entity, "username", None)
    title = getattr(entity, "title", None) or getattr(entity, "first_name", None)
    peer_id = utils.get_peer_id(entity)
    return sanitize_path_part(username or title or str(peer_id))


def init_manifest(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel_key TEXT NOT NULL,
            channel_title TEXT,
            message_id INTEGER NOT NULL,
            message_date TEXT,
            media_kind TEXT,
            telegram_filename TEXT,
            post_title TEXT,
            mime_type TEXT,
            size INTEGER,
            extension TEXT,
            saved_path TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            error TEXT,
            downloaded_at TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(channel_key, message_id)
        );
        CREATE INDEX IF NOT EXISTS idx_files_status ON files(status);
        CREATE INDEX IF NOT EXISTS idx_files_channel ON files(channel_key);
        """
    )
    return conn


def upsert_pending(conn: sqlite3.Connection, record: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT INTO files (
            channel_key, channel_title, message_id, message_date, media_kind,
            telegram_filename, post_title, mime_type, size, extension, status
        ) VALUES (
            :channel_key, :channel_title, :message_id, :message_date, :media_kind,
            :telegram_filename, :post_title, :mime_type, :size, :extension, 'pending'
        )
        ON CONFLICT(channel_key, message_id) DO UPDATE SET
            channel_title=excluded.channel_title,
            message_date=excluded.message_date,
            media_kind=excluded.media_kind,
            telegram_filename=excluded.telegram_filename,
            post_title=excluded.post_title,
            mime_type=excluded.mime_type,
            size=excluded.size,
            extension=excluded.extension,
            status=CASE
                WHEN files.status = 'completed' THEN files.status
                ELSE 'pending'
            END,
            error=CASE
                WHEN files.status = 'completed' THEN files.error
                ELSE NULL
            END,
            updated_at=CURRENT_TIMESTAMP
        """,
        record,
    )
    conn.commit()


def get_manifest_row(conn: sqlite3.Connection, channel_key: str, message_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM files WHERE channel_key = ? AND message_id = ?",
        (channel_key, message_id),
    ).fetchone()


def update_status(
    conn: sqlite3.Connection,
    channel_key: str,
    message_id: int,
    status: str,
    *,
    saved_path: Path | None = None,
    error: str | None = None,
) -> None:
    conn.execute(
        """
        UPDATE files
        SET status = ?,
            saved_path = COALESCE(?, saved_path),
            error = ?,
            downloaded_at = CASE WHEN ? = 'completed' THEN CURRENT_TIMESTAMP ELSE downloaded_at END,
            updated_at = CURRENT_TIMESTAMP
        WHERE channel_key = ? AND message_id = ?
        """,
        (
            status,
            str(saved_path) if saved_path else None,
            error,
            status,
            channel_key,
            message_id,
        ),
    )
    conn.commit()


def status_counts(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT status, COUNT(*) AS count FROM files GROUP BY status ORDER BY status"
    ).fetchall()


def recover_interrupted_downloads(conn: sqlite3.Connection) -> None:
    """Return stale in-progress rows to pending while preserving their part files."""
    conn.execute(
        "UPDATE files SET status = 'pending', updated_at = CURRENT_TIMESTAMP "
        "WHERE status = 'downloading'"
    )
    conn.commit()


def make_record(message: Any, entity: Any) -> dict[str, Any] | None:
    file_obj = getattr(message, "file", None)
    if not getattr(message, "media", None) or file_obj is None:
        return None

    telegram_filename = getattr(file_obj, "name", None)
    mime_type = getattr(file_obj, "mime_type", None)
    extension = get_file_extension(message, telegram_filename, mime_type)
    media_kind = "photo" if getattr(message, "photo", None) else "document"

    return {
        "channel_key": str(utils.get_peer_id(entity)),
        "channel_title": getattr(entity, "title", None) or getattr(entity, "username", None),
        "message_id": int(message.id),
        "message_date": message.date.isoformat() if message.date else None,
        "media_kind": media_kind,
        "telegram_filename": telegram_filename,
        "post_title": first_non_empty_line(getattr(message, "message", None)),
        "mime_type": mime_type,
        "size": getattr(file_obj, "size", None),
        "extension": extension,
    }


def target_directory(config: RuntimeConfig, entity: Any, record: dict[str, Any]) -> Path:
    if config.flat_output:
        return config.output_dir

    date_text = record.get("message_date") or ""
    year = date_text[:4] if len(date_text) >= 4 else "unknown"
    month = date_text[5:7] if len(date_text) >= 7 else "unknown"
    return config.output_dir / channel_slug(entity) / year / month


def target_path(config: RuntimeConfig, entity: Any, record: dict[str, Any]) -> Path:
    directory = target_directory(config, entity, record)
    filename = build_filename(record, name_source=config.name_source)
    return dedupe_path(directory / filename, int(record["message_id"]))


async def open_client(config: RuntimeConfig, *, allow_login: bool) -> TelegramClient:
    client = TelegramClient(str(config.session), config.api_id, config.api_hash)
    if allow_login:
        await client.start()
    else:
        await client.connect()
        if not await client.is_user_authorized():
            await client.disconnect()
            raise RuntimeError("Session is not authorized. Run the login command first.")
    return client


async def iter_media(
    client: TelegramClient,
    entity: Any,
    *,
    limit: int | None,
    oldest_first: bool,
) -> Iterable[tuple[Any, dict[str, Any]]]:
    media_count = 0
    async for message in client.iter_messages(entity, reverse=oldest_first):
        record = make_record(message, entity)
        if record is None:
            continue
        yield message, record
        media_count += 1
        if limit and media_count >= limit:
            break


async def iter_manifest_media(
    client: TelegramClient,
    entity: Any,
    conn: sqlite3.Connection,
    *,
    limit: int | None,
    oldest_first: bool,
) -> Iterable[tuple[Any, dict[str, Any]]]:
    """Fetch known messages by ID in batches instead of rescanning the channel."""
    channel_key = str(utils.get_peer_id(entity))
    direction = "ASC" if oldest_first else "DESC"
    sql = f"SELECT message_id FROM files WHERE channel_key = ? ORDER BY message_id {direction}"
    params: list[Any] = [channel_key]
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    ids = [int(row[0]) for row in conn.execute(sql, params).fetchall()]

    for start in range(0, len(ids), 100):
        batch_ids = ids[start : start + 100]
        messages = await client.get_messages(entity, ids=batch_ids)
        by_id = {int(message.id): message for message in messages if message is not None}
        for message_id in batch_ids:
            message = by_id.get(message_id)
            if message is None:
                continue
            record = make_record(message, entity)
            if record is not None:
                yield message, record


async def download_one(
    client: TelegramClient,
    message: Any,
    target: Path,
    expected_size: int | None,
) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    part_path = target.with_name(f"{target.name}.part")
    if expected_size and part_path.exists() and part_path.stat().st_size > expected_size:
        part_path.unlink()

    offset = part_path.stat().st_size if part_path.exists() else 0
    if expected_size and offset == expected_size:
        part_path.replace(target)
        return target

    started_at = time.monotonic()
    started_offset = offset
    last_report = 0.0
    last_checkpoint = time.monotonic()
    if offset:
        print(f"resuming: {message.id} from {offset:,} bytes", flush=True)

    # Telegram permits 512 KiB chunks. A partial file is appended from its exact
    # byte offset, so a stopped job does not discard already downloaded data.
    while expected_size is None or offset < expected_size:
        try:
            with part_path.open("ab") as output:
                async for chunk in client.iter_download(
                    message.media,
                    offset=offset,
                    chunk_size=512 * 1024,
                    request_size=512 * 1024,
                ):
                    output.write(chunk)
                    offset += len(chunk)
                    now = time.monotonic()
                    if now - last_checkpoint >= 10:
                        output.flush()
                        os.fsync(output.fileno())
                        last_checkpoint = now
                    if now - last_report >= 2:
                        elapsed = max(now - started_at, 0.001)
                        speed = (offset - started_offset) / elapsed
                        percent = (offset / expected_size * 100) if expected_size else 0
                        print(
                            f"progress: {message.id} {offset:,}/{expected_size or 0:,} "
                            f"({percent:.1f}%) {speed / 1024 / 1024:.2f} MiB/s",
                            flush=True,
                        )
                        last_report = now
            break
        except FloodWaitError as exc:
            wait_for = int(getattr(exc, "seconds", 0)) or 1
            print(f"flood-wait: {message.id} sleeping {wait_for}s", file=sys.stderr, flush=True)
            await asyncio.sleep(wait_for)
            offset = part_path.stat().st_size if part_path.exists() else 0

    if not part_path.exists():
        raise RuntimeError("Telegram did not return a downloaded file path")

    actual_size = part_path.stat().st_size
    if expected_size is not None and expected_size > 0 and actual_size != expected_size:
        raise RuntimeError(f"Size mismatch: expected {expected_size}, got {actual_size}")

    part_path.replace(target)
    return target


async def command_login(args: argparse.Namespace) -> int:
    config = resolve_config(args, require_channel=False)
    client = await open_client(config, allow_login=True)
    try:
        me = await client.get_me()
        username = f"@{me.username}" if getattr(me, "username", None) else "no-username"
        print(f"login ok: user_id={me.id}, username={username}")
        if config.channel:
            entity = await resolve_channel(client, config.channel)
            print(f"channel ok: title={getattr(entity, 'title', None)}, peer_id={utils.get_peer_id(entity)}")
    finally:
        await client.disconnect()
    return 0


async def command_scan(args: argparse.Namespace) -> int:
    config = resolve_config(args, require_channel=True)
    configure_run_log(config.output_dir)
    conn = init_manifest(config.manifest_path)
    client = await open_client(config, allow_login=False)
    scanned = 0
    try:
        entity = await resolve_channel(client, config.channel or "")
        async for _message, record in iter_media(
            client,
            entity,
            limit=args.limit,
            oldest_first=args.oldest_first,
        ):
            upsert_pending(conn, record)
            scanned += 1
    finally:
        await client.disconnect()
        conn.close()
    print(f"scan ok: media={scanned}, manifest={config.manifest_path}")
    return 0


async def command_pull(args: argparse.Namespace) -> int:
    config = resolve_config(args, require_channel=True)
    log_path = configure_run_log(config.output_dir)
    print(f"log-file: {log_path}", flush=True)
    conn = init_manifest(config.manifest_path)
    recover_interrupted_downloads(conn)
    client = await open_client(config, allow_login=False)
    stats = {"completed": 0, "skipped": 0, "failed": 0}
    running: set[asyncio.Task[None]] = set()
    reserved_paths: set[Path] = set()

    async def download_record(message: Any, record: dict[str, Any], path: Path) -> None:
        try:
            if args.dry_run:
                print(f"dry-run: {record['message_id']} -> {path}")
                stats["skipped"] += 1
                update_status(conn, record["channel_key"], record["message_id"], "pending", saved_path=path)
                return
            final_path = await download_one(client, message, path, record.get("size"))
            update_status(conn, record["channel_key"], record["message_id"], "completed", saved_path=final_path)
            stats["completed"] += 1
            print(f"downloaded: {record['message_id']} -> {final_path}", flush=True)
        except asyncio.CancelledError:
            update_status(conn, record["channel_key"], record["message_id"], "pending", saved_path=path)
            raise
        except Exception as exc:
            stats["failed"] += 1
            update_status(
                conn,
                record["channel_key"],
                record["message_id"],
                "failed",
                saved_path=path,
                error=str(exc),
            )
            print(f"failed: {record['message_id']}: {exc}", file=sys.stderr, flush=True)
        finally:
            reserved_paths.discard(path)

    try:
        entity = await resolve_channel(client, config.channel or "")
        channel_key = str(utils.get_peer_id(entity))
        known_count = conn.execute(
            "SELECT COUNT(*) FROM files WHERE channel_key = ?", (channel_key,)
        ).fetchone()[0]
        if known_count:
            print(f"manifest-fast-path: {known_count:,} known files", flush=True)
            media_source = iter_manifest_media(
                client, entity, conn, limit=args.limit, oldest_first=args.oldest_first
            )
        else:
            media_source = iter_media(
                client, entity, limit=args.limit, oldest_first=args.oldest_first
            )
        async for message, record in media_source:
            upsert_pending(conn, record)
            row = get_manifest_row(conn, record["channel_key"], record["message_id"])
            saved_path = Path(row["saved_path"]) if row and row["saved_path"] else None
            if (
                not args.force
                and row
                and row["status"] == "completed"
                and saved_path
                and saved_path.exists()
                and saved_path.parent == target_directory(config, entity, record)
            ):
                stats["skipped"] += 1
                continue

            if saved_path and saved_path.parent == target_directory(config, entity, record):
                path = saved_path
            else:
                directory = target_directory(config, entity, record)
                filename = build_filename(record, name_source=config.name_source)
                path = dedupe_reserved_path(directory / filename, int(record["message_id"]), reserved_paths)
            reserved_paths.add(path)
            update_status(conn, record["channel_key"], record["message_id"], "downloading", saved_path=path)
            running.add(asyncio.create_task(download_record(message, record, path)))
            if len(running) >= args.concurrency:
                done, running = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    await task
        if running:
            await asyncio.gather(*running)
    finally:
        await client.disconnect()
        conn.close()

    print(
        "pull done: "
        f"completed={stats['completed']}, skipped={stats['skipped']}, failed={stats['failed']}"
    )
    return 1 if stats["failed"] else 0


async def command_status(args: argparse.Namespace) -> int:
    config = resolve_config(args, require_channel=False, require_api=False)
    if not config.manifest_path.exists():
        print(f"manifest not found: {config.manifest_path}")
        return 1
    conn = init_manifest(config.manifest_path)
    try:
        rows = status_counts(conn)
        if not rows:
            print("manifest is empty")
        for row in rows:
            print(f"{row['status']}: {row['count']}")
    finally:
        conn.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--api-id", type=int, help="Telegram API ID. Prefer TELEGRAM_API_ID.")
    common.add_argument("--api-hash", help="Telegram API hash. Prefer TELEGRAM_API_HASH.")
    common.add_argument("--channel", help="Channel username, invite link, or known numeric ID.")
    common.add_argument("--profile", help="Profile name used for the default session path.")
    common.add_argument("--session", help="Explicit Telethon session path/name.")
    common.add_argument("--session-dir", help="Directory for profile-based sessions.")
    common.add_argument("--output", help="Download output directory.")
    common.add_argument("--manifest", help="SQLite manifest path.")
    common.add_argument(
        "--flat",
        action="store_true",
        help="Save every downloaded file directly in --output without channel/year/month folders.",
    )
    common.add_argument(
        "--name-source",
        choices=("caption", "telegram", "message-id"),
        default="caption",
        help="Filename source. caption uses the first non-empty message line first.",
    )

    parser = argparse.ArgumentParser(
        description="Download Telegram channel media with a reusable user-provided API config."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("login", parents=[common], help="Authorize or validate a Telegram session.")

    scan = subparsers.add_parser("scan", parents=[common], help="Scan media metadata into the manifest.")
    scan.add_argument("--limit", type=positive_int, help="Scan at most this many media messages.")
    scan.add_argument("--oldest-first", action="store_true", help="Scan from oldest media first.")

    pull = subparsers.add_parser("pull", parents=[common], help="Scan and download media.")
    pull.add_argument("--limit", type=positive_int, help="Download at most this many media messages.")
    pull.add_argument("--oldest-first", action="store_true", help="Download oldest media first.")
    pull.add_argument("--dry-run", action="store_true", help="Resolve paths without downloading files.")
    pull.add_argument("--force", action="store_true", help="Redownload even if manifest says completed.")
    pull.add_argument(
        "--concurrency",
        type=positive_int,
        choices=range(1, 5),
        default=3,
        metavar="1-4",
        help="Concurrent file downloads (default: 3, maximum: 4).",
    )

    subparsers.add_parser("status", parents=[common], help="Show manifest status counts.")
    return parser


async def dispatch(args: argparse.Namespace) -> int:
    if args.command == "login":
        return await command_login(args)
    if args.command == "scan":
        return await command_scan(args)
    if args.command == "pull":
        return await command_pull(args)
    if args.command == "status":
        return await command_status(args)
    raise AssertionError(f"unknown command: {args.command}")


def main(argv: list[str] | None = None) -> int:
    load_environment()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return asyncio.run(dispatch(args))
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    except (ValueError, RuntimeError, RPCError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
