"""
The season payload is hand-maintained in the backend, so the parsing here has to
tolerate the shapes it actually returns rather than the one it should.
"""

from datetime import date

import pytest

from nhl_helper import season as season_module
from nhl_helper.season import SeasonInfo, get_season, parse_season_date


def test_parses_the_documented_payload():
    info = SeasonInfo(
        **{
            "start_season_date": "2026-09-29",
            "end_season_date": "2027-04-10",
            "season": 20262027,
            "trade_deadline_date": "2027-03-01",
        }
    )

    assert info.start_season_date == date(2026, 9, 29)
    assert info.end_season_date == date(2027, 4, 10)
    assert info.season == 20262027
    assert info.trade_deadline_date == date(2027, 3, 1)


@pytest.mark.parametrize("value", ["2025-10-7", "2025-10-07"])
def test_accepts_unpadded_days(value):
    # The backend has shipped both forms; date.fromisoformat rejects the first.
    assert parse_season_date(value) == date(2025, 10, 7)


def test_unpadded_dates_survive_the_model():
    info = SeasonInfo(
        **{
            "start_season_date": "2025-10-7",
            "end_season_date": "2026-4-16",
            "season": 20252026,
            "trade_deadline_date": "2026-3-7",
        }
    )

    assert info.start_season_date == date(2025, 10, 7)
    assert info.end_season_date == date(2026, 4, 16)
    assert info.trade_deadline_date == date(2026, 3, 7)


def info(season: int, start: str, end: str) -> SeasonInfo:
    return SeasonInfo(
        start_season_date=start,
        end_season_date=end,
        season=season,
        trade_deadline_date=start,
    )


@pytest.fixture
def seasons(monkeypatch):
    """
    A two-season registry, standing in for `GET /seasons`.

    Patched on the module rather than on the lru_cache so no test can leave a
    cached registry behind for the next one.
    """
    registry = (
        info(20252026, "2025-10-07", "2026-04-16"),
        info(20262027, "2026-09-29", "2027-04-10"),
    )
    monkeypatch.setattr(season_module, "get_seasons", lambda: registry)
    return registry


def test_a_season_is_looked_up_by_its_id(seasons):
    found = get_season(20252026)

    assert found.start_season_date == date(2025, 10, 7)
    assert found.end_season_date == date(2026, 4, 16)


def test_an_unknown_season_raises_rather_than_falling_back(seasons):
    # Falling back to the current season would cumulate the wrong range and
    # write a season of wrong totals under a heading that looks right.
    with pytest.raises(ValueError, match="19992000"):
        get_season(19992000)


def test_the_error_names_the_seasons_on_record(seasons):
    with pytest.raises(ValueError, match="20252026, 20262027"):
        get_season(19992000)
