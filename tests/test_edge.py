"""Tests for the daily NHL EDGE snapshot (sources/edge.py, jobs.snapshot_edge).

Run with: python3 -I run.py selftest
"""
import unittest
from datetime import datetime

from nhlf import config, db, jobs, util
from nhlf.sources import edge


def detail_page(bursts=800):
    return {"skatingSpeed": {"burstsOver20": {"value": bursts}, "burstsOver22": {"value": 40},
                             "speedMax": {"imperial": 23.4}},
            "distanceSkated": {"total": {"imperial": 1683.5}},
            "shotSpeed": {"shotAttemptsOver90": {"value": 14}, "topShotSpeed": {"imperial": 94.6}},
            "sogSummary": [{"locationCode": "all", "shots": 1039, "shootingPctg": 0.0991},
                           {"locationCode": "high", "shots": 269, "shootingPctg": 0.2}]}


def zones_page():
    return {"zoneTimeDetails": [
        {"strengthCode": "all", "offensiveZonePctg": 0.41, "neutralZonePctg": 0.18, "defensiveZonePctg": 0.41},
        {"strengthCode": "es", "offensiveZonePctg": 0.40, "neutralZonePctg": 0.19, "defensiveZonePctg": 0.41},
        {"strengthCode": "pp", "offensiveZonePctg": 0.60, "neutralZonePctg": 0.14, "defensiveZonePctg": 0.26},
        {"strengthCode": "pk", "offensiveZonePctg": 0.25, "neutralZonePctg": 0.12, "defensiveZonePctg": 0.63}],
        "shotDifferential": {"shotAttemptDifferential": -4.24, "sogDifferential": -2.16}}


def schedule_page(pairs, next_start=None):
    ids = {"SEA": 55, "SJS": 28, "VAN": 23, "EDM": 22}
    return {"nextStartDate": next_start, "gameWeek": [{"date": "2026-12-16", "games": [
        {"homeTeam": {"abbrev": h, "id": ids[h]}, "awayTeam": {"abbrev": a, "id": ids[a]}}
        for h, a in pairs]}]}


def at(s):
    return util.parse_iso(datetime.fromisoformat(s).isoformat())


class FakeContext(jobs.Context):
    """Answers the NHL's pages from a dict; records every path asked for."""

    def __init__(self, conn, now, pages, broken=()):
        super().__init__(conn, now=now)
        self.pages, self.broken, self.asked = pages, set(broken), []

    def nhl_json(self, path):
        self.asked.append(path)
        if any(f"/{i}/" in path for i in self.broken):
            raise OSError("503")
        return self.pages[path] if path in self.pages else (
            detail_page() if "/team-detail/" in path else zones_page())


class ParseTests(unittest.TestCase):
    def test_reads_every_column(self):
        row = edge.parse(detail_page(), zones_page())
        self.assertEqual(set(row), set(edge.COLUMNS))
        self.assertEqual(row["bursts_20"], 800)
        self.assertEqual(row["shots_high"], 269)
        self.assertAlmostEqual(row["oz_es"], 0.40)
        self.assertAlmostEqual(row["dz_pk"], 0.63)
        self.assertAlmostEqual(row["sat_diff"], -4.24)
        self.assertIsNone(edge.parse({"skatingSpeed": {}}, {"zoneTimeDetails": []})["oz_es"])

    def test_refuses_a_page_that_is_not_edge(self):
        with self.assertRaises(ValueError):
            edge.parse({"error": "not found"}, zones_page())

    def test_team_ids_from_the_schedule(self):
        self.assertEqual(edge.team_ids(schedule_page([("SEA", "SJS")])), {"SEA": 55, "SJS": 28})


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        for t in ("SEA", "SJS", "VAN", "EDM"):
            self.conn.execute("INSERT INTO teams (abbrev, name, updated_at) VALUES (?, ?, '')", (t, t))
        s = config.CURRENT_SEASON
        games = [(1, "2026-12-14", "SEA", "SJS", "OFF"), (2, "2026-12-14", "VAN", "EDM", "OFF"),
                 (3, "2026-12-16", "SJS", "SEA", "FUT")]
        db.upsert_games(self.conn, [{"game_id": g, "season": s, "game_type": 2, "game_date": d,
                                     "home": h, "away": a, "state": st} for g, d, h, a, st in games], "")
        self.pages = {"/schedule/2026-12-16": schedule_page([("SJS", "SEA")], "2026-12-23"),
                      "/schedule/2026-12-23": schedule_page([("VAN", "EDM")])}

    def test_waits_for_the_morning_and_for_last_nights_games(self):
        self.assertEqual(jobs.edge_through_date(self.conn, at("2026-12-16T09:30:00-05:00"))[0], None)
        # 15 Dec had no games: the snapshot covers games through the 14th
        self.assertEqual(jobs.edge_through_date(self.conn, at("2026-12-16T10:30:00-05:00"))[0], "2026-12-14")
        self.conn.execute("UPDATE games SET state = 'LIVE' WHERE game_id = 2")
        self.assertIsNone(jobs.edge_through_date(self.conn, at("2026-12-16T10:30:00-05:00"))[0])
        # ...but a game stuck for more than a week no longer holds it back
        self.conn.execute("DELETE FROM games WHERE game_id = 3")
        self.assertEqual(jobs.edge_through_date(self.conn, at("2026-12-22T10:30:00-05:00"))[0], "2026-12-14")

    def test_saves_every_team_once_per_night_of_games(self):
        now = at("2026-12-16T10:30:00-05:00")
        ctx = FakeContext(self.conn, now, self.pages)
        self.assertEqual(jobs.snapshot_edge(ctx), "4 teams saved (games through 2026-12-14)")
        rows = {r["team"]: r for r in self.conn.execute("SELECT * FROM edge_daily")}
        self.assertEqual(set(rows), {"SEA", "SJS", "VAN", "EDM"})
        self.assertEqual(rows["SJS"]["team_id"], 28)
        self.assertEqual(rows["SJS"]["games_played"], 1)
        self.assertEqual(rows["SJS"]["bursts_20"], 800)
        self.assertIn(f"/edge/team-detail/28/{config.CURRENT_SEASON}/2", ctx.asked)
        again = FakeContext(self.conn, now, self.pages)
        self.assertEqual(jobs.snapshot_edge(again), "up to date (games through 2026-12-14)")
        self.assertEqual(again.asked, [])   # no requests at all

    def test_a_failed_team_is_tried_again_and_the_rest_kept(self):
        now = at("2026-12-16T10:30:00-05:00")
        with self.assertLogs("nhlf.jobs", "WARNING") as logged, \
                self.assertRaisesRegex(RuntimeError, "3 teams saved, failed: VAN"):
            jobs.snapshot_edge(FakeContext(self.conn, now, self.pages, broken=[23]))
        self.assertIn("EDGE for VAN not saved", logged.output[0])
        retry = FakeContext(self.conn, now, self.pages)
        self.assertEqual(jobs.snapshot_edge(retry), "1 teams saved (games through 2026-12-14)")
        self.assertTrue(all("/23/" in p for p in retry.asked if "/edge/" in p))

    def test_team_ids_come_from_earlier_snapshots_first(self):
        jobs.snapshot_edge(FakeContext(self.conn, at("2026-12-16T10:30:00-05:00"), self.pages))
        self.conn.execute("UPDATE games SET state = 'OFF' WHERE game_id = 3")
        ctx = FakeContext(self.conn, at("2026-12-17T10:30:00-05:00"), {})
        self.assertEqual(jobs.snapshot_edge(ctx), "4 teams saved (games through 2026-12-16)")
        self.assertFalse(any(p.startswith("/schedule/") for p in ctx.asked))
        gp = dict(self.conn.execute(
            "SELECT team, games_played FROM edge_daily WHERE through_date = '2026-12-16'").fetchall())
        self.assertEqual(gp, {"SEA": 2, "SJS": 2, "VAN": 1, "EDM": 1})


if __name__ == "__main__":
    unittest.main()
