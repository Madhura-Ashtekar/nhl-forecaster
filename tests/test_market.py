"""Tests for the Kalshi market prices and the model-vs-market comparison.

Run with: python3 -I run.py selftest
"""
import json
import math
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from nhlf import backtest, db, marketcheck, rolling
from nhlf.sources import kalshi


def market(ticker, status="finalized"):
    return {"ticker": ticker, "event_ticker": ticker.rsplit("-", 1)[0], "status": status}


def candle(ts, bid, ask, last=None, volume=10):
    return {"end_period_ts": ts, "yes_bid": {"close": None if bid is None else f"{bid:.4f}"},
            "yes_ask": {"close": None if ask is None else f"{ask:.4f}"},
            "price": {"close": None if last is None else f"{last:.4f}"}, "volume": f"{volume:.2f}"}


class KalshiParsingTests(unittest.TestCase):
    def test_event_date_and_team_codes(self):
        self.assertEqual(kalshi.event_date("KXNHLGAME-26DEC14VANSJ"), "2026-12-14")
        self.assertEqual(kalshi.event_date("KXNHLGAME-25OCT07CHIFLA"), "2025-10-07")
        self.assertIsNone(kalshi.event_date("KXNHLGAME-BAD"))
        self.assertEqual(kalshi.team(market("KXNHLGAME-26DEC14VANSJ-SJ")), "SJS")
        self.assertEqual(kalshi.team(market("KXNHLGAME-26DEC14VANSJ-VAN")), "VAN")
        self.assertEqual({kalshi.team(market(f"X-1-{c}")) for c in ("LA", "NJ", "TB")}, {"LAK", "NJD", "TBL"})

    def test_events_need_two_teams_and_match_by_date_and_teams(self):
        ms = [market("KXNHLGAME-26DEC14VANSJ-VAN"), market("KXNHLGAME-26DEC14VANSJ-SJ"),
              market("KXNHLGAME-26DEC15SEANSH-SEA")]  # the other side is missing
        evs = kalshi.events(ms)
        self.assertEqual(list(evs), ["KXNHLGAME-26DEC14VANSJ"])
        games = [{"game_id": 1, "game_date": "2026-12-14", "home": "SJS", "away": "VAN", "game_type": 2,
                  "start_utc": "2026-12-15T03:00:00Z"},
                 {"game_id": 2, "game_date": "2026-12-13", "home": "SJS", "away": "VAN", "game_type": 2,
                  "start_utc": "2026-12-14T03:00:00Z"},
                 {"game_id": 3, "game_date": "2026-12-14", "home": "SJS", "away": "VAN", "game_type": 1,
                  "start_utc": "2026-12-15T03:00:00Z"}]  # preseason: never matched
        pairs = kalshi.match(evs, games)  # the preseason game comes last: it must not win the key
        self.assertEqual([g["game_id"] for g, _ in pairs], [1])

    def test_price_at_uses_last_finished_candle_and_skips_thin_books(self):
        start = datetime(2026, 12, 15, 3, tzinfo=timezone.utc).timestamp()
        cs = [candle(start - 7200, .40, .42), candle(start - 3600, .44, .46, last=.45), candle(start, .90, .99)]
        p = kalshi.price_at(cs, datetime.fromtimestamp(start - 1800, timezone.utc))
        self.assertAlmostEqual(p["mid"], .45)
        self.assertEqual(p["at_utc"], "2026-12-15T02:00:00Z")
        self.assertIsNone(kalshi.price_at(cs, datetime.fromtimestamp(start - 10000, timezone.utc)))
        wide = [candle(start - 3600, .30, .45)]
        self.assertIsNone(kalshi.price_at(wide, datetime.fromtimestamp(start, timezone.utc)))
        empty = [candle(start - 3600, 0, 1)]
        self.assertIsNone(kalshi.price_at(empty, datetime.fromtimestamp(start, timezone.utc)))
        missing = [candle(start - 3600, None, .5)]
        self.assertIsNone(kalshi.price_at(missing, datetime.fromtimestamp(start, timezone.utc)))

    def test_price_at_reads_the_regular_endpoints_field_names(self):
        start = datetime(2026, 12, 15, 3, tzinfo=timezone.utc).timestamp()
        cs = [{"end_period_ts": start - 3600, "yes_bid": {"close_dollars": "0.6300"},
               "yes_ask": {"close_dollars": "0.6400"}, "price": {"close_dollars": "0.6400"}, "volume_fp": "301.5"}]
        p = kalshi.price_at(cs, datetime.fromtimestamp(start, timezone.utc))
        self.assertAlmostEqual(p["mid"], .635)
        self.assertEqual((p["last"], p["volume"]), (.64, 301.5))

    def test_price_table_exists(self):
        conn = db.connect(":memory:")
        conn.execute("INSERT INTO market_prices (game_id, source, moment, p_home) VALUES (1, 'kalshi', 'close', .5)")
        conn.execute("INSERT OR REPLACE INTO market_prices (game_id, source, moment, p_home) "
                     "VALUES (1, 'kalshi', 'close', .6)")
        self.assertEqual(conn.execute("SELECT count(*), max(p_home) FROM market_prices").fetchone()[:], (1, .6))


class LiveQuoteTests(unittest.TestCase):
    def test_quote_is_the_middle_and_skips_thin_books(self):
        self.assertEqual(kalshi.quote({"yes_bid_dollars": "0.6600", "yes_ask_dollars": "0.6700"})["p_home"], .665)
        self.assertIsNone(kalshi.quote({"yes_bid_dollars": "0.0000", "yes_ask_dollars": "1.0000"}))
        self.assertIsNone(kalshi.quote({"yes_bid_dollars": "0.4000", "yes_ask_dollars": "0.6000"}))
        self.assertIsNone(kalshi.quote({}))

    def test_card_uses_the_last_quote_before_puck_drop_then_the_close(self):
        from nhlf import web
        conn = db.connect(":memory:")
        for when, p in (("2026-12-15T20:00:00Z", .60), ("2026-12-15T23:30:00Z", .62), ("2026-12-16T00:30:00Z", .90)):
            db.observe(conn, "market_quotes", {"game_id": 7, "source": "kalshi"}, {"p_home": p}, {}, when)
        later = datetime(2026, 12, 16, 1, tzinfo=timezone.utc)
        self.assertEqual(web.kalshi_price(conn, 7, "2026-12-16T00:00:00Z", later), .62)
        self.assertIsNone(web.kalshi_price(conn, 8, "2026-12-16T00:00:00Z", later))
        # once the closing price is read back, it wins over the last live price
        db.observe(conn, "market_quotes", {"game_id": 8, "source": "kalshi"}, {"p_home": .7}, {},
                   "2026-12-15T23:00:00Z")
        conn.execute("INSERT INTO market_prices (game_id, source, moment, p_home) VALUES (8, 'kalshi', 'close', .4)")
        self.assertEqual(web.kalshi_price(conn, 8, "2026-12-16T00:00:00Z", later), .4)
        # a live price last seen hours ago (the Mac slept) isn't shown
        db.observe(conn, "market_quotes", {"game_id": 9, "source": "kalshi"}, {"p_home": .55}, {},
                   "2026-12-15T18:00:00Z")
        self.assertIsNone(web.kalshi_price(conn, 9, "2026-12-16T02:00:00Z", later))
        self.assertEqual(web.kalshi_price(conn, 9, "2026-12-16T02:00:00Z",
                                          datetime(2026, 12, 15, 19, tzinfo=timezone.utc)), .55)


class BlendTests(unittest.TestCase):
    def test_blend_endpoints_and_middle(self):
        self.assertAlmostEqual(marketcheck.blend(.6, .4, 0), .6)
        self.assertAlmostEqual(marketcheck.blend(.6, .4, 1), .4)
        self.assertAlmostEqual(marketcheck.blend(.6, .4, .5), .5)
        mid = marketcheck.blend(.7, .5, .5)
        self.assertTrue(.5 < mid < .7)

    def test_best_weight_finds_the_better_source(self):
        # the model knows the answer, the market says 50%: all weight on the model
        rs = [{"hw": i % 2, "market": .5, "model": .8 if i % 2 else .2} for i in range(40)]
        self.assertEqual(marketcheck.best_weight(rs), 1.0)
        rs = [dict(r, market=r["model"], model=.5) for r in rs]
        self.assertEqual(marketcheck.best_weight(rs), 0.0)

    def test_paired_difference(self):
        rs = [{"hw": 1, "a": .6, "b": .5}, {"hw": 0, "a": .4, "b": .5}]
        d, se = marketcheck.paired(rs, "a", "b")
        self.assertAlmostEqual(d, -math.log(.6) + math.log(.5))
        self.assertAlmostEqual(se, 0)


class MarketTaughtPickTests(unittest.TestCase):
    def rows(self):
        # two seasons; variant "close" always sits on the market's price, BASE is 10 points off
        out = []
        for s, n in ((20252026, 600), (20262027, 100)):
            for i in range(n):
                q = .4 + .2 * (i % 2)
                out.append({"game_id": s * 10000 + i, "season": s, "hw": i % 2,
                            rolling.BASE: q + .1, "close": q})
        return out, {r["game_id"]: (.4 + .2 * (r["game_id"] % 2)) for r in out}

    def test_picks_the_variant_closest_to_the_market_on_earlier_seasons(self):
        rows, prices = self.rows()
        ms = rolling.market_scores(rows, prices, [rolling.BASE, "close"])
        self.assertEqual(ms[(20252026, rolling.BASE)][1], 600)
        self.assertIsNone(rolling.market_pick(ms, [rolling.BASE, "close"], 20252026))  # nothing before it
        self.assertEqual(rolling.market_pick(ms, [rolling.BASE, "close"], 20262027), "close")
        # 2026-27 has too few priced games to teach 2027-28 on its own, but 2025-26 still counts
        self.assertEqual(rolling.market_pick(ms, [rolling.BASE, "close"], 20272028), "close")
        small = {k: v for k, v in ms.items() if k[0] == 20262027}
        self.assertIsNone(rolling.market_pick(small, [rolling.BASE, "close"], 20272028))

    def test_each_past_season_gets_its_own_settings(self):
        saved = backtest.PARAMS_PATH
        with tempfile.TemporaryDirectory() as d:
            backtest.PARAMS_PATH = Path(d) / "p.json"
            try:
                backtest.PARAMS_PATH.write_text(json.dumps({"season_pick": {
                    "season": 20262027, "variant": "home 0.07", "changes": {"home": 0.07},
                    "past": {"20252026": {"variant": "luck", "changes": {"luck_c": 0.1}}}}}))
                got = marketcheck.season_settings([20252026, 20262027, 20272028])
                self.assertEqual(got[20252026], ("luck", {"luck_c": 0.1}))
                self.assertEqual(got[20262027], ("home 0.07", {"home": 0.07}))
                self.assertEqual(got[20272028], ("home 0.07", {"home": 0.07}))
            finally:
                backtest.PARAMS_PATH = saved


class OpeningTests(unittest.TestCase):
    def test_new_season_moves_net_rating_part_way_to_the_market(self):
        from nhlf import model
        targets = {"20262027": {"SJS": 0.2, "PIT": -0.2}}

        def built(open_w):  # ratings off-centre, and a summer carry below 1, so centring does work
            m = model.TeamModel(model.M2Params(carry=0.8, open_w=open_w, opening=targets))
            for t, a, d in (("SJS", -0.1, 0.1), ("PIT", 0.1, -0.1), ("SEA", 0.06, 0.0)):
                m._team(t)
                m.att[t], m.dfn[t] = a, d
            return m

        off, on = built(0.0), built(0.5)
        off.new_season(20262027)
        on.new_season(20262027)
        net = lambda m, t: m.att[t] - m.dfn[t]
        self.assertAlmostEqual(net(off, "SJS"), -0.176)   # centred and carried, nothing else
        self.assertAlmostEqual(net(off, "SEA"), 0.032)
        for t in ("SJS", "PIT"):                           # half way from the carried rating
            self.assertAlmostEqual(net(on, t), net(off, t) + 0.5 * (targets["20262027"][t] - net(off, t)))
        self.assertAlmostEqual(net(on, "SEA"), net(off, "SEA"))   # not in the market's list: untouched
        self.assertAlmostEqual(on.att["SJS"] + on.dfn["SJS"], off.att["SJS"] + off.dfn["SJS"])  # split evenly
        other = built(0.5)
        other.new_season(20252026)  # no prices for that season
        self.assertAlmostEqual(net(other, "SJS"), net(off, "SJS"))

    def test_market_strengths_keep_each_teams_own_offset(self):
        from nhlf import preseason
        s = {"A": 0.1, "B": 0.0, "C": -0.1, "D": 0.05}
        e = {"A": 0.0, "B": 0.3, "C": -0.2, "D": 0.1}   # what divisions, schedule, injuries do to the sims
        sim = {t: preseason._sig(10 * s[t] + e[t]) for t in s}
        mkt = dict(sim, C=preseason._sig(preseason._logit(sim["C"]) + 0.5))   # the market likes C more
        got, beta = preseason.invert(s, sim, mkt)
        _, slope = preseason.fit_line(list(s.values()), [preseason._logit(sim[t]) for t in s])
        self.assertAlmostEqual(beta, 1 / slope)
        self.assertAlmostEqual(got["A"] - got["B"], s["A"] - s["B"])   # agreed: gap kept, offset ignored
        self.assertAlmostEqual(got["A"] - got["D"], s["A"] - s["D"])
        self.assertAlmostEqual(got["C"] - got["A"], s["C"] - s["A"] + beta * 0.5)
        self.assertAlmostEqual(sum(got.values()), sum(s.values()))     # centred on the model's average

    def test_unknown_lineup_can_count_as_the_usual_one(self):
        from nhlf import model
        m = model.M2Model(model.M2Params())
        m.values = {1: 1.0}
        m.usual_strength = lambda t: 10.0
        m.recent_strength = lambda t: 7.0      # recent regulars weaker: last spring's injuries
        self.assertAlmostEqual(m.lineup_delta("FLA", None), -3.0)
        m.unknown_lineup_is_usual = True
        self.assertEqual(m.lineup_delta("FLA", None), 0.0)
        self.assertNotEqual(m.lineup_delta("FLA", [1]), 0.0)   # a known lineup still counts

    def test_price_moment_is_before_any_opener(self):
        from nhlf import preseason
        self.assertEqual(preseason.price_moment("2026-09-29", "2026-09-29T23:00:00Z").hour, 12)
        self.assertEqual(preseason.price_moment("2024-10-04", "2024-10-04T17:00:00Z").hour, 12)  # Prague
        self.assertEqual(preseason.price_moment("2027-10-01", "2027-10-01T10:00:00Z").hour, 9)   # an Asian opener
        self.assertEqual(preseason.price_moment("2026-09-29").hour, 12)

    def test_incomplete_prices_are_noted_and_retried_for_a_week(self):
        from datetime import datetime, timezone
        from nhlf import db, preseason
        conn = db.connect(":memory:")
        db.upsert_games(conn, [{"game_id": 1, "season": 20262027, "game_type": 2, "game_date": "2026-09-29",
                                "start_utc": "2026-09-29T23:00:00Z", "away": "SEA", "home": "SJS", "state": "FUT",
                                "away_score": None, "home_score": None, "period": None, "clock": None,
                                "last_period_type": None}], "2026-09-01T00:00:00Z")
        calls = []
        saved = backtest.OPENING_PATH, preseason.fetch_prices, preseason.season.divisions_now
        at = lambda s: datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            backtest.OPENING_PATH = Path(d) / "o.json"
            preseason.fetch_prices = lambda s, when, opts=None: calls.append(when) or {"SJS": {"prev": 0.5}}
            preseason.season.divisions_now = lambda c: {"SJS": "P", "SEA": "P"}
            try:
                self.assertIn("up to date", preseason.update(conn, at("2026-09-29T11:00"), log=lambda *_: None))
                self.assertEqual(calls, [])                                   # before the price moment
                self.assertIn("skipped", preseason.update(conn, at("2026-09-29T13:00"), log=lambda *_: None))
                self.assertEqual(calls, [at("2026-09-29T12:00")])
                self.assertNotIn("teams", json.loads(backtest.OPENING_PATH.read_text())["20262027"])
                self.assertEqual(backtest.load_opening(), {})                 # a skip opens nothing
                preseason.update(conn, at("2026-09-29T15:00"), log=lambda *_: None)
                self.assertEqual(len(calls), 1)                               # not again so soon
                preseason.update(conn, at("2026-09-29T19:30"), log=lambda *_: None)
                self.assertEqual(len(calls), 2)                               # 6 hours on: again
                preseason.update(conn, at("2026-10-08T12:00"), log=lambda *_: None)
                self.assertEqual(len(calls), 2)                               # after a week: left alone
            finally:
                backtest.OPENING_PATH, preseason.fetch_prices, preseason.season.divisions_now = saved
                conn.close()

    def test_prices_to_chances(self):
        from nhlf import preseason
        self.assertEqual(preseason.event_ticker(20262027), "KXNHLPLAYOFF-27")
        self.assertAlmostEqual(preseason.chance({"bid": .55, "ask": .60, "prev": .5}), .575)
        self.assertEqual(preseason.chance({"bid": .05, "ask": .40, "prev": .2}), .2)   # too wide: last trade
        self.assertEqual(preseason.chance({"bid": 0, "ask": .02, "prev": .01}), .01)
        raw = {f"T{i}": .3 + .02 * i for i in range(32)}
        got = preseason.normalise(raw)
        self.assertAlmostEqual(sum(got.values()), 16, places=6)
        order = sorted(raw, key=raw.get)
        self.assertEqual(order, sorted(got, key=got.get))
        a, b = preseason.fit_line([0, 1, 2], [1, 3, 5])
        self.assertAlmostEqual(a, 1)
        self.assertAlmostEqual(b, 2)

    def test_settings_carry_the_opening_strengths_but_never_save_them(self):
        from dataclasses import asdict
        from nhlf import config, model
        saved = backtest.PARAMS_PATH, backtest.OPENING_PATH
        with tempfile.TemporaryDirectory() as d:
            backtest.PARAMS_PATH, backtest.OPENING_PATH = Path(d) / "p.json", Path(d) / "o.json"
            try:
                backtest.OPENING_PATH.write_text(json.dumps({"20262027": {"teams": {"SJS": 0.1}, "map": [0, 1]}}))
                self.assertEqual(backtest.load_m2_params().opening, {"20262027": {"SJS": 0.1}})
                m2 = backtest.load_m2_params()
                backtest.save_params(model.TeamParams(), model.EloParams(), 0.54, m2=m2)
                self.assertNotIn("opening", json.loads(backtest.PARAMS_PATH.read_text())["m2"])
                self.assertEqual(backtest.load_m2_params().opening, {"20262027": {"SJS": 0.1}})
                self.assertEqual(backtest.load_m2_params(with_pick=False).open_w, 0.0)
                p = json.loads(backtest.PARAMS_PATH.read_text())
                p["season_pick"] = {"season": config.CURRENT_SEASON, "changes": {"open_w": 0.5}}
                backtest.PARAMS_PATH.write_text(json.dumps(p))
                self.assertEqual(backtest.load_m2_params().open_w, 0.5)
                self.assertEqual(backtest.load_m2_params(with_pick=False).open_w, 0.0)  # past seasons: off
                self.assertIn("opening", asdict(m2))
            finally:
                backtest.PARAMS_PATH, backtest.OPENING_PATH = saved


class OpeningNoteTests(unittest.TestCase):
    def test_team_page_note_only_when_this_season_opens_toward_the_market(self):
        from dataclasses import asdict
        from nhlf import config, model, web
        saved = backtest.PARAMS_PATH, backtest.OPENING_PATH
        with tempfile.TemporaryDirectory() as d:
            backtest.PARAMS_PATH, backtest.OPENING_PATH = Path(d) / "p.json", Path(d) / "o.json"
            try:
                backtest.OPENING_PATH.write_text(json.dumps({str(config.CURRENT_SEASON): {
                    "teams": {"SJS": 0.03}, "market_playoffs": {"SJS": 0.57}, "model_playoffs": {"SJS": 0.31}}}))
                m2 = {k: v for k, v in asdict(model.M2Params()).items() if k != "opening"}
                base = {"team_v1": asdict(model.TeamParams()), "elo": asdict(model.EloParams()), "m2": m2,
                        "home_rate": 0.54}
                backtest.PARAMS_PATH.write_text(json.dumps(base))
                self.assertEqual(web.opening_note("SJS"), "")          # no pick: the model didn't use it
                base["season_pick"] = {"season": config.CURRENT_SEASON, "changes": {"open_w": 0.5}}
                backtest.PARAMS_PATH.write_text(json.dumps(base))
                note = web.opening_note("SJS")
                self.assertIn("57%", note)
                self.assertIn("31%", note)
                self.assertIn("half way", note)
                self.assertEqual(web.opening_note("XXX"), "")
            finally:
                backtest.PARAMS_PATH, backtest.OPENING_PATH = saved


def replace_params(p, **ch):
    from dataclasses import replace
    return replace(p, **ch)


if __name__ == "__main__":
    unittest.main()
