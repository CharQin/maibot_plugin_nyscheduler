"""推送时间解析与下一次触发计算。"""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
FALLBACK_TIME = "08:00"


def parse_time_spec(spec: str, *, default: str = FALLBACK_TIME) -> list[time]:
    """解析逗号分隔的 HH:MM 列表；无效内容会被忽略。"""
    text = str(spec or "").strip().replace("，", ",") or default
    values: list[time] = []
    for raw in text.split(","):
        match = _TIME_RE.fullmatch(raw.strip())
        if not match:
            continue
        value = time(int(match.group(1)), int(match.group(2)))
        if value not in values:
            values.append(value)
    if not values:
        values.append(time(8, 0))
    return values


def next_push_at(
    spec: str, timezone: str, *, after: datetime | None = None
) -> datetime:
    """返回严格晚于 after 的下一次推送时间。"""
    zone = ZoneInfo(timezone)
    now = after or datetime.now(zone)
    if now.tzinfo is None:
        now = now.replace(tzinfo=zone)
    else:
        now = now.astimezone(zone)
    candidates: list[datetime] = []
    for value in parse_time_spec(spec):
        target = now.replace(
            hour=value.hour,
            minute=value.minute,
            second=0,
            microsecond=0,
        )
        if target <= now:
            target += timedelta(days=1)
        candidates.append(target)
    return min(candidates)


def seconds_until(spec: str, timezone: str, *, after: datetime | None = None) -> float:
    zone = ZoneInfo(timezone)
    now = after or datetime.now(zone)
    if now.tzinfo is None:
        now = now.replace(tzinfo=zone)
    return max(0.0, (next_push_at(spec, timezone, after=now) - now).total_seconds())


def duration_text(seconds: float) -> str:
    """把剩余秒数转换成便于阅读的中文时长。"""
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}天")
    if hours or days:
        parts.append(f"{hours}小时")
    if minutes or hours or days:
        parts.append(f"{minutes}分钟")
    if not parts:
        parts.append(f"{secs}秒")
    return "".join(parts)


def schedule_line(spec: str, timezone: str, *, after: datetime | None = None) -> str:
    zone = ZoneInfo(timezone)
    now = after or datetime.now(zone)
    if now.tzinfo is None:
        now = now.replace(tzinfo=zone)
    target = next_push_at(spec, timezone, after=now)
    return (
        target.strftime("%Y-%m-%d %H:%M")
        + f"（还有 {duration_text((target - now).total_seconds())}）"
    )
