#!/usr/bin/env python3
"""
main.py
=======
Entry point for the YouTube -> Facebook Live Manager.

Usage:
    python3 main.py                              # interactive menu
    python3 main.py --start --source URL --key K [--profile balanced]
    python3 main.py --stop
    python3 main.py --status
    python3 main.py --low-resource

Only rebroadcast content you own or are explicitly authorized to stream.
"""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from config import CONFIG, DB_FILE, LOG_DIR, AppConfig, ensure_directories
from core.facebook import build_full_rtmps_url, validate_rtmps_url, validate_stream_key
from core.ffmpeg_manager import ReconnectPolicy, StreamController, StreamStats, StreamState
from core.scheduler import Scheduler
from core.security import create_env_from_example
from database.database import Database
from database.models import Schedule


def setup_logging(log_level: str) -> logging.Logger:
    ensure_directories()
    logger = logging.getLogger("yt-fb-live")
    logger.setLevel(getattr(logging, log_level.upper(), logging.INFO))
    logger.handlers.clear()

    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    app_handler = logging.handlers.RotatingFileHandler(
        LOG_DIR / "app.log", maxBytes=5 * 1024 * 1024, backupCount=5
    )
    app_handler.setFormatter(formatter)
    logger.addHandler(app_handler)

    error_handler = logging.handlers.RotatingFileHandler(
        LOG_DIR / "error.log", maxBytes=5 * 1024 * 1024, backupCount=5
    )
    error_handler.setLevel(logging.ERROR)
    error_handler.setFormatter(formatter)
    logger.addHandler(error_handler)

    ffmpeg_handler = logging.handlers.RotatingFileHandler(
        LOG_DIR / "ffmpeg.log", maxBytes=5 * 1024 * 1024, backupCount=5
    )
    ffmpeg_handler.setFormatter(formatter)
    logging.getLogger("yt-fb-live.ffmpeg").addHandler(ffmpeg_handler)
    logging.getLogger("yt-fb-live.ffmpeg").setLevel(logging.INFO)

    return logger


@dataclass
class AppContext:
    config: AppConfig
    db: Database
    logger: logging.Logger
    controllers: dict = field(default_factory=dict)
    scheduler: Scheduler | None = None

    def primary_controller(self) -> StreamController | None:
        return self.controllers.get("primary")

    def primary_active(self) -> bool:
        controller = self.primary_controller()
        return bool(controller and controller.is_active)

    @staticmethod
    def idle_stats() -> StreamStats:
        return StreamStats(state=StreamState.IDLE)

    def on_schedule_due(self, schedule: Schedule) -> None:
        source = self.db.get_source(schedule.source_id)
        destination = self.db.get_destination(schedule.destination_id)
        profile = self.db.get_profile(schedule.profile_name) or self.db.list_profiles()[0]
        if not source or not destination:
            self.logger.error("Scheduled stream '%s' has a missing source/destination", schedule.name)
            return
        output_url = build_full_rtmps_url(destination.rtmps_url, destination.stream_key)
        reconnect_policy = ReconnectPolicy(
            enabled=self.config.reconnect.enabled,
            max_retries=self.config.reconnect.max_retries,
            initial_delay=self.config.reconnect.initial_delay,
            max_delay=self.config.reconnect.max_delay,
            exponential_backoff=self.config.reconnect.exponential_backoff,
        )
        controller = StreamController(
            ytdlp_path=self.config.ytdlp_path,
            ffmpeg_path=self.config.ffmpeg_path,
            source_url=source.url,
            source_name=source.name,
            output_url=output_url,
            destination_name=destination.name,
            profile=profile,
            reconnect=reconnect_policy,
            db=self.db,
            low_resource=self.config.low_resource_mode,
            secrets=[destination.stream_key],
        )
        controller.start()
        self.controllers["primary"] = controller
        self.logger.info("Scheduled stream '%s' started", schedule.name)


def build_context() -> AppContext:
    ensure_directories()
    logger = setup_logging(CONFIG.log_level)
    db = Database(DB_FILE)
    ctx = AppContext(config=CONFIG, db=db, logger=logger)
    ctx.scheduler = Scheduler(db, CONFIG.timezone, ctx.on_schedule_due)
    ctx.scheduler.start()
    return ctx


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="YouTube -> Facebook Live Manager")
    parser.add_argument("--start", action="store_true", help="Start a stream immediately")
    parser.add_argument("--stop", action="store_true", help="Stop the running stream")
    parser.add_argument("--status", action="store_true", help="Print current stream status")
    parser.add_argument("--source", help="YouTube video/live URL (used with --start)")
    parser.add_argument("--key", help="Facebook stream key (used with --start)")
    parser.add_argument(
        "--rtmps-url",
        default="rtmps://live-api-s.facebook.com:443/rtmp/",
        help="Facebook RTMPS base URL",
    )
    parser.add_argument("--profile", default=None, help="Profile name (low_cpu/balanced/high_quality/custom)")
    parser.add_argument("--low-resource", action="store_true", help="Force low-resource mode")
    return parser.parse_args()


def cli_start(ctx: AppContext, args: argparse.Namespace) -> int:
    from core.youtube import is_valid_youtube_url

    if not args.source or not args.key:
        print("ERROR: --start requires --source <YOUTUBE_URL> --key <FB_STREAM_KEY>")
        return 2
    if not is_valid_youtube_url(args.source):
        print("ERROR: --source does not look like a valid YouTube URL.")
        return 2
    key_check = validate_stream_key(args.key)
    url_check = validate_rtmps_url(args.rtmps_url)
    if not key_check.ok or not url_check.ok:
        print(f"ERROR: {key_check.message if not key_check.ok else url_check.message}")
        return 2

    profile_name = args.profile or ctx.config.default_profile
    profile = ctx.db.get_profile(profile_name)
    if not profile:
        print(f"ERROR: profile '{profile_name}' not found.")
        return 2

    output_url = build_full_rtmps_url(args.rtmps_url, args.key)
    reconnect_policy = ReconnectPolicy(
        enabled=ctx.config.reconnect.enabled,
        max_retries=ctx.config.reconnect.max_retries,
        initial_delay=ctx.config.reconnect.initial_delay,
        max_delay=ctx.config.reconnect.max_delay,
        exponential_backoff=ctx.config.reconnect.exponential_backoff,
    )
    controller = StreamController(
        ytdlp_path=ctx.config.ytdlp_path,
        ffmpeg_path=ctx.config.ffmpeg_path,
        source_url=args.source,
        source_name=args.source,
        output_url=output_url,
        destination_name="cli-destination",
        profile=profile,
        reconnect=reconnect_policy,
        db=ctx.db,
        low_resource=args.low_resource or ctx.config.low_resource_mode,
        secrets=[args.key],
    )
    controller.start()
    print("Stream launch requested. Use --status to check progress.")
    # Keep the foreground process alive so the pipeline keeps running
    # when invoked directly (use the systemd service for persistence).
    try:
        while controller.is_active or controller.stats.state == StreamState.RECONNECTING:
            time.sleep(2)
    except KeyboardInterrupt:
        controller.stop()
    return 0


def main() -> int:
    args = parse_args()
    create_env_from_example(Path(__file__).resolve().parent)
    ctx = build_context()

    if args.low_resource:
        ctx.config.low_resource_mode = True

    if args.start:
        return cli_start(ctx, args)
    if args.stop:
        controller = ctx.primary_controller()
        if controller:
            controller.stop()
            print("Stream stopped.")
        else:
            print("No active stream.")
        return 0
    if args.status:
        controller = ctx.primary_controller()
        if not controller:
            print("Status: IDLE (no active stream)")
        else:
            s = controller.stats
            print(f"Status: {s.state.value.upper()}")
            print(f"Bitrate: {s.bitrate_kbps/1000:.2f} Mbps  FPS: {s.fps}  PID: {s.pid}")
            print(f"Reconnects: {s.reconnect_count}")
        return 0

    # No CLI action given: launch the interactive terminal UI.
    from ui.menus import main_menu_loop

    main_menu_loop(ctx)
    return 0


if __name__ == "__main__":
    sys.exit(main())
