"""Lunar calendar against dates published in Vietnamese calendars (Tet, Mid-Autumn, leap months)."""
from datetime import date, timedelta

import pytest

from utils.lunar import LunarDate, leap_month_of, lunar_to_solar, next_solar_for_lunar, solar_to_lunar


@pytest.mark.parametrize("solar, lunar", [
    (date(2024, 2, 10), LunarDate(1, 1, 2024)),        # Tet Giap Thin
    (date(2025, 1, 29), LunarDate(1, 1, 2025)),        # Tet At Ty
    (date(2026, 2, 17), LunarDate(1, 1, 2026)),        # Tet Binh Ngo
    (date(2027, 2, 6), LunarDate(1, 1, 2027)),         # Tet Dinh Mui
    (date(2025, 10, 6), LunarDate(15, 8, 2025)),       # Trung thu 2025
    (date(2025, 7, 25), LunarDate(1, 6, 2025, True)),  # first day of leap month 6, 2025
    (date(2023, 3, 22), LunarDate(1, 2, 2023, True)),  # first day of leap month 2, 2023
])
def test_known_dates(solar, lunar):
    assert solar_to_lunar(solar) == lunar
    assert lunar_to_solar(lunar) == solar


@pytest.mark.parametrize("year, leap", [(2023, 2), (2024, None), (2025, 6), (2026, None), (2028, 5)])
def test_leap_months(year, leap):
    assert leap_month_of(year) == leap


def test_round_trip_every_day_2020_2035():
    d = date(2020, 1, 1)
    while d < date(2035, 1, 1):
        assert lunar_to_solar(solar_to_lunar(d)) == d, d
        d += timedelta(days=1)


def test_missing_leap_month_is_an_error():
    with pytest.raises(ValueError, match="no leap month"):
        lunar_to_solar(LunarDate(1, 6, 2026, True))


def test_day_30_in_short_month_falls_back_with_note():
    solar, ld, note = next_solar_for_lunar(30, 12, date(2026, 12, 2))
    assert (ld.day, ld.month, ld.year) == (29, 12, 2026)
    assert solar == date(2027, 2, 5)
    assert "confirm" in note


def test_yearly_recurrence_skips_past_dates():
    solar, ld, _ = next_solar_for_lunar(18, 10, date(2026, 12, 2))
    assert ld.year == 2027 and solar == date(2027, 11, 15)
