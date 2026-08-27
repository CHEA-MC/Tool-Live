"""
database/database.py
=====================
Thin SQLite wrapper providing CRUD access to:
    sources, destinations, profiles, schedules, stream_history

Facebook stream keys are stored here, but are never printed directly;
callers must use core.security.mask_secret() before display, and this
module always chmod 600s the database file after writes.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from core.security import secure_file_permissions
from database.models import (
    Destination,
    Profile,
    Schedule,
    Source,
    StreamHistoryEntry,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    url         TEXT NOT NULL,
    type        TEXT NOT NULL DEFAULT 'video',
    status      TEXT NOT NULL DEFAULT 'unknown',
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS destinations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    rtmps_url   TEXT NOT NULL,
    stream_key  TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'unknown',
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS profiles (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    name                TEXT UNIQUE NOT NULL,
    resolution          TEXT NOT NULL DEFAULT '1280x720',
    fps                 INTEGER NOT NULL DEFAULT 30,
    video_bitrate_kbps  INTEGER NOT NULL DEFAULT 3500,
    audio_bitrate_kbps  INTEGER NOT NULL DEFAULT 128,
    encoder             TEXT NOT NULL DEFAULT 'libx264',
    preset              TEXT NOT NULL DEFAULT 'veryfast',
    gop                 INTEGER NOT NULL DEFAULT 60,
    threads             INTEGER NOT NULL DEFAULT 2,
    audio_codec         TEXT NOT NULL DEFAULT 'aac',
    allow_stream_copy   INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS schedules (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL,
    source_id       INTEGER NOT NULL,
    destination_id  INTEGER NOT NULL,
    profile_name    TEXT NOT NULL,
    run_at          TEXT NOT NULL,
    recurrence      TEXT NOT NULL DEFAULT 'once',
    cron_expression TEXT,
    enabled         INTEGER NOT NULL DEFAULT 1,
    last_run        TEXT,
    FOREIGN KEY (source_id) REFERENCES sources(id),
    FOREIGN KEY (destination_id) REFERENCES destinations(id)
);

CREATE TABLE IF NOT EXISTS stream_history (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    start_time          TEXT NOT NULL,
    end_time            TEXT,
    duration_seconds    INTEGER,
    source_name         TEXT NOT NULL,
    destination_name    TEXT NOT NULL,
    resolution          TEXT,
    bitrate_kbps        INTEGER,
    reconnect_count     INTEGER NOT NULL DEFAULT 0,
    exit_reason         TEXT NOT NULL DEFAULT 'unknown'
);
"""

DEFAULT_PROFILES = [
    Profile(None, "low_cpu", "1280x720", 30, 2500, 128, "libx264", "ultrafast", 60, 1, "aac", True),
    Profile(None, "balanced", "1280x720", 30, 3500, 128, "libx264", "veryfast", 60, 2, "aac", True),
    Profile(None, "high_quality", "1920x1080", 30, 5000, 160, "libx264", "fast", 60, 4, "aac", True),
]


class Database:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        secure_file_permissions(self.db_path)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()
            secure_file_permissions(self.db_path)

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA)
            existing = conn.execute("SELECT COUNT(*) c FROM profiles").fetchone()["c"]
            if existing == 0:
                for profile in DEFAULT_PROFILES:
                    self._insert_profile(conn, profile)

    # ---------------------------------------------------------------- sources
    def add_source(self, source: Source) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO sources (name, url, type, status, created_at) VALUES (?,?,?,?,?)",
                (source.name, source.url, source.type, source.status, source.created_at),
            )
            return cur.lastrowid

    def list_sources(self) -> list[Source]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM sources ORDER BY id").fetchall()
            return [Source(**dict(row)) for row in rows]

    def get_source(self, source_id: int) -> Source | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
            return Source(**dict(row)) if row else None

    def update_source(self, source: Source) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE sources SET name=?, url=?, type=?, status=? WHERE id=?",
                (source.name, source.url, source.type, source.status, source.id),
            )

    def delete_source(self, source_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM sources WHERE id=?", (source_id,))

    # ----------------------------------------------------------- destinations
    def add_destination(self, destination: Destination) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO destinations (name, rtmps_url, stream_key, status, created_at) "
                "VALUES (?,?,?,?,?)",
                (
                    destination.name,
                    destination.rtmps_url,
                    destination.stream_key,
                    destination.status,
                    destination.created_at,
                ),
            )
            return cur.lastrowid

    def list_destinations(self) -> list[Destination]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM destinations ORDER BY id").fetchall()
            return [Destination(**dict(row)) for row in rows]

    def get_destination(self, destination_id: int) -> Destination | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM destinations WHERE id=?", (destination_id,)
            ).fetchone()
            return Destination(**dict(row)) if row else None

    def update_destination(self, destination: Destination) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE destinations SET name=?, rtmps_url=?, stream_key=?, status=? WHERE id=?",
                (
                    destination.name,
                    destination.rtmps_url,
                    destination.stream_key,
                    destination.status,
                    destination.id,
                ),
            )

    def delete_destination(self, destination_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM destinations WHERE id=?", (destination_id,))

    # --------------------------------------------------------------- profiles
    def _insert_profile(self, conn: sqlite3.Connection, profile: Profile) -> int:
        cur = conn.execute(
            """INSERT INTO profiles
               (name, resolution, fps, video_bitrate_kbps, audio_bitrate_kbps,
                encoder, preset, gop, threads, audio_codec, allow_stream_copy)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                profile.name,
                profile.resolution,
                profile.fps,
                profile.video_bitrate_kbps,
                profile.audio_bitrate_kbps,
                profile.encoder,
                profile.preset,
                profile.gop,
                profile.threads,
                profile.audio_codec,
                int(profile.allow_stream_copy),
            ),
        )
        return cur.lastrowid

    def add_or_update_profile(self, profile: Profile) -> None:
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT id FROM profiles WHERE name=?", (profile.name,)
            ).fetchone()
            if existing:
                conn.execute(
                    """UPDATE profiles SET resolution=?, fps=?, video_bitrate_kbps=?,
                       audio_bitrate_kbps=?, encoder=?, preset=?, gop=?, threads=?,
                       audio_codec=?, allow_stream_copy=? WHERE name=?""",
                    (
                        profile.resolution,
                        profile.fps,
                        profile.video_bitrate_kbps,
                        profile.audio_bitrate_kbps,
                        profile.encoder,
                        profile.preset,
                        profile.gop,
                        profile.threads,
                        profile.audio_codec,
                        int(profile.allow_stream_copy),
                        profile.name,
                    ),
                )
            else:
                self._insert_profile(conn, profile)

    def list_profiles(self) -> list[Profile]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM profiles ORDER BY id").fetchall()
            profiles = []
            for row in rows:
                data = dict(row)
                data["allow_stream_copy"] = bool(data["allow_stream_copy"])
                profiles.append(Profile(**data))
            return profiles

    def get_profile(self, name: str) -> Profile | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM profiles WHERE name=?", (name,)).fetchone()
            if not row:
                return None
            data = dict(row)
            data["allow_stream_copy"] = bool(data["allow_stream_copy"])
            return Profile(**data)

    def delete_profile(self, name: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM profiles WHERE name=?", (name,))

    # -------------------------------------------------------------- schedules
    def add_schedule(self, schedule: Schedule) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """INSERT INTO schedules
                   (name, source_id, destination_id, profile_name, run_at,
                    recurrence, cron_expression, enabled, last_run)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    schedule.name,
                    schedule.source_id,
                    schedule.destination_id,
                    schedule.profile_name,
                    schedule.run_at,
                    schedule.recurrence,
                    schedule.cron_expression,
                    int(schedule.enabled),
                    schedule.last_run,
                ),
            )
            return cur.lastrowid

    def list_schedules(self, enabled_only: bool = False) -> list[Schedule]:
        with self._connect() as conn:
            query = "SELECT * FROM schedules"
            if enabled_only:
                query += " WHERE enabled=1"
            query += " ORDER BY run_at"
            rows = conn.execute(query).fetchall()
            schedules = []
            for row in rows:
                data = dict(row)
                data["enabled"] = bool(data["enabled"])
                schedules.append(Schedule(**data))
            return schedules

    def update_schedule_last_run(self, schedule_id: int, last_run: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE schedules SET last_run=? WHERE id=?", (last_run, schedule_id)
            )

    def delete_schedule(self, schedule_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM schedules WHERE id=?", (schedule_id,))

    # ---------------------------------------------------------------- history
    def start_history_entry(
        self, start_time: str, source_name: str, destination_name: str, resolution: str
    ) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """INSERT INTO stream_history
                   (start_time, source_name, destination_name, resolution,
                    reconnect_count, exit_reason)
                   VALUES (?,?,?,?,0,'running')""",
                (start_time, source_name, destination_name, resolution),
            )
            return cur.lastrowid

    def finish_history_entry(
        self,
        entry_id: int,
        end_time: str,
        duration_seconds: int,
        bitrate_kbps: int | None,
        reconnect_count: int,
        exit_reason: str,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """UPDATE stream_history
                   SET end_time=?, duration_seconds=?, bitrate_kbps=?,
                       reconnect_count=?, exit_reason=? WHERE id=?""",
                (end_time, duration_seconds, bitrate_kbps, reconnect_count, exit_reason, entry_id),
            )

    def list_history(self, limit: int = 50) -> list[StreamHistoryEntry]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM stream_history ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [StreamHistoryEntry(**dict(row)) for row in rows]
