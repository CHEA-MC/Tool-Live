"""
config.py
=========
Central configuration for the YouTube -> Facebook Live Manager.

Loads settings from (in order of increasing priority):
    1. Built-in defaults
    2. config.yaml (persistent user settings)
    3. .env / real environment variables (secrets & overrides)

Never put secrets in config.yaml. Secrets (stream keys, RTMPS URLs)
live in .env and/or the encrypted destinations store (core/security.py).
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
LOG_DIR = BASE_DIR / "logs"
PROFILES_DIR = BASE_DIR / "profiles"
CONFIG_FILE = BASE_DIR / "config.yaml"
ENV_FILE = BASE_DIR / ".env"
DB_FILE = DATA_DIR / "streams.db"

DEFAULT_CONFIG: dict[str, Any] = {
    "default_profile": "balanced",
    "default_destination": "",
    "reconnect": {
        "enabled": True,
        "max_retries": 10,
        "initial_delay": 5,
        "max_delay": 60,
        "exponential_backoff": True,
    },
    "log_level": "INFO",
    "timezone": "UTC",
    "ffmpeg_path": "ffmpeg",
    "ytdlp_path": "yt-dlp",
    "low_resource_mode": False,
    "dashboard_refresh_seconds": 1.5,
    "min_free_disk_mb": 512,
    "min_free_ram_mb": 200,
}


def _deep_merge(base: dict, override: dict) -> dict:
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


@dataclass
class ReconnectConfig:
    enabled: bool = True
    max_retries: int = 10
    initial_delay: int = 5
    max_delay: int = 60
    exponential_backoff: bool = True


@dataclass
class AppConfig:
    default_profile: str = "balanced"
    default_destination: str = ""
    reconnect: ReconnectConfig = field(default_factory=ReconnectConfig)
    log_level: str = "INFO"
    timezone: str = "UTC"
    ffmpeg_path: str = "ffmpeg"
    ytdlp_path: str = "yt-dlp"
    low_resource_mode: bool = False
    dashboard_refresh_seconds: float = 1.5
    min_free_disk_mb: int = 512
    min_free_ram_mb: int = 200

    @classmethod
    def load(cls) -> "AppConfig":
        merged = dict(DEFAULT_CONFIG)
        if CONFIG_FILE.exists():
            try:
                with open(CONFIG_FILE, "r", encoding="utf-8") as fh:
                    user_cfg = yaml.safe_load(fh) or {}
                merged = _deep_merge(merged, user_cfg)
            except (yaml.YAMLError, OSError):
                pass

        if ENV_FILE.exists():
            load_dotenv(ENV_FILE, override=True)

        # Environment variables override everything below.
        merged["ffmpeg_path"] = os.getenv("FFMPEG_PATH", merged["ffmpeg_path"])
        merged["ytdlp_path"] = os.getenv("YTDLP_PATH", merged["ytdlp_path"])
        merged["log_level"] = os.getenv("LOG_LEVEL", merged["log_level"])
        merged["timezone"] = os.getenv("TIMEZONE", merged["timezone"])
        if os.getenv("LOW_RESOURCE_MODE"):
            merged["low_resource_mode"] = os.getenv("LOW_RESOURCE_MODE") == "1"

        reconnect = ReconnectConfig(**merged.get("reconnect", {}))
        return cls(
            default_profile=merged["default_profile"],
            default_destination=merged.get("default_destination", ""),
            reconnect=reconnect,
            log_level=merged["log_level"],
            timezone=merged["timezone"],
            ffmpeg_path=merged["ffmpeg_path"],
            ytdlp_path=merged["ytdlp_path"],
            low_resource_mode=bool(merged["low_resource_mode"]),
            dashboard_refresh_seconds=float(merged["dashboard_refresh_seconds"]),
            min_free_disk_mb=int(merged["min_free_disk_mb"]),
            min_free_ram_mb=int(merged["min_free_ram_mb"]),
        )

    def save(self) -> None:
        payload = asdict(self)
        with open(CONFIG_FILE, "w", encoding="utf-8") as fh:
            yaml.safe_dump(payload, fh, default_flow_style=False, sort_keys=False)
        try:
            os.chmod(CONFIG_FILE, 0o600)
        except OSError:
            pass


def ensure_directories() -> None:
    for directory in (DATA_DIR, LOG_DIR, PROFILES_DIR):
        directory.mkdir(parents=True, exist_ok=True)


def resolve_binary(name_or_path: str) -> str | None:
    """Return an absolute path to a required binary, or None if missing."""
    if os.path.isabs(name_or_path) and os.path.exists(name_or_path):
        return name_or_path
    return shutil.which(name_or_path)


CONFIG = AppConfig.load()
ensure_directories()
