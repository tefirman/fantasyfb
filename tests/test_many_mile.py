"""Tests for the Many Mile consolation bracket.

The six non-playoff teams of a 12-team, 6-playoff-team league play a bracket
where the loser of every game advances; the loser of the final takes the
punishment. With zero variance the bracket is deterministic, so these pin
exactly who advances, plus the settings plumbing.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from fantasyfb.sim.season_simulator import SeasonSimulator

TEAMS = np.array([f"T{i}" for i in range(12)])
START = 15
SETTINGS = {
    "playoff_start_week": START,
    "num_playoff_teams": 6,
    "num_teams": 12,
    "many_mile": True,
}


def _projections(scores: dict, default: float = 100.0, stdev: float = 0.0) -> pd.DataFrame:
    """Team-week projections; ``scores[(team_index, week)]`` overrides ``default``."""
    rows = [
        dict(fantasy_team=TEAMS[t], week=w,
             points_avg=scores.get((t, w), default), points_stdev=stdev)
        for t in range(12) for w in (START, START + 1, START + 2)
    ]
    return pd.DataFrame(rows)


def _zeros(shape):
    return np.zeros(shape)


def _bracket(sim: SeasonSimulator, scores: dict, order=None) -> pd.Series:
    order = np.arange(12)[None, :] if order is None else order
    return sim._simulate_many_mile(order, TEAMS, _projections(scores), _zeros)


class TestBracket:
    def test_loser_advances_every_round(self):
        scores = {
            # Round 1: T6 (100) vs T9 (90) -> T9 advances; T7 (80) vs T8 (95) -> T7 advances.
            (6, START): 100, (9, START): 90, (7, START): 80, (8, START): 95,
            # Round 2: bye T10 (70) vs T9 (90) -> T10; bye T11 (60) vs T7 (80) -> T11.
            (10, START + 1): 70, (9, START + 1): 90, (11, START + 1): 60, (7, START + 1): 80,
            # Final: T10 (50) vs T11 (75) -> T10 is the ultimate loser.
            (10, START + 2): 50, (11, START + 2): 75,
        }
        result = _bracket(SeasonSimulator(SETTINGS), scores)
        assert result["T10"] == 1.0
        assert result.drop("T10").sum() == 0.0

    def test_bye_teams_skip_round_one(self):
        # T10 and T11 score hugely in week 15, which would lose them a round-1
        # game (the high score doesn't advance), but they have byes.
        scores = {(10, START): 1000, (11, START): 1000,
                  # Both bye teams lose round 2, so both reach the final.
                  (10, START + 1): 0, (11, START + 1): 0,
                  (11, START + 2): 0, (10, START + 2): 1000}
        result = _bracket(SeasonSimulator(SETTINGS), scores)
        assert result["T11"] == 1.0

    def test_seeds_follow_the_order_array(self):
        # Reverse the seeding: T0 is now the worst seed and gets a bye.
        order = np.arange(12)[::-1][None, :].copy()
        scores = {(0, START + 2): -5, (1, START + 2): 500, (0, START + 1): -5,
                  (1, START + 1): 500}
        result = _bracket(SeasonSimulator(SETTINGS), scores, order=order)
        # Seeds 7-12 are T5..T0; only they can be the ultimate loser.
        assert set(result[result > 0].index) <= {"T0", "T1", "T2", "T3", "T4", "T5"}

    def test_probabilities_sum_to_one_and_exclude_playoff_teams(self):
        scores = {}
        sim = SeasonSimulator(SETTINGS)
        projections = _projections(scores, default=100.0, stdev=15.0)
        order = np.tile(np.arange(12), (4000, 1))
        result = sim._simulate_many_mile(order, TEAMS, projections, np.random.default_rng(0).standard_normal)
        assert result.sum() == pytest.approx(1.0)
        assert (result.iloc[:6] == 0).all()
        # With equal teams, every consolation team has a real chance.
        assert (result.iloc[6:] > 0).all()


class TestSettings:
    def test_requires_twelve_teams_and_six_playoff_teams(self):
        with pytest.raises(ValueError, match="many_mile"):
            SeasonSimulator({**SETTINGS, "num_playoff_teams": 4})
        with pytest.raises(ValueError, match="many_mile"):
            SeasonSimulator({**SETTINGS, "num_teams": 10})

    def test_off_by_default(self):
        settings = {k: v for k, v in SETTINGS.items() if k != "many_mile"}
        SeasonSimulator({**settings, "num_playoff_teams": 4, "num_teams": 8})


def _season(many_mile: bool):
    """A tiny full season: 12 teams, 2 regular-season weeks, then the playoffs."""
    settings = {**SETTINGS, "playoff_start_week": 3, "many_mile": many_mile}
    projections = pd.DataFrame([
        dict(fantasy_team=TEAMS[t], week=w, points_avg=200.0 - 10 * t, points_stdev=1.0)
        for t in range(12) for w in range(1, 6)
    ])
    schedule = pd.DataFrame([
        dict(week=w, team_1=TEAMS[i], team_2=TEAMS[11 - i], score_1=0.0, score_2=0.0)
        for w in (1, 2) for i in range(6)
    ])
    return SeasonSimulator(settings).simulate_season(
        projections, schedule, num_sims=200, payouts=[800, 300, 100]
    )[1]


class TestStandingsColumn:
    def test_many_mile_column_is_added_when_on(self):
        standings = _season(True).set_index("team")
        assert standings["many_mile"].sum() == pytest.approx(1.0)
        # T0 to T5 are the best teams and make the playoffs, so can't lose Many Mile.
        assert (standings.loc[TEAMS[:6], "many_mile"] == 0).all()
        # T11 is far and away the worst team, but it only matters that the
        # loser is one of the consolation teams.
        assert (standings.loc[TEAMS[6:], "many_mile"] > 0).any()

    def test_no_column_when_off(self):
        assert "many_mile" not in _season(False).columns


class TestHtmlExport:
    def test_many_mile_reaches_the_report_data(self, tmp_path):
        from fantasyfb.io.html_exporter import FantasyHtmlExporter

        standings = pd.DataFrame([
            dict(team="A", wins_avg=7.0, playoffs=0.4, many_mile=0.25),
            dict(team="B", wins_avg=5.0, playoffs=0.1, many_mile=0.75),
        ])
        exporter = FantasyHtmlExporter(str(tmp_path / "r.html"), week=3, me="A")
        exporter.export_standings(standings)
        assert [r["many_mile"] for r in exporter.data["standings"]] == [0.25, 0.75]

    def test_report_data_has_no_many_mile_when_off(self, tmp_path):
        from fantasyfb.io.html_exporter import FantasyHtmlExporter

        exporter = FantasyHtmlExporter(str(tmp_path / "r.html"), week=3, me="A")
        exporter.export_standings(pd.DataFrame([dict(team="A", wins_avg=7.0)]))
        assert "many_mile" not in exporter.data["standings"][0]
