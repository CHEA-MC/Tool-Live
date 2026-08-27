"""
core/security.py
=================
Secret handling helpers.

Rules enforced throughout the app:
    - Facebook stream keys are NEVER written to logs or stdout in full.
    - Sensitive files (.env, config.yaml, data/streams.db) are chmod 600.
    - Secrets can be supplied via .env / real environment variables,
      which always take precedence over anything stored in the database.
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path

SENSITIVE_FILE_MODE = 0o600
RTMPS_URL_RE = re.compile(r"^rtmps://[a-zA-Z0-9\.\-]+(:\d+)?/.*$")


def mask_secret(value: str, visible_start: int = 4, visible_end: int = 3) -> str:
    """Mask a secret for display: ABCD************XYZ"""
    if not value:
        return ""
    if len(value) <= visible_start + visible_end:
        return "*" * len(value)
    middle = "*" * max(len(value) - visible_start - visible_end, 4)
    return f"{value[:visible_start]}{middle}{value[-visible_end:]}"


def secure_file_permissions(path: Path | str) -> None:
    """Restrict a file to owner read/write only (chmod 600)."""
    path = Path(path)
    if path.exists():
        os.chmod(path, SENSITIVE_FILE_MODE)


def verify_file_permissions(path: Path | str) -> bool:
    """Return True if the file is NOT accessible by group/other."""
    path = Path(path)
    if not path.exists():
        return True
    mode = stat.S_IMODE(os.stat(path).st_mode)
    return not (mode & (stat.S_IRWXG | stat.S_IRWXO))


def is_valid_rtmps_url(url: str) -> bool:
    return bool(RTMPS_URL_RE.match(url.strip())) or url.strip().startswith("rtmp://")


def sanitize_for_log(text: str, secrets: list[str]) -> str:
    """Replace any occurrence of known secret strings with a masked form."""
    sanitized = text
    for secret in secrets:
        if secret and secret in sanitized:
            sanitized = sanitized.replace(secret, mask_secret(secret))
    return sanitized


def redact_ffmpeg_command(command: list[str], secrets: list[str]) -> str:
    """Build a display-safe string version of an FFmpeg/yt-dlp command line."""
    parts = []
    for token in command:
        redacted = token
        for secret in secrets:
            if secret and secret in redacted:
                redacted = redacted.replace(secret, mask_secret(secret))
        parts.append(redacted)
    return " ".join(parts)


def create_env_from_example(base_dir: Path) -> bool:
    """Create .env from .env.example if .env does not already exist."""
    env_path = base_dir / ".env"
    example_path = base_dir / ".env.example"
    if env_path.exists():
        return False
    if example_path.exists():
        env_path.write_text(example_path.read_text(encoding="utf-8"), encoding="utf-8")
    else:
        env_path.write_text("FACEBOOK_RTMPS_URL=\nFACEBOOK_STREAM_KEY=\n", encoding="utf-8")
    secure_file_permissions(env_path)
    return True
