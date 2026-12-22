#!/usr/bin/env python
# -*-coding:utf-8 -*-
'''
@File    :   fantasyfb.py
@Time    :   2019/09/07 19:09:47  
@Author  :   Taylor Firman  
@Version :   1.0  
@Contact :   tefirman@gmail.com  
@Desc    :   Firman Fantasy Football Algorithm
'''

import pandas as pd
import copy
import os
import numpy as np
import datetime
import time
import warnings
from .scoring.fantasy_scoring import FantasyScorer, LONG_PLAY_CATEGORIES
from .configs import get_league_config, apply_default_scoring_categories
from .sim.schedule_manager import ScheduleManager
from .projections.engine_v2 import ProjectionEngineV2
from .scoring.matchup_model import MatchupModel
from .sim.season_simulator import SeasonSimulator
from .data.yahoo_client import YahooFantasyClient
from .data.sleeper_client import SleeperClient
from .data.generic_client import GenericClient
from .data.platform_client import FantasyPlatformClient
from .io.excel_exporter import FantasyExcelExporter
from .io.html_exporter import FantasyHtmlExporter
from .analysis.war_calculator import WARCalculator
from .data.player_data_manager import PlayerDataManager
from .scoring.lineup_optimizer import LineupOptimizer
from .analysis.move_analyzer import MoveAnalyzer
from .analysis.sim_session import SeasonSimSession
from .cli import initialize_inputs
from .data.nfl_provider import NFLDataProvider
from .data.game_state import EspnGameStateProvider
from .data.nflreadpy_provider import LIVE_WEEK_CACHE_SECONDS, NflreadpyProvider

class League:
    """
    League class that gathers all relevant settings and statistics
    to simulate and assess the fantasy league in question.

    Attributes:  
        season: integer specifying the season of interest  
        week: integer specifiying the week of interest  
        oauth: yahoo_oauth object contain user credentials and auth tokens  
        lg: yahoo_fantasy_api league object used to connect to Yahoo's API  
        gm: yahoo_fantasy_api game object used to connect to Yahoo's API  
        name: string specifying the name of the fantasy to be analyzed  
        settings: dictionary containing the scheduling and roster settings for the league in question  
        scoring: dictionary containing the scoring categories and values for the league in question  
        teams: list of dictionaries containing identifiers for each fantasy team in the league  
        nfl_teams: dataframe containing different identifiers for each NFL team  
        nfl_schedule: dataframe containing NFL schedules throughout the years with elo statistics for both teams  
        players: dataframe containing demographics and rates for current NFL players  
        num_sims: integer specifying the number of Monte Carlo simulations to run
        earliest: integer describing the earliest week to pull statistics from (YYYYWW)
        schedule: dataframe containing the fantasy schedule for the league and season in question
    """

    # Live game clock source for in-progress scoring. None disables it, which is
    # the default for League objects built without __init__ (e.g. test doubles).
    game_state_provider = None

    def __init__(
        self,
        name: str = None,
        season: int = None,
        week: int = None,
        injurytries: int = 10,
        num_sims: int = 10000,
        earliest: int = None,
        bestball: str = "",
        nfl_provider: NFLDataProvider = None,
        fit_matchup: bool = True,
        platform: str = "yahoo",
        sleeper_league_id: str = None,
        client: FantasyPlatformClient = None,
        num_teams: int = 12,
        mock_scoring: str = "ppr",
        roster_spots: pd.DataFrame = None,
        many_mile: bool = None,
    ):
        """
        Initializes a League object using the parameters provided and class functions defined below.

        Args:
            name (str, optional): string describing the name of the fantasy team in question, defaults to None.
                For platform="sleeper", this identifies "my team" by matching against a Sleeper
                team's name or manager display name (raises ValueError if given but unmatched).
            season (int, optional): integer specifying the season of interest, defaults to None.
            week (int, optional): integer specifiying the week of interest, defaults to None.
            injurytries (int, optional): integer specifying the number of attempts to pull injury statuses, defaults to 10.
            num_sims (int, optional): integer specifying the number of Monte Carlo simulations to run, defaults to 10000.
            earliest (int, optional): integer describing the earliest week to pull statistics from (YYYYWW), defaults to None.
            bestball (str, optional): which platform to use when implementing best ball settings/scoring, defaults to a blank string (no bestball).
            platform (str, optional): which fantasy platform backend to use, "yahoo", "sleeper", or "generic"
                (a fully synthetic mock draft with no real league -- see issue #47), defaults to "yahoo".
            sleeper_league_id (str, optional): numeric Sleeper league ID (from the league URL), required when platform="sleeper".
            client (FantasyPlatformClient, optional): pre-constructed client instance, bypasses platform/sleeper_league_id. Mainly for testing.
            num_teams (int, optional): number of teams to synthesize, only used when platform="generic", defaults to 12.
            mock_scoring (str, optional): generic scoring preset ("standard", "half_ppr", or "ppr"),
                only used when platform="generic", defaults to "ppr".
            roster_spots (pd.DataFrame, optional): custom roster shape (position/count columns,
                same schema as League.roster_spots -- base positions plus flex codes W/T, W/R/T,
                Q/W/R/T, plus BN/IR), only used when platform="generic". Defaults to None, which
                falls back to the fixed roster shape for mock_scoring (see issue #59).
            many_mile (bool, optional): simulate the Many Mile consolation bracket, where the six
                non-playoff teams of a 12-team, 6-playoff-team league advance by losing and the
                ultimate loser takes the punishment. Overrides the ``many_mile`` league setting;
                defaults to None, which keeps that setting (off unless a config turns it on).
        """
        self.latest_season = datetime.datetime.now().year - int(datetime.datetime.now().month < 6)
        """ Year of the most recent season """
        self.nfl_provider = nfl_provider if nfl_provider is not None else NflreadpyProvider()
        self.game_state_provider = EspnGameStateProvider()
        """ Pluggable NFL data backend; defaults to nflreadpy """
        self.season = season if type(season) == int else self.latest_season
        """ Season of interest, defaults to most recent season when no value is provided """
        if client is not None:
            self.client = client
            # A pre-connected client (e.g. a YahooFantasyClient the caller
            # already ran connect_to_league on) carries its own league id.
            self.name = name
            self.lg_id = getattr(client, "lg_id", None)
        elif platform == "sleeper":
            if not sleeper_league_id:
                raise ValueError("sleeper_league_id is required when platform='sleeper'")
            self.client = SleeperClient(sleeper_league_id, my_team_name=name)
            self.name = name
            self.lg_id = sleeper_league_id
        elif platform == "yahoo":
            self.client = YahooFantasyClient()
            self.name, self.lg_id = self.client.connect_to_league(self.season, name)
        elif platform == "generic":
            self.client = GenericClient(
                num_teams=num_teams, scoring=mock_scoring, my_team_name=name,
                season=self.season, nfl_provider=self.nfl_provider,
                roster_spots=roster_spots,
            )
            self.name = name
            self.lg_id = None
        else:
            raise ValueError(f"Unknown platform: {platform!r}")
        self.current_week = self.client.get_current_week()
        """ Most recent week of the season of interest """
        self.my_team_key = self.client.get_my_team_key()
        """ team_key of the team identified by `name`, if resolvable """
        if platform == "sleeper" and name and self.my_team_key is None:
            raise ValueError(f"No Sleeper team found matching name/manager {name!r}")
        if platform == "generic" and name and self.my_team_key is None:
            raise ValueError(f"No generic-draft team found matching name {name!r}")
        self.week = week if type(week) == int else self.current_week
        """ Week of interest during the season of interest, defaults to most recent week """
        self.load_settings(bestball)
        if many_mile is not None:
            self.settings["many_mile"] = bool(many_mile)
        self.load_fantasy_teams()
        self.schedule_manager = ScheduleManager(
            self.client,
            self.teams,
            self.settings,
            self.lg_id,
            self.latest_season
        )
        self.load_nfl_abbrevs()
        self.load_nfl_schedule()
        self.players = self.client.get_all_players(injurytries)
        # Yahoo only has rosters for weeks within the season; clamp the
        # fetch so that --week N > end_week (e.g. "show final standings")
        # doesn't infinite-retry against a nonexistent week.
        roster_week = min(self.week, self.settings["end_week"])
        selected = self.client.get_team_rosters(self.teams, roster_week)
        self.players = pd.merge(
            left=self.players,
            right=selected,
            how="left",
            on="player_id"
        )
        self.lineup_optimizer = LineupOptimizer(self.roster_spots, self.teams, self.client)
        self.move_analyzer = MoveAnalyzer(self)

        # Initialize player data manager and process all player data
        player_manager = PlayerDataManager(
            self.client, self.season, self.current_week, self.nfl_provider
        )

        self.load_stats((self.season - 2) * 100 + 1, self.season * 100 + self.week - 1)

        # Load NFL rosters for get_rates() method
        self.nfl_rosters = self.nfl_provider.get_rosters(self.season - 1, self.latest_season)

        # Process all player data in one call
        self.players = player_manager.process_players(
            self.players,
            self.nfl_schedule,
            self.week
        )
        
        self.load_parameters(earliest)
        self.num_sims = num_sims if type(num_sims) == int else 10000
        """ Number of simulations to run when assessing the league of interest """
        self.matchup_model = MatchupModel.from_history(self.stats, self.nfl_schedule)
        if fit_matchup:
            self.refit_matchup_weights()
        self.get_rates()
        self.war_sim()
        self.get_schedule()
        self.starters(self.week)

    def for_league(self, client: FantasyPlatformClient, name: str = None) -> "League":
        """
        Builds a League for another league on the same platform, reusing the
        league-independent work already done here.

        The NFL data, player pool, projections and matchup model are shared by
        reference; only the settings, teams, rosters, schedule and lineups are
        pulled from ``client``. That skips the data load and matchup fit that
        dominate ``League()``, which matters when many leagues with the same
        scoring and roster rules are analyzed back to back (e.g. the Scott
        Fish Bowl field). ``war_sim`` is not rerun, so the ``war`` columns carry
        this league's values rather than the new league's.

        Args:
            client: client for the other league.
            name: team name identifying "my team" in the other league, if any.

        Returns:
            A new League; this one is left unchanged.

        Raises:
            ValueError: if the other league's scoring or roster spots differ,
                since the shared projections would not apply to it.
        """
        other = copy.copy(self)
        other.client = client
        other.name = name
        other.lg_id = getattr(client, "lg_id", None)
        if hasattr(client, "my_team_name"):
            client.my_team_name = name
        other.my_team_key = client.get_my_team_key()
        other.load_settings()
        # Zero-weight categories are filled in lazily as stats load, so only
        # the categories that actually score are compared.
        scored = lambda scoring: {k: v for k, v in scoring.items() if v}
        if (
            scored(other.scoring) != scored(self.scoring)
            or not other.roster_spots.equals(self.roster_spots)
        ):
            raise ValueError(
                "Scoring or roster spots differ from the template league, so "
                "its projections can't be reused; construct a League directly."
            )
        other.load_fantasy_teams()
        other.schedule_manager = ScheduleManager(
            client, other.teams, other.settings, other.lg_id, other.latest_season
        )
        roster_week = min(other.week, other.settings["end_week"])
        selected = client.get_team_rosters(other.teams, roster_week)
        other.players = pd.merge(
            left=self.players.drop(columns=["fantasy_team", "selected_position"]),
            right=selected,
            how="left",
            on="player_id",
        )
        other.lineup_optimizer = LineupOptimizer(other.roster_spots, other.teams, client)
        other.move_analyzer = MoveAnalyzer(other)
        other.get_schedule()
        other.starters(other.week)
        return other

    def load_settings(self, bestball: str = ""):
        """
        Pulls league roster/schedule settings and scoring modifiers

        Args:
            bestball (str, optional): which best ball settings to use if desired, defaults to "" (redraft).
        """
        # Pulling league settings
        config = self.client.get_league_config()
        self.settings = config["settings"]
        self.roster_spots = config["roster_spots"]
        self.scoring = config["scoring"]

        # Check for predefined platform configurations
        config = None
        if str(bestball).lower() in ["dk", "draftkings"]:
            config = get_league_config('draftkings')
        elif str(bestball).lower() in ["underdog"]:
            config = get_league_config('underdog')

        if config:
            # Apply predefined configuration
            if 'settings' in config:
                for key, value in config['settings'].items():
                    self.settings[key] = value
            self.scoring = config['scoring']
            self.roster_spots = config['roster_spots']
        else:
            # Use default Yahoo scoring with missing categories filled in
            self.scoring = apply_default_scoring_categories(self.scoring)

    def load_fantasy_teams(self):
        """
        Pulls a list of all fantasy team names and ids for the league in question.
        """
        # Pulling list of teams in the fantasy league
        self.teams = self.client.get_fantasy_teams()

    def load_nfl_abbrevs(self):
        """
        Loads a translation table for all NFL team abbreviations across platforms.

        Sourced from the active NFL data provider so the `real_abbrev`
        column matches whatever team codes the rest of the pipeline will
        see in stats and schedules.
        """
        self.nfl_teams = self.nfl_provider.team_aliases()

    def load_nfl_schedule(self, path: str = "NFLSchedule.csv"):
        """
        Loads and processes the NFL schedule for use in future simulations.

        Pulls the last eight seasons through the current season from the
        configured NFL data provider; the on-disk cache is bypassed because
        nflreadpy reads parquet locally and is already fast.

        Args:
            path (str, optional): retained for backward compatibility, unused.
        """
        nfl_schedule = self.nfl_provider.get_schedule(self.season - 8, self.season)
        nfl_schedule["date"] = pd.to_datetime(nfl_schedule["date"], errors="coerce")
        self.nfl_schedule = nfl_schedule.sort_values(
            by=["season", "week"], ignore_index=True
        )

    def pull_stats(self, start: int, finish: int, path: str = "GameByGameFantasyFootballStats.csv"):
        """
        Pulls per-game player and team-defense statistics for the requested
        YYYYWW range from the configured NFL data provider.

        Args:
            start (int): year and number of the first week of interest (YYYYWW, e.g. 202102 = week 2 of 2021).
            finish (int): year and number of the last week of interest (YYYYWW, e.g. 202307 = week 7 of 2023).
            path (str, optional): retained for backward compatibility, unused.
        """
        self.stats = self._add_long_plays(
            self.nfl_provider.get_player_stats(start, finish), start, finish
        )

    def _add_long_plays(self, stats: pd.DataFrame, start: int, finish: int) -> pd.DataFrame:
        """
        Attach per-game long-play counts when the league scores them.

        Leagues that don't (every Yahoo league, the generic league, SFB-style
        weights of zero) get ``stats`` back untouched, with no extra download.
        """
        if not any(self.scoring.get(category) for category in LONG_PLAY_CATEGORIES):
            return stats
        counts = self.nfl_provider.get_long_play_counts(start, finish)
        counts = counts.drop_duplicates(subset=["player_id_sr", "season", "week"])
        long_play_cols = [c for c in counts.columns if c in LONG_PLAY_CATEGORIES.values()]
        stats = stats.merge(counts, how="left", on=["player_id_sr", "season", "week"])
        stats[long_play_cols] = stats[long_play_cols].fillna(0)
        return stats

    def add_points(self):
        """
        Calculates per-game fantasy points based on per-game statistics and provided scoring settings.
        """
        scorer = FantasyScorer(self.scoring)
        self.stats = scorer.calculate_points(self.stats)
    
    def load_stats(self, start: int, finish: int):
        """
        Loads individual player statistics for each game in the specified timeframe 
        and calculates fantasy points based on league settings. Initially looks for 
        pre-pulled statistics saved locally and pulls new stats when necessary.

        Args:
            start (int): year and number of the first week of interest (YYYYWW, e.g. 202102 = week 2 of 2021).  
            finish (int): year and number of the last week of interest (YYYYWW, e.g. 202307 = week 7 of 2023).
        """
        self.pull_stats(start, finish)
        self.add_points()
        self.stats = pd.merge(
            left=self.stats,
            right=self.nfl_schedule,
            how="left",
            on=["season", "week", "team"],
        )

    def load_parameters(self, earliest: int = None):
        """
        Initializes rate adjustment parameters for the projection engine.

        Args:
            earliest (int, optional): YYYYWW of the earliest game to consider.
                Defaults to two seasons before the current one.
        """
        positions = ["QB", "RB", "WR", "TE", "K", "DEF"]
        if earliest:
            self.earliest = {pos: earliest for pos in positions}
        else:
            self.earliest = {pos: (self.season - 2) * 100 + 1 for pos in positions}

    def refit_matchup_weights(self, training_seasons: list = None) -> None:
        """Refit MatchupModel coefficients via walk-forward least squares.

        Defaults to training on the season prior to the current one.
        Costs ~5-10s on typical history; the default-weight model the
        constructor builds is competitive enough that this is only worth
        running when you want the small extra accuracy that comes from
        empirically fitting alpha and beta against your own scoring rules.
        """
        from .projections.model_fitter import fit_from_history

        seasons = training_seasons or [self.season - 1]
        fitted = fit_from_history(self.stats, self.nfl_schedule, seasons)
        self.matchup_model = MatchupModel.from_history(
            self.stats, self.nfl_schedule, weights=fitted,
        )

    def get_rates(self, reload: bool = True):
        """
        Calculates the average and standard deviation of fantasy points for each player 
        based on the specified prior and normalizing with respect to the provided weighting factors.

        Args:
            reload (bool, optional): whether to reload the statistics dataframe, defaults to True.
        """
        as_of = self.season * 100 + self.week
        if not hasattr(self, "stats") or reload:
            self.load_stats(min(self.earliest.values()), as_of - 1)
        
        engine = ProjectionEngineV2()
        projections = engine.calculate_projections(
            self.stats,
            self.earliest,
            as_of,
            self.nfl_schedule,
        )

        # Metadata a platform may supply beyond the common set (Sleeper's
        # popularity rank), carried through the rebuilds below when present.
        extra_cols = [c for c in ("sleeper_rank",) if c in self.players.columns]

        # Separate average players and real players
        league_avg = projections[projections['player_id_sr'].str.startswith('avg_')].copy()
        league_avg['string'] = 2.0

        # Merge projections with existing player metadata
        by_player = pd.merge(
            projections[~projections['player_id_sr'].str.startswith('avg_')],
            self.players[[
                "player_id_sr", "player_id", "status", "fantasy_team", "current_team",
                "position", "string", "until", "bye_week", "pct_rostered", "selected_position"
            ] + extra_cols].drop_duplicates(subset=["player_id_sr", "position"], keep="last"),
            how="right",
            on=["player_id_sr", "position"],
        )

        # Handle rookies (players not in projections) - merge with position averages
        rookies = pd.merge(
            left=by_player.loc[
                by_player.num_games.isnull(),
                ["player_id_sr", "player_id", "status", "fantasy_team", "current_team",
                "position", "string", "until", "bye_week", "pct_rostered", "selected_position"]
                + extra_cols,
            ],
            right=league_avg[["position", "points_rate", "points_stdev",
                              "volume_rate", "efficiency_rate", "num_games"]],
            how="inner",
            on="position",
        )

        # Combine players with data and rookies
        by_player = by_player.loc[~by_player.num_games.isnull()]
        keep_cols = [
            "player_id_sr", "player_id", "status", "fantasy_team", "current_team",
            "position", "points_rate", "points_stdev", "num_games",
            "volume_rate", "efficiency_rate",
            "string", "until", "bye_week", "pct_rostered", "selected_position",
        ] + extra_cols
        by_player = pd.concat([
            by_player[keep_cols],
            rookies[keep_cols],
            league_avg,
        ], ignore_index=True, sort=False)
        
        # Add back player names from NFL rosters
        by_player = pd.merge(
            left=by_player,
            right=self.nfl_rosters[['player_id_sr','name']].drop_duplicates(subset=['player_id_sr'], keep='last'),
            how='left',
            on='player_id_sr'
        )
        
        # Add Yahoo names for players not found in NFL rosters
        by_player = pd.merge(
            left=by_player,
            right=self.players[['player_id','name']].rename(columns={'name':'yahoo_name'}).drop_duplicates(),
            how="left",
            on='player_id'
        )
        missing = by_player.name.isnull() & ~by_player.yahoo_name.isnull()
        by_player.loc[missing,'name'] = by_player.loc[missing,'yahoo_name']
        del by_player['yahoo_name']
        
        # Handle defense naming
        # Keep the platform's display name (e.g. Yahoo's "Chiefs") and fall
        # back to the team abbreviation only when there isn't one.
        defenses = (
            by_player.player_id_sr.isin(self.nfl_teams.real_abbrev.tolist())
            & by_player.name.isnull()
        )
        by_player.loc[defenses,'name'] = by_player.loc[defenses,'player_id_sr']
        
        # Handle average player naming
        avgs = by_player.player_id_sr.astype(str).str.startswith("avg_")
        by_player.loc[avgs,"name"] = "Average_" + by_player.loc[avgs,"position"]
        
        # Update current teams for players who changed teams mid-season
        teams_as_of = (
            self.stats.loc[self.stats.season * 100 + self.stats.week >= as_of]
            .sort_values(by=["season","week"],ascending=True)
            .drop_duplicates(subset="player_id_sr", keep="first")[
                ["player_id_sr", "team"]
            ]
            .rename(columns={"team": "actual_team"})
        )
        by_player = pd.merge(
            left=by_player,
            right=teams_as_of,
            how="left",
            on="player_id_sr",
        )
        not_yet = ~by_player.actual_team.isnull()
        by_player.loc[not_yet,'current_team'] = by_player.loc[not_yet,'actual_team']
        del by_player['actual_team']
        
        self.players = by_player

    def get_schedule(self):
        """
        Pulls the fantasy schedule for the season in question as well as 
        scores for all matchups up to the week in question.
        """
        self.schedule = self.schedule_manager.get_schedule(
            self.season,
            self.week,
            self.current_week,
            self.my_team_key
        )
        self.apply_many_mile_pairings()
        if self.settings.get("sfb"):
            # The platform schedules more weeks than count (Sleeper keeps
            # going so lineups can be set through the playoffs).
            self.schedule = self.schedule[
                self.schedule["week"] < self.settings["playoff_start_week"]
            ].reset_index(drop=True)

    def apply_many_mile_pairings(self):
        """Swap the platform's consolation games for the Many Mile pairings.

        Does nothing unless the ``many_mile`` setting is on. Called by
        ``get_schedule``, and again by anything that turns the setting on
        after the schedule was pulled.
        """
        if not self.settings.get("many_mile"):
            return
        my_name = next(
            (t["name"] for t in self.teams if t["team_key"] == self.my_team_key),
            None,
        )
        simulator = SeasonSimulator(
            {
                "playoff_start_week": self.settings["playoff_start_week"],
                "num_playoff_teams": self.settings["num_playoff_teams"],
                "median_win": self.settings.get("median_win", False),
                "uses_playoff_reseeding": self.settings.get("uses_playoff_reseeding", False),
            }
        )
        # Teams the platform byes in its own consolation bracket have no
        # schedule game, so ask the platform for what they scored.
        team_scores = {}
        if (self.schedule["week"] >= self.settings["playoff_start_week"]).any():
            keys = {t["name"]: t["team_key"] for t in self.teams}
            missing = simulator.many_mile_missing_scores(
                self.schedule, self.current_week - 1
            )
            for week, team in missing:
                try:
                    points = self.client.get_team_week_points(keys[team], week)
                except Exception as exc:
                    warnings.warn(f"Couldn't get {team}'s week {week} score: {exc}")
                    points = None
                if points is not None:
                    team_scores[(week, team)] = points
        self.schedule = simulator.many_mile_schedule(
            self.schedule, me=my_name, team_scores=team_scores
        )

    def playoff_bracket(self):
        """What the report needs to draw the playoff brackets, or None.

        None until a playoff week is on the schedule (the regular season is
        over, so the seeds are real) and for bracket sizes other than 4 or 6.
        Otherwise a dict with the first playoff week, the number of playoff
        teams, whether the bracket reseeds, whether the Many Mile is on, and
        every team in seed order.
        """
        start = self.settings["playoff_start_week"]
        num = self.settings["num_playoff_teams"]
        if num not in (4, 6) or not (self.schedule["week"] >= start).any():
            return None
        simulator = SeasonSimulator(
            {
                "playoff_start_week": start,
                "num_playoff_teams": num,
                "median_win": self.settings.get("median_win", False),
            }
        )
        return {
            "start_week": int(start),
            "num_playoff_teams": int(num),
            "reseed": bool(self.settings.get("uses_playoff_reseeding", False)),
            "many_mile": bool(self.settings.get("many_mile", False)),
            "seeds": simulator.actual_seeds(self.schedule),
        }

    def starters(self, week: int, teams: list = None):
        """
        Identifies which players should be started on each fantasy team
        based on fantasy point projections and available roster spots.

        Args:
            week: week for which to identify starters.
            teams: names of the fantasy teams to set lineups for, defaults to
                every team. Lineups are chosen team by team, so the others
                are simply left unset (``starter`` False) rather than changed.
        """
        self.players = self.lineup_optimizer.set_optimal_lineup(
            self.players,
            week,
            self.season,
            self.current_week,
            self.latest_season,
            self.nfl_schedule,
            self.matchup_model,
            teams=teams,
            started_teams=self._started_nfl_teams(week),
        )

    def _live_game_state(self, week: int) -> dict:
        """``{team: {state, remaining, game}}`` from the live game-state feed.

        Empty outside a live week or when the feed is disabled or down. Cached
        for 30 seconds, since one run asks for it from several places.
        """
        provider = self.game_state_provider
        if provider is None or not self._is_live_week(week):
            return {}
        cache = self.__dict__.setdefault("_game_state_cache", {})
        cached = cache.get(week)
        if cached is not None and time.monotonic() - cached[0] < 30:
            return cached[1]
        state = provider.get_game_state(week)
        cache[week] = (time.monotonic(), state)
        return state

    def _live_player_points(self, week: int) -> pd.Series:
        """Points scored so far this week, from the platform, cached for 30 seconds.

        Yahoo needs one request per team, and one run asks from several places.
        """
        cache = self.__dict__.setdefault("_live_points_cache", {})
        cached = cache.get(week)
        if cached is not None and time.monotonic() - cached[0] < 30:
            return cached[1]
        points = self.client.get_live_player_points(week)
        cache[week] = (time.monotonic(), points)
        return points

    def _started_nfl_teams(self, week: int) -> list:
        """NFL teams whose ``week`` game has kicked off (in progress or final)
        according to the live game clock, so their players' lineup spots are locked."""
        return [t for t, info in self._live_game_state(week).items() if info["state"] != "pre"]

    def _completed_nfl_teams(self, week: int) -> list:
        """NFL teams whose game for ``week`` of the current season has
        already finished, by the same date heuristic
        LineupOptimizer._handle_live_week_lineup uses.

        A game is treated as complete once its kickoff date is in the past
        (before ~8pm local, we back the cutoff up a day so the current
        day's not-yet-final games aren't counted). This is a heuristic --
        it flips a game to "done" roughly a day after kickoff regardless
        of the actual final whistle -- but it keeps the live-week lineup
        lock and the live-week scoring lock consistent with each other.
        """
        cutoff = datetime.datetime.now()
        if datetime.datetime.now().hour < 20:
            cutoff -= datetime.timedelta(days=1)
        return self.nfl_schedule.loc[
            (self.nfl_schedule.season == self.season)
            & (self.nfl_schedule.week == week)
            & (self.nfl_schedule.date < cutoff),
            "team",
        ].tolist()

    def _is_live_week(self, week: int) -> bool:
        """Whether ``week`` is the current week of the latest season, past August."""
        return (
            week == self.current_week
            and self.season == self.latest_season
            and datetime.datetime.now().month > 8
        )

    def live_week_pending_box_scores(self) -> list:
        """NFL teams counted as finished this week whose box score isn't published yet.

        ``_completed_nfl_teams`` calls a game finished from its kickoff date, but
        nflverse publishes box scores hours after the final whistle (Monday night
        games usually show up early Tuesday). Until then those teams' starters keep
        their projections, with full variance, in ``_live_week_actuals``, unless
        the live feeds cover them: teams whose game has kicked off are left out
        when the platform is reporting points, since ``_apply_in_progress_games``
        already scores those players.

        Returns:
            Sorted team abbreviations, empty outside a live week or when every
            finished game has its box score or live points.
        """
        week = self.current_week
        if not self._is_live_week(week):
            return []
        completed = set(self._completed_nfl_teams(week))
        if not completed:
            return []
        box = self.nfl_provider.get_player_stats(
            self.season * 100 + week, self.season * 100 + week
        )
        published = set(box.team) if not box.empty else set()
        pending = completed - published
        if pending and self._started_nfl_teams(week):
            try:
                covered = not self._live_player_points(week).empty
            except Exception:  # best-effort, same as the blend itself
                covered = False
            if covered:
                pending -= set(self._started_nfl_teams(week))
        return sorted(pending)

    def live_week_box_score_notice(self) -> str:
        """A one-sentence caveat for reports and pages when box scores are pending, else ``""``."""
        pending = self.live_week_pending_box_scores()
        if not pending:
            return ""
        return (
            f"Box scores for the Week {self.current_week} games of {', '.join(pending)}, which may be "
            "underway or finished, aren't in the NFL data yet, so those players are still counted "
            "at their projections. Numbers sharpen once the box scores are published."
        )

    def _live_week_actuals(self, week: int) -> pd.Series:
        """Actual fantasy points, indexed by ``player_id_sr``, for players
        whose NFL game in ``week`` of the current season is already over.

        Empty unless ``week == self.current_week``, the season is the
        latest one, and it's past August -- i.e. a genuine live week.
        Empty too when no game for the week has finished yet, or the box
        scores for the week aren't published.

        In-progress games are deliberately excluded: a game is either done
        (real points) or not (caller keeps the projection). See issue #18.
        """
        empty = pd.Series(dtype=float, name="points")
        if not self._is_live_week(week):
            return empty

        completed_teams = self._completed_nfl_teams(week)
        if not completed_teams:
            return empty

        # Pull just this week's box scores and run them through the same
        # scorer load_stats uses, so the numbers match league settings.
        actual = self._add_long_plays(
            self.nfl_provider.get_player_stats(
                self.season * 100 + week, self.season * 100 + week
            ),
            self.season * 100 + week, self.season * 100 + week,
        )
        if actual.empty:
            return empty
        actual = actual[actual.team.isin(completed_teams)]
        if actual.empty:
            return empty
        actual = FantasyScorer(self.scoring).calculate_points(actual)
        return (
            actual[["player_id_sr", "points"]]
            .dropna(subset=["player_id_sr"])
            .drop_duplicates(subset=["player_id_sr"], keep="last")
            .set_index("player_id_sr")["points"]
        )

    def _apply_live_week_actuals(self, players: pd.DataFrame, week: int) -> pd.DataFrame:
        """Return ``players`` with live scoring applied for ``week``.

        Starters whose NFL game has kicked off are blended with the points they
        have scored so far, taken from the platform (``_apply_in_progress_games``),
        so finished games match the league's own scoring too. Any other starter
        whose game is finished gets their actual points from nflverse's box
        scores, scored by us (``_apply_finished_game_actuals``).
        Always returns a fresh copy; ``self.players`` is never mutated.
        """
        players, settled = self._apply_in_progress_games(players, week)
        return self._apply_finished_game_actuals(players, week, skip=settled)

    def _apply_in_progress_games(self, players: pd.DataFrame, week: int):
        """Blend starters in games that have kicked off with live points.

        Finished games count too, with nothing remaining: until the schedule's
        kickoff-date heuristic and nflverse's box scores catch up (hours later),
        the platform's points are already final.

        For a starter whose game has ``r`` of regulation left, ``points_avg``
        becomes ``points_so_far + points_avg * r`` and ``points_stdev`` shrinks
        by ``sqrt(r)``: the projection is pro-rated over the time remaining and
        the uncertainty of the unplayed part scales with it. This assumes scoring
        is spread evenly over the game, so it ignores game script and cannot tell
        that a player has left the game injured.

        Needs two live feeds: the game clock (``self.game_state_provider``) and
        the platform's points so far (``client.get_live_player_points``). If
        either is missing or fails, the players are returned unchanged with
        their full projections. A player in a finished game who is missing from
        the platform's feed is left alone, for the box-score path to handle.

        Returns:
            ``(players, settled)``: a fresh copy, and the index of the rows
            this method set, which the finished-game step must not overwrite.
        """
        players = players.copy()
        nothing = players.index[:0]
        provider = self.game_state_provider
        client = getattr(self, "client", None)
        if provider is None or client is None or not self._is_live_week(week):
            return players, nothing

        remaining = {
            team: info["remaining"]
            for team, info in self._live_game_state(week).items()
            if info["state"] != "pre"
        }
        if not remaining:
            return players, nothing

        try:
            points_so_far = self._live_player_points(week)
        except Exception as exc:  # live feeds are best-effort
            warnings.warn(
                f"Could not fetch live player points ({exc}); in-progress "
                "games will keep their full projections.",
                stacklevel=2,
            )
            return players, nothing
        if points_so_far.empty:
            return players, nothing

        remaining_by_player = players.current_team.map(remaining)
        in_feed = players.player_id.astype(str).isin(points_so_far.index)
        # Mid-game, a rostered player missing from the feed hasn't scored yet.
        # After the final whistle he's more likely missing from the feed itself.
        in_play = players.starter & remaining_by_player.notna() & (
            (remaining_by_player > 0) | in_feed
        )
        if not in_play.any():
            return players, nothing

        rem = remaining_by_player[in_play].astype(float)
        so_far = (
            players.loc[in_play, "player_id"].astype(str).map(points_so_far).fillna(0.0).astype(float)
        )
        players.loc[in_play, "points_avg"] = so_far + players.loc[in_play, "points_avg"] * rem
        players.loc[in_play, "points_stdev"] = players.loc[in_play, "points_stdev"] * np.sqrt(rem)
        return players, players.index[in_play]

    def _apply_finished_game_actuals(
        self, players: pd.DataFrame, week: int, skip: pd.Index = None
    ) -> pd.DataFrame:
        """Return ``players`` with real points substituted for starters
        whose NFL game in ``week`` is already finished.

        For every locked starter, ``points_avg`` becomes their actual
        fantasy points and ``points_stdev`` becomes 0, so the simulator's
        current-week matchup is deterministic for the part of the slate
        already played and only pending games contribute uncertainty.
        Everyone else is returned unchanged.

        Rows in ``skip`` are left as they are, because the platform's own
        points were already applied to them.

        Always returns a fresh copy -- ``self.players`` is never mutated.
        This matters because ``starters()`` recomputes ``points_avg`` but
        not ``points_stdev`` on each call, so an in-place zero would leak
        into later weeks of the season_sims loop; and because callers add
        their own scratch columns (e.g. ``points_var``) to the result.
        """
        players = players.copy()
        real_points = self._live_week_actuals(week)
        if real_points.empty:
            return players

        locked = players.starter & players.player_id_sr.isin(real_points.index)
        if skip is not None:
            locked &= ~players.index.isin(skip)
        # Nobody to lock happens whenever only some teams are projected (the
        # move analysis projects one team) and none of theirs has played.
        # Mapping an empty selection of string ids returns an empty string
        # array on pandas 3.1, which can't be written into the float column.
        if not locked.any():
            return players
        players.loc[locked, "points_avg"] = (
            players.loc[locked, "player_id_sr"].map(real_points).astype(float)
        )
        players.loc[locked, "points_stdev"] = 0.0
        return players

    def bestball_sims(self, payouts: list = [20,20,20]):
        """
        Simulates the remainder of the fantasy season based on current rosters 
        and best ball settings using Monte Carlo simulations.

        Args:
            payouts (list, optional): list of prize amounts for first, second, and third, defaults to [800, 300, 100].

        Returns:
            standings (pd.DataFrame): simulated results for the final season standings and playoff projections.
        """
        self.client.refresh_oauth()
        projections = pd.DataFrame(columns=["fantasy_team", "week", "points_avg", "points_stdev"])
        for week in range(self.week,self.settings['playoff_start_week']):
            self.starters(week)
            week_players = self._apply_live_week_actuals(self.players, week)
            projections = pd.concat([projections,week_players.loc[~week_players.fantasy_team.isnull(),\
            ['player_id_sr','name','position','fantasy_team','points_avg','points_stdev']].reset_index(drop=True)],ignore_index=True,sort=False)
            projections.loc[projections.week.isnull(), "week"] = week
        season_sims = pd.concat([projections] * self.num_sims, ignore_index=True)
        season_sims["num_sim"] = season_sims.index // projections.shape[0]
        season_sims["points_sim"] = (
            np.random.normal(loc=0, scale=1, size=season_sims.shape[0])
            * season_sims["points_stdev"]
            + season_sims["points_avg"]
        ).astype(float)
        season_sims = season_sims.sort_values(by='points_sim',ascending=False,ignore_index=True)
        season_sims['injured'] = np.random.rand(season_sims.shape[0]) < 0.1
        season_sims['starter'] = False
        num_pos = self.roster_spots.loc[~self.roster_spots.position.isin(["W/T", "W/R/T", "Q/W/R/T", "BN", "IR"])].set_index('position').to_dict()['count']
        for pos in num_pos:
            inds = season_sims.loc[(season_sims.position == pos) & ~season_sims.injured]\
            .groupby(['num_sim','week','fantasy_team']).head(num_pos[pos]).index
            season_sims.loc[inds,'starter'] = True
        flex_pos = {"W/T":['WR','TE'],"W/R/T":['WR','RB','TE'],"Q/W/R/T":['WR','RB','TE','QB']}
        for pos in flex_pos:
            num_flex = self.roster_spots.loc[self.roster_spots.position == pos,'count'].sum()
            inds = season_sims.loc[season_sims.position.isin(flex_pos[pos]) & ~season_sims.injured & ~season_sims.starter]\
            .groupby(['num_sim','week','fantasy_team']).head(num_flex).index
            season_sims.loc[inds,'starter'] = True
        standings_sims = season_sims.loc[season_sims.starter].groupby(['num_sim','fantasy_team']).points_sim.sum().reset_index()
        standings_sims = standings_sims.sort_values(by=['num_sim','points_sim'],ascending=[True,False],ignore_index=True)
        standings_sims['place'] = standings_sims.index%len(self.teams) + 1
        standings_sims["playoffs"] = (standings_sims['place'] <= self.settings["num_playoff_teams"]).astype(float)
        standings_sims["winner"] = (standings_sims['place'] == 1).astype(float)
        standings_sims["runner_up"] = (standings_sims['place'] == 2).astype(float)
        standings_sims["third"] = (standings_sims['place'] == 3).astype(float)
        payouts += [0]*(len(self.teams) - len(payouts))
        standings_sims['earnings'] = payouts*self.num_sims
        standings = standings_sims.groupby('fantasy_team').mean().reset_index()
        standings = pd.merge(left=standings,right=standings_sims.groupby('fantasy_team').points_sim.std()\
        .reset_index().rename(columns={'points_sim':'points_stdev'}),how='inner',on='fantasy_team')
        standings = standings.rename(columns={'fantasy_team':'team','points_sim':'points_avg','place':'avg_place'})
        del standings['num_sim']
        standings[["wins_avg","wins_stdev","playoff_bye"]] = 0.0

        weekly_totals = season_sims.loc[season_sims.starter]\
        .groupby(['num_sim','week','fantasy_team']).points_sim.sum().reset_index()
        per_game_stats = weekly_totals.groupby('fantasy_team').points_sim.agg(['mean','std']).reset_index()
        per_game_stats = per_game_stats.rename(columns={
            'fantasy_team':'team','mean':'per_game_avg','std':'per_game_stdev',
        })
        per_game_stats['per_game_fano'] = per_game_stats['per_game_stdev'] / per_game_stats['per_game_avg']
        standings = pd.merge(left=standings, right=per_game_stats, how='inner', on='team')
        standings = standings.sort_values(
            by=['earnings', 'wins_avg', 'points_avg'],
            ascending=[False, False, False],
            ignore_index=True,
        )
        return standings

    def season_sims(
        self, 
        postseason: bool = True, 
        payouts: list = [800, 300, 100], 
        fixed_winner: list = None,
    ):
        """
        Simulates the remainder of the fantasy season based on current rosters 
        and redraft settings using Monte Carlo simulations.

        Args:
            postseason (bool, optional): whether to simulate the postseason in addition to the regular season, defaults to True.  
            payouts (list, optional): list of prize amounts for first, second, and third, defaults to [800, 300, 100].  
            fixed_winner (list, optional): list containing the week and team name of a fixed winner, defaults to None.

        Returns:
            schedule (pd.DataFrame): simulated results for each matchup throughout the season in question  
            standings (pd.DataFrame): simulated results for the final season standings and playoff projections
        """
        self.client.refresh_oauth()
        projections = self._season_projections()
        return self._simulate_season(
            projections, postseason, payouts, fixed_winner
        )

    def season_sim_session(self, postseason: bool = True, payouts: list = [800, 300, 100]):
        """
        Starts a session for simulating the season under many roster scenarios.

        The current rosters are the baseline. Change ``players.fantasy_team``,
        then ask the session for ``standings(changed_teams)``: only those
        teams are re-projected and every run shares the same random draws,
        which is much faster and less noisy than repeated ``season_sims``.

        Args:
            postseason (bool, optional): whether to simulate the postseason, defaults to True.
            payouts (list, optional): list of prize amounts for first, second, and third, defaults to [800, 300, 100].

        Returns:
            SeasonSimSession
        """
        return SeasonSimSession(self, postseason, payouts)

    def _season_projections(self, teams: list = None) -> pd.DataFrame:
        """Weekly mean and variance of each team's starting lineup.

        Args:
            teams: names of the fantasy teams to project, defaults to all of
                them. A team's lineup depends only on its own roster, so
                projecting a subset gives the same rows for those teams as
                projecting everyone.

        Returns:
            DataFrame with ``fantasy_team``, ``week``, ``points_avg``,
            ``points_var`` and ``points_stdev``, ordered by week then team.
        """
        # Calculate team projections for each week. points_var is derived
        # per-week on a copy (via _apply_live_week_actuals) rather than on
        # self.players, since a live-week lock zeroes points_stdev for some
        # starters and that must not leak into later weeks of this loop.
        projections_list = []
        for week in range(17):
            self.starters(week + 1, teams=teams)
            week_players = self._apply_live_week_actuals(self.players, week + 1)
            week_players["points_var"] = week_players.points_stdev**2
            week_projections = (
                week_players.loc[week_players.starter]
                .groupby("fantasy_team")[["points_avg", "points_var"]]
                .sum()
                .reset_index()
            )
            if teams is not None:
                week_projections = week_projections[
                    week_projections.fantasy_team.isin(teams)
                ]
            if not week_projections.empty:
                week_projections["week"] = week + 1
                projections_list.append(week_projections)
        if projections_list:
            projections = pd.concat(projections_list, ignore_index=True)
        else:
            projections = pd.DataFrame(columns=["fantasy_team", "week", "points_avg", "points_var"])
        projections["points_stdev"] = projections["points_var"] ** 0.5
        return projections

    def _simulate_season(
        self,
        projections: pd.DataFrame,
        postseason: bool,
        payouts: list,
        fixed_winner: list = None,
        normals=None,
    ):
        """Runs the season simulation for already-computed team projections.

        See ``season_sims`` for the arguments and return values; ``normals``
        is an optional source of standard-normal draws (see
        ``SeasonSimulator.simulate_season``).
        """
        # Prepare league settings for simulator
        league_settings = {
            'playoff_start_week': self.settings['playoff_start_week'],
            'num_playoff_teams': self.settings['num_playoff_teams'],
            'uses_playoff_reseeding': self.settings.get('uses_playoff_reseeding', False),
            'num_teams': len(self.teams),
            'median_win': self.settings.get('median_win', False),
            'playoff_win_threshold': self.settings.get('playoff_win_threshold'),
            'many_mile': self.settings.get('many_mile', False),
        }
        
        # Use the new SeasonSimulator for regular season AND playoffs
        simulator = SeasonSimulator(league_settings)
        
        schedule, standings = simulator.simulate_season(
            player_projections=projections,
            schedule_df=self.schedule,
            num_sims=self.num_sims,
            include_playoffs=postseason,  # Re-enable playoff simulation
            payouts=payouts,
            fixed_winner=fixed_winner,
            normals=normals,
        )
        
        # Add back the 'me' column from original schedule
        if 'me' in self.schedule.columns:
            schedule = pd.merge(
                schedule, 
                self.schedule[['week', 'team_1', 'team_2', 'me']], 
                on=['week', 'team_1', 'team_2'], 
                how='left'
            )
            schedule['me'] = schedule['me'].fillna(False)
        
        # Add per-game statistics (your existing logic)
        scores = pd.concat([
            schedule[["team_1", "sim_1"]].rename(columns={"team_1": "team", "sim_1": "sim"}),
            schedule[["team_2", "sim_2"]].rename(columns={"team_2": "team", "sim_2": "sim"})
        ], ignore_index=True).groupby("team")
        
        per_game_stats = pd.DataFrame({
            'team': scores.groups.keys(),
            'per_game_avg': [scores.get_group(team)['sim'].mean() for team in scores.groups.keys()],
            'per_game_stdev': [scores.get_group(team)['sim'].std() for team in scores.groups.keys()]
        })
        per_game_stats["per_game_fano"] = per_game_stats["per_game_stdev"] / per_game_stats["per_game_avg"]
        
        # Merge per-game stats into standings
        standings = pd.merge(standings, per_game_stats, on='team', how='left')
        
        # Round values to match your existing format
        standings["wins_avg"] = round(standings["wins_avg"], 3)
        standings["wins_stdev"] = round(standings["wins_stdev"], 3)
        standings["points_avg"] = round(standings["points_avg"], 1)
        standings["points_stdev"] = round(standings["points_stdev"], 1)
        standings["per_game_avg"] = round(standings["per_game_avg"], 1)
        standings["per_game_stdev"] = round(standings["per_game_stdev"], 1)
        standings["per_game_fano"] = round(standings["per_game_fano"], 3)
        
        # Round schedule values
        schedule["points_avg_1"] = round(schedule["points_avg_1"], 1)
        schedule["points_stdev_1"] = round(schedule["points_stdev_1"], 1)
        schedule["points_avg_2"] = round(schedule["points_avg_2"], 1)
        schedule["points_stdev_2"] = round(schedule["points_stdev_2"], 1)
        
        return schedule, standings

    def war_sim(self):
        """
        Simulates the wins-above-replacement (WAR) for each of the players eligible to roster.
        """
        as_of = self.season * 100 + self.week
        self.load_stats(as_of - 100, as_of - 1)
        
        calculator = WARCalculator(self.num_sims)
        self.players = calculator.calculate_war(self.players, self.stats)

    def possible_pickups(self, **kwargs):
        """Analyze potential pickup moves."""
        return self.move_analyzer.possible_pickups(**kwargs)

    def possible_adds(self, **kwargs):
        """Analyze potential add moves."""
        return self.move_analyzer.possible_adds(**kwargs)

    def possible_drops(self, **kwargs):
        """Analyze potential drop moves."""
        return self.move_analyzer.possible_drops(**kwargs)

    def possible_trades(self, **kwargs):
        """Analyze potential trade moves."""
        return self.move_analyzer.possible_trades(**kwargs)

    def perGameDelta(self, team_name: str = None, postseason: bool = True, payouts: list = [800, 300, 100]):
        """
        Simulates the remainder of the season and compares it to a simulation 
        of the season given one team winning or losing each matchup.

        Args:
            team_name (str, optional): name of team to analyze matchup values for, defaults to None (and therefore team of interest).  
            postseason (bool, optional): whether to analyze postseason gains or just regular season, defaults to True.  
            payouts (list, optional): list of payout amounts for top three finishers, defaults to [800, 300, 100].

        Returns:
            pd.DataFrame: dataframe containing the impact and value of every matchup during the week of interest.
        """
        as_of = self.season * 100 + self.week
        self.client.refresh_oauth()
        if not team_name:
            team_name = [
                team["name"]
                for team in self.teams
                if team["team_key"] == self.my_team_key
            ][0]
        deltas = self.season_sims(postseason, payouts)[1][["team", "earnings"]]
        for team in self.players.fantasy_team.unique():
            new_standings = self.season_sims(
                postseason, payouts, fixed_winner=[as_of % 100, team]
            )[1][["team", "earnings"]].rename(columns={"earnings": "earnings_new"})
            deltas = pd.merge(left=deltas, right=new_standings, how="inner", on="team")
            deltas[team] = deltas["earnings_new"] - deltas["earnings"]
            del deltas["earnings_new"]
            print(deltas[["team", team]].to_string(index=False))
        del deltas["earnings"]
        return (
            deltas.set_index("team").T.reset_index().rename(columns={"index": "winner"})
        )


def main():
    options = initialize_inputs()
    league = League(
        name=options.team,
        season=options.season,
        week=options.week,
        injurytries=options.injurytries,
        num_sims=options.sims,
        earliest=options.earliest,
        nfl_provider=NflreadpyProvider(
            refresh=options.refresh_cache,
            live_cache_duration=LIVE_WEEK_CACHE_SECONDS,
        ),
        many_mile=True if options.many_mile else None,
    )
    # Create exporters for the requested report format(s)
    stem = options.output + "FantasyFootballProjections_{}Week{}{}".format(
        datetime.datetime.now().strftime("%A"), league.week, "_BestBall" if options.bestball else ""
    )
    excel_exporter = (
        FantasyExcelExporter(stem + ".xlsx") if options.format in ("excel", "both") else None
    )
    html_exporter = (
        FantasyHtmlExporter(
            stem + ".html",
            week=league.week,
            me=options.team,
            sims=league.num_sims,
            day=datetime.datetime.now().strftime("%A"),
            bestball=bool(options.bestball),
            median_win=bool(league.settings.get("median_win")),
            sfb=bool(league.settings.get("sfb")),
            drop_safe_threshold=options.drop_safe_threshold,
            drop_depth_threshold=options.drop_depth_threshold,
        )
        if options.format in ("html", "both")
        else None
    )
    exporters = [e for e in (excel_exporter, html_exporter) if e is not None]

    rosters = (
        league.players.loc[~league.players.fantasy_team.isnull()]
        .sort_values(by=["fantasy_team", "WAR"], ascending=[True, False])
        .copy()
    )
    for exporter in exporters:
        exporter.export_rosters(rosters)

    available = league.players.loc[
        league.players.fantasy_team.isnull()
        & (league.players.until.isnull() | (league.players.until < 17))
    ].sort_values(by="WAR", ascending=False)
    del available["fantasy_team"]
    for exporter in exporters:
        exporter.export_available(available)

    if options.bestball:
        standings_sim = league.bestball_sims(payouts=options.payouts)
    else:
        schedule_sim, standings_sim = league.season_sims(True, payouts=options.payouts)
        print(
            schedule_sim.loc[
                schedule_sim.week == league.week,
                [
                    "week",
                    "team_1",
                    "team_2",
                    "win_1",
                    "win_2",
                    "points_avg_1",
                    "points_avg_2",
                ],
            ].to_string(index=False)
        )
        for exporter in exporters:
            exporter.export_schedule(schedule_sim)
            exporter.export_bracket(league.playoff_bracket())
    print(
        standings_sim[
            [
                "team",
                "wins_avg",
                "points_avg",
                "playoffs",
                "playoff_bye",
                "winner",
                "earnings",
            ]
        ].to_string(index=False)
    )
    for exporter in exporters:
        exporter.export_standings(standings_sim)

    if options.pickups:
        pickups = league.possible_pickups(
            focus_on=[val.strip() for val in options.pickups.split(",")]
            if options.pickups.lower() != "all"
            else [],
            exclude=["Tom Brady"],
            limit_per=5,
            payouts=options.payouts,
            bestball=options.bestball,
        )
        for exporter in exporters:
            exporter.export_analysis(pickups, "Pickups", freeze_cols=2)

    if options.adds:
        adds = league.possible_adds(
            exclude=["Tom Brady"],
            limit_per=5,
            payouts=options.payouts,
            bestball=options.bestball,
        )
        for exporter in exporters:
            exporter.export_analysis(adds, "Adds")

    if options.drops:
        drops = league.possible_drops(
            payouts=options.payouts,
            bestball=options.bestball,
        )
        for exporter in exporters:
            exporter.export_analysis(drops, "Drops")

    if options.trades or options.given:
        if not options.trades:
            options.trades = "all"
        trades = league.possible_trades(
            focus_on=[val.strip() for val in options.trades.split(",")]
            if options.trades.lower() != "all"
            else [],
            exclude=["Tom Brady"],
            given=[val.strip() for val in options.given.split(",")] if options.given else [],
            limit_per=10,
            payouts=options.payouts,
            bestball=options.bestball,
        )
        for exporter in exporters:
            exporter.export_analysis(trades, "Trades", freeze_cols=3)

    if options.deltas:
        deltas = league.perGameDelta(payouts=options.payouts)
        for exporter in exporters:
            exporter.export_deltas(deltas)

    for exporter in exporters:
        exporter.close()
    os.system(
        'touch -t {} "{}"'.format(
            datetime.datetime.now().strftime("%Y%m%d%H%M"),
            "/".join(options.output.split("/")[:-2]),
        )
    )


if __name__ == "__main__":
    main()
