"""Slovenian network tariff calendar (Europe/Ljubljana)."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from ..models import DayType, Season, TariffBlockInfo

DATA_DIR = Path(__file__).parent / "data"
TZ = ZoneInfo("Europe/Ljubljana")

# One-off work-free days declared outside the Holidays Act, if any are ever
# declared (none since the five-block network tariff started).
EXTRA_WORK_FREE_DAYS: frozenset[date] = frozenset()


def to_local(when: datetime) -> datetime:
    """Return an aware Europe/Ljubljana datetime (naive input is local)."""
    if when.tzinfo is None:
        return when.replace(tzinfo=TZ)
    return when.astimezone(TZ)


def _parse_hhmm(value: str) -> tuple[int, int]:
    hour_s, minute_s = value.split(":")
    return int(hour_s), int(minute_s)


def _minutes_since_midnight(local_dt: datetime) -> int:
    return local_dt.hour * 60 + local_dt.minute


@lru_cache(maxsize=1)
def _load_schedules() -> dict[str, Any]:
    with (DATA_DIR / "schedules.json").open(encoding="utf-8") as handle:
        return json.load(handle)


def easter_sunday(year: int) -> date:
    """Gregorian Easter Sunday (anonymous Gregorian algorithm)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    weekday_offset = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * weekday_offset) // 451
    month, day = divmod(h + weekday_offset - 7 * m + 114, 31)
    return date(year, month, day + 1)


@lru_cache(maxsize=32)
def slovenian_work_free_days(year: int) -> frozenset[date]:
    """Work-free days (dela prosti dnevi) under the Slovenian Holidays Act."""
    easter = easter_sunday(year)
    days = {
        date(year, 1, 1),
        date(year, 1, 2),
        date(year, 2, 8),
        easter,
        easter + timedelta(days=1),
        date(year, 4, 27),
        date(year, 5, 1),
        date(year, 5, 2),
        easter + timedelta(days=49),  # binkošti (always a Sunday)
        date(year, 6, 25),
        date(year, 8, 15),
        date(year, 10, 31),
        date(year, 11, 1),
        date(year, 12, 25),
        date(year, 12, 26),
    }
    days |= {d for d in EXTRA_WORK_FREE_DAYS if d.year == year}
    return frozenset(days)


def is_slovenian_holiday(day: date) -> bool:
    """Return True if the date is a Slovenian work-free public holiday."""
    return day in slovenian_work_free_days(day.year)


def classify_day(day: date) -> DayType:
    """Classify a calendar day for network tariff purposes."""
    if is_slovenian_holiday(day):
        return DayType.HOLIDAY
    if day.weekday() >= 5:
        return DayType.WEEKEND
    return DayType.WORKDAY


def classify_season(day: date, high_season_months: list[int]) -> Season:
    """Classify high/low season from schedule months."""
    if day.month in high_season_months:
        return Season.HIGH
    return Season.LOW


def _schedule_bounds(schedule: dict[str, Any]) -> tuple[date, date | None]:
    start = date.fromisoformat(schedule["effective_from"])
    end_raw = schedule.get("effective_until")
    return start, (date.fromisoformat(end_raw) if end_raw else None)


def _select_schedule(when: date) -> tuple[dict[str, Any], bool]:
    """Return (schedule, assumed).

    ``assumed`` is True when no bundled schedule covers the date and the
    nearest one is used instead, so callers can flag the result rather than
    fail.
    """
    schedules = _load_schedules()["schedules"]
    for schedule in schedules:
        start, end = _schedule_bounds(schedule)
        if when >= start and (end is None or when <= end):
            return schedule, False
    ordered = sorted(schedules, key=lambda s: _schedule_bounds(s)[0])
    if when < _schedule_bounds(ordered[0])[0]:
        return ordered[0], True
    return ordered[-1], True


def _segments_for(
    schedule: dict[str, Any], day_type: DayType, season: Season
) -> list[dict[str, Any]]:
    key = "workday" if day_type == DayType.WORKDAY else "weekend_holiday"
    season_key = "high" if season == Season.HIGH else "low"
    return list(schedule[key][season_key])


def _block_at_minutes(segments: list[dict[str, Any]], minutes: int) -> tuple[int, int]:
    """Return (block, segment_index) for minutes since local midnight."""
    for idx, segment in enumerate(segments):
        start_h, start_m = _parse_hhmm(segment["start"])
        end_h, end_m = _parse_hhmm(segment["end"])
        start = start_h * 60 + start_m
        end = 24 * 60 if end_h == 24 else end_h * 60 + end_m
        if start <= minutes < end:
            return int(segment["block"]), idx
    # Fallback: last segment
    return int(segments[-1]["block"]), len(segments) - 1


def _segments_on(day: date) -> tuple[list[dict[str, Any]], dict[str, Any], bool]:
    schedule, assumed = _select_schedule(day)
    season = classify_season(day, schedule["high_season_months"])
    return _segments_for(schedule, classify_day(day), season), schedule, assumed


def _next_transition(
    local_dt: datetime, segments: list[dict[str, Any]], segment_idx: int
) -> tuple[int | None, datetime | None]:
    if segment_idx + 1 < len(segments):
        nxt = segments[segment_idx + 1]
        hour, minute = _parse_hhmm(nxt["start"])
        transition = local_dt.replace(
            hour=hour, minute=minute, second=0, microsecond=0
        )
        return int(nxt["block"]), transition
    # Next day first segment
    nxt_day = (local_dt + timedelta(days=1)).date()
    nxt_segments, _schedule, _assumed = _segments_on(nxt_day)
    nxt = nxt_segments[0]
    hour, minute = _parse_hhmm(nxt["start"])
    transition = datetime(
        nxt_day.year,
        nxt_day.month,
        nxt_day.day,
        hour,
        minute,
        tzinfo=TZ,
    )
    return int(nxt["block"]), transition


class TariffCalendar:
    """Effective-dated Slovenian network tariff calendar."""

    def resolve(self, when: datetime) -> TariffBlockInfo:
        """Resolve network tariff block for an aware or naive datetime."""
        local = to_local(when)
        day = local.date()
        schedule, assumed = _select_schedule(day)
        day_type = classify_day(day)
        season = classify_season(day, schedule["high_season_months"])
        segments = _segments_for(schedule, day_type, season)
        minutes = _minutes_since_midnight(local)
        block, idx = _block_at_minutes(segments, minutes)
        next_block, next_transition = _next_transition(local, segments, idx)
        return TariffBlockInfo(
            block=block,
            season=season,
            day_type=day_type,
            schedule_id=schedule["schedule_id"],
            local_time=local,
            next_block=next_block,
            next_transition=next_transition,
            schedule_assumed=assumed,
        )


_DEFAULT_CALENDAR = TariffCalendar()


def get_tariff_block(when: datetime) -> TariffBlockInfo:
    """Resolve the current network tariff block using the default calendar."""
    return _DEFAULT_CALENDAR.resolve(when)


def get_supplier_vt_mt(when: datetime) -> str:
    """Return 'VT' or 'MT' for the default dual-tariff supplier schedule."""
    local = to_local(when)
    schedule = _load_schedules()["supplier_vt_mt"]
    day = local.date()
    if schedule.get("holiday_is_mt") and is_slovenian_holiday(day):
        return "MT"
    if schedule.get("weekend_is_mt") and day.weekday() >= 5:
        return "MT"
    start_h, start_m = _parse_hhmm(schedule["vt_start"])
    end_h, end_m = _parse_hhmm(schedule["vt_end"])
    minutes = _minutes_since_midnight(local)
    start = start_h * 60 + start_m
    end = end_h * 60 + end_m
    if start <= minutes < end:
        return "VT"
    return "MT"
