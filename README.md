# YouTube → Facebook Live Manager

A headless, terminal-based tool for Ubuntu 22.04 VPS that relays an
authorized YouTube video/live stream to Facebook Live via RTMPS, using
`yt-dlp` + `ffmpeg`. No OBS, no desktop GUI, no RDP required — everything
runs over plain SSH.

> **Only rebroadcast content you own or are explicitly authorized to
> stream.** Respect YouTube's and Facebook's Terms of Service and the
> rights of content owners. This tool does not download or permanently
> store copyrighted media; it streams the source directly through the
> pipeline.

## Requirements

- Ubuntu 22.04 (or compatible), 2 vCPU / 2 GB RAM minimum
- Python 3.10+
- `ffmpeg`, `yt-dlp` (installed automatically by `install.sh`)
- A Facebook Page/Profile with Live Producer access (for the RTMPS URL
  and Stream Key)
- Outbound network access to YouTube and Facebook

## Installation

```bash
git clone <your-repo-url> yt-fb-live
cd yt-fb-live
chmod +x install.sh
./install.sh
```

`install.sh` is safe to re-run at any time. It will:

1. Detect your Ubuntu version
2. Install `python3`, `python3-venv`, `ffmpeg`, `git`, `curl` via apt
3. Create/reuse a virtual environment in `venv/`
4. Install Python dependencies from `requirements.txt`
5. Install/update `yt-dlp`
6. Verify `ffmpeg` is available
7. Create `data/`, `logs/`, `profiles/`, `backups/`
8. Restrict permissions on sensitive paths
9. Create `.env` from `.env.example` (if missing)
10. Install (but not start) the systemd unit
11. Run a final dependency check

## First run

```bash
source venv/bin/activate
python3 main.py
```

You'll land on the main menu. Recommended first steps:

1. **[7] Facebook Destinations** → Add → paste your RTMPS URL (usually
   `rtmps://live-api-s.facebook.com:443/rtmp/`) and Stream Key.
2. **[6] YouTube Sources** → Add → paste the YouTube video or live URL
   you are authorized to rebroadcast.
3. **[2] Start Live** → follow the wizard (resolution, bitrate, FPS,
   auto-reconnect). Confirm to launch.
4. **[1] Dashboard** or **[10] Stream Monitor** → watch it go LIVE.

## Configuration

Two layers of configuration:

- **`config.yaml`** (created on first run, edit via menu **[15]
  Configuration**) — non-secret settings: default profile, log level,
  timezone, ffmpeg/yt-dlp paths, low-resource mode, reconnect policy.
- **`.env`** (chmod 600, never committed) — secrets and environment
  overrides. Copy `.env.example` → `.env` if it wasn't created
  automatically.

Environment variables always override `config.yaml`.

## Stream Profiles

Three built-in profiles (menu **[5]**), plus unlimited custom ones:

| Profile      | Resolution | Bitrate   | FPS | Audio    |
|--------------|-----------|-----------|-----|----------|
| low_cpu      | 720p      | 2500 kbps | 30  | AAC 128k |
| balanced     | 720p      | 3500 kbps | 30  | AAC 128k |
| high_quality | 1080p     | 5000 kbps | 30  | AAC 160k |

Each profile also controls encoder, preset, GOP, thread count, and
whether stream-copy (no re-encode) should be attempted first. Stream
copy is used whenever the source is already H.264/AAC-compatible with
Facebook's ingest, which keeps CPU usage minimal on small VPS plans.

## Auto Reconnect

Configurable via menu **[9]**:

- Maximum retries
- Initial retry delay
- Exponential backoff on/off
- Maximum delay cap

Retries are **bounded** — after `max_retries` consecutive failures the
stream is marked `FAILED` and stops retrying, rather than looping
forever.

## Scheduler

Menu **[8] Schedule Live** supports one-time, daily, weekly, and custom
(`HH:MM mon,wed,fri`-style) schedules, evaluated against the timezone
set in Configuration (IANA names, e.g. `America/New_York`).

## Systemd (survives SSH disconnect, no RDP needed)

```bash
sudo systemctl enable youtube-facebook-live
sudo systemctl start youtube-facebook-live
sudo systemctl status youtube-facebook-live
sudo systemctl restart youtube-facebook-live
sudo systemctl stop youtube-facebook-live
journalctl -u youtube-facebook-live -f
```

The unit runs `main.py --start` using `STREAM_SOURCE`,
`FACEBOOK_STREAM_KEY`, `FACEBOOK_RTMPS_URL`, and `STREAM_PROFILE` from
`.env`. Fill those in before enabling the service. For interactive,
menu-driven use, prefer running `python3 main.py` inside `tmux` or
`screen` instead of the systemd unit.

## Logs

```
logs/app.log      general application log (rotated, 5 x 5 MB)
logs/ffmpeg.log   ffmpeg/stream events
logs/error.log    errors only
logs/service.log  systemd stdout/stderr (if using the unit)
```

Menu **[12] Stream Logs** lets you view, search, clear, and export
logs from the TUI.

## Stream History

Every stream session is recorded in SQLite (`data/streams.db`,
`stream_history` table): start/end time, duration, source,
destination, resolution, bitrate, reconnect count, and exit reason.
View via menu **[13]**.

## Security

- Stream keys are **never** printed in full — always masked
  (`ABCD************XYZ`) in the UI and in logs.
- `.env`, `config.yaml`, and `data/streams.db` are `chmod 600`.
- Secrets belong in `.env`; `.env` is git-ignored.
- Menu **[16] Security** shows current file permission status and can
  re-apply `chmod 600` on demand.

## CLI usage

```bash
python3 main.py                      # interactive menu
python3 main.py --start --source <YOUTUBE_URL> --key <FB_KEY> \
                 --rtmps-url rtmps://live-api-s.facebook.com:443/rtmp/ \
                 --profile balanced
python3 main.py --stop
python3 main.py --status
python3 main.py --low-resource       # force low-resource mode
```

## Low-resource mode

`--low-resource` (or `low_resource_mode: true` in `config.yaml`)
forces `ultrafast` preset, single-threaded encoding, and prefers
stream-copy whenever possible — suited to a 2 vCPU / 2 GB VPS.

## Troubleshooting

| Symptom | Likely cause | Action |
|---|---|---|
| ❌ Facebook connection failed | Invalid/expired stream key, network issue | Menu 7 → Test Destination; regenerate the key in Facebook Live Producer |
| ❌ YouTube source unavailable | Video is private, region-locked, or ended | Menu 6 → Test Source; confirm you have rebroadcast rights |
| High CPU usage | Transcoding instead of stream-copy | Use `low_cpu` profile or enable `--low-resource` |
| Frequent reconnects | Upload bandwidth too low for chosen bitrate | Lower video bitrate/resolution in your profile |
| `ffmpeg`/`yt-dlp` not found | Not installed or not on PATH | Re-run `./install.sh`; check `config.yaml` paths |

## Uninstallation

```bash
chmod +x uninstall.sh
./uninstall.sh
```

Stops/removes the systemd service and optionally removes the virtual
environment and runtime data. Source files and `.env`/`config.yaml`
are left in place unless you remove them manually.

## Project structure

```
yt-fb-live/
├── main.py                 CLI entry point + interactive menu launcher
├── config.py                Configuration loading (config.yaml + .env)
├── core/
│   ├── ffmpeg_manager.py    FFmpeg engine + auto-reconnect controller
│   ├── youtube.py           YouTube URL validation / yt-dlp integration
│   ├── facebook.py          Facebook RTMPS validation / reachability
│   ├── scheduler.py         Timezone-aware stream scheduler
│   ├── monitor.py           CPU/RAM/disk/network monitoring (psutil)
│   └── security.py          Secret masking, file permissions
├── ui/
│   ├── dashboard.py         Rich dashboard renderers
│   ├── menus.py             All interactive menu screens/wizards
│   └── prompts.py           Validated input prompts
├── database/
│   ├── database.py          SQLite access layer
│   └── models.py            Dataclasses matching the schema
├── data/streams.db          SQLite database (created at runtime)
├── logs/                    Rotated log files
├── profiles/                Reserved for exported profile JSON/YAML
├── systemd/youtube-facebook-live.service
├── install.sh / uninstall.sh
└── .env.example / .env
```
