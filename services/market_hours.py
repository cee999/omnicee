"""Weekly market calendar: is an instrument's market open, and when did it last close?

Pure functions, no I/O. This answers exactly one question the feeds cannot:
"is silence expected right now?" so a quiet weekend is not mistaken for a dead
feed (and, just as important, a dead feed is not excused as a quiet weekend).

Scope is deliberately narrow. Only the *weekly* closure is modelled, because it
is the only one that is both certain and identical across providers:

* Crypto (``*USDT``)            -> 24/7, never closed.
* Spot FX, spot metals, crude   -> closed from Friday 17:00 to Sunday 17:00
  New York time (DST-aware via ``zoneinfo``).

Not modelled, so reported as *open* (the conservative direction: an unexplained
gap stays visible instead of being excused): exchange holidays, the daily
17:00-18:00 ET maintenance break, early closes. Unknown instruments return
``None`` -- never a guess.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

_NY = ZoneInfo("America/New_York")
_WEEK_BOUNDARY = time(17, 0)
_FRIDAY, _SATURDAY, _SUNDAY = 4, 5, 6

_FX_CURRENCIES = frozenset(
    {"USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "NZD", "SEK", "NOK", "DKK", "SGD",
     "HKD", "MXN", "ZAR", "TRY", "PLN", "CZK", "HUF", "CNH"}
)
_WEEKLY_NON_FX = frozenset({"XAUUSD", "XAGUSD", "XPTUSD", "XPDUSD", "USOIL", "UKOIL"})

CONTINUOUS = "continuous"
WEEKLY_FX = "weekly_fx"


def schedule_for(symbol: str) -> str | None:
    """Calendar family of ``symbol``, or None when it is not recognised."""
    s = symbol.strip().upper()
    if s.endswith("USDT") and len(s) > 4:
        return CONTINUOUS
    if s in _WEEKLY_NON_FX:
        return WEEKLY_FX
    if len(s) == 6 and s.isalpha() and s[:3] in _FX_CURRENCIES and s[3:] in _FX_CURRENCIES \
            and s[:3] != s[3:]:
        return WEEKLY_FX
    return None


def _ny(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000.0, tz=_NY)


def _weekly_closed(local: datetime) -> bool:
    wd, t = local.weekday(), local.time()
    return (wd == _FRIDAY and t >= _WEEK_BOUNDARY) or wd == _SATURDAY \
        or (wd == _SUNDAY and t < _WEEK_BOUNDARY)


def is_open(symbol: str, now_ms: int) -> bool | None:
    """True/False per the weekly calendar; None for an unrecognised instrument."""
    kind = schedule_for(symbol)
    if kind is None:
        return None
    if kind == CONTINUOUS:
        return True
    return not _weekly_closed(_ny(now_ms))


def last_weekly_close_ms(symbol: str, now_ms: int) -> int | None:
    """Unix ms of the most recent Friday-17:00-ET close at or before ``now_ms``.

    None for instruments with no weekly closure or an unknown calendar.
    """
    if schedule_for(symbol) != WEEKLY_FX:
        return None
    local = _ny(now_ms)
    days_back = (local.weekday() - _FRIDAY) % 7
    friday = local.date() - timedelta(days=days_back)
    close = datetime.combine(friday, _WEEK_BOUNDARY, tzinfo=_NY)
    if close > local:  # Friday before 17:00: this week's close is still ahead
        close -= timedelta(days=7)
    return int(close.timestamp() * 1000)


def closure_explains_age(symbol: str, received_ms: int | None, now_ms: int,
                         max_age_ms: int) -> bool:
    """Is a quote's age fully accounted for by the market being closed?

    True only when the market is closed now AND the last tick arrived within
    ``max_age_ms`` of (or after) the most recent close, i.e. the feed was alive
    up to the closure. A tick from before that window means the feed went quiet
    while the market was still open, and a closed market must not excuse it.
    An unknown arrival time never qualifies.
    """
    if received_ms is None or is_open(symbol, now_ms) is not False:
        return False
    close = last_weekly_close_ms(symbol, now_ms)
    return close is not None and received_ms >= close - max_age_ms
