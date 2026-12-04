"""Vietnamese lunar calendar: solar <-> lunar conversion, leap months, yearly recurrence.

Astronomical method published by Ho Ngoc Duc (new moon and sun longitude series, as in Jean Meeus,
"Astronomical Algorithms"), computed for Vietnam's time zone UTC+7. Valid roughly 1800-2199. No dependencies.

The app only converts dates. It never decides which day is lucky; that stays with the family.
"""
import math
from dataclasses import dataclass
from datetime import date

VN_TZ = 7.0
_JD_OFFSET = 1721425  # date.toordinal() + _JD_OFFSET = Julian day number


@dataclass(frozen=True)
class LunarDate:
    day: int
    month: int
    year: int
    leap: bool = False

    def __str__(self):
        return f"{self.day}/{self.month}{' nhuan' if self.leap else ''}/{self.year} am lich"


def _jd(d: date) -> int:
    return d.toordinal() + _JD_OFFSET


def _from_jd(jd: int) -> date:
    return date.fromordinal(jd - _JD_OFFSET)


def _new_moon(k: int) -> float:
    """Julian date of the k-th new moon after 1900-01-01."""
    t = k / 1236.85
    t2, t3 = t * t, t * t * t
    dr = math.pi / 180
    jd1 = 2415020.75933 + 29.53058868 * k + 0.0001178 * t2 - 0.000000155 * t3
    jd1 += 0.00033 * math.sin((166.56 + 132.87 * t - 0.009173 * t2) * dr)
    m = 359.2242 + 29.10535608 * k - 0.0000333 * t2 - 0.00000347 * t3
    mpr = 306.0253 + 385.81691806 * k + 0.0107306 * t2 + 0.00001236 * t3
    f = 21.2964 + 390.67050646 * k - 0.0016528 * t2 - 0.00000239 * t3
    c1 = (0.1734 - 0.000393 * t) * math.sin(m * dr) + 0.0021 * math.sin(2 * dr * m)
    c1 -= 0.4068 * math.sin(mpr * dr) - 0.0161 * math.sin(dr * 2 * mpr)
    c1 -= 0.0004 * math.sin(dr * 3 * mpr)
    c1 += 0.0104 * math.sin(dr * 2 * f) - 0.0051 * math.sin(dr * (m + mpr))
    c1 -= 0.0074 * math.sin(dr * (m - mpr)) - 0.0004 * math.sin(dr * (2 * f + m))
    c1 -= 0.0004 * math.sin(dr * (2 * f - m)) + 0.0006 * math.sin(dr * (2 * f + mpr))
    c1 += 0.0010 * math.sin(dr * (2 * f - mpr)) + 0.0005 * math.sin(dr * (2 * mpr + m))
    if t < -11:
        delta_t = 0.001 + 0.000839 * t + 0.0002261 * t2 - 0.00000845 * t3 - 0.000000081 * t * t3
    else:
        delta_t = -0.000278 + 0.000265 * t + 0.000262 * t2
    return jd1 + c1 - delta_t


def _new_moon_day(k: int, tz: float) -> int:
    return math.floor(_new_moon(k) + 0.5 + tz / 24)


def _sun_longitude(jdn: float) -> float:
    """Sun longitude in radians, normalized to [0, 2*pi)."""
    t = (jdn - 2451545.0) / 36525
    t2 = t * t
    dr = math.pi / 180
    m = 357.52910 + 35999.05030 * t - 0.0001559 * t2 - 0.00000048 * t * t2
    l0 = 280.46645 + 36000.76983 * t + 0.0003032 * t2
    dl = (1.914600 - 0.004817 * t - 0.000014 * t2) * math.sin(dr * m)
    dl += (0.019993 - 0.000101 * t) * math.sin(dr * 2 * m) + 0.000290 * math.sin(dr * 3 * m)
    lon = (l0 + dl) * dr
    return lon - math.pi * 2 * math.floor(lon / (math.pi * 2))


def _sun_sector(day_number: int, tz: float) -> int:
    """Which of the 12 solar sectors (30 degrees each) the sun is in at the start of this day."""
    return math.floor(_sun_longitude(day_number - 0.5 - tz / 24) / math.pi * 6)


def _lunar_month_11(year: int, tz: float) -> int:
    """Day number of the start of lunar month 11 (the month holding the winter solstice) of a year."""
    off = _jd(date(year, 12, 31)) - 2415021
    k = math.floor(off / 29.530588853)
    nm = _new_moon_day(k, tz)
    if _sun_sector(nm, tz) >= 9:
        nm = _new_moon_day(k - 1, tz)
    return nm


def _leap_month_offset(a11: int, tz: float) -> int:
    """Offset (in months after month 11) of the first month with no solar term, i.e. the leap month."""
    k = math.floor((a11 - 2415021.076998695) / 29.530588853 + 0.5)
    i = 1
    arc = _sun_sector(_new_moon_day(k + i, tz), tz)
    while True:
        last = arc
        i += 1
        arc = _sun_sector(_new_moon_day(k + i, tz), tz)
        if arc == last or i >= 14:
            break
    return i - 1


def solar_to_lunar(d: date, tz: float = VN_TZ) -> LunarDate:
    day_number = _jd(d)
    k = math.floor((day_number - 2415021.076998695) / 29.530588853)
    month_start = _new_moon_day(k + 1, tz)
    # The k estimate can be one month high near a new moon; step back until the month contains the day.
    while month_start > day_number:
        k -= 1
        month_start = _new_moon_day(k + 1, tz)
    a11 = _lunar_month_11(d.year, tz)
    b11 = a11
    if a11 >= month_start:
        lunar_year = d.year
        a11 = _lunar_month_11(d.year - 1, tz)
    else:
        lunar_year = d.year + 1
        b11 = _lunar_month_11(d.year + 1, tz)
    lunar_day = day_number - month_start + 1
    diff = math.floor((month_start - a11) / 29)
    leap = False
    lunar_month = diff + 11
    if b11 - a11 > 365:
        leap_diff = _leap_month_offset(a11, tz)
        if diff >= leap_diff:
            lunar_month = diff + 10
            leap = diff == leap_diff
    if lunar_month > 12:
        lunar_month -= 12
    if lunar_month >= 11 and diff < 4:
        lunar_year -= 1
    return LunarDate(lunar_day, lunar_month, lunar_year, leap)


def _month_start(month: int, year: int, leap: bool, tz: float) -> int | None:
    """Day number of lunar month start, or None if that leap month does not exist that year."""
    if month < 11:
        a11, b11 = _lunar_month_11(year - 1, tz), _lunar_month_11(year, tz)
    else:
        a11, b11 = _lunar_month_11(year, tz), _lunar_month_11(year + 1, tz)
    k = math.floor(0.5 + (a11 - 2415021.076998695) / 29.530588853)
    off = month - 11
    if off < 0:
        off += 12
    if b11 - a11 > 365:
        leap_off = _leap_month_offset(a11, tz)
        leap_month = leap_off - 2
        if leap_month < 0:
            leap_month += 12
        if leap and month != leap_month:
            return None
        if leap or off >= leap_off:
            off += 1
    elif leap:
        return None
    return _new_moon_day(k + off, tz)


def lunar_month_length(month: int, year: int, leap: bool = False, tz: float = VN_TZ) -> int | None:
    start = _month_start(month, year, leap, tz)
    if start is None:
        return None
    # The next month starts at the following new moon.
    k = math.floor((start - 2415021.076998695) / 29.530588853 + 0.5)
    nxt = _new_moon_day(k + 1, tz)
    if nxt <= start:
        nxt = _new_moon_day(k + 2, tz)
    return nxt - start


def leap_month_of(lunar_year: int, tz: float = VN_TZ) -> int | None:
    """The leap month number of a lunar year, or None if the year has no leap month."""
    for month in range(1, 13):
        if _month_start(month, lunar_year, True, tz) is not None:
            return month
    return None


def lunar_to_solar(ld: LunarDate, tz: float = VN_TZ) -> date:
    """Convert a lunar date to solar. Raises ValueError with a readable reason when the date does not exist."""
    if not (1 <= ld.month <= 12 and 1 <= ld.day <= 30):
        raise ValueError(f"{ld} is not a valid lunar date")
    start = _month_start(ld.month, ld.year, ld.leap, tz)
    if start is None:
        raise ValueError(f"Lunar year {ld.year} has no leap month {ld.month}")
    length = lunar_month_length(ld.month, ld.year, ld.leap, tz)
    if ld.day > length:
        raise ValueError(f"Lunar month {ld.month}{' nhuan' if ld.leap else ''}/{ld.year} has only {length} days")
    return _from_jd(start + ld.day - 1)


def next_solar_for_lunar(day: int, month: int, today: date, leap: bool = False,
                         tz: float = VN_TZ) -> tuple[date, LunarDate, str | None]:
    """Next solar date (on or after today) for a lunar day and month that repeats every year.

    Used for death anniversaries and lunar birthdays. When the day does not exist in that year's month
    (day 30 in a 29-day month) it falls back to the last day of the month and says so in the note;
    families may follow another rule, so the note asks them to confirm.
    """
    start_year = solar_to_lunar(today, tz).year
    for year in (start_year, start_year + 1, start_year + 2):
        note = None
        use_leap = leap and leap_month_of(year, tz) == month
        if leap and not use_leap:
            note = f"Lunar year {year} has no leap month {month}; using the regular month {month}."
        length = lunar_month_length(month, year, use_leap, tz)
        use_day = min(day, length)
        if use_day != day:
            note = (f"Lunar month {month}/{year} has {length} days, so day {day} is read as day {use_day}. "
                    "Please confirm with the family.")
        ld = LunarDate(use_day, month, year, use_leap)
        solar = lunar_to_solar(ld, tz)
        if solar >= today:
            return solar, ld, note
    raise ValueError(f"Could not find a solar date for lunar {day}/{month} after {today}")
