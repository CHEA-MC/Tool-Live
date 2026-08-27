"""
core/ffmpeg_manager.py
=======================
The streaming engine.

Two classes are provided:

    FFmpegManager   - owns a single yt-dlp | ffmpeg pipeline. Knows how
                       to start it, stop it gracefully, parse its stderr
                       for live stats, and report crashes.

    StreamController - wraps an FFmpegManager with the auto-reconnect
                        policy (bounded retries + exponential backoff),
                        and writes start/stop events into the database
                        stream_history table.

Design notes:
    - The pipeline is: `yt-dlp -o - <url>` piped into
      `ffmpeg -i - ... -f flv rtmps://...`
      This avoids ever writing the source video to disk.
    - If the profile allows it and the source is already H.264/AAC
      compatible, `-c:v copy -c:a copy` is used (no re-encode, minimal
      CPU). Otherwise the profile's encoder/bitrate/preset settings are
      used to transcode.
    - All secrets (stream key) are redacted before anything is logged.
"""

from __future__ import annotations

import logging
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Callable, Optional

from core.security import redact_ffmpeg_command
from core.youtube import build_ytdlp_command
from database.models import Profile

logger = logging.getLogger("yt-fb-live.ffmpeg")

FFMPEG_STATS_RE = re.compile(
    r"frame=\s*(?P<frame>\d+)\s+fps=\s*(?P<fps>[\d.]+)\s+q=(?P<q>[\-\d.]+)\s+"
    r"(L?size=)?\s*(?P<size>\S+)?\s*time=(?P<time>[\d:.]+)\s+"
    r"bitrate=\s*(?P<bitrate>[\d.]+)kbits/s(\s+speed=\s*(?P<speed>[\d.]+)x)?"
)

ERROR_PATTERNS = [
    (re.compile(r"Connection refused", re.I), "Connection refused by destination"),
    (re.compile(r"Broken pipe", re.I), "Connection to Facebook lost (broken pipe)"),
    (re.compile(r"Operation timed out|Connection timed out", re.I), "Connection timed out"),
    (re.compile(r"RTMP_Connect0|RTMP.*failed", re.I), "RTMP handshake with Facebook failed"),
    (re.compile(r"HTTP error 4\d\d", re.I), "YouTube source returned an HTTP client error"),
    (re.compile(r"Unable to open|No such file", re.I), "Input source could not be opened"),
    (re.compile(r"Server returned 5\d\d", re.I), "Facebook ingest server error"),
]


class StreamState(str, Enum):
    IDLE = "idle"
    STARTING = "starting"
    LIVE = "live"
    RECONNECTING = "reconnecting"
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"


@dataclass
class StreamStats:
    state: StreamState = StreamState.IDLE
    frame: int = 0
    fps: float = 0.0
    bitrate_kbps: float = 0.0
    speed: float = 0.0
    time_position: str = "00:00:00"
    resolution: str = ""
    dropped_frames: int = 0
    pid: Optional[int] = None
    started_at: Optional[float] = None
    reconnect_count: int = 0
    last_error: str = ""


@dataclass
class ReconnectPolicy:
    enabled: bool = True
    max_retries: int = 10
    initial_delay: int = 5
    max_delay: int = 60
    exponential_backoff: bool = True

    def delay_for_attempt(self, attempt: int) -> int:
        if not self.exponential_backoff:
            return min(self.initial_delay, self.max_delay)
        delay = self.initial_delay * (2 ** max(attempt - 1, 0))
        return int(min(delay, self.max_delay))


def build_ffmpeg_command(
    ffmpeg_path: str,
    profile: Profile,
    output_url: str,
    low_resource: bool = False,
) -> list[str]:
    """
    Build the FFmpeg command line that reads from stdin (piped from
    yt-dlp) and pushes an FLV stream to Facebook's RTMPS ingest.
    """
    width, height = (profile.resolution.split("x") + ["", ""])[:2]

    cmd: list[str] = [
        ffmpeg_path,
        "-hide_banner",
        "-loglevel", "info",
        "-re",
        "-i", "pipe:0",
    ]

    if profile.allow_stream_copy:
        cmd += ["-c:v", "copy", "-c:a", "copy"]
    else:
        threads = 1 if low_resource else profile.threads
        cmd += [
            "-c:v", profile.encoder,
            "-preset", "ultrafast" if low_resource else profile.preset,
            "-b:v", f"{profile.video_bitrate_kbps}k",
            "-maxrate", f"{profile.video_bitrate_kbps}k",
            "-bufsize", f"{profile.video_bitrate_kbps * 2}k",
            "-g", str(profile.gop),
            "-r", str(profile.fps),
            "-threads", str(threads),
        ]
        if width and height:
            cmd += ["-s", f"{width}x{height}"]
        cmd += [
            "-c:a", profile.audio_codec,
            "-b:a", f"{profile.audio_bitrate_kbps}k",
            "-ar", "44100",
        ]

    cmd += [
        "-flvflags", "no_duration_filesize",
        "-f", "flv",
        output_url,
    ]
    return cmd


class FFmpegManager:
    """Owns exactly one yt-dlp -> ffmpeg pipeline."""

    def __init__(
        self,
        ytdlp_path: str,
        ffmpeg_path: str,
        source_url: str,
        output_url: str,
        profile: Profile,
        low_resource: bool = False,
        on_stats: Optional[Callable[[StreamStats], None]] = None,
        on_exit: Optional[Callable[[int, str], None]] = None,
        secrets: Optional[list[str]] = None,
    ):
        self.ytdlp_path = ytdlp_path
        self.ffmpeg_path = ffmpeg_path
        self.source_url = source_url
        self.output_url = output_url
        self.profile = profile
        self.low_resource = low_resource
        self.on_stats = on_stats
        self.on_exit = on_exit
        self.secrets = secrets or []

        self.stats = StreamStats()
        self._ytdlp_proc: Optional[subprocess.Popen] = None
        self._ffmpeg_proc: Optional[subprocess.Popen] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._stop_requested = threading.Event()
        self._lock = threading.Lock()

    @property
    def is_running(self) -> bool:
        return self._ffmpeg_proc is not None and self._ffmpeg_proc.poll() is None

    def start(self) -> None:
        with self._lock:
            if self.is_running:
                return
            self._stop_requested.clear()
            self.stats = StreamStats(state=StreamState.STARTING, started_at=time.time())

            ytdlp_cmd = build_ytdlp_command(self.source_url, self.ytdlp_path)
            ffmpeg_cmd = build_ffmpeg_command(
                self.ffmpeg_path, self.profile, self.output_url, self.low_resource
            )

            logger.info("yt-dlp command: %s", redact_ffmpeg_command(ytdlp_cmd, self.secrets))
            logger.info("ffmpeg command: %s", redact_ffmpeg_command(ffmpeg_cmd, self.secrets))

            self._ytdlp_proc = subprocess.Popen(
                ytdlp_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=10 ** 7,
            )
            self._ffmpeg_proc = subprocess.Popen(
                ffmpeg_cmd,
                stdin=self._ytdlp_proc.stdout,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
            # Allow yt-dlp to receive SIGPIPE if ffmpeg exits first.
            if self._ytdlp_proc.stdout:
                self._ytdlp_proc.stdout.close()

            self.stats.pid = self._ffmpeg_proc.pid
            self._reader_thread = threading.Thread(target=self._read_stderr, daemon=True)
            self._reader_thread.start()

    def _read_stderr(self) -> None:
        assert self._ffmpeg_proc is not None and self._ffmpeg_proc.stderr is not None
        last_error = ""
        for line in self._ffmpeg_proc.stderr:
            line = line.strip()
            if not line:
                continue
            self._parse_line(line)
            for pattern, human_message in ERROR_PATTERNS:
                if pattern.search(line):
                    last_error = human_message
                    self.stats.last_error = human_message
                    break

        exit_code = self._ffmpeg_proc.wait()
        if self._ytdlp_proc and self._ytdlp_proc.poll() is None:
            self._ytdlp_proc.terminate()

        if self._stop_requested.is_set():
            self.stats.state = StreamState.STOPPED
            reason = "stopped_by_user"
        elif exit_code == 0:
            self.stats.state = StreamState.STOPPED
            reason = "completed"
        else:
            self.stats.state = StreamState.FAILED
            reason = last_error or f"ffmpeg exited with code {exit_code}"

        if self.on_exit:
            self.on_exit(exit_code, reason)

    def _parse_line(self, line: str) -> None:
        match = FFMPEG_STATS_RE.search(line)
        if match:
            self.stats.state = StreamState.LIVE
            self.stats.frame = int(match.group("frame") or 0)
            self.stats.fps = float(match.group("fps") or 0.0)
            self.stats.bitrate_kbps = float(match.group("bitrate") or 0.0)
            self.stats.time_position = match.group("time") or self.stats.time_position
            speed = match.group("speed")
            self.stats.speed = float(speed) if speed else self.stats.speed
            if self.on_stats:
                self.on_stats(self.stats)
        if "drop=" in line:
            drop_match = re.search(r"drop=(\d+)", line)
            if drop_match:
                self.stats.dropped_frames = int(drop_match.group(1))
        if "Stream #0" in line and "Video:" in line:
            res_match = re.search(r"(\d{2,5})x(\d{2,5})", line)
            if res_match:
                self.stats.resolution = f"{res_match.group(1)}x{res_match.group(2)}"

    def stop(self, timeout: float = 8.0) -> None:
        with self._lock:
            self._stop_requested.set()
            self.stats.state = StreamState.STOPPING
            for proc in (self._ffmpeg_proc, self._ytdlp_proc):
                if proc and proc.poll() is None:
                    proc.terminate()
            deadline = time.time() + timeout
            for proc in (self._ffmpeg_proc, self._ytdlp_proc):
                if proc:
                    remaining = max(deadline - time.time(), 0)
                    try:
                        proc.wait(timeout=remaining)
                    except subprocess.TimeoutExpired:
                        proc.kill()
            if self._reader_thread and self._reader_thread.is_alive():
                self._reader_thread.join(timeout=2.0)
            self.stats.state = StreamState.STOPPED


class StreamController:
    """
    High-level controller that runs an FFmpegManager with a bounded,
    exponential-backoff auto-reconnect policy, and records history
    into the database.
    """

    def __init__(
        self,
        ytdlp_path: str,
        ffmpeg_path: str,
        source_url: str,
        source_name: str,
        output_url: str,
        destination_name: str,
        profile: Profile,
        reconnect: ReconnectPolicy,
        db,
        low_resource: bool = False,
        secrets: Optional[list[str]] = None,
        on_stats: Optional[Callable[[StreamStats], None]] = None,
        on_state_change: Optional[Callable[[StreamState, str], None]] = None,
    ):
        self.ytdlp_path = ytdlp_path
        self.ffmpeg_path = ffmpeg_path
        self.source_url = source_url
        self.source_name = source_name
        self.output_url = output_url
        self.destination_name = destination_name
        self.profile = profile
        self.reconnect = reconnect
        self.db = db
        self.low_resource = low_resource
        self.secrets = secrets or []
        self.on_stats = on_stats
        self.on_state_change = on_state_change

        self.manager: Optional[FFmpegManager] = None
        self.stats = StreamStats()
        self._history_id: Optional[int] = None
        self._start_time: Optional[float] = None
        self._reconnect_attempt = 0
        self._next_retry_seconds = 0
        self._stopped_by_user = threading.Event()
        self._supervisor_thread: Optional[threading.Thread] = None

    @property
    def is_active(self) -> bool:
        return self.manager is not None and self.manager.is_running

    def start(self) -> None:
        self._stopped_by_user.clear()
        self._start_time = time.time()
        self._history_id = self.db.start_history_entry(
            start_time=datetime.now(timezone.utc).isoformat(),
            source_name=self.source_name,
            destination_name=self.destination_name,
            resolution=self.profile.resolution,
        )
        self._supervisor_thread = threading.Thread(target=self._run_supervised, daemon=True)
        self._supervisor_thread.start()

    def _run_supervised(self) -> None:
        while not self._stopped_by_user.is_set():
            self.manager = FFmpegManager(
                ytdlp_path=self.ytdlp_path,
                ffmpeg_path=self.ffmpeg_path,
                source_url=self.source_url,
                output_url=self.output_url,
                profile=self.profile,
                low_resource=self.low_resource,
                on_stats=self._handle_stats,
                on_exit=self._handle_exit_and_wait,
                secrets=self.secrets,
            )
            exit_event = threading.Event()

            def on_exit(code: int, reason: str, _event=exit_event) -> None:
                self.stats.last_error = reason
                _event.set()

            self.manager.on_exit = on_exit
            self.manager.start()
            self._notify_state(StreamState.STARTING, "Launching stream pipeline")
            exit_event.wait()

            if self._stopped_by_user.is_set():
                break

            should_retry = self._should_reconnect()
            if not should_retry:
                self._finalize_history("failed" if self.stats.last_error else "completed")
                self._notify_state(StreamState.FAILED, self.stats.last_error or "Stream ended")
                return

            self._reconnect_attempt += 1
            self.stats.reconnect_count = self._reconnect_attempt
            delay = self.reconnect.delay_for_attempt(self._reconnect_attempt)
            self._next_retry_seconds = delay
            self._notify_state(
                StreamState.RECONNECTING,
                f"Reconnect attempt {self._reconnect_attempt}/{self.reconnect.max_retries} "
                f"in {delay}s",
            )
            waited = 0
            while waited < delay and not self._stopped_by_user.is_set():
                time.sleep(1)
                waited += 1
                self._next_retry_seconds = delay - waited

        self._finalize_history("stopped_by_user")
        self._notify_state(StreamState.STOPPED, "Stream stopped")

    def _should_reconnect(self) -> bool:
        if not self.reconnect.enabled:
            return False
        return self._reconnect_attempt < self.reconnect.max_retries

    def _handle_stats(self, stats: StreamStats) -> None:
        self.stats.frame = stats.frame
        self.stats.fps = stats.fps
        self.stats.bitrate_kbps = stats.bitrate_kbps
        self.stats.speed = stats.speed
        self.stats.time_position = stats.time_position
        self.stats.resolution = stats.resolution or self.profile.resolution
        self.stats.dropped_frames = stats.dropped_frames
        self.stats.pid = stats.pid
        self.stats.state = StreamState.LIVE
        if self.on_stats:
            self.on_stats(self.stats)

    def _handle_exit_and_wait(self, code: int, reason: str) -> None:
        # Real synchronization happens via the exit_event closure created
        # in _run_supervised; this callback only records the human reason.
        self.stats.last_error = reason

    def _notify_state(self, state: StreamState, message: str) -> None:
        self.stats.state = state
        if self.on_state_change:
            self.on_state_change(state, message)

    def stop(self) -> None:
        self._stopped_by_user.set()
        if self.manager:
            self.manager.stop()
        if self._supervisor_thread:
            self._supervisor_thread.join(timeout=15)

    def restart(self) -> None:
        self.stop()
        self._reconnect_attempt = 0
        self.start()

    def _finalize_history(self, exit_reason: str) -> None:
        if self._history_id is None or self._start_time is None:
            return
        duration = int(time.time() - self._start_time)
        self.db.finish_history_entry(
            entry_id=self._history_id,
            end_time=datetime.now(timezone.utc).isoformat(),
            duration_seconds=duration,
            bitrate_kbps=int(self.stats.bitrate_kbps) or None,
            reconnect_count=self._reconnect_attempt,
            exit_reason=exit_reason,
        )
        self._history_id = None
