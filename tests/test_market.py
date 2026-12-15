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


if __name__ == "__main__":
    unittest.main()
