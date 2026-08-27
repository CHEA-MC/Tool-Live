"""
core/facebook.py
=================
Facebook Live destination validation.

Facebook Live ingest generally looks like:
    rtmps://live-api-s.facebook.com:443/rtmp/
plus a per-broadcast stream key. Because Facebook can change ingest
hostnames, nothing here is hard-coded as a requirement beyond "must be
a well-formed rtmps:// (or rtmp://) URL" -- the actual host/port always
comes from user configuration.
"""

from __future__ import annotations

import socket
from dataclasses import dataclass
from urllib.parse import urlparse

from core.security import is_valid_rtmps_url, mask_secret


@dataclass
class DestinationCheck:
    ok: bool
    message: str


def validate_stream_key(key: str) -> DestinationCheck:
    key = key.strip()
    if not key:
        return DestinationCheck(False, "Stream key is empty.")
    if len(key) < 10:
        return DestinationCheck(False, "Stream key looks too short to be valid.")
    if any(c.isspace() for c in key):
        return DestinationCheck(False, "Stream key must not contain whitespace.")
    return DestinationCheck(True, f"Stream key OK ({mask_secret(key)})")


def validate_rtmps_url(url: str) -> DestinationCheck:
    url = url.strip()
    if not url:
        return DestinationCheck(False, "RTMPS URL is empty.")
    if not is_valid_rtmps_url(url):
        return DestinationCheck(False, "URL must start with rtmps:// (or rtmp://).")
    return DestinationCheck(True, "RTMPS URL format OK")


def test_destination_reachable(rtmps_url: str, timeout: float = 5.0) -> DestinationCheck:
    """
    Perform a lightweight TCP reachability check against the RTMPS host.
    This does NOT fully validate the stream key (that only happens once
    FFmpeg actually connects), but it catches DNS failures, firewall
    issues, and typos quickly, before spending time starting FFmpeg.
    """
    parsed = urlparse(rtmps_url)
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "rtmps" else 1935)

    if not host:
        return DestinationCheck(False, "Could not parse hostname from RTMPS URL.")

    try:
        with socket.create_connection((host, port), timeout=timeout):
            return DestinationCheck(True, f"Reached {host}:{port}")
    except socket.gaierror:
        return DestinationCheck(False, f"DNS resolution failed for {host}.")
    except OSError as exc:
        return DestinationCheck(False, f"Could not connect to {host}:{port} ({exc}).")


def build_full_rtmps_url(rtmps_base_url: str, stream_key: str) -> str:
    """Join base ingest URL and stream key, avoiding a double slash."""
    base = rtmps_base_url.rstrip("/")
    return f"{base}/{stream_key}"
