"""
Rebuild player season totals from the daily leaders.

The job accumulates raw counting stats first and derives the averages once at
the end, so a player who only appears on a single day gets the same treatment as
one who appears every night.

Totals land in two places. `db.players` holds one document per player with the
*current* season's numbers, which is what every live view reads. Alongside it,
`db.player_season_stats` holds one row per (player, season), which is what a
draft held after opening day reads through `GET /players?season=`. Only the
counting stats are duplicated: who a player is -- his team, age, cap hit and
contract -- stays on the single `players` document and is always today's, since
a draft board wants last season's points on this season's roster.
"""

import argparse
import datetime
import logging

from pydantic import BaseModel
from pymongo import UpdateOne

from nhl_helper.data.daily_leaders import Decision, MongoDailyLeaders
from nhl_helper.db import get_database
from nhl_helper.season import SeasonInfo, get_season, get_season_info


class SkaterStats(BaseModel):
    active: bool = True
    game_played: int = 0
    goals: int = 0
    assists: int = 0
    points: int = 0
    points_per_game: float = 0.0


class GoalieStats(BaseModel):
    active: bool = True
    game_played: int = 0
    wins: int = 0
    ot: int = 0
    shots: int = 0
    saves: int = 0
    goal_against_average: float = 0.0
    save_percentage: float = 0.0


class SeasonStats(BaseModel):
    skaters: dict[int, SkaterStats] = {}
    goalies: dict[int, GoalieStats] = {}

    def finalize(self, games_played: dict[int, int]) -> None:
        """
        Apply games played and derive every average, for first-timers included.
        """
        for player_id, skater in self.skaters.items():
            skater.game_played = games_played.get(player_id, 0)
            skater.points_per_game = round(skater.points / skater.game_played, 4) if skater.game_played else 0.0

        for player_id, goalie in self.goalies.items():
            goalie.game_played = games_played.get(player_id, 0)
            goalie.save_percentage = round(goalie.saves / goalie.shots, 4) if goalie.shots else 0.0
            goals_against = goalie.shots - goalie.saves
            goalie.goal_against_average = round(goals_against / goalie.game_played, 4) if goalie.game_played else 0.0

    def as_documents(self) -> dict[int, dict]:
        return {player_id: stats.model_dump() for player_id, stats in (self.skaters | self.goalies).items()}

    def as_season_documents(self) -> dict[int, dict]:
        """
        The same totals without `active`.

        Whether a player is on a roster is true of him today, not of a season he
        played four years ago, so it belongs on the one `players` document and
        not on a row per season.
        """
        return {
            player_id: {field: value for field, value in document.items() if field != "active"}
            for player_id, document in self.as_documents().items()
        }


def accumulate_day(stats: SeasonStats, games_played: dict[int, int], day: MongoDailyLeaders) -> None:
    """
    Fold a single day of leaders into the running totals.
    """
    for player_id in day.played:
        games_played[player_id] = games_played.get(player_id, 0) + 1

    for player in day.skaters:
        skater = stats.skaters.setdefault(player.id, SkaterStats())
        skater.goals += player.stats.goals
        skater.assists += player.stats.assists
        skater.points += player.stats.goals + player.stats.assists

    for goalie_of_day in day.goalies:
        goalie = stats.goalies.setdefault(goalie_of_day.id, GoalieStats())
        goalie.wins += 1 if goalie_of_day.stats.decision == Decision.W else 0
        goalie.ot += 1 if goalie_of_day.stats.decision == Decision.O else 0
        goalie.shots += goalie_of_day.stats.shots
        goalie.saves += goalie_of_day.stats.saves


def parse_all_season_players_stats(start: datetime.date, end: datetime.date) -> SeasonStats:
    """
    Cumulate every `day_leaders` document between `start` and `end`, inclusive.

    The range is passed in rather than read from the season info so the same
    walk can rebuild a past season's totals, which is what a draft held after
    opening day needs on the board.
    """
    db = get_database()

    stats = SeasonStats()
    games_played: dict[int, int] = {}

    current = start
    delta = datetime.timedelta(days=1)

    while current <= end:
        doc = db.day_leaders.find_one({"date": str(current)})

        if doc is not None:
            accumulate_day(stats, games_played, MongoDailyLeaders(**doc))

        current += delta

    stats.finalize(games_played)
    return stats


def erase_player_stats() -> None:
    # Fields to set to null
    update_fields = {
        "assists": None,
        "game_played": None,
        "goal_against_average": None,
        "goals": None,
        "points": None,
        "points_per_game": None,
        "save_percentage": None,
        "wins": None,
        "ot": None,
        "saves": None,
        "shots": None,
    }

    # Update all documents
    get_database().players.update_many({}, {"$set": update_fields})


def update_player_stats(stats: SeasonStats) -> None:
    players = get_database().players
    for player_id, document in stats.as_documents().items():
        players.update_one({"id": player_id}, {"$set": document})


def write_season_stats(season: int, stats: SeasonStats) -> None:
    """
    Record one row per player in `player_season_stats` for `season`.

    Upserted on (id, season), which the backend also holds a unique index on, so
    a run that is interrupted and started again updates its rows rather than
    doubling them. Rows are never erased first: a player missing from a rebuild
    did not play, and a read for that season already answers nulls for him.
    """
    documents = stats.as_season_documents()

    if not documents:
        return

    get_database().player_season_stats.bulk_write(
        [
            UpdateOne({"id": player_id, "season": season}, {"$set": document}, upsert=True)
            for player_id, document in documents.items()
        ]
    )
    logging.info(f"season {season}: {len(documents)} rows written to player_season_stats")


def cumulate_season(season: SeasonInfo) -> SeasonStats:
    """
    Cumulate one whole season, refusing to come back empty.

    Nothing at all between the dates means the daily job stopped filling
    `day_leaders`, not that nobody scored. Both callers go on to overwrite what
    is on record, so an empty result has to stop the run rather than erase it.
    """
    stats = parse_all_season_players_stats(season.start_season_date, season.end_season_date)
    logging.info(f"season {season.season}: {len(stats.skaters)} skaters and {len(stats.goalies)} goalies cumulated")

    if not stats.skaters and not stats.goalies:
        raise RuntimeError(
            f"No day_leaders found between {season.start_season_date} and {season.end_season_date}; "
            "refusing to erase the stats already on record."
        )

    return stats


def has_season_started(today: datetime.date, season: SeasonInfo) -> bool:
    """
    Whether there is at least one completed day of the season to cumulate.

    The backend rolls `GET /season-info` over to the next season months before
    it starts, so most of the year the range this job would scan holds no
    `day_leaders` at all. Running anyway erases every player's stats and then
    recomputes nothing, which is why this is checked before anything is written.

    The start date itself does not count: no game has finished when the job runs
    on the morning of opening day.
    """
    return today > season.start_season_date


def main() -> None:
    """
    Rebuild the current season's totals, or backfill past ones with --season.

    The default run is the nightly one: it rewrites `players`, which always
    holds the current season, and records the same totals as this season's row
    in `player_season_stats`. Naming seasons instead writes only their rows and
    leaves `players` alone -- a draft held after opening day reads them through
    `GET /players?season=`, so the live table never has to be faked.
    """
    logging.basicConfig(level=logging.INFO)

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--season",
        type=int,
        nargs="+",
        metavar="SEASON",
        help=(
            "Season ids to write into player_season_stats, e.g. 20252026. Leaves the `players` collection untouched."
        ),
    )
    args = parser.parse_args()

    if args.season:
        for season_id in args.season:
            season = get_season(season_id)
            write_season_stats(season.season, cumulate_season(season))
        return

    season = get_season_info()

    if not has_season_started(datetime.date.today(), season):
        logging.info(
            f"Season {season.season} starts {season.start_season_date} and has no completed days yet; "
            "leaving the current stats alone."
        )
        return

    stats = cumulate_season(season)

    # Cumulate before erasing, not after: the stats are null between the two
    # calls, and any job that reads a player in that window writes the nulls
    # back. Season-long scan first keeps that window to the writes themselves.
    erase_player_stats()
    update_player_stats(stats)
    write_season_stats(season.season, stats)


if __name__ == "__main__":
    main()
