"""Tests for the blind test: a game's result must never reach its own prediction.

Run with: python3 -I run.py selftest
"""
import copy
import random
import unittest
from datetime import date, timedelta

from nhlf import blindtest

TEAMS = ["SEA", "SJS", "VAN", "EDM", "CGY", "LAK"]


def game(gid, day, home, away, hs, as_, how="REG"):
    return {"game_id": gid, "season": 20262027, "game_type": 2, "game_date": day, "start_utc": f"{day}T23:00:00Z",
            "home": home, "away": away, "state": "OFF", "home_score": hs, "away_score": as_,
            "last_period_type": how, "home_xg": 2.6, "away_xg": 2.2, "home_g": hs, "away_g": as_,
            "home_b2b": 0, "away_b2b": 0, "starters": None,
            "lineups": {"home": [(100 + TEAMS.index(home) * 20 + i, f"{home} {i}", "F") for i in range(18)],
                        "away": [(100 + TEAMS.index(away) * 20 + i, f"{away} {i}", "F") for i in range(18)]},
            "goalies": {"home": [{"id": 10 + TEAMS.index(home), "name": f"{home} G", "started": 1, "xga": 2.2,
                                  "ga": as_}],
                        "away": [{"id": 10 + TEAMS.index(away), "name": f"{away} G", "started": 1, "xga": 2.6,
                                  "ga": hs},
                                 {"id": 30 + TEAMS.index(away), "name": f"{away} backup", "started": 0,
                                  "xga": 0.8, "ga": 1}]}}


def season(days=12, seed=3):
    rnd = random.Random(seed)
    out, gid = [], 1
    start = date(2026, 12, 1)
    for d in range(days):
        day = (start + timedelta(days=d)).isoformat()
        teams = TEAMS[:]
        rnd.shuffle(teams)
        for h, a in zip(teams[::2], teams[1::2]):
            hs, as_ = rnd.sample(range(7), 2)
            out.append(game(gid, day, h, a, hs, as_))
            gid += 1
    return out


class BlindTests(unittest.TestCase):
    def test_blind_hides_the_result(self):
        g = game(1, "2026-12-10", "SEA", "SJS", 4, 2, "OT")
        before = copy.deepcopy(g)
        b = blindtest.blind(g)
        for k in blindtest.HIDDEN:
            self.assertIsNone(b[k], k)
        self.assertEqual(b["state"], "FUT")
        self.assertEqual([x["id"] for x in b["goalies"]["away"]], [10 + TEAMS.index("SJS")])  # relief dropped
        self.assertTrue(all(x["ga"] is None and x["xga"] is None for xs in b["goalies"].values() for x in xs))
        self.assertEqual(b["lineups"], g["lineups"])  # who dressed is known at warm-ups
        self.assertEqual(g, before)  # the original is untouched

    def test_scramble_flips_results_and_keeps_pregame_facts(self):
        games = season()
        fake = blindtest.scramble(games, "2026-12-08", seed=1)
        for g, f in zip(games, fake):
            if g["game_date"] < "2026-12-08":
                self.assertIs(f, g)
                continue
            self.assertNotEqual(g["home_score"] > g["away_score"], f["home_score"] > f["away_score"])
            self.assertEqual((f["lineups"], f["home"], f["away"]), (g["lineups"], g["home"], g["away"]))
            self.assertEqual([x["id"] for x in f["goalies"]["home"] if x["started"]],
                             [x["id"] for x in g["goalies"]["home"] if x["started"]])

    def test_no_result_reaches_its_own_prediction(self):
        games = season()
        rows = blindtest.predict_window(games, "2026-12-08", "2026-12-12", log=lambda *_: None, records={})
        self.assertEqual(len(rows), 15)
        for n, day in enumerate(sorted({r["date"] for r in rows})):
            fake = blindtest.predict_window(blindtest.scramble(games, day, seed=n), "2026-12-08", day,
                                            log=lambda *_: None, records={})
            self.assertEqual([r for r in fake if r["date"] == day], [r for r in rows if r["date"] == day], day)

    def test_the_check_can_catch_a_leak(self):
        games = season()
        rows = blindtest.predict_window(games, "2026-12-08", "2026-12-12", log=lambda *_: None, records={})
        fake = blindtest.predict_window(blindtest.scramble(games, "2026-12-08", seed=5), "2026-12-08",
                                        "2026-12-12", log=lambda *_: None, records={})
        last = [r for r in rows if r["date"] == "2026-12-12"]
        self.assertNotEqual([r for r in fake if r["date"] == "2026-12-12"], last)
        self.assertGreater(blindtest._max_diff([r for r in fake if r["date"] == "2026-12-12"], last), 0.001)

    def test_locked_file_holds_no_results(self):
        rows = [{"game_id": 1, "p_home": 0.6}]
        with self.assertRaises(AssertionError):
            blindtest.lock([dict(rows[0], home_score=3)], "2026-12-10", "2026-12-10")

    def test_how_many_right(self):
        dist = blindtest.how_many_right([0.5, 0.5])
        self.assertEqual([round(x, 3) for x in dist], [0.25, 0.5, 0.25])
        self.assertAlmostEqual(sum(blindtest.how_many_right([0.6, 0.7, 0.55])), 1.0)


if __name__ == "__main__":
    unittest.main()
