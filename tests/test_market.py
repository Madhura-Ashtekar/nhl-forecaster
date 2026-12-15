"""Tests for the Kalshi market prices and the model-vs-market comparison.

Run with: python3 -I run.py selftest
"""
import math
import unittest
from datetime import datetime, timezone

from nhlf import db, marketcheck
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
        pairs = kalshi.match(evs, games[1:] + games[:1])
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
        self.assertEqual(web.kalshi_price(conn, 7, "2026-12-16T00:00:00Z"), .62)
        self.assertIsNone(web.kalshi_price(conn, 8, "2026-12-16T00:00:00Z"))
        conn.execute("INSERT INTO market_prices (game_id, source, moment, p_home) VALUES (8, 'kalshi', 'close', .4)")
        self.assertEqual(web.kalshi_price(conn, 8, "2026-12-16T00:00:00Z"), .4)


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


if __name__ == "__main__":
    unittest.main()
