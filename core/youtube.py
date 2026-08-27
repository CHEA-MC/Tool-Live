"""
core/youtube.py
================
YouTube URL validation and metadata resolution using yt-dlp.

This module only ever resolves and streams URLs the user supplies.
It never searches YouTube or downloads/stores full copies of media;
it asks yt-dlp for metadata (and, when starting a stream, hands the
same URL directly to the FFmpeg pipeline via ffmpeg_manager).

IMPORTANT: Only use this to (re)broadcast content you own or are
explicitly authorized to stream. Respect YouTube's Terms of Service
and the rights of content owners.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass

YOUTUBE_URL_RE = re.compile(
    r"^(https?://)?(www\.)?(youtube\.com/(watch\?v=|live/|shorts/)|youtu\.be/)[\w\-]+",
    re.IGNORECASE,
)


@dataclass
class YouTubeInfo:
    ok: bool
    title: str = ""
    is_live: bool = False
    duration: float | None = None
    resolution: str = ""
    error: str = ""


def is_valid_youtube_url(url: str) -> bool:
    return bool(YOUTUBE_URL_RE.match(url.strip()))


def probe_source(url: str, ytdlp_path: str = "yt-dlp", timeout: int = 25) -> YouTubeInfo:
    """
    Ask yt-dlp for metadata about a YouTube URL without downloading it.
    Used to validate a source and show info to the user before streaming.
    """
    if not is_valid_youtube_url(url):
        return YouTubeInfo(ok=False, error="URL does not look like a valid YouTube link.")

    cmd = [ytdlp_path, "-J", "--no-warnings", "--no-playlist", url]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, check=False
        )
    except FileNotFoundError:
        return YouTubeInfo(ok=False, error="yt-dlp binary not found on PATH.")
    except subprocess.TimeoutExpired:
        return YouTubeInfo(ok=False, error="Timed out contacting YouTube.")

    if result.returncode != 0:
        message = result.stderr.strip().splitlines()[-1] if result.stderr else "Unknown error"
        return YouTubeInfo(ok=False, error=message)

    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        return YouTubeInfo(ok=False, error="Could not parse yt-dlp metadata output.")

    width = data.get("width")
    height = data.get("height")
    resolution = f"{width}x{height}" if width and height else ""

    return YouTubeInfo(
        ok=True,
        title=data.get("title", "Unknown title"),
        is_live=bool(data.get("is_live", False)),
        duration=data.get("duration"),
        resolution=resolution,
    )


def build_ytdlp_command(
    url: str,
    ytdlp_path: str = "yt-dlp",
    format_selector: str = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best",
) -> list[str]:
    """
    Build the yt-dlp command that streams the authorized source to stdout,
    ready to be piped into FFmpeg. No file is written to disk.

    For an in-progress YouTube live broadcast, yt-dlp joins at the current
    live position by default (the correct behavior for rebroadcasting).
    """
    return [
        ytdlp_path,
        "--no-warnings",
        "--no-playlist",
        "--no-part",
        "-f",
        format_selector,
        "-o",
        "-",
        url,
    ]
