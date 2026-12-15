"""Tests for M4-M6: the season and playoff simulator, the real playoff bracket, the
Standings and Report card screens, and the trust score's levels.

Run with: python3 -I run.py selftest
"""
import json
import random
import unittest
from datetime import datetime, timezone

from nhlf import db, playoffs, report, reportpage, scheduler, season, standingspage, trust

PACIFIC = ["SEA", "SJS", "VAN", "EDM", "LAK"]
CENTRAL = ["COL", "DAL", "MIN", "WPG", "NSH"]
ATLANTIC = ["TOR", "BOS", "MTL", "OTT", "BUF"]
METRO = ["CAR", "NYR", "PIT", "PHI", "WSH"]
DIVS = {**{t: ("Pacific", "Western") for t in PACIFIC}, **{t: ("Central", "Western") for t in CENTRAL},
        **{t: ("Atlantic", "Eastern") for t in ATLANTIC}, **{t: ("Metropolitan", "Eastern") for t in METRO}}


def game(gid, date, home, away, hs=None, as_=None, how="REG", gtype=2):
    return {"game_id": gid, "season": 20262027, "game_type": gtype, "game_date": date, "home": home, "away": away,
            "home_score": hs, "away_score": as_, "last_period_type": how if hs is not None else None}


def tiny_setup(n_games=60, seed=3) -> season.Setup:
    """20 teams, 4 divisions of 5, a random schedule; every game a coin flip-ish."""
    teams = sorted(DIVS)
    divs = sorted({d for d, _ in DIVS.values()})
    confs = sorted({c for _, c in DIVS.values()})
    rnd = random.Random(seed)
    width = 2 * season.HALF + 1
    games = []
    for k in range(n_games):
        h, a = rnd.sample(range(len(teams)), 2)
        games.append((h, a, min(season.CHUNKS - 1, k * season.CHUNKS // n_games), k / n_games, 0.0,
                      [0.40] * width, [0.78] * width, [0.5] * width))
    pair = {(i, j): (1.1, 0.05) for i in range(len(teams)) for j in range(len(teams)) if i != j}
    z = [0] * len(teams)
    return season.Setup(season=20262027, as_of="2026-12-15", teams=teams,
                        division=[divs.index(DIVS[t][0]) for t in teams],
                        conference=[confs.index(DIVS[t][1]) for t in teams],
                        divisions=divs, conferences=confs, gp=z[:], pts=[rnd.randint(20, 40) for _ in teams],
                        rw=z[:], row=z[:], w=z[:], games=games, pair=pair)


class TableTests(unittest.TestCase):
    def test_points_and_tiebreak_columns(self):
        gs = [game(1, "2026-10-10", "SEA", "SJS", 3, 2, "REG"),
              game(2, "2026-10-11", "SJS", "SEA", 2, 1, "OT"),
              game(3, "2026-10-12", "SEA", "SJS", 2, 1, "SO"),
              game(4, "2026-10-13", "SEA", "SJS")]          # not played yet
        t = season.table(gs, ["SEA", "SJS"])
        self.assertEqual((t["SEA"]["pts"], t["SEA"]["rw"], t["SEA"]["row"], t["SEA"]["w"]), (5, 1, 1, 2))
        self.assertEqual((t["SJS"]["pts"], t["SJS"]["rw"], t["SJS"]["row"], t["SJS"]["w"]), (3, 0, 1, 1))
        self.assertEqual(t["SEA"]["gp"], 3)
        # points first, then regulation wins, regulation + overtime wins, wins
        self.assertGreater(season.rank_key(90, 30, 35, 40), season.rank_key(90, 29, 40, 44))
        self.assertGreater(season.rank_key(91, 0, 0, 0), season.rank_key(90, 40, 44, 45))


class SeriesTests(unittest.TestCase):
    def test_series_math(self):
        self.assertAlmostEqual(season.series_win(0.5, 0.5), 0.5)
        self.assertAlmostEqual(season.series_win(1.0, 1.0), 1.0)
        # home ice is worth something when home games are easier
        self.assertGreater(season.series_win(0.55, 0.45), 0.5)
        # the better team wins more often over seven games than in one
        self.assertGreater(season.series_win(0.6, 0.6), 0.6)

    def test_series_from_a_state(self):
        self.assertAlmostEqual(season.series_win(0.5, 0.5, 3, 0), 15 / 16)
        self.assertEqual(season.series_win(0.5, 0.5, 4, 2), 1.0)
        self.assertEqual(season.series_win(0.5, 0.5, 1, 4), 0.0)
        self.assertAlmostEqual(season.series_win(0.6, 0.3, 3, 3), 0.6)   # game 7 is at home

    def test_playoff_game(self):
        self.assertAlmostEqual(season.playoff_game(1.1, 0.0, 1.3), 0.5)
        self.assertGreater(season.playoff_game(1.1, 0.1, 1.3), 0.5)


class SimulateTests(unittest.TestCase):
    def test_every_simulated_playoffs_adds_up(self):
        st = tiny_setup()
        n = 300
        acc = season.simulate(st, season.SeasonParams(0.04, 0.16, 0.0, True), n, seed=1)
        self.assertEqual(acc["sims"], n)
        self.assertEqual(sum(acc["playoffs"]), 16 * n)
        self.assertEqual(sum(acc["division"]), 4 * n)
        self.assertEqual(sum(acc["round2"]), 8 * n)
        self.assertEqual(sum(acc["conf_final"]), 4 * n)
        self.assertEqual(sum(acc["final"]), 2 * n)
        self.assertEqual(sum(acc["cup"]), n)
        rows = season.summarize(st, acc)
        for r in rows:
            self.assertLessEqual(r["points_lo"], r["proj_points"])
            self.assertGreaterEqual(r["points_hi"], r["proj_points"])
            self.assertGreaterEqual(r["p_playoffs"], r["p_round2"])
            self.assertGreaterEqual(r["p_round2"], r["p_conf_final"])
            self.assertGreaterEqual(r["p_final"], r["p_cup"])

    def test_injury_shift_counts_the_lineup_once(self):
        """Future games already measure the recent regulars against the usual lineup; the
        injury shift adds only the latest lineup's difference from the recent regulars."""
        from nhlf import model
        m2 = model.M2Model(model.M2Params(l_usage=0.999))
        m2.values = {1: 0.3, 2: 0.0, 3: -0.1}
        m2.dressed["SEA"] = {1: 500.0, 2: 500.0}   # usual (long memory): 1 and 2
        m2.recent["SEA"] = {2: 20.0, 3: 20.0}      # recent regulars: 2 and 3
        self.assertAlmostEqual(season.injury_shift(m2, "SEA", [2, 3]), 0.0)      # latest = recent: nothing new
        self.assertAlmostEqual(season.injury_shift(m2, "SEA", [1, 2]),
                               2 * model.LINEUP_SCALE * (m2.lineup_delta("SEA", [1, 2]) - m2.lineup_delta("SEA", None)))
        self.assertGreater(season.injury_shift(m2, "SEA", [1, 2]), 0)             # player 1 is back

    def test_same_seed_same_answer(self):
        st = tiny_setup()
        a = season.simulate(st, season.SeasonParams(), 100, seed=5)
        b = season.simulate(st, season.SeasonParams(), 100, seed=5)
        self.assertEqual(a["cup"], b["cup"])

    def test_real_series_state_is_respected(self):
        """In the playoffs: a series already won is won in every simulation, and a team
        knocked out never wins the Cup."""
        st = tiny_setup(n_games=0)
        i = {t: k for k, t in enumerate(st.teams)}
        # the real Western bracket: halves Central then Pacific, home ice first
        st.bracket = {st.conferences.index("Western"): [(i["COL"], i["NSH"]), (i["DAL"], i["MIN"]),
                                                        (i["EDM"], i["SJS"]), (i["SEA"], i["VAN"])]}
        st.series = {frozenset((i["COL"], i["NSH"])): (i["COL"], 4, 1),
                     frozenset((i["SEA"], i["VAN"])): (i["SEA"], 0, 4),
                     frozenset((i["EDM"], i["SJS"])): (i["EDM"], 2, 1)}
        n = 300
        acc = season.simulate(st, season.SeasonParams(0.04, 0.16, 0.0, True), n, seed=2)
        self.assertEqual(acc["round2"][i["COL"]], n)
        self.assertEqual(acc["round2"][i["VAN"]], n)
        self.assertEqual(acc["round2"][i["SEA"]], 0)
        self.assertEqual(acc["cup"][i["SEA"]], 0)
        self.assertEqual(acc["playoffs"][i["SEA"]], n)
        self.assertEqual(acc["playoffs"][i["LAK"]], 0)     # not in the real bracket
        self.assertGreater(acc["round2"][i["EDM"]], acc["round2"][i["SJS"]])   # leads 2-1 with home ice
        self.assertEqual(sum(acc["cup"]), n)


class BracketTests(unittest.TestCase):
    def games(self):
        gs, gid = [], 100
        def series(home, away, results, start, gtype=3):
            nonlocal gid
            out = []
            homes = [home, home, away, away, home, away, home]
            for k, home_won in enumerate(results):
                h = homes[k]
                a = away if h == home else home
                winner = (home if home_won else away)
                gid += 1
                out.append(game(gid, f"2027-04-{start + k:02d}", h, a,
                                *((3, 1) if winner == h else (1, 3)), gtype=gtype))
            return out
        for home, away in (("COL", "NSH"), ("DAL", "MIN"), ("EDM", "SJS"), ("SEA", "VAN")):
            gs += series(home, away, [True, True, True, True], 10)
        gs += series("COL", "DAL", [True, False], 20)                    # second round, 1-1
        return gs

    def test_series_scores_rounds_and_halves(self):
        sr = playoffs.series(self.games())
        first = {(s["hi"], s["lo"]): s for s in sr if s["round"] == 1}
        self.assertEqual(len(first), 4)
        self.assertEqual(first[("COL", "NSH")]["winner"], "COL")
        two = [s for s in sr if s["round"] == 2]
        self.assertEqual(len(two), 1)
        self.assertEqual((two[0]["hi"], two[0]["wins_hi"], two[0]["wins_lo"], two[0]["winner"]), ("COL", 1, 1, None))
        b = playoffs.first_round(sr, DIVS)
        self.assertEqual(set(b), {"Western"})
        halves = [set(b["Western"][:2]), set(b["Western"][2:])]
        self.assertIn({("COL", "NSH"), ("DAL", "MIN")}, halves)
        self.assertIn({("EDM", "SJS"), ("SEA", "VAN")}, halves)

    def test_replay_does_not_peek_at_later_games(self):
        conn = db.connect(":memory:")
        db.upsert_games(conn, [dict(g, start_utc=g["game_date"] + "T23:00:00Z", state="OFF",
                                    season=20262027) for g in self.games()], "2027-04-01T00:00:00Z")
        for g in self.games():
            conn.execute("UPDATE games SET home_score = ?, away_score = ? WHERE game_id = ?",
                         (g["home_score"], g["away_score"], g["game_id"]))
        sr = playoffs.from_db(conn, 20262027, before="2027-04-12")
        conn.close()
        self.assertEqual(len(sr), 4)                     # no second round yet
        self.assertTrue(all(s["wins_hi"] + s["wins_lo"] == 2 for s in sr))


    def test_live_game_is_not_a_win_yet(self):
        """SEA leads 3-0 and game 4 is on, tied 0-0: still 3-0, not 3-1 to either side."""
        conn = db.connect(":memory:")
        gs = [g for g in self.games() if {g["home"], g["away"]} == {"SEA", "VAN"}]
        db.upsert_games(conn, [dict(g, start_utc=g["game_date"] + "T23:00:00Z", season=20262027,
                                    state="LIVE" if k == 3 else "OFF") for k, g in enumerate(gs)],
                        "2027-04-01T00:00:00Z")
        for k, g in enumerate(gs):
            hs, as_ = (0, 0) if k == 3 else (g["home_score"], g["away_score"])
            conn.execute("UPDATE games SET home_score = ?, away_score = ? WHERE game_id = ?", (hs, as_, g["game_id"]))
        sr = playoffs.from_db(conn, 20262027)
        conn.close()
        self.assertEqual((sr[0]["hi"], sr[0]["wins_hi"], sr[0]["wins_lo"], sr[0]["winner"]), ("SEA", 3, 0, None))


class SchedulerTests(unittest.TestCase):
    def test_season_runs_once_each_morning(self):
        at = lambda s: datetime.fromisoformat(s).astimezone(timezone.utc)
        self.assertTrue(scheduler.season_due(None, at("2026-12-15T03:00:00-05:00"), "quiet"))
        self.assertFalse(scheduler.season_due(None, at("2026-12-15T21:00:00-05:00"), "live"))
        done = {"last_started": "2026-12-15T09:10:00Z", "last_ok": "2026-12-15T09:10:05Z"}   # 4:10 am ET
        self.assertFalse(scheduler.season_due(done, at("2026-12-15T23:00:00-05:00"), "quiet"))
        self.assertFalse(scheduler.season_due(done, at("2026-12-16T03:59:00-05:00"), "quiet"))
        self.assertTrue(scheduler.season_due(done, at("2026-12-16T04:01:00-05:00"), "quiet"))


class TrustLevelTests(unittest.TestCase):
    def test_levels(self):
        self.assertEqual(trust.level(0.02, 0), "High")
        self.assertEqual(trust.level(0.02, 1), "Medium")
        self.assertEqual(trust.level(0.05, 0), "Medium")
        self.assertEqual(trust.level(0.05, 2), "Low")
        self.assertEqual(trust.level(0.08, 0), "Low")

    def test_few_games_is_a_note_not_a_flag(self):
        inputs = {"goalies": {s: {"name": "G", "status": "confirmed", "starts": 50} for s in ("home", "away")},
                  "lineups": {s: {"projected": True, "gtd": [], "missing": []} for s in ("home", "away")},
                  "home": {"games": 4}, "away": {"games": 30}, "scenarios": [{"weight": 1.0, "p_home": 0.55}]}
        t = trust.assess({"p_home": 0.55, "inputs": json.dumps(inputs)}, None, "SEA", "SJS")
        self.assertEqual(t["level"], "High")
        self.assertEqual(t["flags"], [])
        self.assertTrue(any("only 4 games" in n for n in t["notes"]))


class ReportTests(unittest.TestCase):
    def rows(self):
        out = []
        for k in range(200):
            p = 0.3 + 0.4 * (k % 10) / 9
            out.append({"p_home": p, "home_won": int((k * 7919) % 100 < 100 * p), "date": "2026-12-01",
                        "home": "SEA", "away": "SJS", "home_score": 3, "away_score": 2, "how": "REG",
                        "books": 0.5, "level": ("High", "Medium", "Low")[k % 3],
                        "first_level": ("High", "Medium", "Low")[k % 3], "move": 0.01 * (k % 3)})
        return out

    def test_bands_and_calibration(self):
        rows = self.rows()
        b = report.bands(rows)
        self.assertEqual([x["band"] for x in b], ["Toss-up", "Lean", "Favourite", "Strong favourite"])
        self.assertEqual(sum(x["n"] for x in b), len(rows))
        cal = report.calibration(rows)
        self.assertEqual(sum(c["n"] for c in cal), len(rows))
        for c in cal:
            self.assertLessEqual(c["lo"], c["said"])
            self.assertLessEqual(c["said"], c["hi"])

    def test_trust_and_books(self):
        rows = self.rows()
        t = {x["level"]: x for x in report.by_trust(rows)}
        self.assertLess(t["High"]["move"], t["Low"]["move"])
        vb = report.vs_books(rows)
        self.assertEqual(vb["n"], len(rows))
        self.assertGreater(vb["gap_n"], 0)
        up = report.upsets(rows, 3)
        self.assertEqual(len(up), 3)
        self.assertTrue(all(up[0]["winner_p"] <= x["winner_p"] for x in up))


class PageTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        for t, (d, c) in DIVS.items():
            self.conn.execute("INSERT INTO teams (abbrev, name, division, conference) VALUES (?, ?, ?, ?)",
                              (t, f"Team {t}", d, c))
        for day, p in (("2026-12-01", 0.30), ("2026-12-08", 0.25), ("2026-12-15", 0.19)):
            for t in DIVS:
                pp = p if t == "SEA" else 0.5
                self.conn.execute(
                    "INSERT INTO season_odds VALUES (?, 20262027, ?, 10000, 31, 32, 82.4, 74, 91, ?, 0.05, 0.08, "
                    "0.03, 0.01, 0.0, ?)", (day, t, pp, day + "T09:00:00Z"))

    def tearDown(self):
        self.conn.close()

    def test_fmt(self):
        self.assertEqual(standingspage.fmt(0.0), "&lt;0.1%")
        self.assertEqual(standingspage.fmt(0.999), "&gt;99%")
        self.assertEqual(standingspage.fmt(0.19), "19%")
        self.assertEqual(standingspage.fmt(0.059), "5.9%")
        self.assertEqual(standingspage.short("Vegas Golden Knights"), "Golden Knights")
        self.assertEqual(standingspage.short("Seattle Kraken"), "Kraken")

    def test_standings_page(self):
        html = standingspage.standings_page(self.conn)
        self.assertLess(html.index("Pacific Division"), html.index("Central Division"))
        self.assertLess(html.index("Western Conference"), html.index("Eastern Conference"))
        self.assertIn("Team SEA", html)
        self.assertIn("▼ 6", html)                  # SEA: 25% on 8 Dec -> 19% on 15 Dec
        self.assertIn('card odds-chart', html)
        self.assertNotIn("<h2>Playoffs</h2>", html)  # no bracket before the playoffs

    def test_featured_line_and_team_section(self):
        line = standingspage.featured_line(self.conn, "SEA")
        self.assertIn("Playoffs <b>19%</b>", line)
        self.assertIn("down 6 this week", line)
        sec = standingspage.team_section(self.conn, "SEA", "Seattle Kraken")
        self.assertIn("Season odds", sec)

    def test_bracket_in_the_playoffs(self):
        g = BracketTests().games()
        db.upsert_games(self.conn, [dict(x, start_utc=x["game_date"] + "T23:00:00Z", state="OFF") for x in g],
                        "2027-04-01T00:00:00Z")
        for x in g:
            self.conn.execute("UPDATE games SET home_score = ?, away_score = ? WHERE game_id = ?",
                              (x["home_score"], x["away_score"], x["game_id"]))
        html = standingspage.standings_page(self.conn)
        self.assertIn("<h2>Playoffs</h2>", html)
        self.assertIn("won 4–0", html)
        self.assertIn("Game 3 next", html)
        line = standingspage.featured_line(self.conn, "SEA")
        self.assertIn("beat VAN 4–0", line)

    def test_report_page_with_nothing_yet(self):
        saved = report.REPLAY_PATH
        report.REPLAY_PATH = report.config.DATA_DIR / "does-not-exist.json"
        try:
            html = reportpage.report_page(self.conn)
        finally:
            report.REPLAY_PATH = saved
        self.assertIn("Report card", html)
        self.assertIn("Too few games to judge yet", html)


if __name__ == "__main__":
    unittest.main()
