"""Tests for the M0 data logger. Fixtures are real pages saved on 13 Dec 2026.
They stay on this Mac (they are other sites' pages), so the parser tests skip without them.

Run with: python3 -I run.py selftest
"""
import copy
import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from nhlf import db, launchd, scheduler, util
from nhlf.sources import dailyfaceoff as dfo
from nhlf.sources import nhl

FIX = Path(__file__).parent / "fixtures"


def load(name):
    path = FIX / name
    if not path.exists():
        raise unittest.SkipTest(f"saved page {name} is not here")
    return json.loads(path.read_text())


class ParserTests(unittest.TestCase):
    def test_extract_next_data(self):
        html = b'<html><script id="__NEXT_DATA__" type="application/json">{"a": 1}</script></html>'
        self.assertEqual(json.loads(dfo.extract_next_data(html)), {"a": 1})
        with self.assertRaises(dfo.LayoutChanged):
            dfo.extract_next_data(b"<html>nothing here</html>")

    def test_goalies(self):
        slug_map = {"vancouver-canucks": "VAN", "san-jose-sharks": "SJS",
                    "buffalo-sabres": "BUF"}  # Ottawa deliberately left out
        rows = dfo.parse_goalies(load("dfo_goalies_2026-12-14.json"), slug_map)
        self.assertEqual(len(rows), 10)  # 5 games x 2 teams
        sjs = next(r for r in rows if r["team"] == "SJS")
        self.assertEqual((sjs["opponent"], sjs["is_home"]), ("VAN", 1))
        self.assertEqual(sjs["start_utc"], "2026-12-15T03:00:00Z")
        self.assertEqual(sjs["game_date"], "2026-12-14")
        self.assertTrue(sjs["goalie"])
        buf = next(r for r in rows if r["team"] == "BUF")
        self.assertIsNone(buf["opponent"])  # unmapped team stays unmapped, never guessed

    def test_lineup(self):
        header, players = dfo.parse_lineup(load("dfo_lines_tor.json"))
        self.assertEqual(header["slug"], "toronto-maple-leafs")
        self.assertEqual(len(players), 44)
        groups = {p["grp"] for p in players}
        self.assertTrue({"f1", "f4", "d1", "d3", "g", "pp1", "pp2", "pk1", "pk2"} <= groups)
        self.assertEqual(sum(p["category"] == "oi" for p in players), 6)

    def test_lineup_fingerprint(self):
        _, players = dfo.parse_lineup(load("dfo_lines_tor.json"))
        base = dfo.lineup_fingerprint(players)
        self.assertEqual(base, dfo.lineup_fingerprint(copy.deepcopy(players)))
        # News about a healthy player is not a lineup change...
        healthy = copy.deepcopy(players)
        i = next(i for i, p in enumerate(healthy) if p["category"] == "ev" and not p["injury_status"])
        healthy[i]["news"] = "Scored twice in practice."
        self.assertEqual(base, dfo.lineup_fingerprint(healthy))
        # ...but a new injury is.
        healthy[i]["injury_status"] = "dtd"
        self.assertNotEqual(base, dfo.lineup_fingerprint(healthy))

    def test_team_list(self):
        teams = dfo.parse_team_list(load("dfo_lines_tor.json"))
        self.assertEqual(len(teams), 32)
        self.assertIn("san-jose-sharks", {t["slug"] for t in teams})

    def test_odds(self):
        meta, rows = nhl.parse_odds(load("nhl_odds_2026-12-13.json"))
        self.assertEqual(meta["odds_date"], "2026-12-13")
        self.assertEqual(meta["partner"], "DraftKings")
        self.assertEqual(len({r["game_id"] for r in rows}), 4)
        ml = [r for r in rows if r["market"] == "MONEY_LINE_2_WAY"]
        self.assertEqual(len(ml), 8)  # both sides of 4 games
        self.assertTrue(all(isinstance(r["value"], float) for r in ml))
        self.assertTrue(any(r["qualifier"] == "Draw" for r in rows))

    def test_norm_name(self):
        self.assertEqual(util.norm_name("Montréal Canadiens"), util.norm_name("Montreal Canadiens"))
        self.assertEqual(util.norm_name("St. Louis Blues"), "stlouisblues")


class DbTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")

    def test_observe_keeps_only_changes(self):
        key = {"game_id": 1, "side": "home", "market": "MONEY_LINE_2_WAY", "qualifier": ""}
        self.assertTrue(db.observe(self.conn, "odds", key, {"value": -150.0}, {}, "T1"))
        self.assertFalse(db.observe(self.conn, "odds", key, {"value": -150.0}, {}, "T2"))
        self.assertTrue(db.observe(self.conn, "odds", key, {"value": -170.0}, {}, "T3"))
        rows = self.conn.execute("SELECT value, first_seen, last_seen FROM odds ORDER BY id").fetchall()
        self.assertEqual([tuple(r) for r in rows], [(-150.0, "T1", "T2"), (-170.0, "T3", "T3")])

    def test_observe_refreshes_details_but_keeps_one_row(self):
        key = {"game_id": 7, "model": "m2"}
        value = {"p_home": 0.6, "p_home_reg": None, "p_away_reg": None, "p_ot": 0.2,
                 "lam_home": None, "lam_away": None}
        self.assertTrue(db.observe(self.conn, "predictions", key, value, {"inputs": "gtd: Star"}, "T1"))
        # same %, new explanation: the row's inputs follow, no new row
        self.assertFalse(db.observe(self.conn, "predictions", key, value, {"inputs": "settled"}, "T2",
                                    refresh=("inputs",)))
        # not asked to refresh: the inputs stay as first saved
        self.assertFalse(db.observe(self.conn, "predictions", key, value, {"inputs": "ignored"}, "T3"))
        rows = self.conn.execute("SELECT inputs, first_seen, last_seen FROM predictions").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("settled", "T1", "T3")])

    def test_observe_matches_null_keys(self):
        key = {"game_date": "2026-12-14", "team": "SJS"}
        self.assertTrue(db.observe(self.conn, "goalie_reports", key,
                                   {"goalie": "A", "status": None, "news_at": None}, {}, "T1"))
        self.assertFalse(db.observe(self.conn, "goalie_reports", key,
                                    {"goalie": "A", "status": None, "news_at": None}, {}, "T2"))

    def test_upsert_games_never_wipes_scores(self):
        db.upsert_games(self.conn, [{"game_id": 7, "state": "OFF", "away_score": 4, "home_score": 3}], "T1")
        db.upsert_games(self.conn, [{"game_id": 7, "state": "OFF", "away_score": None}], "T2")
        r = self.conn.execute("SELECT away_score, home_score FROM games").fetchone()
        self.assertEqual(tuple(r), (4, 3))


def at(h, m=0):
    return datetime(2026, 12, 14, h, m, tzinfo=timezone.utc)


class SchedulerTests(unittest.TestCase):
    games = [{"start_utc": "2026-12-15T03:00:00Z", "state": "FUT"}]

    def test_phases(self):
        self.assertEqual(scheduler.game_phase(at(10), self.games)[0], "quiet")    # 17 h before
        self.assertEqual(scheduler.game_phase(at(16), self.games)[0], "pregame")  # 11 h before
        live = [{"start_utc": "2026-12-14T19:00:00Z", "state": "LIVE"}] + self.games
        self.assertEqual(scheduler.game_phase(at(20), live)[0], "live")
        done = [{"start_utc": "2026-12-14T19:00:00Z", "state": "OFF"}]
        self.assertEqual(scheduler.game_phase(at(20), done)[0], "quiet")
        # A game past its start time that the feed hasn't marked live yet still counts as live.
        late = [{"start_utc": "2026-12-14T19:00:00Z", "state": "PRE"}]
        self.assertEqual(scheduler.game_phase(at(19, 5), late)[0], "live")

    def test_cadences(self):
        self.assertEqual(scheduler.cadences("live", ["SJS"])["odds"], 60)
        self.assertEqual(scheduler.cadences("quiet", [])["odds"], 3600)
        self.assertIsNone(scheduler.cadences("quiet", ["SJS"])["lineups_today"])
        self.assertIsNone(scheduler.cadences("pregame", [])["lineups_today"])

    def test_is_due(self):
        now = at(12)
        self.assertTrue(scheduler.is_due(None, 60, now))
        self.assertFalse(scheduler.is_due(None, None, now))
        ok = {"last_started": util.iso(now - timedelta(seconds=55)),
              "last_ok": util.iso(now - timedelta(seconds=52))}
        self.assertTrue(scheduler.is_due(ok, 60, now))        # within the 10 s tolerance
        self.assertFalse(scheduler.is_due(ok, 300, now))
        failed = {"last_started": util.iso(now - timedelta(minutes=11)),
                  "last_ok": util.iso(now - timedelta(days=2))}
        self.assertTrue(scheduler.is_due(failed, 86400, now))  # failures retry after 10 min
        failed["last_started"] = util.iso(now - timedelta(minutes=3))
        self.assertFalse(scheduler.is_due(failed, 86400, now))



class FileTests(unittest.TestCase):
    def test_write_atomic_with_two_writers(self):
        # 13 Dec: the logger and the history download saved the same game at once
        # and one of them lost its temporary file. Each writer now has its own.
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d) / "sub" / "2026020466.json.gz"
            errors = []

            def writer(data):
                try:
                    for _ in range(200):
                        util.write_atomic(dest, data)
                except Exception as e:  # noqa: BLE001
                    errors.append(e)

            threads = [threading.Thread(target=writer, args=(bytes([i]) * 1000,)) for i in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            self.assertIn(dest.read_bytes(), [bytes([i]) * 1000 for i in range(4)])
            self.assertEqual(sorted(p.name for p in dest.parent.iterdir()), [dest.name])


class LaunchdTests(unittest.TestCase):
    def test_spec(self):
        spec = launchd.spec()
        self.assertTrue(spec["AbandonProcessGroup"])   # caffeinate outlives each tick
        self.assertEqual(spec["StartInterval"], 60)
        self.assertEqual(spec["ProgramArguments"][-1], "tick")
        self.assertNotIn("/Cellar/", spec["ProgramArguments"][0])  # survives brew upgrades

    def test_web_spec(self):
        spec = launchd.spec("web")
        self.assertEqual(spec["Label"], "local.nhl-forecaster.web")
        self.assertTrue(spec["KeepAlive"])
        self.assertIn("--lan", spec["ProgramArguments"])
        self.assertNotIn("StartInterval", spec)
        self.assertNotEqual(spec["StandardErrorPath"], launchd.spec()["StandardErrorPath"])

if __name__ == "__main__":
    unittest.main()
