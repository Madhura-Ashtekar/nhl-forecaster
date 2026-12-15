"""Tests for M3: the in-game timeline (penalties, strength), the live win chance, the
live poller and the Game screen.

Run with: python3 -I run.py selftest
"""
import json
import unittest
from datetime import datetime, timezone

from nhlf import db, ingame, jobs, live

HOME, AWAY = 10, 24


def ev(i, per, clock, kind, team=None, code="1551", **details):
    d = dict(details)
    if team is not None:
        d["eventOwnerTeamId"] = HOME if team == "home" else AWAY
    return {"eventId": i, "typeDescKey": kind, "periodDescriptor": {"number": per},
            "timeInPeriod": clock, "situationCode": code, "details": d}


def pbp(plays, state="OFF", home=None, away=None, game_id=2026020999, clock=None, period=3):
    hs = home if home is not None else sum(1 for p in plays if p["typeDescKey"] == "goal"
                                            and p["details"].get("eventOwnerTeamId") == HOME)
    as_ = away if away is not None else sum(1 for p in plays if p["typeDescKey"] == "goal"
                                            and p["details"].get("eventOwnerTeamId") == AWAY)
    return {"id": game_id, "season": 20262027, "gameType": 2, "gameState": state,
            "homeTeam": {"id": HOME, "abbrev": "TOR", "score": hs}, "awayTeam": {"id": AWAY, "abbrev": "ANA", "score": as_},
            "periodDescriptor": {"number": period}, "clock": clock or {"timeRemaining": "00:00", "secondsRemaining": 0},
            "plays": plays, "rosterSpots": []}


def penalty(i, per, clock, team, minutes=2, code="MIN"):
    return ev(i, per, clock, "penalty", team, typeCode=code, duration=minutes, descKey="tripping")


def goal(i, per, clock, team, h, a, code="1551", goalie=None):
    d = {"homeScore": h, "awayScore": a}
    if goalie:
        d["goalieInNetId"] = goalie
    return ev(i, per, clock, "goal", team, code=code, **d)


def flat_factors(sigma=0.0) -> live.Factors:
    """Goals come at the same rate all game, with typical strength effects."""
    n = ingame.REG_SECONDS // live.BUCKET
    return live.Factors(
        by_time={d: [1.0] * n for d in range(-live.CAP, live.CAP + 1)},
        strength={"5,5,1,1": 0.9, "5,4,1,1": 2.6, "4,5,1,1": 0.35, "5,3,1,1": 6.3, "3,5,1,1": 0.1,
                  "4,4,1,1": 1.0, "5,5,0,1": 2.8, "5,5,1,0": 7.3},
        ot_home=0.5, playoff_ot=0.9, games=0, seasons=[], ot_a=0.0, ot_b=0.9, sigma=sigma)


def replay_state(plays, upto=None):
    tr = ingame.Tracker(HOME)
    for p in plays:
        tr.play(p)
    if upto is not None:
        tr.advance(upto)
    return tr.state


class TrackerTests(unittest.TestCase):
    def test_minor_runs_two_minutes(self):
        s = replay_state([penalty(1, 1, "05:00", "home")], upto=360)
        self.assertEqual((s.home_skaters, s.away_skaters), (4, 5))
        self.assertEqual(s.pp_left("home"), 60)
        self.assertEqual(s.segments(), [(420, 4, 5)])
        s = replay_state([penalty(1, 1, "05:00", "home")], upto=421)
        self.assertEqual((s.home_skaters, s.away_skaters), (5, 5))

    def test_power_play_goal_ends_a_minor_but_not_a_major(self):
        s = replay_state([penalty(1, 1, "05:00", "home"), goal(2, 1, "05:30", "away", 0, 1, code="1541")])
        self.assertEqual((s.home_skaters, s.away_skaters), (5, 5))
        s = replay_state([penalty(1, 1, "05:00", "home", 5, "MAJ"), goal(2, 1, "05:30", "away", 0, 1, code="1541")])
        self.assertEqual((s.home_skaters, s.away_skaters), (4, 5))

    def test_double_minor_loses_one_half_on_a_goal(self):
        s = replay_state([penalty(1, 1, "05:00", "home", 4), goal(2, 1, "05:30", "away", 0, 1, code="1541")])
        self.assertEqual(s.home_skaters, 4)
        self.assertEqual(s.pp_left("home"), 120)

    def test_five_on_three_then_five_on_four(self):
        s = replay_state([penalty(1, 2, "16:36", "home"), penalty(2, 2, "16:40", "home")], upto=2200)
        self.assertEqual((s.home_skaters, s.away_skaters), (3, 5))
        self.assertEqual(s.segments(), [(2316, 3, 5), (2320, 4, 5)])

    def test_third_penalty_waits_its_turn(self):
        s = replay_state([penalty(1, 1, "05:00", "home"), penalty(2, 1, "05:10", "home"),
                          penalty(3, 1, "05:20", "home")], upto=330)
        self.assertEqual(s.home_skaters, 3)
        starts = sorted(p.start for p in s.penalties)
        self.assertEqual(starts, [300, 310, 420])   # the third starts when the first ends

    def test_coincidental_minors(self):
        s = replay_state([penalty(1, 1, "05:00", "home"), penalty(2, 1, "05:00", "away")], upto=310)
        self.assertEqual((s.home_skaters, s.away_skaters), (4, 4))   # one each at full strength: 4-on-4
        s = replay_state([penalty(1, 1, "05:00", "home"), penalty(2, 1, "05:00", "home"),
                          penalty(3, 1, "05:00", "away"), penalty(4, 1, "05:00", "away")], upto=310)
        self.assertEqual((s.home_skaters, s.away_skaters), (5, 5))   # two each: no effect on the ice

    def test_extract(self):
        plays = [ev(1, 1, "00:00", "period-start"), penalty(2, 1, "05:00", "home"),
                 goal(3, 1, "05:30", "away", 0, 1, code="1541"), goal(4, 3, "19:30", "away", 0, 2, code="1560"),
                 ev(5, 3, "20:00", "game-end")]
        x = ingame.extract(pbp(plays))
        self.assertEqual(x["home_won"], 0)
        self.assertEqual(x["reg_diff"], -2)
        self.assertEqual([g[:3] for g in x["goals"]], [[330, 0, 0], [3570, 0, -1]])
        self.assertEqual(x["goals"][1][5:], [0, 1])   # the second goal went into an empty net
        self.assertIn([300, 330, 0, 4, 5, 1, 1], x["segments"])
        self.assertEqual(len(x["snapshots"]), 60)
        self.assertEqual(x["snapshots"][5][4], [[420, 4, 5]])


class LiveModelTests(unittest.TestCase):
    def setUp(self):
        self.fx = flat_factors()
        self.game = live.Game(self.fx, 3.0, 3.0, 0.5)

    def test_end_of_regulation(self):
        self.assertEqual(self.game.value(3600, 1), 1.0)
        self.assertEqual(self.game.value(3600, -1), 0.0)
        self.assertEqual(self.game.value(3600, 0), 0.5)
        self.assertAlmostEqual(self.game.value(0, 0), 0.5, places=6)

    def test_leads_matter_more_as_time_runs_out(self):
        self.assertLess(self.game.value(1200, 1), self.game.value(3000, 1))
        self.assertLess(self.game.value(3000, 1), self.game.value(3000, 2))
        self.assertGreater(self.game.value(3000, -1), 0.0)

    def test_stronger_team(self):
        strong = live.Game(self.fx, 3.5, 2.5, live.ot_chance(self.fx, 3.5, 2.5))
        self.assertGreater(strong.value(0, 0), 0.6)
        self.assertGreater(strong.p_ot, 0.5)

    def test_five_on_three_moves_it_before_any_goal(self):
        base = self.game.value(2200, -1)
        pp = self.game.win(2200, -1, [(2316, 3, 5), (2320, 4, 5)])
        self.assertLess(pp, base - 0.03)
        home_pp = self.game.win(2200, -1, [(2320, 5, 4)])
        self.assertGreater(home_pp, base)

    def test_pulled_goalie(self):
        late = self.game.win(3500, -1, (), home_goalie=False)
        self.assertGreater(late, self.game.value(3500, -1))
        # earlier in the game a goalie out is a delayed penalty: no effect
        self.assertEqual(self.game.win(2600, -1, (), home_goalie=False), self.game.value(2600, -1))

    def test_blend(self):
        self.assertAlmostEqual(live.Blend(self.fx, 3.2, 2.8, sigma=0.0).value(1800, 1),
                               live.Game(self.fx, 3.2, 2.8, live.ot_chance(self.fx, 3.2, 2.8)).value(1800, 1))
        sure = live.Blend(self.fx, 3.6, 2.4, sigma=0.0).value(0, 0)
        unsure = live.Blend(self.fx, 3.6, 2.4, sigma=0.3).value(0, 0)
        self.assertLess(unsure, sure)   # uncertainty pulls the favourite back toward even

    def test_fit_overtime(self):
        rows = [(0.2, 1)] * 60 + [(0.2, 0)] * 40 + [(-0.2, 1)] * 40 + [(-0.2, 0)] * 60
        a, b = live.fit_overtime(rows)
        self.assertAlmostEqual(a, 0.0, places=6)
        self.assertGreater(b, 1.0)


def anaheim_toronto_like():
    """Toronto (home) scores first, Anaheim scores twice, a 5-on-3, Anaheim scores on it,
    Toronto ties it 3-3, Anaheim wins it late."""
    return [ev(1, 1, "00:00", "period-start"),
            goal(2, 1, "19:11", "home", 1, 0), goal(3, 1, "19:34", "away", 1, 1),
            goal(4, 2, "00:35", "away", 1, 2),
            penalty(5, 2, "16:36", "home"), penalty(6, 2, "16:40", "home"),
            goal(7, 2, "18:26", "away", 1, 3, code="1531"),
            goal(8, 3, "07:43", "home", 2, 3), goal(9, 3, "09:35", "home", 3, 3),
            goal(10, 3, "13:51", "away", 3, 4),
            ev(11, 3, "19:13", "shot-on-goal", "home", code="1560", goalieInNetId=99),
            ev(12, 3, "20:00", "game-end", code="1560")]


class CurveTests(unittest.TestCase):
    def setUp(self):
        self.fx = flat_factors()
        self.inputs = {"lam_home": 3.3, "lam_away": 3.2, "p_ot_home": 0.5}

    def test_reacts_to_each_moment(self):
        c = live.curve(pbp(anaheim_toronto_like()), self.inputs, self.fx)
        goals = [m for m in c["marks"] if m["type"] == "goal"]
        p = [m["p_home"] for m in goals]
        self.assertGreater(p[0], 0.6)                    # Toronto first
        self.assertLess(p[2], 0.4)                       # 2-1 Anaheim
        self.assertLess(p[3], p[2] - 0.1)                # 3-1 on the 5-on-3
        self.assertAlmostEqual(p[5], 0.5, delta=0.06)    # 3-3: back near even
        self.assertLess(p[6], 0.2)                       # 4-3 Anaheim with 6 minutes left
        pts = dict(c["points"])
        self.assertLess(pts[2200], pts[2190] - 0.02)     # the 5-on-3 moves it before the goal
        self.assertEqual(c["points"][-1], (3600, 0.0))   # final
        self.assertIn((2200, 2306, "away", 2), c["power_plays"])
        self.assertTrue(any(m["type"] == "pull" for m in c["marks"]))

    def test_chance_at_a_logged_moment(self):
        game = pbp(anaheim_toronto_like())
        m = live.chance_at(game, self.inputs, self.fx, 2, "03:30")    # 2-1 Anaheim, just before the 5-on-3
        self.assertEqual((m["t"], m["away_score"], m["home_score"]), (2190, 2, 1))
        during = live.chance_at(game, self.inputs, self.fx, 2, "03:10")
        self.assertLess(during["p_home"], m["p_home"] - 0.03)
        self.assertEqual(live.chance_at(game, self.inputs, self.fx, 3, "06:09")["away_score"], 4)  # the 13:51 goal
        self.assertIsNone(live.chance_at(game, self.inputs, self.fx, 3, "00:00"))   # over
        self.assertIsNone(live.chance_at(game, self.inputs, self.fx, 3, "bad"))

    def test_now_state_during_a_game(self):
        plays = anaheim_toronto_like()[:5]  # 2-1 Anaheim early in the 2nd, then a Toronto penalty
        cur = live.now_state(pbp(plays, state="LIVE", clock={"timeRemaining": "03:00", "secondsRemaining": 180},
                                 period=2), self.inputs, self.fx)
        self.assertEqual(cur["t"], 1200 + 1020)
        self.assertEqual((cur["away_score"], cur["home_score"]), (2, 1))
        self.assertEqual(cur["pp_side"], "away")
        self.assertEqual(cur["pp_left"], 1200 + 996 + 120 - 2220)
        self.assertGreater(cur["p_home_if_home_next"], cur["p_home"])
        self.assertLess(cur["p_home_if_away_next"], cur["p_home"])
        self.assertFalse(cur["final"])


class PollerTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.upsert_games(self.conn, [{"game_id": 2026020999, "season": 20262027, "game_type": 2,
                                     "game_date": "2026-12-14", "start_utc": "2026-12-15T00:00:00Z",
                                     "away": "ANA", "home": "TOR", "state": "LIVE"}], "2026-12-14T00:00:00Z")
        db.observe(self.conn, "predictions", {"game_id": 2026020999, "model": "m2"},
                   {"p_home": 0.52, "p_home_reg": 0.4, "p_away_reg": 0.38, "p_ot": 0.22,
                    "lam_home": 3.3, "lam_away": 3.2}, {"inputs": None}, "2026-12-14T20:00:00Z")
        self.saved = (jobs.http.fetch, jobs.util.write_atomic, live.load_factors)
        self.feed = pbp(anaheim_toronto_like()[:5], state="LIVE", period=2,
                        clock={"timeRemaining": "03:00", "secondsRemaining": 180})
        jobs.http.fetch = lambda url, **kw: json.dumps(self.feed).encode()
        jobs.util.write_atomic = lambda path, data: None
        live.load_factors = lambda: flat_factors()

    def tearDown(self):
        jobs.http.fetch, jobs.util.write_atomic, live.load_factors = self.saved

    def test_poll_records_state_and_events(self):
        row = self.conn.execute("SELECT * FROM games").fetchone()
        cur = jobs.poll_game(self.conn, row, flat_factors())
        self.assertEqual((cur["away_score"], cur["home_score"]), (2, 1))
        states = self.conn.execute("SELECT * FROM live_states").fetchall()
        self.assertEqual(len(states), 1)
        kinds = [r["kind"] for r in self.conn.execute("SELECT kind FROM live_events ORDER BY t")]
        self.assertEqual(kinds, ["goal", "goal", "goal", "penalty"])
        # nothing changed: no new state row; the game row has the live score
        jobs.poll_game(self.conn, row, flat_factors())
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM live_states").fetchone()[0], 1)
        g = self.conn.execute("SELECT * FROM games").fetchone()
        self.assertEqual((g["away_score"], g["home_score"], g["period"]), (2, 1, 2))

    def test_page(self):
        from nhlf import gamepage, web
        saved = gamepage.load_pbp, gamepage.factors
        gamepage.load_pbp = lambda g: (pbp(anaheim_toronto_like()), "archive", 0.0)
        gamepage.factors = lambda: flat_factors()
        try:
            self.conn.execute("UPDATE games SET state = 'OFF', away_score = 4, home_score = 3")
            self.conn.execute("INSERT INTO teams (abbrev, name) VALUES ('TOR', 'Toronto Maple Leafs'), ('ANA', 'Anaheim Ducks')")
            page = gamepage.game_page(self.conn, 2026020999, datetime(2026, 12, 15, 6, tzinfo=timezone.utc))
        finally:
            gamepage.load_pbp, gamepage.factors = saved
        self.assertIn("Anaheim Ducks @ Toronto Maple Leafs", page)
        self.assertIn("Won", page)
        self.assertIn('id="gdata"', page)
        self.assertIn("Goal ANA", page)
        self.assertIn("Penalty TOR", page)
        self.assertIn("TOR pulls the goalie", page)
        self.assertNotIn("data-refresh=", page)   # a finished game doesn't refresh itself
        self.assertIsNone(gamepage.game_page(self.conn, 1))

    def test_bookmakers_live_price(self):
        from nhlf import gamepage
        now = datetime(2026, 12, 15, 1, tzinfo=timezone.utc)
        for side, value, seen in (("away", -150, "2026-12-15T00:58:00Z"), ("home", 130, "2026-12-15T00:59:30Z")):
            self.conn.execute("INSERT INTO odds (game_id, side, team, market, value, partner, game_state, "
                              "first_seen, last_seen) VALUES (2026020999, ?, ?, 'MONEY_LINE_2_WAY', ?, "
                              "'DraftKings', 'LIVE', ?, ?)", (side, side.upper(), value, seen, seen))
        bk = gamepage.books_now(self.conn, 2026020999, now)
        self.assertAlmostEqual(bk["p_home"], (100 / 230) / (100 / 230 + 150 / 250), places=6)
        self.assertEqual(bk["partner"], "DraftKings")
        self.assertIsNone(gamepage.books_now(self.conn, 2026020999, datetime(2026, 12, 15, 2, tzinfo=timezone.utc)))

    def test_tonight_card_shows_live_chance(self):
        from nhlf import web
        row = self.conn.execute("SELECT * FROM games").fetchone()
        jobs.poll_game(self.conn, row, flat_factors())
        page = web.tonight_page(self.conn, datetime(2026, 12, 14).date(), datetime(2026, 12, 15, 1, tzinfo=timezone.utc))
        self.assertIn("Live chance: ANA", page)
        self.assertIn('href="/game?id=2026020999"', page)


class StayTests(unittest.TestCase):
    """The background tick stays a minute at a time while a game is on."""

    def run_stay(self, games_on, stamps, phase="live"):
        from nhlf import scheduler
        calls = []
        saved = scheduler._tick, scheduler.jobs.games_on, scheduler.time.sleep, scheduler._code_stamp
        scheduler._tick = lambda conn, until: (calls.append(until), (f"phase={phase}; ran: live", phase))[1]
        scheduler.jobs.games_on = lambda conn, now: [1] if games_on.pop(0) else []
        scheduler.time.sleep = lambda s: None
        scheduler._code_stamp = lambda: stamps.pop(0) if len(stamps) > 1 else stamps[0]
        scheduler.log.disabled = True   # keep the test out of the real job log
        try:
            return scheduler._stay(None), len(calls)
        finally:
            scheduler._tick, scheduler.jobs.games_on, scheduler.time.sleep, scheduler._code_stamp = saved
            scheduler.log.disabled = False

    def test_stays_until_no_game_is_on(self):
        out, n = self.run_stay([True, True, False], [1.0])
        self.assertEqual(n, 3)
        self.assertEqual(out, "phase=live; ran: live")

    def test_hands_back_when_the_code_changes(self):
        out, n = self.run_stay([True, True, True], [1.0, 2.0])
        self.assertEqual(n, 1)
        self.assertIn("code changed", out)

    def test_one_pass_when_nothing_is_live(self):
        out, n = self.run_stay([True], [1.0], phase="pregame")
        self.assertEqual(n, 1)


if __name__ == "__main__":
    unittest.main()
