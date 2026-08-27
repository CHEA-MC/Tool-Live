"""
database/models.py
===================
Plain dataclasses that mirror the SQLite schema used by database.py.
Kept dependency-free so they can be imported anywhere without pulling
in the sqlite3 connection.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Source:
    id: int | None
    name: str
    url: str
    type: str = "video"          # "video" | "live"
    status: str = "unknown"      # "ok" | "unavailable" | "unknown"
    created_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())


@dataclass
class Destination:
    id: int | None
    name: str
    rtmps_url: str
    stream_key: str
    status: str = "unknown"
    created_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())


@dataclass
class Profile:
    id: int | None
    name: str
    resolution: str = "1280x720"
    fps: int = 30
    video_bitrate_kbps: int = 3500
    audio_bitrate_kbps: int = 128
    encoder: str = "libx264"
    preset: str = "veryfast"
    gop: int = 60
    threads: int = 2
    audio_codec: str = "aac"
    allow_stream_copy: bool = True


@dataclass
class Schedule:
    id: int | None
    name: str
    source_id: int
    destination_id: int
    profile_name: str
    run_at: str            # ISO 8601, timezone-aware
    recurrence: str = "once"   # "once" | "daily" | "weekly" | "custom"
    cron_expression: str | None = None
    enabled: bool = True
    last_run: str | None = None


@dataclass
class StreamHistoryEntry:
    id: int | None
    start_time: str
    end_time: str | None
    duration_seconds: int | None
    source_name: str
    destination_name: str
    resolution: str
    bitrate_kbps: int | None
    reconnect_count: int
    exit_reason: str
