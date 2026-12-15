"""Tests for M2: starting goalies (data, model, live reports), lineups, the trust score
and the Team screen.

Run with: python3 -I run.py selftest
"""
import csv
import io
import json
import tempfile
import unittest
import zipfile
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path

from nhlf import db, model, predict, trust, web
from nhlf.sources import moneypuck, nhl

from test_m1 import game


def with_goalies(g, home, away):
    """home/away: lists of (goalie id, name, started, xga, ga)."""
    g["goalies"] = {side: [{"id": i, "name": n, "started": s, "xga": x, "ga": a} for i, n, s, x, a in rows]
                    for side, rows in (("home", home), ("away", away))}
    return g


class GoalieDataTests(unittest.TestCase):
    def test_shot_file_goalies(self):
        cols = ["game_id", "period", "isHomeTeam", "xGoal", "goal", "shotOnEmptyNet", "time",
                "goalieIdForShot", "goalieNameForShot"]
        rows = [["20001", "1", "1", "0.20", "0", "0", "300", "31", "Away Backup"],   # pulled later
                ["20001", "1", "1", "0.30", "1", "0", "100", "30", "Away Starter"],  # first shot against
                ["20001", "1", "0", "0.40", "1", "0", "50", "40", "Home Starter"],
                ["20001", "3", "0", "0.90", "1", "1", "3500", "0", ""],              # empty net: skipped
                ["20001", "4", "1", "0.50", "1", "0", "3700", "31", "Away Backup"]]  # overtime: skipped
        buf = io.StringIO()
        csv.writer(buf).writerows([cols, *rows])
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "shots_2025.zip"
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("shots_2025.csv", buf.getvalue())
            games, goalies = moneypuck.parse_shot_file(path, 2025)
        got = {(r["side"], r["goalie_id"]): r for r in goalies[2025020001]}
        self.assertEqual(set(got), {("away", 30), ("away", 31), ("home", 40)})
        self.assertEqual(got[("away", 30)]["started"], 1)
        self.assertEqual(got[("away", 31)]["started"], 0)
        self.assertAlmostEqual(got[("away", 31)]["xga"], 0.20)   # overtime shot not counted
        self.assertEqual((got[("home", 40)]["ga"], got[("away", 30)]["ga"]), (1, 1))
        self.assertEqual(games[2025020001]["away_g"], 1)          # empty-net goal not counted

    def test_play_by_play_goalies(self):
        def shot(kind, period, team, goalie):
            d = {"eventOwnerTeamId": team}
            if goalie:
                d["goalieInNetId"] = goalie
            return {"typeDescKey": kind, "periodDescriptor": {"number": period}, "details": d}
        pbp = {"homeTeam": {"id": 10}, "rosterSpots": [
            {"playerId": 1, "firstName": {"default": "Home"}, "lastName": {"default": "Goalie"},
             "positionCode": "G", "teamId": 10}],
            "plays": [shot("shot-on-goal", 1, 24, 1), shot("goal", 2, 24, 1),
                      shot("goal", 3, 10, None),       # into an empty net: no goalie
                      shot("goal", 4, 24, 1),          # overtime: skipped
                      shot("missed-shot", 1, 10, 2)]}
        got = {(r["side"], r["goalie_id"]): r for r in nhl.goalie_games(pbp)}
        self.assertEqual(got[("home", 1)]["ga"], 1)
        self.assertEqual(got[("home", 1)]["goalie"], "Home Goalie")
        self.assertEqual(got[("away", 2)]["started"], 1)
        self.assertIsNone(got[("away", 2)]["xga"])


def history():
    """Twenty finished games: SEA's usual goalie (1) is good, its backup (2) is bad."""
    out = []
    for i in range(20):
        g = game(100 + i, f"2026-10-{i + 1:02d}", "SEA", "SJS", 3, 3, 3.0, 3.0)
        starter = 1 if i % 4 else 2
        ga = 1 if starter == 1 else 5
        out.append(with_goalies(g, [(starter, "Good Goalie" if starter == 1 else "Bad Backup", 1, 3.0, ga)],
                                [(9, "Other", 1, 3.0, 3)]))
    return out


def m2_params(**kw):
    return replace(model.M2Params(), g_weight=1.0, g_prior=10, g_memory=1000, **kw)


class GoalieModelTests(unittest.TestCase):
    def _predict(self, params, starters=None, actual=None):
        upcoming = game(999, "2026-11-01", "SEA", "SJS")
        if starters:
            upcoming["starters"] = starters
        if actual:
            with_goalies(upcoming, [actual], [(9, "Other", 1, None, None)])
            upcoming["home_score"] = None
        m = model.M2Model(params)
        pred = [p for g, p in model.walk(history() + [upcoming], [m]) if g["game_id"] == 999][0]["m2"]
        return m, pred

    def test_no_goalie_weight_is_m1(self):
        tm = model.TeamModel(model.TeamParams())
        p1 = [p for g, p in model.walk(history() + [game(999, "2026-11-01", "SEA", "SJS")], [tm])][-1]
        _, p2 = self._predict(replace(model.M2Params(), g_weight=0.0))
        self.assertAlmostEqual(p1["team_v1"]["home"], p2["home"], places=9)

    def test_starter_moves_the_win_chance(self):
        _, good = self._predict(m2_params(), {"home": {"name": "Good Goalie", "p": 1.0}})
        _, bad = self._predict(m2_params(), {"home": {"name": "Bad Backup", "p": 1.0}})
        _, unknown = self._predict(m2_params())
        self.assertGreater(good["home"], unknown["home"])
        self.assertLess(bad["home"], unknown["home"])

    def test_uncertain_report_averages_the_starters(self):
        m, mixed = self._predict(m2_params(), {"home": {"name": "Bad Backup", "p": 0.8}})
        _, sure = self._predict(m2_params(), {"home": {"name": "Bad Backup", "p": 1.0}})
        _, good = self._predict(m2_params(), {"home": {"name": "Good Goalie", "p": 1.0}})
        self.assertLess(sure["home"], mixed["home"])
        self.assertLess(mixed["home"], good["home"])
        self.assertAlmostEqual(sum(c["weight"] for c in mixed["cases"]), 1.0)

    def test_finding_goalies_by_name(self):
        m, _ = self._predict(m2_params())
        self.assertEqual(m.find_goalie("GOOD GOALIE", "SEA"), 1)
        self.assertEqual(m.find_goalie("G. Backup", "SEA"), 2)      # last name, this team
        self.assertIsNone(m.find_goalie("Never Played", "SEA"))
        upcoming = game(999, "2026-11-01", "SEA", "SJS")
        upcoming["starters"] = {"home": {"name": "Never Played", "p": 1.0}}
        self.assertEqual(m.scenarios(upcoming, "home"), [(model.NEW_GOALIE, 1.0)])

    def test_actual_starter_wins_over_reports(self):
        m, _ = self._predict(m2_params())
        g = with_goalies(game(5, "2026-11-01", "SEA", "SJS", 1, 0), [(2, "Bad Backup", 1, 1.0, 0)], [])
        g["starters"] = {"home": {"name": "Good Goalie", "p": 1.0}}
        self.assertEqual(m.scenarios(g, "home"), [(2, 1.0)])

    def test_traded_goalie_is_not_a_possible_starter(self):
        """Good Goalie (1) moves from SEA to SJS: SEA's possible starters drop him, but SEA's
        usual goalie rating (the comparison point for every SEA starter) still counts him."""
        later = with_goalies(game(200, "2026-10-25", "VGK", "SJS", 2, 1, 2.0, 2.0),
                             [(50, "Vegas Goalie", 1, 2.0, 1)], [(1, "Good Goalie", 1, 2.0, 2)])
        upcoming = game(999, "2026-11-01", "SEA", "SJS")
        m = model.M2Model(m2_params())
        list(model.walk(history() + [later, upcoming], [m]))
        self.assertEqual(m.scenarios(upcoming, "home"), [(2, 1.0)])
        self.assertIn(1, dict(m.usual("SEA")))
        upcoming["starters"] = {"home": {"name": "Bad Backup", "p": 0.7}}
        self.assertEqual(m.scenarios(upcoming, "home"), [(2, 1.0)])   # no one else left to share 30%

    def test_unpublished_games_still_count_starts(self):
        m = model.M2Model(m2_params())
        g = with_goalies(game(1, "2026-10-01", "SEA", "SJS", 2, 1), [(1, "Good Goalie", 1, None, 2)],
                         [(9, "Other", 1, None, 1)])
        list(model.walk([g], [m]))
        self.assertEqual(m.games_in_net[1], 1)
        self.assertNotIn(1, m.faced)   # no expected goals yet: the rating waits for MoneyPuck


def skater_record(name, pos="F", minutes=12.0, on_off=0.0, gp=82):
    """A players.records entry: 5-on-5 minutes per game and on-ice minus off-ice net xG per 60."""
    toi = gp * minutes * 60
    bench = gp * (48 - minutes) * 60
    return {"name": name, "pos": pos, "gp": gp, "toi": toi, "bench": bench,
            "on_f": on_off * toi / 3600, "on_a": 0.0, "off_f": 0.0, "off_a": 0.0,
            "pos_toi": 12.0 if pos == "F" else 16.0}


class LineupTests(unittest.TestCase):
    def setUp(self):
        # SEA's 18 skaters: a star (id 1) and 17 average players; a call-up (id 99) has no record
        recs = {i: skater_record(f"Player {i}") for i in range(2, 19)}
        recs[1] = skater_record("Star Player", minutes=18.0, on_off=1.0)
        recs[50] = skater_record("Fill In", minutes=10.0, on_off=-0.3)
        self.records = {20262027: recs}
        self.params = replace(model.M2Params(), g_weight=0.0, l_alpha=0.01, l_beta=0.5, l_usage=0.9)
        self.history = []
        for i in range(15):
            g = game(100 + i, f"2026-10-{i + 1:02d}", "SEA", "SJS", 3, 3, 3.0, 3.0)
            g["lineups"] = {"home": [(pid, recs[pid]["name"], "F") for pid in range(1, 19)],
                            "away": [(200 + pid, None, "F") for pid in range(18)]}
            self.history.append(g)

    def _predict(self, home_names):
        g = game(999, "2026-11-01", "SEA", "SJS")
        if home_names is not None:
            g["lineups"] = {"home": [(None, n, "F") for n in home_names]}
        m = model.M2Model(self.params, self.records)
        pred = [p for x, p in model.walk(self.history + [g], [m]) if x["game_id"] == 999][0]["m2"]
        return m, g, pred

    def test_star_out_lowers_the_win_chance(self):
        usual = ["Star Player"] + [f"Player {i}" for i in range(2, 19)]
        without = ["Fill In"] + [f"Player {i}" for i in range(2, 19)]
        _, _, full = self._predict(usual)
        m, g, out = self._predict(without)
        _, _, unknown = self._predict(None)
        self.assertAlmostEqual(full["home"], unknown["home"], places=3)  # usual lineup = no change
        self.assertLess(out["home"], full["home"] - 0.01)
        missing = m.missing(g, "home")
        self.assertEqual([x["name"] for x in missing], ["Star Player"])
        self.assertLess(m.lineup_effects(g)["home"], -0.01)

    def test_goalie_effect_leaves_out_the_lineup(self):
        # the star is out and nothing is known about the goalies: the lineup moves the %,
        # the goalie line must not repeat it (before 15 Dec it showed the lineup's effect too)
        m, g, _ = self._predict(["Fill In"] + [f"Player {i}" for i in range(2, 19)])
        self.assertLess(m.lineup_effects(g)["home"], -0.01)
        self.assertAlmostEqual(m.goalie_effects(g)["home"], 0.0, places=9)

    def test_long_memory_still_counts_a_regular_out_for_weeks(self):
        # 40 games with the star, then 15 without him (a fill-in in his place)
        recs = self.records[20262027]
        star = [(pid, recs[pid]["name"], "F") for pid in range(1, 19)]
        without = [(50, "Fill In", "F")] + star[1:]
        history = []
        for i in range(55):
            day = date(2026, 10, 1).toordinal() + i
            g = game(300 + i, date.fromordinal(day).isoformat(), "SEA", "SJS", 3, 3, 3.0, 3.0)
            g["lineups"] = {"home": star if i < 40 else without, "away": [(200 + pid, None, "F") for pid in range(18)]}
            history.append(g)
        out = {}
        for usage in (0.95, 0.998):
            g = game(999, "2026-12-01", "SEA", "SJS")
            # Player 2, a regular all along, is out tonight too (a call-up in his place)
            g["lineups"] = {"home": [(None, n if n != "Player 2" else "Nobody Known", "F") for _, n, _ in without]}
            m = model.M2Model(replace(self.params, l_usage=usage), self.records)
            list(model.walk(history + [g], [m]))
            out[usage] = {"model": m.lineup_delta("SEA", m.tonight_skaters(g, "home")),
                          "shown": m.lineup_effects(g)["home"],
                          "missing": [x["name"] for x in m.missing(g, "home")]}
        # the model (values vs. an average skater, goals a game: star +0.15, fill-in -0.03,
        # Player 2's stand-in -0.02): with the long memory the star still makes up most of
        # the usual lineup (tonight -0.15 vs. it); with the short one the fill-in has
        # mostly become usual (-0.10)
        self.assertLess(out[0.998]["model"], -0.13)
        self.assertGreater(out[0.95]["model"], -0.11)
        # the app: the lineup line and the Missing list are measured against the recent
        # regulars whatever l_usage is (Player 2 is listed; the star, out for 15 games, is no
        # longer a regular)
        self.assertAlmostEqual(out[0.998]["shown"], out[0.95]["shown"], delta=0.002)
        self.assertEqual(out[0.998]["missing"], ["Player 2"])
        self.assertEqual(out[0.95]["missing"], ["Player 2"])

    def test_no_lineup_means_the_recent_regulars(self):
        m, g, _ = self._predict(None)
        self.assertIsNotNone(m.recent_strength("SEA"))
        self.assertIsNotNone(m.usual_strength("SEA"))
        self.assertAlmostEqual(m.lineup_delta("SEA", None), m.recent_strength("SEA") - m.usual_strength("SEA"))
        self.assertEqual(m.lineup_effects(g)["home"], 0.0)

    def test_traded_skater_is_labelled(self):
        """The star moves to SJS: still missing for SEA (and still counted), labelled with his new team."""
        later = game(300, "2026-10-20", "VAN", "SJS", 2, 2, 2.0, 2.0)
        later["lineups"] = {"home": [(400 + i, None, "F") for i in range(18)],
                            "away": [(1, "Star Player", "F")] + [(201 + i, None, "F") for i in range(17)]}
        without = ["Fill In"] + [f"Player {i}" for i in range(2, 19)]
        g = game(999, "2026-11-01", "SEA", "SJS")
        g["lineups"] = {"home": [(None, n, "F") for n in without]}
        m = model.M2Model(self.params, self.records)
        list(model.walk(self.history + [later, g], [m]))
        miss = m.missing(g, "home")
        self.assertEqual([(x["name"], x["now_with"]) for x in miss], [("Star Player", "SJS")])

    def test_last_lineup_stands_in(self):
        """No projected lineup: the team's next game uses its last dressed lineup, later games don't."""
        star_out = game(120, "2026-10-20", "SEA", "SJS", 3, 3, 3.0, 3.0)
        star_out["lineups"] = {"home": [(50, "Fill In", "F")] + [(pid, f"Player {pid}", "F") for pid in range(2, 19)],
                               "away": [(200 + pid, None, "F") for pid in range(18)]}
        last = predict.last_lineups(self.history + [star_out])
        self.assertEqual([pid for pid, _, _ in last["SEA"]][0], 50)
        self.assertEqual(len(last["SJS"]), 18)
        m = model.M2Model(self.params, self.records)
        self.assertEqual(len(predict.settings_version(m)), 10)
        self.assertNotEqual(predict.settings_version(m),
                            predict.settings_version(model.M2Model(replace(self.params, luck_c=0.1))))

    def test_call_up_counts_as_no_record(self):
        m, g, _ = self._predict(["Nobody Known"] + [f"Player {i}" for i in range(2, 19)])
        self.assertIsNone(m.tonight_skaters(g, "home")[0])

    def test_name_matching(self):
        m, _, _ = self._predict(None)
        self.assertEqual(m.find_skater("STAR PLAYER", "SEA"), 1)
        m.player_names[7] = "Zachary Bolduc"
        m.player_names[8], m.player_pos[8] = "Elias Pettersson", "F"
        m.player_names[9], m.player_pos[9] = "Elias Pettersson", "D"
        m._skater_index = (None,)
        self.assertEqual(m.find_skater("Zack Bolduc", "SEA"), 7)    # unique last name on the team
        self.assertEqual(m.find_skater("Elias Nils Pettersson", "SEA", "D"), 9)  # same name: position decides
        self.assertIsNone(m.find_skater("E. Pettersson", "SEA"))   # two of them, no position: no guess

    def test_lineup_flags(self):
        pred = saved_pred(0.6)
        inputs = json.loads(pred["inputs"])
        inputs["lineups"] = {"home": {"projected": True, "gtd": ["Star Player"], "effect": -0.03,
                                      "missing": [{"name": "Star Player", "share": 0.95, "pts": 0.03, "value": 0.1}]},
                             "away": {"projected": False, "gtd": [], "missing": []}}
        t = trust.assess({"p_home": 0.6, "inputs": json.dumps(inputs)}, None, "SEA", "SJS")
        self.assertEqual(t["level"], "Low")
        self.assertTrue(any("Game-time decision: Star Player (SEA)" in f for f in t["flags"]))
        self.assertTrue(any("Only just out of the lineup: Star Player (SEA)" in f for f in t["flags"]))
        self.assertTrue(any("No projected lineup for SJS" in f for f in t["flags"]))


class SettingsFileTests(unittest.TestCase):
    def test_pick_and_unknown_settings(self):
        """This season's pick applies on request only; settings this code doesn't know are ignored."""
        from nhlf import backtest, config
        from dataclasses import asdict
        saved = backtest.PARAMS_PATH
        with tempfile.TemporaryDirectory() as d:
            backtest.PARAMS_PATH = Path(d) / "p.json"
            try:
                m2 = dict(asdict(model.M2Params()), some_future_setting=1.0)
                backtest.PARAMS_PATH.write_text(json.dumps({
                    "team_v1": dict(asdict(model.TeamParams()), some_future_setting=1.0),
                    "elo": asdict(model.EloParams()), "m2": m2, "home_rate": 0.54,
                    "season_pick": {"season": config.CURRENT_SEASON, "changes": {"luck_games": 20, "luck_c": 0.1}}}))
                self.assertEqual(backtest.load_params()[2], 0.54)
                self.assertEqual(backtest.load_m2_params().luck_games, 20)
                self.assertEqual(backtest.load_m2_params(with_pick=False).luck_games, 0)
                d2 = json.loads(backtest.PARAMS_PATH.read_text())
                d2["season_pick"]["season"] = config.CURRENT_SEASON - 10001   # last season's pick
                backtest.PARAMS_PATH.write_text(json.dumps(d2))
                self.assertEqual(backtest.load_m2_params().luck_games, 0)
            finally:
                backtest.PARAMS_PATH = saved


class ReportTests(unittest.TestCase):
    def test_latest_report_before_now(self):
        conn = db.connect(":memory:")
        for status, goalie, at in (("", "A", "2026-12-14T15:00:00Z"), ("Confirmed", "B", "2026-12-14T17:00:00Z")):
            db.observe(conn, "goalie_reports", {"game_date": "2026-12-14", "team": "OTT"},
                       {"goalie": goalie, "status": status, "news_at": None}, {"game_id": 7}, at)
        early = predict.goalie_reports(conn, [7], datetime(2026, 12, 14, 16, tzinfo=timezone.utc))
        late = predict.goalie_reports(conn, [7], datetime(2026, 12, 14, 18, tzinfo=timezone.utc))
        self.assertEqual((early[7]["OTT"]["name"], early[7]["OTT"]["status"]), ("A", "projected"))
        self.assertEqual((late[7]["OTT"]["name"], late[7]["OTT"]["status"]), ("B", "confirmed"))
        self.assertEqual(late[7]["OTT"]["p"], model.REPORT_CONFIDENCE["confirmed"])


def saved_pred(p_home, home_status="confirmed", away_status="confirmed", scenarios=None, starts=50):
    gl = lambda st, gid, alt: {"name": f"G{gid}", "status": st, "id": gid, "starts": starts, "effect": -0.03,
                               "cases": [{"id": gid, "name": f"G{gid}", "p": 0.8}, {"id": alt, "name": f"G{alt}", "p": 0.2}]}
    inputs = {"home": {"games": 30}, "away": {"games": 30},
              "goalies": {"home": gl(home_status, 1, 2), "away": gl(away_status, 3, 4)},
              "scenarios": scenarios or [{"home_goalie": 1, "away_goalie": 3, "weight": 1.0, "p_home": p_home}]}
    return {"p_home": p_home, "inputs": json.dumps(inputs)}


class TrustTests(unittest.TestCase):
    def test_levels(self):
        self.assertEqual(trust.assess(saved_pred(0.6), None, "OTT", "BUF")["level"], "High")
        unsure = saved_pred(0.6, home_status="projected", scenarios=[
            {"home_goalie": 1, "away_goalie": 3, "weight": 0.8, "p_home": 0.61},
            {"home_goalie": 2, "away_goalie": 3, "weight": 0.2, "p_home": 0.56}])
        t = trust.assess(unsure, None, "OTT", "BUF")
        self.assertEqual(t["level"], "Medium")
        self.assertEqual(t["what_if"], [{"team": "OTT", "goalie": "G2", "p_home": 0.56}])
        self.assertAlmostEqual(t["low"], 0.56)
        t = trust.assess(unsure, {"p_home": 0.5}, "OTT", "BUF")   # plus a 10-point gap with the books
        self.assertEqual(t["level"], "Low")
        self.assertTrue(any("differ by 10" in f for f in t["flags"]))

    def test_new_goalie_and_old_predictions(self):
        t = trust.assess(saved_pred(0.6, starts=3), None, "OTT", "BUF")
        self.assertTrue(any("only 3 NHL starts" in f for f in t["flags"]))
        self.assertIsNone(trust.assess({"p_home": 0.6, "inputs": None}, None, "OTT", "BUF"))

    def test_page_shows_goalie_effect_and_trust(self):
        conn = db.connect(":memory:")
        db.upsert_games(conn, [{"game_id": 7, "season": 20262027, "game_type": 2, "game_date": "2026-12-14",
                                "start_utc": "2026-12-15T03:00:00Z", "away": "BUF", "home": "OTT", "state": "FUT"}],
                        "2026-12-14T00:00:00Z")
        pred = saved_pred(0.6, home_status="projected")
        db.observe(conn, "predictions", {"game_id": 7, "model": "m2"},
                   {"p_home": 0.6, "p_home_reg": 0.47, "p_away_reg": 0.31, "p_ot": 0.22,
                    "lam_home": 3.1, "lam_away": 2.6}, {"inputs": pred["inputs"]}, "2026-12-14T18:00:00Z")
        db.observe(conn, "goalie_reports", {"game_date": "2026-12-14", "team": "OTT"},
                   {"goalie": "G1", "status": "", "news_at": None}, {"game_id": 7}, "2026-12-14T17:00:00Z")
        page = web.tonight_page(conn, date(2026, 12, 14), datetime(2026, 12, 14, 20, tzinfo=timezone.utc))
        self.assertIn("OTT: G1 (projected, −3 pts vs. usual)", page)
        self.assertIn("Trust: <b>Medium</b>", page)
        self.assertIn("Starting goalie not confirmed: OTT", page)


class TeamPageTests(unittest.TestCase):
    def setUp(self):
        self.saved = web.skater_records
        web.skater_records = lambda: {
            11: skater_record("Matty Beniers", minutes=15.0, on_off=0.2),
            12: {**skater_record("Vince Dunn", pos="D", minutes=18.0),
                 "pp_toi": 3000.0, "pp_bench": 9000.0, "pp_on": 8.0, "pp_off": 15.0}}

    def tearDown(self):
        web.skater_records = self.saved

    def test_team_page(self):
        conn = db.connect(":memory:")
        conn.execute("INSERT INTO teams (abbrev, name) VALUES ('SEA', 'Seattle Kraken'), ('SJS', 'San Jose Sharks')")
        conn.execute("INSERT INTO lineup_snapshots (id, team, content_sha, first_seen, last_seen) "
                     "VALUES (1, 'SEA', 'x', '2026-12-14T17:00:00Z', '2026-12-14T19:00:00Z')")
        rows = [("ev", "f1", "c", "Matty Beniers", None, 0, None), ("ev", "d1", "ld", "Vince Dunn", None, 1, None),
                ("ev", "f1", "lw", "New Kid", None, 0, None), ("pp", "pp1", "sk1", "Vince Dunn", None, 0, None),
                ("g", "g", "g1", "Joey Daccord", None, 0, None),
                ("oi", "ir", "c", "Jared McCann", "ir", 0, "McCann (lower-body) is out.")]
        conn.executemany("INSERT INTO lineup_players (snapshot_id, category, grp, position, player, injury_status, "
                         "game_time_decision, news) VALUES (1, ?, ?, ?, ?, ?, ?, ?)", rows)
        conn.execute("INSERT INTO game_skaters VALUES (1, 'home', 11, 'Matty Beniers', 'C')")
        db.upsert_games(conn, [{"game_id": 1, "season": 20262027, "game_type": 2, "game_date": "2026-12-01",
                                "start_utc": "2026-12-02T03:00:00Z", "away": "SJS", "home": "SEA", "state": "OFF"}],
                        "2026-12-02T06:00:00Z")
        page = web.team_page(conn, "SEA", datetime(2026, 12, 14, 20, tzinfo=timezone.utc))
        self.assertIn("<h1>Seattle Kraken</h1>", page)
        self.assertIn("Jared McCann", page)
        self.assertIn("injured reserve", page)
        self.assertIn("Vince Dunn <span class=\"sub\">(game-time decision)</span>", page)
        self.assertIn("no record", page)                       # New Kid
        self.assertIn("Power play, unit 1</b>Vince Dunn", page)
        self.assertIn("Joey Daccord", page)
        self.assertIn("No upcoming game", page)
        self.assertLess(page.index("F1 LW"), page.index("F1 C"))  # left wing, centre, right wing
        self.assertIsNone(web.team_page(conn, "XYZ"))


if __name__ == "__main__":
    unittest.main()
