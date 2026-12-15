"""Tests for M1: the team model, the backtest loop, saved predictions and the Tonight page.

Run with: python3 -I run.py selftest
"""
import csv
import io
import json
import tempfile
import unittest
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path

from nhlf import backtest, db, model, predict, util, web
from nhlf.sources import moneypuck, nhl


def game(gid, day, home, away, hs=None, as_=None, hxg=None, axg=None, season=20262027,
         state="OFF", start=None, last="REG"):
    return {"game_id": gid, "season": season, "game_type": 2, "game_date": day,
            "start_utc": start or f"{day}T23:00:00Z", "home": home, "away": away,
            "state": state if hs is not None else "FUT",
            "home_score": hs, "away_score": as_, "last_period_type": last if hs is not None else None,
            "home_xg": hxg, "away_xg": axg, "home_g": hs, "away_g": as_,
            "home_b2b": 0, "away_b2b": 0}


class OutcomeTests(unittest.TestCase):
    def test_adds_up_and_is_symmetric(self):
        o = model.outcome(3.0, 3.0, 1.3, 1.0, 0.0)
        self.assertAlmostEqual(o["home_reg"] + o["away_reg"] + o["ot"], 1.0, places=6)
        self.assertAlmostEqual(o["home"], 0.5, places=6)
        self.assertAlmostEqual(o["ot"], 1.3 * model.outcome(3.0, 3.0, 1.0, 1.0, 0.0)["ot"], places=6)

    def test_stronger_team_favoured(self):
        o = model.outcome(3.5, 2.5, 1.3, 1.0, 0.0)
        self.assertGreater(o["home"], 0.6)
        self.assertGreater(o["home_ot"], 0.5)          # overtime leans to the stronger team
        self.assertLess(o["ot"], model.outcome(3.0, 3.0, 1.3, 1.0, 0.0)["ot"])


class TeamModelTests(unittest.TestCase):
    def test_ratings_follow_results(self):
        tm = model.TeamModel(model.TeamParams(k=0.05, xg_weight=0.5))
        tm.new_season(20262027)
        tm.update(game(1, "2026-10-01", "SEA", "SJS", 6, 1, 4.0, 1.0))
        self.assertGreater(tm.att["SEA"], 0)
        self.assertGreater(tm.dfn["SJS"], 0)   # SJS allowed more than expected
        self.assertLess(tm.att["SJS"], 0)

    def test_utah_inherits_arizona(self):
        tm = model.TeamModel()
        tm.att["ARI"], tm.dfn["ARI"] = 0.1, -0.05
        tm._team("UTA")
        self.assertEqual((tm.att["UTA"], tm.dfn["UTA"]), (0.1, -0.05))

    def test_walk_never_uses_same_day_results(self):
        # Two games on one day: the second game's prediction must not see the first's result.
        day1 = [game(1, "2026-10-01", "SEA", "SJS", 2, 2, 2.0, 2.0)]
        quiet = model.walk(day1 + [game(2, "2026-10-02", "SEA", "VAN", 3, 2, 3, 2),
                                   game(3, "2026-10-02", "SEA", "SJS", 3, 2, 3, 2)],
                           [model.TeamModel(model.TeamParams(k=0.05))])
        blowout = model.walk(day1 + [game(2, "2026-10-02", "SEA", "VAN", 9, 0, 6, 0),
                                     game(3, "2026-10-02", "SEA", "SJS", 3, 2, 3, 2)],
                             [model.TeamModel(model.TeamParams(k=0.05))])
        p_quiet = [p["team_v1"]["home"] for g, p in quiet if g["game_id"] == 3][0]
        p_blow = [p["team_v1"]["home"] for g, p in blowout if g["game_id"] == 3][0]
        self.assertEqual(p_quiet, p_blow)

    def test_luck_fade(self):
        """SEA scores 3 goals a game on 2 expected: with the luck fade on, SEA's next game
        expects fewer SEA goals, but the learned ratings are exactly the same as without it."""
        history = [game(i, f"2026-10-{i:02d}", "SEA" if i % 2 else "SJS", "SJS" if i % 2 else "SEA",
                        3 if i % 2 else 2, 2 if i % 2 else 3, 2.0, 2.0) for i in range(1, 11)]
        nxt = game(99, "2026-10-20", "SEA", "VAN")
        off = model.TeamModel(model.TeamParams(k=0.02))
        on = model.TeamModel(model.TeamParams(k=0.02, luck_games=20, luck_c=0.2))
        list(model.walk(history, [off, on]))
        for a, b in ((off.att, on.att), (off.dfn, on.dfn)):
            for t in a:
                self.assertAlmostEqual(a[t], b[t], places=12)
        self.assertAlmostEqual(on.recent_luck("SEA")[0], 1.0)   # 3 goals on 2.0 xG, every game
        self.assertAlmostEqual(on.recent_luck("SEA")[1], 0.0)
        self.assertLess(on.rates(nxt)[0], off.rates(nxt)[0])
        self.assertEqual(on.rates(nxt)[1], off.rates(nxt)[1])  # VAN has no history
        eff = on.luck_effects(nxt)
        self.assertLess(eff["home"], 0)
        self.assertEqual(eff["away"], 0.0)
        self.assertEqual(off.luck_effects(nxt), {"home": 0.0, "away": 0.0})

    def test_upcoming_games_teach_nothing(self):
        tm = model.TeamModel()
        list(model.walk([game(1, "2026-12-20", "SEA", "SJS")], [tm, model.Elo()]))
        self.assertEqual(tm.att["SEA"], 0.0)


class PostponedAndMissedGamesTests(unittest.TestCase):
    def test_postponed_game_state(self):
        g = {"id": 1, "season": 20262027, "gameType": 2, "gameDate": "2026-12-20", "gameState": "FUT",
             "gameScheduleState": "PPD", "awayTeam": {"abbrev": "SEA"}, "homeTeam": {"abbrev": "SJS"}}
        self.assertEqual(nhl.parse_score_games({"games": [g]})[0]["state"], "PPD")
        self.assertEqual(nhl.parse_score_games({"games": [dict(g, gameScheduleState="OK")]})[0]["state"], "FUT")

    def test_postponed_game_is_no_back_to_back(self):
        conn = db.connect(":memory:")
        db.upsert_games(conn, [
            {"game_id": 1, "season": 20262027, "game_type": 2, "game_date": "2026-12-20", "start_utc": "2026-12-21T03:00:00Z",
             "away": "SEA", "home": "SJS", "state": "PPD", "away_score": None, "home_score": None, "period": None,
             "clock": None, "last_period_type": None},
            {"game_id": 2, "season": 20262027, "game_type": 2, "game_date": "2026-12-21", "start_utc": "2026-12-22T03:00:00Z",
             "away": "SEA", "home": "VAN", "state": "FUT", "away_score": None, "home_score": None, "period": None,
             "clock": None, "last_period_type": None}], "2026-12-01T00:00:00Z")
        g = [g for g in model.load_games(conn) if g["game_id"] == 2][0]
        conn.close()
        self.assertEqual(g["away_b2b"], 0)

    def test_missed_days_are_read_again(self):
        from nhlf import jobs
        conn = db.connect(":memory:")
        def row(gid, day, state):
            return {"game_id": gid, "season": 20262027, "game_type": 2, "game_date": day, "start_utc": f"{day}T23:00:00Z",
                    "away": "SEA", "home": "SJS", "state": state, "away_score": None, "home_score": None,
                    "period": None, "clock": None, "last_period_type": None}
        db.upsert_games(conn, [row(1, "2026-12-10", "FUT"), row(2, "2026-12-11", "OFF"), row(3, "2026-12-12", "LIVE"),
                               row(4, "2026-12-13", "PPD"), row(5, "2026-12-14", "FUT"), row(6, "2026-11-01", "FUT")],
                        "2026-12-01T00:00:00Z")
        days = jobs.stale_days(conn, date(2026, 12, 15))
        self.assertEqual(days, ["2026-12-12", "2026-12-10"])   # not yesterday (read anyway), not 6 weeks back
        db.upsert_games(conn, [row(7, "2026-12-05", "FUT"), row(8, "2026-12-06", "FUT")], "2026-12-01T00:00:00Z")
        self.assertEqual(jobs.stale_days(conn, date(2026, 12, 15)), ["2026-12-12", "2026-12-10", "2026-12-06"])
        conn.close()


class LoadGamesTests(unittest.TestCase):
    def test_back_to_back_from_schedule(self):
        conn = db.connect(":memory:")
        db.upsert_games(conn, [
            {"game_id": 1, "season": 20262027, "game_type": 2, "game_date": "2026-12-14",
             "start_utc": "2026-12-15T03:00:00Z", "away": "VAN", "home": "SJS", "state": "FUT"},
            {"game_id": 2, "season": 20262027, "game_type": 2, "game_date": "2026-12-15",
             "start_utc": "2026-12-16T03:00:00Z", "away": "SJS", "home": "LAK", "state": "FUT"},
        ], "2026-12-14T00:00:00Z")
        g = {x["game_id"]: x for x in model.load_games(conn)}
        self.assertEqual((g[1]["home_b2b"], g[1]["away_b2b"]), (0, 0))
        self.assertEqual((g[2]["away_b2b"], g[2]["home_b2b"]), (1, 0))
        self.assertIsNone(g[2]["home_score"])


class GoalCountTests(unittest.TestCase):
    def test_parse_shots_skips_empty_net_and_overtime(self):
        cols = ["game_id", "period", "isHomeTeam", "xGoal", "goal", "shotOnEmptyNet", "extra",
                "time", "goalieIdForShot", "goalieNameForShot"]
        rows = [["20001", "1", "1", "0.30", "1", "0", "x", "100", "9", "A"],
                ["20001", "2", "0", "0.10", "0", "0", "x", "1500", "8", "B"],
                ["20001", "3", "1", "0.90", "1", "1", "x", "3500", "0", ""],   # empty net: skipped
                ["20001", "4", "0", "0.50", "1", "0", "x", "3700", "8", "B"]]  # overtime: skipped
        buf = io.StringIO()
        csv.writer(buf).writerows([cols, *rows])
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "shots_2025.zip"
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("shots_2025.csv", buf.getvalue())
            got = moneypuck.parse_shots(path, 2025)
        self.assertEqual(list(got), [2025020001])
        g = got[2025020001]
        self.assertEqual((g["home_g"], g["away_g"]), (1, 0))
        self.assertAlmostEqual(g["home_xg"], 0.30)
        self.assertAlmostEqual(g["away_xg"], 0.10)

    def test_parse_shots_layout_change(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "shots_2025.zip"
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("shots_2025.csv", "a,b\n1,2\n")
            with self.assertRaises(moneypuck.LayoutChanged):
                moneypuck.parse_shots(path, 2025)

    def test_regulation_goals(self):
        def goal(period, code, team):
            return {"typeDescKey": "goal", "periodDescriptor": {"number": period},
                    "situationCode": code, "details": {"eventOwnerTeamId": team}}
        pbp = {"homeTeam": {"id": 10}, "plays": [
            goal(1, "1551", 10), goal(2, "1531", 24),   # 5-on-3 still counts
            goal(3, "0651", 10),                        # home scores, away net empty: skipped
            goal(3, "1560", 24),                        # away scores into empty home net: skipped
            goal(4, "1331", 24)]}                       # overtime: skipped
        self.assertEqual(nhl.regulation_goals(pbp), (1, 1))


class BacktestTests(unittest.TestCase):
    def test_scores(self):
        rows = [{"p": 0.7, "home_won": 1}, {"p": 0.4, "home_won": 1}, {"p": 0.5, "home_won": 0}]
        s = backtest.score(rows, "p")
        self.assertEqual(s["n"], 3)
        self.assertAlmostEqual(s["accuracy"], (1 + 0 + 0.5) / 3)
        self.assertAlmostEqual(s["brier"], (0.09 + 0.36 + 0.25) / 3)


class PredictionTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.upsert_games(self.conn, [{
            "game_id": 7, "season": 20262027, "game_type": 2, "game_date": "2026-12-14",
            "start_utc": "2026-12-15T03:00:00Z", "away": "VAN", "home": "SJS", "state": "FUT"}],
            "2026-12-14T00:00:00Z")
        self.conn.execute("INSERT INTO teams (abbrev, name) VALUES ('VAN', 'Vancouver Canucks'), "
                          "('SJS', 'San Jose Sharks')")

    def _pred(self, p, at):
        db.observe(self.conn, "predictions", {"game_id": 7, "model": "team_v1"},
                   {"p_home": p, "p_home_reg": None, "p_away_reg": None, "p_ot": 0.2,
                    "lam_home": None, "lam_away": None}, {"inputs": None}, at)

    def test_latest_ignores_predictions_after_puck_drop(self):
        self._pred(0.60, "2026-12-14T18:00:00Z")
        self._pred(0.63, "2026-12-15T01:00:00Z")
        self._pred(0.90, "2026-12-15T03:30:00Z")   # after the start: doesn't count
        self.assertEqual(predict.latest(self.conn, [7])[7]["p_home"], 0.63)

    def test_page_flags_big_gap_with_books(self):
        self._pred(0.63, "2026-12-14T18:00:00Z")
        for side, team, price in (("home", "SJS", 130), ("away", "VAN", -150)):
            self.conn.execute(
                "INSERT INTO odds (game_id, side, team, market, value, partner, first_seen, last_seen) "
                "VALUES (7, ?, ?, 'MONEY_LINE_2_WAY', ?, 'DraftKings', ?, ?)",
                (side, team, price, "2026-12-14T20:00:00Z", "2026-12-14T20:00:00Z"))
        m = web.market(self.conn, 7, "2026-12-15T03:00:00Z")
        self.assertAlmostEqual(m["p_home"], (100 / 230) / (100 / 230 + 150 / 250))
        now = datetime(2026, 12, 14, 20, 30, tzinfo=timezone.utc)
        page = web.tonight_page(self.conn, date(2026, 12, 14), now)
        self.assertIn("San Jose Sharks", page)
        self.assertIn("differ by 21 points", page)
        self.assertIn("+130", page)

    def test_page_without_prices(self):
        now = datetime(2026, 12, 14, 20, 30, tzinfo=timezone.utc)
        page = web.tonight_page(self.conn, date(2026, 12, 14), now)
        self.assertIn("not posted yet", page)


class WebTests(unittest.TestCase):
    def test_home_network_only(self):
        for ok in ("127.0.0.1", "192.168.1.20", "10.0.0.5", "::1", "::ffff:192.168.1.3", "fe80::1"):
            self.assertTrue(web.allowed(ok), ok)
        for bad in ("8.8.8.8", "1.1.1.1", "2001:4860::8888", "nonsense"):
            self.assertFalse(web.allowed(bad), bad)

    def test_american_odds(self):
        self.assertAlmostEqual(web.american_to_prob(-150), 0.6)
        self.assertAlmostEqual(web.american_to_prob(150), 0.4)


if __name__ == "__main__":
    unittest.main()
