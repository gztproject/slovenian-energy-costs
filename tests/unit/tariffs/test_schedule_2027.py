"""2027 network time blocks and Slovenian work-free days."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.slovenian_energy_costs.models import DayType, Season
from custom_components.slovenian_energy_costs.tariffs.calendar import (
    classify_day,
    easter_sunday,
    get_tariff_block,
    slovenian_work_free_days,
)

TZ = ZoneInfo("Europe/Ljubljana")

# Annex 2, chapter 3 of the network charge methodology act (Uradni list RS
# 76/25, applies from 1 Jan 2027): hour of day -> block for
# (high workday, low workday, high work-free day, low work-free day).
ACT_TABLE_2027 = {
    0: (3, 5, 4, 5), 1: (3, 5, 4, 5), 2: (3, 5, 4, 5), 3: (3, 5, 4, 5),
    4: (3, 5, 4, 5), 5: (3, 5, 4, 5), 6: (1, 3, 3, 4), 7: (1, 3, 3, 4),
    8: (1, 3, 3, 4), 9: (1, 3, 3, 4), 10: (1, 3, 3, 4), 11: (1, 3, 3, 4),
    12: (2, 4, 4, 5), 13: (2, 4, 4, 5), 14: (2, 4, 4, 5), 15: (2, 4, 4, 5),
    16: (2, 4, 4, 5), 17: (1, 3, 3, 4), 18: (1, 3, 3, 4), 19: (1, 3, 3, 4),
    20: (2, 3, 3, 4), 21: (2, 3, 3, 4), 22: (3, 5, 4, 5), 23: (3, 5, 4, 5),
}

# One sample day per column (none of them is a holiday).
SAMPLE_DAYS = (
    date(2027, 2, 3),  # Wednesday, high season
    date(2027, 6, 9),  # Wednesday, low season
    date(2027, 2, 6),  # Saturday, high season
    date(2027, 6, 13),  # Sunday, low season
)


@pytest.mark.parametrize("hour", range(24))
def test_2027_blocks_match_the_act_for_every_hour(hour: int) -> None:
    for column, day in enumerate(SAMPLE_DAYS):
        for minute in (0, 30, 59):
            when = datetime(day.year, day.month, day.day, hour, minute, tzinfo=TZ)
            info = get_tariff_block(when)
            assert info.schedule_id == "si_network_blocks_2027"
            assert info.block == ACT_TABLE_2027[hour][column], (day, hour, minute)


def test_2027_low_season_has_no_block_2_and_high_work_free_no_block_1() -> None:
    seen: dict[tuple[Season, DayType], set[int]] = {}
    day = date(2027, 1, 1)
    while day.year == 2027:
        for hour in range(24):
            info = get_tariff_block(
                datetime(day.year, day.month, day.day, hour, tzinfo=TZ)
            )
            day_kind = (
                DayType.WORKDAY if info.day_type == DayType.WORKDAY else DayType.WEEKEND
            )
            seen.setdefault((info.season, day_kind), set()).add(info.block)
        day += timedelta(days=1)
    assert seen[(Season.HIGH, DayType.WORKDAY)] == {1, 2, 3}
    assert seen[(Season.LOW, DayType.WORKDAY)] == {3, 4, 5}
    assert seen[(Season.HIGH, DayType.WEEKEND)] == {3, 4}
    assert seen[(Season.LOW, DayType.WEEKEND)] == {4, 5}


def test_new_year_2027_crossing_resolves() -> None:
    late = get_tariff_block(datetime(2026, 12, 31, 22, 30, tzinfo=TZ))
    assert late.schedule_id == "si_network_blocks_2024_2026"
    assert late.block == 3
    # 1 Jan 2027 is a holiday in the high season: 00-06 is block 4.
    assert late.next_transition == datetime(2027, 1, 1, 0, 0, tzinfo=TZ)
    assert late.next_block == 4
    first = get_tariff_block(datetime(2027, 1, 1, 0, 15, tzinfo=TZ))
    assert first.schedule_id == "si_network_blocks_2027"
    assert first.day_type == DayType.HOLIDAY
    assert first.block == 4


def test_utc_timestamps_use_local_date() -> None:
    # 23:30 UTC on 31 Dec is 00:30 local on 1 Jan 2027.
    info = get_tariff_block(datetime(2026, 12, 31, 23, 30, tzinfo=ZoneInfo("UTC")))
    assert info.local_time.date() == date(2027, 1, 1)
    assert info.schedule_id == "si_network_blocks_2027"


# The previously bundled list (si_holidays.json) for the years it covered.
PREVIOUS_LIST = {
    2025: ["01-01", "01-02", "02-08", "04-20", "04-21", "04-27", "05-01",
           "05-02", "06-25", "08-15", "10-31", "11-01", "12-25", "12-26"],
    2026: ["01-01", "01-02", "02-08", "04-05", "04-06", "04-27", "05-01",
           "05-02", "06-25", "08-15", "10-31", "11-01", "12-25", "12-26"],
    2027: ["01-01", "01-02", "02-08", "03-28", "03-29", "04-27", "05-01",
           "05-02", "06-25", "08-15", "10-31", "11-01", "12-25", "12-26"],
}


@pytest.mark.parametrize("year", sorted(PREVIOUS_LIST))
def test_computed_holidays_match_previous_list(year: int) -> None:
    expected = {date.fromisoformat(f"{year}-{md}") for md in PREVIOUS_LIST[year]}
    pentecost = easter_sunday(year) + timedelta(days=49)
    assert slovenian_work_free_days(year) - {pentecost} == expected


@pytest.mark.parametrize(
    ("year", "easter"),
    [(2028, date(2028, 4, 16)), (2029, date(2029, 4, 1)), (2030, date(2030, 4, 21))],
)
def test_holidays_work_for_future_years(year: int, easter: date) -> None:
    assert easter_sunday(year) == easter
    assert classify_day(easter + timedelta(days=1)) == DayType.HOLIDAY
    assert classify_day(date(year, 12, 26)) == DayType.HOLIDAY
