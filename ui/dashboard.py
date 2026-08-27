"""
ui/dashboard.py
================
Rich-based dashboard rendering: the boxed status panel plus a detailed
live-stream monitor table. Both are pure render functions - they take
snapshots of state and return renderables, so main.py can drive the
refresh loop with rich.live.Live.
"""

from __future__ import annotations

import time

from rich import box
from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from core.ffmpeg_manager import StreamState, StreamStats
from core.monitor import ProcessStats, ServerStats

STATE_BADGES = {
    StreamState.IDLE: ("○ IDLE", "dim"),
    StreamState.STARTING: ("● STARTING", "yellow"),
    StreamState.LIVE: ("● LIVE", "bold green"),
    StreamState.RECONNECTING: ("● RECONNECTING", "bold yellow"),
    StreamState.STOPPING: ("● STOPPING", "yellow"),
    StreamState.STOPPED: ("○ STOPPED", "dim"),
    StreamState.FAILED: ("● FAILED", "bold red"),
}


def _fmt_uptime(seconds: float) -> str:
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def render_header() -> Panel:
    title = Text("YOUTUBE -> FACEBOOK LIVE MANAGER", style="bold white on blue", justify="center")
    return Panel(title, box=box.DOUBLE, style="blue")


def render_status_panel(
    stream_stats: StreamStats,
    server_stats: ServerStats,
    process_stats: ProcessStats,
    source_name: str,
    destination_name: str,
) -> Panel:
    badge_text, badge_style = STATE_BADGES.get(stream_stats.state, ("UNKNOWN", "white"))
    uptime = _fmt_uptime(time.time() - stream_stats.started_at) if stream_stats.started_at else "00:00:00"

    table = Table.grid(padding=(0, 2))
    table.add_column(justify="left", style="bold")
    table.add_column(justify="left")

    table.add_row("Status", "[bold green]ONLINE[/]")
    table.add_row("Stream", f"[{badge_style}]{badge_text}[/]")
    table.add_row("Source", source_name or "-")
    table.add_row("Destination", destination_name or "-")
    table.add_row("Uptime", uptime)
    table.add_row("CPU (app)", f"{process_stats.cpu_percent:.1f}%")
    table.add_row("RAM (app)", f"{process_stats.ram_mb:.0f} MB")
    table.add_row("Server CPU", f"{server_stats.cpu_percent:.1f}%")
    table.add_row("Server RAM", f"{server_stats.ram_used_mb:.0f}/{server_stats.ram_total_mb:.0f} MB")
    table.add_row("Bitrate", f"{stream_stats.bitrate_kbps / 1000:.2f} Mbps")
    table.add_row("FPS", f"{stream_stats.fps:.1f}")
    table.add_row("Resolution", stream_stats.resolution or "-")
    table.add_row("Dropped Frames", str(stream_stats.dropped_frames))
    table.add_row("FFmpeg PID", str(stream_stats.pid or "-"))
    table.add_row("Reconnects", str(stream_stats.reconnect_count))

    return Panel(table, title="Dashboard", border_style="cyan", box=box.ROUNDED)


def render_server_table(server_stats: ServerStats) -> Table:
    table = Table(title="Server Monitor", box=box.SIMPLE_HEAVY, expand=True)
    table.add_column("Metric", style="bold cyan")
    table.add_column("Value")
    table.add_row("CPU Usage", f"{server_stats.cpu_percent:.1f}%")
    table.add_row("RAM Usage", f"{server_stats.ram_used_mb:.0f}/{server_stats.ram_total_mb:.0f} MB "
                                f"({server_stats.ram_percent:.1f}%)")
    table.add_row("Disk Usage", f"{server_stats.disk_used_gb:.1f}/{server_stats.disk_total_gb:.1f} GB "
                                 f"({server_stats.disk_percent:.1f}%)")
    table.add_row("Load Average", " / ".join(f"{v:.2f}" for v in server_stats.load_avg))
    table.add_row("Net Upload", f"{server_stats.net_upload_kbps:.0f} kbps")
    table.add_row("Net Download", f"{server_stats.net_download_kbps:.0f} kbps")
    table.add_row("Server Uptime", _fmt_uptime(server_stats.uptime_seconds))
    table.add_row("Temperature", f"{server_stats.temperature_c:.1f} C" if server_stats.temperature_c else "N/A")
    return table


def render_stream_monitor(
    stream_stats: StreamStats, source_name: str, destination_name: str
) -> Panel:
    badge_text, badge_style = STATE_BADGES.get(stream_stats.state, ("UNKNOWN", "white"))
    uptime = _fmt_uptime(time.time() - stream_stats.started_at) if stream_stats.started_at else "00:00:00"

    table = Table.grid(padding=(0, 2))
    table.add_column(style="bold")
    table.add_column()
    table.add_row("State", f"[{badge_style}]{badge_text}[/]")
    table.add_row("Source", source_name or "-")
    table.add_row("Output", destination_name or "-")
    table.add_row("Resolution", stream_stats.resolution or "-")
    table.add_row("FPS", f"{stream_stats.fps:.1f}")
    table.add_row("Bitrate", f"{stream_stats.bitrate_kbps / 1000:.2f} Mbps")
    table.add_row("Dropped Frames", str(stream_stats.dropped_frames))
    table.add_row("Uptime", uptime)
    table.add_row("Reconnects", str(stream_stats.reconnect_count))
    table.add_row("FFmpeg PID", str(stream_stats.pid or "-"))
    if stream_stats.last_error:
        table.add_row("Last Message", f"[yellow]{stream_stats.last_error}[/]")
    return Panel(table, title="Stream Monitor", border_style="green", box=box.ROUNDED)


def render_full_dashboard(
    stream_stats: StreamStats,
    server_stats: ServerStats,
    process_stats: ProcessStats,
    source_name: str,
    destination_name: str,
) -> Group:
    return Group(
        render_header(),
        render_status_panel(stream_stats, server_stats, process_stats, source_name, destination_name),
        render_server_table(server_stats),
    )
