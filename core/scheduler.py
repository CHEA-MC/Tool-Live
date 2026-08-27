"""
core/scheduler.py
==================
Lightweight, dependency-free (stdlib zoneinfo only) scheduler.

Runs a background thread that wakes up every 20 seconds, checks the
`schedules` table for due entries, and invokes a supplied callback to
start a stream. Supports one-time, daily, weekly and custom (cron-like
"HH:MM on weekday1,weekday2") recurrence.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Callable
from zoneinfo import ZoneInfo

from database.database import Database
from database.models import Schedule

logger = logging.getLogger("yt-fb-live.scheduler")

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def _now(tz_name: str) -> datetime:
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = ZoneInfo("UTC")
    return datetime.now(tz)


def is_due(schedule: Schedule, tz_name: str, tolerance_seconds: int = 30) -> bool:
    """Check whether a schedule entry should fire right now."""
    now = _now(tz_name)

    if schedule.recurrence == "once":
        run_at = datetime.fromisoformat(schedule.run_at)
        if run_at.tzinfo is None:
            run_at = run_at.replace(tzinfo=now.tzinfo)
        return schedule.last_run is None and abs((now - run_at).total_seconds()) <= tolerance_seconds

    if schedule.recurrence == "daily":
        target_time = datetime.fromisoformat(schedule.run_at)
        matches_time = (
            now.hour == target_time.hour
            and abs(now.minute - target_time.minute) == 0
            and now.second <= tolerance_seconds
        )
        already_ran_today = (
            schedule.last_run
            and datetime.fromisoformat(schedule.last_run).astimezone(now.tzinfo).date() == now.date()
        )
        return matches_time and not already_ran_today

    if schedule.recurrence == "weekly":
        target_time = datetime.fromisoformat(schedule.run_at)
        matches_day = now.weekday() == target_time.weekday()
        matches_time = now.hour == target_time.hour and now.minute == target_time.minute
        already_ran_this_week = (
            schedule.last_run
            and (now - datetime.fromisoformat(schedule.last_run).astimezone(now.tzinfo)).days < 6
        )
        return matches_day and matches_time and not already_ran_this_week and now.second <= tolerance_seconds

    if schedule.recurrence == "custom" and schedule.cron_expression:
        # Format: "HH:MM mon,wed,fri"
        try:
            time_part, days_part = schedule.cron_expression.split(" ", 1)
            hour, minute = (int(x) for x in time_part.split(":"))
            days = [d.strip().lower() for d in days_part.split(",")]
        except ValueError:
            return False
        matches = (
            WEEKDAYS[now.weekday()] in days
            and now.hour == hour
            and now.minute == minute
            and now.second <= tolerance_seconds
        )
        already_ran = (
            schedule.last_run
            and (now - datetime.fromisoformat(schedule.last_run).astimezone(now.tzinfo)).total_seconds()
            < 60
        )
        return matches and not already_ran

    return False


class Scheduler:
    def __init__(
        self,
        db: Database,
        timezone_name: str,
        on_due: Callable[[Schedule], None],
        poll_interval: int = 20,
    ):
        self.db = db
        self.timezone_name = timezone_name
        self.on_due = on_due
        self.poll_interval = poll_interval
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        logger.info("Scheduler started (poll every %ss, tz=%s)", self.poll_interval, self.timezone_name)

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._check_due()
            except Exception:
                logger.exception("Scheduler tick failed")
            self._stop_event.wait(self.poll_interval)

    def _check_due(self) -> None:
        for schedule in self.db.list_schedules(enabled_only=True):
            if is_due(schedule, self.timezone_name):
                logger.info("Schedule '%s' is due - triggering stream", schedule.name)
                self.db.update_schedule_last_run(
                    schedule.id, _now(self.timezone_name).isoformat()
                )
                try:
                    self.on_due(schedule)
                except Exception:
                    logger.exception("Failed to start scheduled stream '%s'", schedule.name)
