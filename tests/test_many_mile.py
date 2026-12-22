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


class TestSchedulePairings:
    """The platform's consolation games are swapped for the Many Mile ones."""

    @staticmethod
    def _schedule(weeks=(START,)):
        # One regular-season week: even teams beat the odd team next to them,
        # so seeds 1-6 are T0,T2,...,T10 and the Many Mile teams are
        # T1,T3,T5,T7,T9,T11 in that order.
        rows = [
            dict(week=1, team_1=TEAMS[i], team_2=TEAMS[i + 1],
                 score_1=200.0 - i, score_2=200.0 - i - 1)
            for i in range(0, 12, 2)
        ]
        # The platform's own pairings: playoff teams as a bracket would,
        # consolation teams matched adjacently (not the Many Mile way).
        platform = [("T0", "T3"), ("T2", "T1"), ("T4", "T5"), ("T6", "T7"), ("T8", "T9"), ("T10", "T11")]
        for w in weeks:
            for a, b in platform:
                ia, ib = int(a[1:]), int(b[1:])
                rows.append(dict(
                    week=w, team_1=a, team_2=b,
                    score_1=100.0 - ia if w < max(weeks) else 0.0,
                    score_2=100.0 - ib if w < max(weeks) else 0.0,
                ))
        df = pd.DataFrame(rows)
        df["me"] = (df.team_1 == "T5") | (df.team_2 == "T5")
        return df

    def test_first_round_pairs_seeds_7v10_and_8v9(self):
        out = SeasonSimulator(SETTINGS).many_mile_schedule(self._schedule(), me="T5")
        wk = out[out.week == START]
        games = {tuple(r) for r in wk[["team_1", "team_2"]].to_numpy()}
        # Many Mile: seed 7 (T1) v 10 (T7), seed 8 (T3) v 9 (T5); 11 and 12 have byes.
        assert ("T1", "T7") in games and ("T3", "T5") in games
        assert not any("T9" in g or "T11" in g for g in games)
        assert ("T6", "T7") not in games
        mine = out[out.me & (out.week == START)]
        assert len(mine) == 1 and mine.iloc[0].team_1 == "T3" and mine.iloc[0].team_2 == "T5"

    def test_second_round_uses_round_one_losers(self):
        out = SeasonSimulator(SETTINGS).many_mile_schedule(self._schedule((START, START + 1)))
        wk = out[out.week == START + 1]
        games = {tuple(r) for r in wk[["team_1", "team_2"]].to_numpy()}
        # Round 1 losers (lower scorers): T7 and T5; byes T9 and T11 meet them.
        assert ("T7", "T9") in games and ("T11", "T5") in games or ("T5", "T11") in games
        first = out[(out.week == START) & (out.team_1 == "T1")].iloc[0]
        assert first.score_1 == 99.0 and first.score_2 == 93.0

    def test_no_playoff_weeks_is_a_no_op(self):
        sched = self._schedule()
        sched = sched[sched.week < START]
        out = SeasonSimulator(SETTINGS).many_mile_schedule(sched)
        pd.testing.assert_frame_equal(out, sched)


class TestBracketData:
    def test_actual_seeds_follow_the_regular_season(self):
        sched = TestSchedulePairings._schedule()
        seeds = SeasonSimulator(SETTINGS).actual_seeds(sched)
        # Even teams won (best score first), then the odd teams in score order.
        assert seeds == ["T0", "T2", "T4", "T6", "T8", "T10", "T1", "T3", "T5", "T7", "T9", "T11"]

    def test_exporter_carries_the_bracket(self):
        from fantasyfb.io.html_exporter import FantasyHtmlExporter

        exporter = FantasyHtmlExporter("", week=16, me="T0", sims=10)
        assert exporter._payload()["bracket"] is None
        info = {"start_week": 15, "num_playoff_teams": 6, "reseed": False,
                "many_mile": True, "seeds": list(TEAMS)}
        exporter.export_bracket(info)
        assert exporter._payload()["bracket"] == info


RESEED = {**SETTINGS, "uses_playoff_reseeding": True}


class TestReseeding:
    # Seed 7 (T6) and seed 8 (T7) lose round 1. Fixed: 11 (T10) draws T6 and
    # 12 (T11) draws T7. Reseeded: 12 draws T6, the better-seeded loser.
    ROUND_1 = {(6, START): 80, (9, START): 90, (7, START): 80, (8, START): 95}

    def test_fixed_bracket_keeps_the_12_seed_on_the_8v9_loser(self):
        scores = {**self.ROUND_1,
                  (10, START + 1): 70, (6, START + 1): 90,
                  (11, START + 1): 100, (7, START + 1): 60,
                  (10, START + 2): 50, (7, START + 2): 75}
        assert _bracket(SeasonSimulator(SETTINGS), scores)["T10"] == 1.0

    def test_reseeded_bracket_gives_the_12_seed_the_better_loser(self):
        # Same scores: now T10 beats T7 (T7 advances) and T11 beats T6 (T6 advances).
        scores = {**self.ROUND_1,
                  (10, START + 1): 70, (7, START + 1): 60,
                  (11, START + 1): 100, (6, START + 1): 90,
                  (6, START + 2): 50, (7, START + 2): 75}
        assert _bracket(SeasonSimulator(RESEED), scores)["T6"] == 1.0

    @pytest.mark.parametrize("settings, expected", [
        (SETTINGS, {("T1", "T9"), ("T11", "T3")}),
        (RESEED, {("T3", "T9"), ("T1", "T11")}),
    ])
    def test_schedule_pairings_follow_the_setting(self, settings, expected):
        sched = TestSchedulePairings._schedule((START, START + 1))
        # Make seed 8 (T3) and seed 7 (T1) lose round 1, so the modes differ.
        first = sched.week == START
        for team, score in {"T1": 50.0, "T7": 90.0, "T3": 50.0, "T5": 90.0}.items():
            sched.loc[first & (sched.team_1 == team), "score_1"] = score
            sched.loc[first & (sched.team_2 == team), "score_2"] = score
        out = SeasonSimulator(settings).many_mile_schedule(sched)
        wk = out[(out.week == START + 1) & (out.team_1.isin(["T11", "T5", "T7", "T9", "T1", "T3"]))]
        games = {tuple(r) for r in wk[["team_1", "team_2"]].to_numpy()}
        assert expected <= games


def test_unplayed_round_does_not_advance_anyone():
    """Weeks from the current one on arrive zeroed; those zeros are not ties."""
    teams = [f"T{i:02d}" for i in range(12)]
    rows = [dict(week=1, team_1=teams[i], team_2=teams[11 - i],
                 score_1=200.0 - i, score_2=100.0 - (11 - i)) for i in range(6)]
    scores = {15: {teams[6]: 100, teams[9]: 90, teams[7]: 80, teams[8]: 95}}
    for week, pairs in {15: [(6, 9), (7, 8)], 16: [(10, 9), (11, 7)], 17: [(10, 11)]}.items():
        for a, b in pairs:
            sc = scores.get(week, {})
            rows.append(dict(week=week, team_1=teams[a], team_2=teams[b],
                             score_1=float(sc.get(teams[a], 0)), score_2=float(sc.get(teams[b], 0))))
    sim = SeasonSimulator({"playoff_start_week": 15, "num_playoff_teams": 6})
    out = sim.many_mile_schedule(pd.DataFrame(rows))
    wk16 = out[out.week == 16]
    assert {frozenset(r) for r in zip(wk16.team_1, wk16.team_2)} == {
        frozenset((teams[10], teams[9])), frozenset((teams[11], teams[7]))}
    # Week 16 hasn't been scored, so nobody has advanced to the final yet.
    assert out[out.week == 17].empty


def test_bye_team_scores_come_from_team_scores():
    """The platform's consolation byes leave seeds 7 and 8 with no game and no score."""
    teams = [f"T{i:02d}" for i in range(12)]
    rows = [dict(week=1, team_1=teams[i], team_2=teams[11 - i],
                 score_1=200.0 - i, score_2=100.0 - (11 - i)) for i in range(6)]
    # Week 15 on the platform: T08 and T09 (and T10 v T11) played; T06 and T07 had byes.
    rows += [dict(week=15, team_1=teams[8], team_2=teams[9], score_1=95.0, score_2=90.0),
             dict(week=15, team_1=teams[10], team_2=teams[11], score_1=70.0, score_2=60.0),
             dict(week=16, team_1=teams[6], team_2=teams[7], score_1=0.0, score_2=0.0)]
    sched = pd.DataFrame(rows)
    sim = SeasonSimulator({"playoff_start_week": 15, "num_playoff_teams": 6})
    assert (15, teams[6]) in sim.many_mile_missing_scores(sched, 15)
    out = sim.many_mile_schedule(sched, team_scores={(15, teams[6]): 130.0, (15, teams[7]): 80.0})
    wk16 = out[out.week == 16]
    # T06 (130) beats T09 (90), T07 (80) loses to T08 (95): T09 and T07 advance.
    assert {frozenset(r) for r in zip(wk16.team_1, wk16.team_2)} == {
        frozenset((teams[10], teams[9])), frozenset((teams[11], teams[7]))}
