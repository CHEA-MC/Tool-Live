"""
ui/menus.py
===========
All interactive terminal screens. Each function receives the running
`AppContext` (defined in main.py) and drives one menu / wizard. Kept
separate from main.py so the control loop stays readable.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from rich import box
from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.table import Table

from core.facebook import (
    build_full_rtmps_url,
    test_destination_reachable,
    validate_rtmps_url,
    validate_stream_key,
)
from core.ffmpeg_manager import ReconnectPolicy, StreamController, StreamState
from core.monitor import SystemMonitor
from core.security import mask_secret
from core.youtube import is_valid_youtube_url, probe_source
from database.models import Destination, Profile, Schedule, Source
from ui.dashboard import render_full_dashboard, render_server_table, render_stream_monitor
from ui.prompts import (
    ask_int,
    ask_menu_choice,
    ask_resolution_choice,
    ask_text,
    ask_yes_no,
    console,
    pause,
)

if TYPE_CHECKING:
    from main import AppContext

MENU_ITEMS = [
    ("1", "Dashboard"),
    ("2", "Start Live"),
    ("3", "Stop Live"),
    ("4", "Restart Live"),
    ("5", "Stream Profiles"),
    ("6", "YouTube Sources"),
    ("7", "Facebook Destinations"),
    ("8", "Schedule Live"),
    ("9", "Auto Reconnect"),
    ("10", "Stream Monitor"),
    ("11", "Server Monitor"),
    ("12", "Stream Logs"),
    ("13", "Stream History"),
    ("14", "Multi-Stream"),
    ("15", "Configuration"),
    ("16", "Security"),
    ("17", "System Service"),
    ("18", "Update"),
    ("19", "Backup / Restore"),
    ("20", "Help"),
    ("0", "Exit"),
]


def render_main_menu(ctx: "AppContext") -> Panel:
    table = Table.grid(padding=(0, 3))
    table.add_column()
    table.add_column()
    rows = [(f"[cyan][{k}][/] {v}") for k, v in MENU_ITEMS]
    for i in range(0, len(rows), 2):
        left = rows[i]
        right = rows[i + 1] if i + 1 < len(rows) else ""
        table.add_row(left, right)
    status = "[bold green]LIVE[/]" if ctx.primary_active() else "[dim]IDLE[/]"
    header = Panel(
        f"Status: {status}    Active streams: {len(ctx.controllers)}",
        border_style="blue",
    )
    return Panel.fit(table, title="Main Menu", border_style="magenta", box=box.ROUNDED), header


def main_menu_loop(ctx: "AppContext") -> None:
    while True:
        console.clear()
        console.print(render_header_banner())
        menu_panel, header_panel = render_main_menu(ctx)
        console.print(header_panel)
        console.print(menu_panel)
        choice = ask_menu_choice("Select an option", [k for k, _ in MENU_ITEMS])
        handler = ROUTES.get(choice)
        if handler is None:
            continue
        if choice == "0":
            handle_exit(ctx)
            break
        try:
            handler(ctx)
        except KeyboardInterrupt:
            console.print("\n[yellow]Cancelled.[/]")
            pause()


def render_header_banner() -> Panel:
    return Panel(
        "[bold white on blue] YOUTUBE -> FACEBOOK LIVE MANAGER [/]",
        box=box.DOUBLE,
        border_style="blue",
    )


# --------------------------------------------------------------------- (1)
def screen_dashboard(ctx: "AppContext") -> None:
    console.print("[dim]Press Ctrl+C to return to the menu.[/]")
    monitor = SystemMonitor()
    try:
        with Live(refresh_per_second=2, screen=True) as live:
            while True:
                controller = ctx.primary_controller()
                stream_stats = controller.stats if controller else ctx.idle_stats()
                server_stats = monitor.sample()
                pid = stream_stats.pid
                process_stats = SystemMonitor.process_stats(pid)
                source_name = controller.source_name if controller else "-"
                dest_name = controller.destination_name if controller else "-"
                live.update(
                    render_full_dashboard(
                        stream_stats, server_stats, process_stats, source_name, dest_name
                    )
                )
                time.sleep(ctx.config.dashboard_refresh_seconds)
    except KeyboardInterrupt:
        pass


# --------------------------------------------------------------------- (2)
def screen_start_live(ctx: "AppContext") -> None:
    console.print(Panel("Start Live - Wizard", border_style="green"))

    sources = ctx.db.list_sources()
    destinations = ctx.db.list_destinations()

    if sources:
        console.print("\n[bold]Saved YouTube sources:[/]")
        _print_sources_table(sources)
    youtube_url = ask_text("YouTube Video/Live URL")

    if not is_valid_youtube_url(youtube_url):
        console.print("[red]This does not look like a valid YouTube URL.[/]")
        pause()
        return

    console.print("[dim]Validating source with yt-dlp...[/]")
    info = probe_source(youtube_url, ctx.config.ytdlp_path)
    if not info.ok:
        console.print(f"[red]Source validation failed: {info.error}[/]")
        if not ask_yes_no("Continue anyway?", default=False):
            return
    else:
        console.print(f"[green]OK[/] - '{info.title}' | live={info.is_live} | {info.resolution or 'unknown res'}")

    if destinations:
        console.print("\n[bold]Saved Facebook destinations:[/]")
        _print_destinations_table(destinations)

    dest_choice = ask_text(
        "Use saved destination ID (blank to enter manually)", required=False
    )
    if dest_choice:
        dest = ctx.db.get_destination(int(dest_choice))
        if not dest:
            console.print("[red]Destination not found.[/]")
            return
        rtmps_base, stream_key = dest.rtmps_url, dest.stream_key
        dest_name = dest.name
    else:
        rtmps_base = ask_text("Facebook RTMPS URL", default="rtmps://live-api-s.facebook.com:443/rtmp/")
        stream_key = ask_text("Facebook Stream Key")
        dest_name = "Manual destination"

    key_check = validate_stream_key(stream_key)
    url_check = validate_rtmps_url(rtmps_base)
    if not key_check.ok or not url_check.ok:
        console.print(f"[red]{key_check.message if not key_check.ok else url_check.message}[/]")
        pause()
        return

    resolution = ask_resolution_choice()
    video_bitrate = ask_int("Video Bitrate (kbps)", 3500, min_value=300, max_value=20000)
    audio_bitrate = ask_int("Audio Bitrate (kbps)", 128, min_value=32, max_value=320)
    fps = ask_int("FPS", 30, min_value=10, max_value=60)
    auto_reconnect = ask_yes_no("Auto Reconnect", default=True)
    stream_copy = ask_yes_no("Try stream copy first (no re-encode, lowest CPU)?", default=True)

    profile = Profile(
        id=None,
        name="custom_session",
        resolution=resolution if resolution else "1280x720",
        fps=fps,
        video_bitrate_kbps=video_bitrate,
        audio_bitrate_kbps=audio_bitrate,
        encoder="libx264",
        preset="ultrafast" if ctx.config.low_resource_mode else "veryfast",
        gop=fps * 2,
        threads=1 if ctx.config.low_resource_mode else 2,
        audio_codec="aac",
        allow_stream_copy=stream_copy,
    )

    if not ask_yes_no("Start stream?", default=True):
        console.print("[yellow]Cancelled.[/]")
        pause()
        return

    _run_preflight_and_start(
        ctx,
        source_url=youtube_url,
        source_name=info.title if info.ok else youtube_url,
        rtmps_base=rtmps_base,
        stream_key=stream_key,
        destination_name=dest_name,
        profile=profile,
    )
    pause()


def _run_preflight_and_start(
    ctx: "AppContext",
    source_url: str,
    source_name: str,
    rtmps_base: str,
    stream_key: str,
    destination_name: str,
    profile: Profile,
) -> None:
    checks = [
        ("Python interpreter", lambda: (True, "OK")),
        ("FFmpeg binary", lambda: _check_binary(ctx.config.ffmpeg_path)),
        ("yt-dlp binary", lambda: _check_binary(ctx.config.ytdlp_path)),
        ("YouTube URL format", lambda: (is_valid_youtube_url(source_url), "format OK")),
        ("Facebook destination", lambda: _check_destination(rtmps_base)),
        ("Network connectivity", lambda: (SystemMonitor.check_network_connectivity(), "reachable")),
        ("System resources", lambda: _check_resources(ctx)),
    ]

    console.print("\n[bold]Pre-flight checks:[/]")
    all_ok = True
    for label, check in checks:
        ok, message = check()
        icon = "[green]OK[/]" if ok else "[red]FAIL[/]"
        console.print(f"  {icon}  {label}: {message}")
        if not ok:
            all_ok = False

    if not all_ok:
        console.print("\n[red]Pre-flight checks failed. Fix the issues above and try again.[/]")
        return

    output_url = build_full_rtmps_url(rtmps_base, stream_key)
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
        source_url=source_url,
        source_name=source_name,
        output_url=output_url,
        destination_name=destination_name,
        profile=profile,
        reconnect=reconnect_policy,
        db=ctx.db,
        low_resource=ctx.config.low_resource_mode,
        secrets=[stream_key],
        on_state_change=lambda state, msg: ctx.logger.info("[%s] %s", state.value, msg),
    )
    controller.start()
    ctx.controllers["primary"] = controller
    console.print("\n[green]Stream launch requested.[/] Watch [cyan]Dashboard[/] or [cyan]Stream Monitor[/] for LIVE status.")


def _check_binary(path: str) -> tuple[bool, str]:
    from config import resolve_binary

    resolved = resolve_binary(path)
    return (True, resolved) if resolved else (False, f"'{path}' not found on PATH")


def _check_destination(rtmps_base: str) -> tuple[bool, str]:
    result = test_destination_reachable(rtmps_base)
    return result.ok, result.message


def _check_resources(ctx: "AppContext") -> tuple[bool, str]:
    warnings = SystemMonitor.check_minimum_resources(
        ctx.config.min_free_disk_mb, ctx.config.min_free_ram_mb
    )
    return (len(warnings) == 0, "; ".join(warnings) if warnings else "sufficient")


# --------------------------------------------------------------------- (3)
def screen_stop_live(ctx: "AppContext") -> None:
    controller = ctx.primary_controller()
    if not controller or not controller.is_active:
        console.print("[yellow]No active stream to stop.[/]")
    else:
        console.print("[cyan]Stopping stream...[/]")
        controller.stop()
        console.print("[green]Stream stopped.[/]")
        ctx.controllers.pop("primary", None)
    pause()


# --------------------------------------------------------------------- (4)
def screen_restart_live(ctx: "AppContext") -> None:
    controller = ctx.primary_controller()
    if not controller:
        console.print("[yellow]No stream configured yet. Use 'Start Live' first.[/]")
    else:
        console.print("[cyan]Restarting stream...[/]")
        controller.restart()
        console.print("[green]Restart requested.[/]")
    pause()


# --------------------------------------------------------------------- (5)
def screen_profiles(ctx: "AppContext") -> None:
    while True:
        console.clear()
        profiles = ctx.db.list_profiles()
        table = Table(title="Stream Profiles", box=box.SIMPLE_HEAVY)
        for col in ["Name", "Resolution", "FPS", "V.Bitrate", "A.Bitrate", "Encoder", "Preset", "Copy?"]:
            table.add_column(col)
        for p in profiles:
            table.add_row(
                p.name, p.resolution, str(p.fps), f"{p.video_bitrate_kbps}k",
                f"{p.audio_bitrate_kbps}k", p.encoder, p.preset, "yes" if p.allow_stream_copy else "no"
            )
        console.print(table)
        console.print("\n[1] Add/Edit Custom Profile  [2] Delete Profile  [0] Back")
        choice = ask_menu_choice("Choose", ["1", "2", "0"])
        if choice == "0":
            return
        if choice == "1":
            _edit_profile_wizard(ctx)
        elif choice == "2":
            name = ask_text("Profile name to delete")
            if name in ("low_cpu", "balanced", "high_quality"):
                console.print("[red]Cannot delete a built-in profile.[/]")
            else:
                ctx.db.delete_profile(name)
                console.print("[green]Deleted.[/]")
            pause()


def _edit_profile_wizard(ctx: "AppContext") -> None:
    name = ask_text("Profile name")
    resolution = ask_resolution_choice()
    fps = ask_int("FPS", 30, 10, 60)
    video_bitrate = ask_int("Video bitrate (kbps)", 3500, 300, 20000)
    audio_bitrate = ask_int("Audio bitrate (kbps)", 128, 32, 320)
    encoder = ask_text("Encoder", default="libx264")
    preset = ask_text("Preset", default="veryfast")
    gop = ask_int("GOP size", fps * 2, 2, 300)
    threads = ask_int("Threads", 2, 1, 16)
    allow_copy = ask_yes_no("Allow stream copy when compatible?", default=True)

    profile = Profile(
        id=None, name=name, resolution=resolution or "1280x720", fps=fps,
        video_bitrate_kbps=video_bitrate, audio_bitrate_kbps=audio_bitrate,
        encoder=encoder, preset=preset, gop=gop, threads=threads,
        audio_codec="aac", allow_stream_copy=allow_copy,
    )
    ctx.db.add_or_update_profile(profile)
    console.print(f"[green]Profile '{name}' saved.[/]")
    pause()


# --------------------------------------------------------------------- (6)
def _print_sources_table(sources: list[Source]) -> None:
    table = Table(box=box.SIMPLE_HEAVY)
    for col in ["ID", "Name", "URL", "Type", "Status"]:
        table.add_column(col)
    for s in sources:
        table.add_row(str(s.id), s.name, s.url, s.type, s.status)
    console.print(table)


def screen_youtube_sources(ctx: "AppContext") -> None:
    while True:
        console.clear()
        sources = ctx.db.list_sources()
        _print_sources_table(sources)
        console.print("\n[1] Add [2] Edit [3] Delete [4] Test [5] Info [0] Back")
        choice = ask_menu_choice("Choose", ["1", "2", "3", "4", "5", "0"])
        if choice == "0":
            return
        if choice == "1":
            name = ask_text("Source name")
            url = ask_text("YouTube URL")
            src_type = "live" if ask_yes_no("Is this a live stream (vs. a normal video)?", True) else "video"
            ctx.db.add_source(Source(id=None, name=name, url=url, type=src_type))
            console.print("[green]Added.[/]")
        elif choice == "2":
            sid = ask_int("Source ID to edit", 0, 0)
            src = ctx.db.get_source(sid)
            if not src:
                console.print("[red]Not found.[/]")
            else:
                src.name = ask_text("Name", default=src.name)
                src.url = ask_text("URL", default=src.url)
                ctx.db.update_source(src)
                console.print("[green]Updated.[/]")
        elif choice == "3":
            sid = ask_int("Source ID to delete", 0, 0)
            ctx.db.delete_source(sid)
            console.print("[green]Deleted.[/]")
        elif choice == "4":
            sid = ask_int("Source ID to test", 0, 0)
            src = ctx.db.get_source(sid)
            if not src:
                console.print("[red]Not found.[/]")
            else:
                info = probe_source(src.url, ctx.config.ytdlp_path)
                src.status = "ok" if info.ok else "unavailable"
                ctx.db.update_source(src)
                console.print("[green]OK[/]" if info.ok else f"[red]{info.error}[/]")
        elif choice == "5":
            sid = ask_int("Source ID", 0, 0)
            src = ctx.db.get_source(sid)
            if src:
                info = probe_source(src.url, ctx.config.ytdlp_path)
                console.print(info)
        pause()


# --------------------------------------------------------------------- (7)
def _print_destinations_table(destinations: list[Destination]) -> None:
    table = Table(box=box.SIMPLE_HEAVY)
    for col in ["ID", "Name", "RTMPS URL", "Key", "Status"]:
        table.add_column(col)
    for d in destinations:
        table.add_row(str(d.id), d.name, d.rtmps_url, mask_secret(d.stream_key), d.status)
    console.print(table)


def screen_facebook_destinations(ctx: "AppContext") -> None:
    while True:
        console.clear()
        destinations = ctx.db.list_destinations()
        _print_destinations_table(destinations)
        console.print("\n[1] Add [2] Edit [3] Delete [4] Test [0] Back")
        choice = ask_menu_choice("Choose", ["1", "2", "3", "4", "0"])
        if choice == "0":
            return
        if choice == "1":
            name = ask_text("Destination name")
            rtmps_url = ask_text("Facebook RTMPS URL", default="rtmps://live-api-s.facebook.com:443/rtmp/")
            key = ask_text("Facebook Stream Key")
            url_check, key_check = validate_rtmps_url(rtmps_url), validate_stream_key(key)
            if not url_check.ok or not key_check.ok:
                console.print(f"[red]{url_check.message if not url_check.ok else key_check.message}[/]")
            else:
                ctx.db.add_destination(Destination(id=None, name=name, rtmps_url=rtmps_url, stream_key=key))
                console.print("[green]Added.[/]")
        elif choice == "2":
            did = ask_int("Destination ID to edit", 0, 0)
            dest = ctx.db.get_destination(did)
            if not dest:
                console.print("[red]Not found.[/]")
            else:
                dest.name = ask_text("Name", default=dest.name)
                dest.rtmps_url = ask_text("RTMPS URL", default=dest.rtmps_url)
                if ask_yes_no("Update stream key?", default=False):
                    dest.stream_key = ask_text("New stream key")
                ctx.db.update_destination(dest)
                console.print("[green]Updated.[/]")
        elif choice == "3":
            did = ask_int("Destination ID to delete", 0, 0)
            ctx.db.delete_destination(did)
            console.print("[green]Deleted.[/]")
        elif choice == "4":
            did = ask_int("Destination ID to test", 0, 0)
            dest = ctx.db.get_destination(did)
            if not dest:
                console.print("[red]Not found.[/]")
            else:
                result = test_destination_reachable(dest.rtmps_url)
                dest.status = "ok" if result.ok else "unreachable"
                ctx.db.update_destination(dest)
                console.print("[green]" + result.message + "[/]" if result.ok else f"[red]{result.message}[/]")
        pause()


# --------------------------------------------------------------------- (8)
def screen_schedule(ctx: "AppContext") -> None:
    while True:
        console.clear()
        schedules = ctx.db.list_schedules()
        table = Table(title="Scheduled Streams", box=box.SIMPLE_HEAVY)
        for col in ["ID", "Name", "Run At", "Recurrence", "Profile", "Enabled", "Last Run"]:
            table.add_column(col)
        for s in schedules:
            table.add_row(
                str(s.id), s.name, s.run_at, s.recurrence, s.profile_name,
                "yes" if s.enabled else "no", s.last_run or "-",
            )
        console.print(table)
        console.print("\n[1] Add Schedule [2] Delete Schedule [0] Back")
        choice = ask_menu_choice("Choose", ["1", "2", "0"])
        if choice == "0":
            return
        if choice == "1":
            _add_schedule_wizard(ctx)
        elif choice == "2":
            sid = ask_int("Schedule ID to delete", 0, 0)
            ctx.db.delete_schedule(sid)
            console.print("[green]Deleted.[/]")
            pause()


def _add_schedule_wizard(ctx: "AppContext") -> None:
    sources = ctx.db.list_sources()
    destinations = ctx.db.list_destinations()
    if not sources or not destinations:
        console.print("[red]You need at least one saved Source and Destination first.[/]")
        pause()
        return
    _print_sources_table(sources)
    source_id = ask_int("Source ID", sources[0].id, 0)
    _print_destinations_table(destinations)
    destination_id = ask_int("Destination ID", destinations[0].id, 0)
    profile_name = ask_text("Profile name", default=ctx.config.default_profile)
    name = ask_text("Schedule name", default=f"schedule-{int(time.time())}")

    date_str = ask_text("Date (YYYY-MM-DD)", default=datetime.now().strftime("%Y-%m-%d"))
    time_str = ask_text("Time 24h (HH:MM)", default="20:00")
    try:
        run_at = datetime.fromisoformat(f"{date_str}T{time_str}:00")
    except ValueError:
        console.print("[red]Invalid date/time.[/]")
        pause()
        return

    console.print("Recurrence: [1] Once [2] Daily [3] Weekly [4] Custom")
    rec_choice = ask_menu_choice("Choose", ["1", "2", "3", "4"])
    recurrence = {"1": "once", "2": "daily", "3": "weekly", "4": "custom"}[rec_choice]
    cron_expr = None
    if recurrence == "custom":
        cron_expr = ask_text("Custom rule (e.g. '20:00 mon,wed,fri')")

    schedule = Schedule(
        id=None, name=name, source_id=source_id, destination_id=destination_id,
        profile_name=profile_name, run_at=run_at.isoformat(), recurrence=recurrence,
        cron_expression=cron_expr, enabled=True, last_run=None,
    )
    ctx.db.add_schedule(schedule)
    console.print("[green]Schedule saved.[/]")
    pause()


# --------------------------------------------------------------------- (9)
def screen_auto_reconnect(ctx: "AppContext") -> None:
    cfg = ctx.config.reconnect
    console.print(Panel(
        f"Enabled: {cfg.enabled}\nMax retries: {cfg.max_retries}\n"
        f"Initial delay: {cfg.initial_delay}s\nMax delay: {cfg.max_delay}s\n"
        f"Exponential backoff: {cfg.exponential_backoff}",
        title="Auto Reconnect Settings", border_style="cyan",
    ))
    controller = ctx.primary_controller()
    if controller and controller.stats.state == StreamState.RECONNECTING:
        console.print(
            f"[yellow]Reconnect attempt: {controller._reconnect_attempt}/{cfg.max_retries}[/]\n"
            f"[yellow]Next retry in: {controller._next_retry_seconds}s[/]"
        )
    if ask_yes_no("Edit settings?", default=False):
        cfg.enabled = ask_yes_no("Enabled", cfg.enabled)
        cfg.max_retries = ask_int("Maximum retries", cfg.max_retries, 0, 1000)
        cfg.initial_delay = ask_int("Retry delay (seconds)", cfg.initial_delay, 1, 600)
        cfg.exponential_backoff = ask_yes_no("Exponential backoff", cfg.exponential_backoff)
        cfg.max_delay = ask_int("Maximum delay (seconds)", cfg.max_delay, cfg.initial_delay, 3600)
        ctx.config.save()
        console.print("[green]Saved.[/]")
    pause()


# --------------------------------------------------------------------- (10)
def screen_stream_monitor(ctx: "AppContext") -> None:
    console.print("[dim]Press Ctrl+C to return to the menu.[/]")
    try:
        with Live(refresh_per_second=2, screen=True) as live:
            while True:
                controller = ctx.primary_controller()
                stats = controller.stats if controller else ctx.idle_stats()
                source_name = controller.source_name if controller else "-"
                dest_name = controller.destination_name if controller else "-"
                live.update(render_stream_monitor(stats, source_name, dest_name))
                time.sleep(ctx.config.dashboard_refresh_seconds)
    except KeyboardInterrupt:
        pass


# --------------------------------------------------------------------- (11)
def screen_server_monitor(ctx: "AppContext") -> None:
    console.print("[dim]Press Ctrl+C to return to the menu.[/]")
    monitor = SystemMonitor()
    try:
        with Live(refresh_per_second=1, screen=True) as live:
            while True:
                live.update(render_server_table(monitor.sample()))
                time.sleep(2)
    except KeyboardInterrupt:
        pass


# --------------------------------------------------------------------- (12)
def screen_logs(ctx: "AppContext") -> None:
    from config import LOG_DIR

    while True:
        console.clear()
        console.print("[1] View app.log  [2] View ffmpeg activity  [3] View error.log "
                       "[4] Search Logs [5] Clear Logs [6] Export Logs [0] Back")
        choice = ask_menu_choice("Choose", ["1", "2", "3", "4", "5", "6", "0"])
        if choice == "0":
            return
        files = {"1": "app.log", "2": "ffmpeg.log", "3": "error.log"}
        if choice in files:
            path = LOG_DIR / files[choice]
            if path.exists():
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-100:]
                console.print("\n".join(lines) or "[dim](empty)[/]")
            else:
                console.print("[dim](no log file yet)[/]")
        elif choice == "4":
            term = ask_text("Search term")
            for name in files.values():
                path = LOG_DIR / name
                if not path.exists():
                    continue
                matches = [l for l in path.read_text(encoding="utf-8", errors="replace").splitlines() if term in l]
                if matches:
                    console.print(f"\n[bold]{name}[/]:")
                    console.print("\n".join(matches[-30:]))
        elif choice == "5":
            if ask_yes_no("Clear all logs?", default=False):
                for name in files.values():
                    path = LOG_DIR / name
                    if path.exists():
                        path.write_text("", encoding="utf-8")
                console.print("[green]Cleared.[/]")
        elif choice == "6":
            import shutil as _shutil
            from config import BASE_DIR

            export_path = BASE_DIR / f"logs_export_{int(time.time())}.tar.gz"
            _shutil.make_archive(str(export_path).replace(".tar.gz", ""), "gztar", LOG_DIR)
            console.print(f"[green]Exported to {export_path}[/]")
        pause()


# --------------------------------------------------------------------- (13)
def screen_history(ctx: "AppContext") -> None:
    entries = ctx.db.list_history(limit=50)
    table = Table(title="Stream History", box=box.SIMPLE_HEAVY)
    for col in ["ID", "Start", "End", "Duration", "Source", "Destination", "Res", "Bitrate", "Reconnects", "Exit"]:
        table.add_column(col)
    for e in entries:
        duration = str(timedelta(seconds=e.duration_seconds)) if e.duration_seconds else "-"
        table.add_row(
            str(e.id), e.start_time[:19], (e.end_time or "-")[:19], duration,
            e.source_name, e.destination_name, e.resolution or "-",
            f"{e.bitrate_kbps}k" if e.bitrate_kbps else "-", str(e.reconnect_count), e.exit_reason,
        )
    console.print(table)
    pause()


# --------------------------------------------------------------------- (14)
def screen_multi_stream(ctx: "AppContext") -> None:
    console.print(Panel(
        "Multi-Stream sends ONE YouTube source to MULTIPLE Facebook destinations "
        "simultaneously, each with its own FFmpeg process, reconnect logic and logs.\n"
        "[yellow]Warning:[/] each destination consumes its own upload bandwidth and CPU. "
        "Test on a small scale before adding many destinations.",
        title="Multi-Stream", border_style="yellow",
    ))
    console.print("\n[1] Start multi-stream [2] Show active streams [3] Stop all [0] Back")
    choice = ask_menu_choice("Choose", ["1", "2", "3", "0"])
    if choice == "0":
        return
    if choice == "1":
        sources = ctx.db.list_sources()
        destinations = ctx.db.list_destinations()
        if not sources or len(destinations) < 1:
            console.print("[red]Add at least one source and one destination first.[/]")
            pause()
            return
        _print_sources_table(sources)
        source_id = ask_int("Source ID", sources[0].id, 0)
        source = ctx.db.get_source(source_id)
        _print_destinations_table(destinations)
        ids_raw = ask_text("Destination IDs, comma-separated (e.g. 1,2,3)")
        dest_ids = [int(x.strip()) for x in ids_raw.split(",") if x.strip().isdigit()]
        profile = ctx.db.get_profile(ctx.config.default_profile) or ctx.db.list_profiles()[0]

        for dest_id in dest_ids:
            dest = ctx.db.get_destination(dest_id)
            if not dest or not source:
                continue
            output_url = build_full_rtmps_url(dest.rtmps_url, dest.stream_key)
            reconnect_policy = ReconnectPolicy(**vars(ctx.config.reconnect))
            controller = StreamController(
                ytdlp_path=ctx.config.ytdlp_path, ffmpeg_path=ctx.config.ffmpeg_path,
                source_url=source.url, source_name=source.name, output_url=output_url,
                destination_name=dest.name, profile=profile, reconnect=reconnect_policy,
                db=ctx.db, low_resource=ctx.config.low_resource_mode, secrets=[dest.stream_key],
            )
            controller.start()
            ctx.controllers[f"dest-{dest_id}"] = controller
            console.print(f"[green]Started stream to '{dest.name}'.[/]")
    elif choice == "2":
        table = Table(box=box.SIMPLE_HEAVY)
        for col in ["Key", "Destination", "State", "Bitrate", "PID"]:
            table.add_column(col)
        for key, controller in ctx.controllers.items():
            table.add_row(
                key, controller.destination_name, controller.stats.state.value,
                f"{controller.stats.bitrate_kbps / 1000:.2f} Mbps", str(controller.stats.pid or "-"),
            )
        console.print(table)
    elif choice == "3":
        for controller in ctx.controllers.values():
            controller.stop()
        ctx.controllers.clear()
        console.print("[green]All streams stopped.[/]")
    pause()


# --------------------------------------------------------------------- (15)
def screen_configuration(ctx: "AppContext") -> None:
    cfg = ctx.config
    console.print(Panel(
        f"Default profile: {cfg.default_profile}\n"
        f"Default destination: {cfg.default_destination or '(none)'}\n"
        f"Log level: {cfg.log_level}\n"
        f"Timezone: {cfg.timezone}\n"
        f"FFmpeg path: {cfg.ffmpeg_path}\n"
        f"yt-dlp path: {cfg.ytdlp_path}\n"
        f"Low resource mode: {cfg.low_resource_mode}\n"
        f"Dashboard refresh: {cfg.dashboard_refresh_seconds}s",
        title="Configuration", border_style="cyan",
    ))
    if ask_yes_no("Edit configuration?", default=False):
        cfg.default_profile = ask_text("Default profile", default=cfg.default_profile)
        cfg.log_level = ask_text("Log level", default=cfg.log_level)
        cfg.timezone = ask_text("Timezone (IANA name)", default=cfg.timezone)
        cfg.ffmpeg_path = ask_text("FFmpeg path", default=cfg.ffmpeg_path)
        cfg.ytdlp_path = ask_text("yt-dlp path", default=cfg.ytdlp_path)
        cfg.low_resource_mode = ask_yes_no("Low resource mode", cfg.low_resource_mode)
        cfg.save()
        console.print("[green]Saved.[/]")
    pause()


# --------------------------------------------------------------------- (16)
def screen_security(ctx: "AppContext") -> None:
    from config import CONFIG_FILE, DB_FILE, ENV_FILE
    from core.security import verify_file_permissions

    table = Table(title="Security Status", box=box.SIMPLE_HEAVY)
    table.add_column("File")
    table.add_column("Exists")
    table.add_column("Permissions OK (600)")
    for path in (ENV_FILE, CONFIG_FILE, DB_FILE):
        table.add_row(str(path), "yes" if path.exists() else "no",
                       "yes" if verify_file_permissions(path) else "[red]NO - fix with chmod 600[/]")
    console.print(table)

    console.print("\n[bold]Stream key masking example:[/]")
    console.print(f"  LIVE_KEY={mask_secret('ABCD1234EFGH5678XYZ')}")

    if ask_yes_no("Enforce 600 permissions on sensitive files now?", default=True):
        import os
        for path in (ENV_FILE, CONFIG_FILE, DB_FILE):
            if path.exists():
                os.chmod(path, 0o600)
        console.print("[green]Permissions enforced.[/]")
    pause()


# --------------------------------------------------------------------- (17)
def screen_system_service(ctx: "AppContext") -> None:
    console.print(Panel(
        "sudo cp systemd/youtube-facebook-live.service /etc/systemd/system/\n"
        "sudo systemctl daemon-reload\n"
        "sudo systemctl enable youtube-facebook-live\n"
        "sudo systemctl start youtube-facebook-live\n"
        "sudo systemctl status youtube-facebook-live\n"
        "sudo systemctl restart youtube-facebook-live\n"
        "sudo systemctl stop youtube-facebook-live\n"
        "journalctl -u youtube-facebook-live -f",
        title="System Service (runs after SSH disconnect, no RDP needed)",
        border_style="cyan",
    ))
    pause()


# --------------------------------------------------------------------- (18)
def screen_update(ctx: "AppContext") -> None:
    import subprocess

    if ask_yes_no("Update yt-dlp now (pip install -U yt-dlp)?", default=True):
        result = subprocess.run(
            ["pip", "install", "--upgrade", "yt-dlp"], capture_output=True, text=True
        )
        console.print(result.stdout[-2000:] or result.stderr[-2000:])
    console.print("\n[dim]To update this application, pull the latest project files and "
                   "re-run ./install.sh (it is safe to run repeatedly).[/]")
    pause()


# --------------------------------------------------------------------- (19)
def screen_backup_restore(ctx: "AppContext") -> None:
    import shutil as _shutil
    from config import BASE_DIR, CONFIG_FILE, DATA_DIR, PROFILES_DIR

    console.print("[1] Backup [2] Restore [0] Back")
    choice = ask_menu_choice("Choose", ["1", "2", "0"])
    if choice == "0":
        return
    if choice == "1":
        backup_name = f"backup_{int(time.time())}"
        backup_dir = BASE_DIR / "backups"
        backup_dir.mkdir(exist_ok=True)
        staging = backup_dir / backup_name
        staging.mkdir()
        if DATA_DIR.exists():
            _shutil.copytree(DATA_DIR, staging / "data", dirs_exist_ok=True)
        if PROFILES_DIR.exists():
            _shutil.copytree(PROFILES_DIR, staging / "profiles", dirs_exist_ok=True)
        if CONFIG_FILE.exists():
            _shutil.copy(CONFIG_FILE, staging / "config.yaml")
        archive = _shutil.make_archive(str(backup_dir / backup_name), "gztar", staging)
        _shutil.rmtree(staging)
        console.print(f"[green]Backup created: {archive}[/]\n[dim]Note: .env (secrets) is NOT included; back it up separately and securely.[/]")
    elif choice == "2":
        path_str = ask_text("Path to backup .tar.gz file")
        import tarfile

        try:
            with tarfile.open(path_str, "r:gz") as tar:
                tar.extractall(BASE_DIR / "restore_staging")
            console.print(f"[green]Extracted to {BASE_DIR / 'restore_staging'}. "
                           f"Review and manually copy files into data/ and profiles/.[/]")
        except (OSError, tarfile.TarError) as exc:
            console.print(f"[red]Restore failed: {exc}[/]")
    pause()


# --------------------------------------------------------------------- (20)
def screen_help(ctx: "AppContext") -> None:
    console.print(Panel(
        "Quick start:\n"
        "  1. Add a Facebook Destination (menu 7) with your RTMPS URL + Stream Key.\n"
        "  2. Optionally save a YouTube Source (menu 6).\n"
        "  3. Use 'Start Live' (menu 2) and follow the wizard.\n"
        "  4. Watch 'Dashboard' (menu 1) or 'Stream Monitor' (menu 10).\n\n"
        "CLI equivalent:\n"
        "  python3 main.py --start --source <YOUTUBE_URL> --key <FB_KEY> --profile balanced\n"
        "  python3 main.py --status\n"
        "  python3 main.py --stop\n\n"
        "Only rebroadcast content you own or are explicitly authorized to stream.\n"
        "See README.md for full documentation and troubleshooting.",
        title="Help", border_style="cyan",
    ))
    pause()


def handle_exit(ctx: "AppContext") -> None:
    if ctx.controllers and ask_yes_no("Streams are active. Stop them before exiting?", default=True):
        for controller in ctx.controllers.values():
            controller.stop()
    console.print("[bold cyan]Goodbye.[/]")


ROUTES = {
    "1": screen_dashboard,
    "2": screen_start_live,
    "3": screen_stop_live,
    "4": screen_restart_live,
    "5": screen_profiles,
    "6": screen_youtube_sources,
    "7": screen_facebook_destinations,
    "8": screen_schedule,
    "9": screen_auto_reconnect,
    "10": screen_stream_monitor,
    "11": screen_server_monitor,
    "12": screen_logs,
    "13": screen_history,
    "14": screen_multi_stream,
    "15": screen_configuration,
    "16": screen_security,
    "17": screen_system_service,
    "18": screen_update,
    "19": screen_backup_restore,
    "20": screen_help,
    "0": handle_exit,
}
