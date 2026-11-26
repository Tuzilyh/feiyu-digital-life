"""Lifecycle & Time-Window Utilities (Asia/Shanghai)."""
from datetime import datetime
from typing import Any

from shared.db import get_settings


def _parse_hhmm(val: str, default_h: int, default_m: int) -> int:
    try:
        parts = (val or "").strip().split(":")
        h = int(parts[0])
        m = int(parts[1])
        if 0 <= h <= 23 and 0 <= m <= 59:
            return h * 60 + m
    except Exception:
        pass
    return default_h * 60 + default_m


def is_in_time_window(start_hhmm: str, end_hhmm: str, now: datetime | None = None) -> bool:
    """
    Check if current CST time falls inside [start_hhmm, end_hhmm).
    Correctly handles overnight windows such as 23:30 -> 11:30 or 00:30 -> 05:30.
    """
    dt = now or datetime.now()
    cur = dt.hour * 60 + dt.minute
    s = _parse_hhmm(start_hhmm, 0, 0)
    e = _parse_hhmm(end_hhmm, 0, 0)
    if s == e:
        return False
    if s < e:
        return s <= cur < e
    # Overnight wrap (e.g. 23:30 -> 11:30)
    return cur >= s or cur < e


async def get_lifecycle_config() -> dict[str, Any]:
    s = await get_settings()
    return {
        "no_surf_start": s.get("no_surf_start", "23:30"),
        "no_surf_end": s.get("no_surf_end", "11:30"),
        "silent_start": s.get("silent_start", "00:30"),
        "silent_end": s.get("silent_end", "05:30"),
        "summary_time": s.get("summary_time", "05:30"),
        "heartbeat_interval_minutes": max(5, min(180, int(float(s.get("heartbeat_interval_minutes", "20"))))),
        "surf_probability": max(0.0, min(1.0, float(s.get("surf_probability", "0.30")))),
        "surf_max_items": max(1, min(5, int(float(s.get("surf_max_items", "5"))))),
        "proactive_cooldown_hours": max(0.5, min(72.0, float(s.get("proactive_cooldown_hours", "6")))),
        "proactive_probability": max(0.0, min(1.0, float(s.get("proactive_probability", "0.12")))),
        "thought_moment_probability": max(0.0, min(1.0, float(s.get("thought_moment_probability", "0.10")))),
        "daily_image_auto_limit": max(0, min(30, int(float(s.get("daily_image_auto_limit", "5"))))),
        "daily_video_auto_limit": max(0, min(10, int(float(s.get("daily_video_auto_limit", "1"))))),
        "daily_external_comment_limit": max(0, min(50, int(float(s.get("daily_external_comment_limit", "6"))))),
    }


async def is_silent_now() -> bool:
    cfg = await get_lifecycle_config()
    return is_in_time_window(cfg["silent_start"], cfg["silent_end"])


async def is_no_surf_now() -> bool:
    cfg = await get_lifecycle_config()
    return is_in_time_window(cfg["no_surf_start"], cfg["no_surf_end"])
