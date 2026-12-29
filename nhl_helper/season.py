"""
Season dates, read from the rust backend.

The backend owns the season constants and exposes them on ``GET /season-info``,
the same endpoint the frontend reads. Keeping a second copy here meant editing
this repo every September, and a stale copy silently gives the cumulator a date
range that no longer matches the pools it feeds.
"""

from datetime import date
from functools import lru_cache
from typing import Any

import requests
from pydantic import BaseModel, field_validator

from nhl_helper.config import get_settings


def parse_season_date(value: str) -> date:
    """
    Parse a date from the season-info payload.

    The backend hardcodes these as strings and does not always zero-pad them, so
    ``2025-10-7`` has to parse as well as ``2025-10-07``; ``date.fromisoformat``
    rejects the former.
    """
    year, month, day = (int(part) for part in value.split("-"))
    return date(year, month, day)


class SeasonInfo(BaseModel):
    """The ``GET /season-info`` payload, with the dates parsed."""

    start_season_date: date
    end_season_date: date
    season: int
    trade_deadline_date: date

    @field_validator("start_season_date", "end_season_date", "trade_deadline_date", mode="before")
    @classmethod
    def _parse_dates(cls, value: Any) -> Any:
        return parse_season_date(value) if isinstance(value, str) else value


@lru_cache(maxsize=1)
def get_season_info() -> SeasonInfo:
    """
    Fetch the current season info, once per process.

    Raises if the backend is unreachable: every caller needs the real season to
    write correct data, and guessing would corrupt the collections it updates.
    """
    settings = get_settings()

    response = requests.get(f"{settings.pool_api_url}/season-info", timeout=settings.request_timeout_seconds)
    response.raise_for_status()

    return SeasonInfo(**response.json())


@lru_cache(maxsize=1)
def get_seasons() -> tuple[SeasonInfo, ...]:
    """
    Fetch every season on record, oldest first, once per process.

    The backend owns this table for the same reason it owns the current season:
    a second copy here would be updated once and then drift. The last entry is
    the current season, so ``get_seasons()[-1]`` and ``get_season_info()`` agree.
    """
    settings = get_settings()

    response = requests.get(f"{settings.pool_api_url}/seasons", timeout=settings.request_timeout_seconds)
    response.raise_for_status()

    return tuple(SeasonInfo(**season) for season in response.json())


def get_season(season: int) -> SeasonInfo:
    """
    Look up one season's dates by its id, e.g. ``20252026``.

    An unknown id raises rather than returning the current season: cumulating
    the wrong range would write a season's worth of wrong totals under a
    heading that looks right.
    """
    seasons = get_seasons()

    for known in seasons:
        if known.season == season:
            return known

    on_record = ", ".join(str(known.season) for known in seasons)
    raise ValueError(f"{season} is not a season on record. Known: {on_record}.")
