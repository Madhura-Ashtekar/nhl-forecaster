"""Kalshi: past and current prices of NHL game-winner markets (public market data, no
account or key needed). Used as a market benchmark: what the crowd thought just before
puck drop.

Each game is an event (KXNHLGAME-26DEC14VANSJ: date, then the two teams) with one market
per team ("Vancouver wins", overtime and shootouts included). A market's price history
comes in hourly candles with the best bid and ask; the price at a moment is the middle
of the bid and ask in the last candle that ended by then.

Markets settled before Kalshi's "historical cutoff" (mid-October 2026) are served from
/historical/...; newer ones from the regular endpoints. A settled market's candles never
change, so they are cached under data/history/kalshi/ and never fetched twice.
"""
import gzip
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

from .. import config, db, http, util

API = "https://api.elections.kalshi.com/trade-api/v2"
SERIES = "KXNHLGAME"
# Kalshi's team codes that differ from the NHL's
CODE_TO_NHL = {"LA": "LAK", "NJ": "NJD", "SJ": "SJS", "TB": "TBL"}
MONTHS = {m: i + 1 for i, m in enumerate(("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP",
                                          "OCT", "NOV", "DEC"))}
# the moments priced, by hours before the scheduled start
MOMENTS = {"close": 0, "6h": 6}


def cache_dir() -> Path:
    return config.HISTORY_DIR / "kalshi"


# the scheduled job must never hold up a tick for long: short timeout, one retry
QUICK = {"timeout": 10, "retries": 2}


def list_markets(historical: bool, log=print, fetch_opts=None, **filters) -> list[dict]:
    """Markets in the NHL game series, from the historical or the regular endpoint.
    filters: Kalshi's own, such as status="open" or min_close_ts."""
    path = "/historical/markets" if historical else "/markets"
    out, cursor = [], None
    for _ in range(200):
        q = {"limit": 1000, **filters}
        if "event_ticker" not in q:  # Kalshi won't take both
            q.setdefault("series_ticker", SERIES)
        if cursor:
            q["cursor"] = cursor
        page = json.loads(http.fetch(f"{API}{path}?{urlencode(q)}", **(fetch_opts or {})))
        out += page.get("markets") or []
        cursor = page.get("cursor")
        if not cursor or not page.get("markets"):
            break
    log(f"kalshi: {len(out)} {'historical' if historical else 'current'} markets")
    return out


def event_date(event_ticker: str) -> str | None:
    """KXNHLGAME-26DEC14VANSJ -> 2026-12-14 (the date the game was first scheduled, Eastern)."""
    try:
        part = event_ticker.split("-", 1)[1]
        return date(2000 + int(part[:2]), MONTHS[part[2:5]], int(part[5:7])).isoformat()
    except (IndexError, KeyError, ValueError):
        return None


def team(market: dict) -> str:
    code = market["ticker"].rsplit("-", 1)[1]
    return CODE_TO_NHL.get(code, code)


def events(markets: list[dict]) -> dict[str, dict]:
    """event ticker -> {date, markets: {NHL team: market}} for events with exactly two teams."""
    out: dict[str, dict] = {}
    for m in markets:
        e = out.setdefault(m["event_ticker"], {"date": event_date(m["event_ticker"]), "markets": {}})
        e["markets"][team(m)] = m
    return {k: v for k, v in out.items() if v["date"] and len(v["markets"]) == 2}


def match(evs: dict[str, dict], games: list[dict]) -> list[tuple[dict, dict]]:
    """(game, event) for NHL regular-season and playoff games, by date and the two teams."""
    by_key = {(g["game_date"], frozenset((g["home"], g["away"]))): g for g in games
              if g["game_type"] in (2, 3) and g.get("start_utc")}
    out = []
    for e in evs.values():
        g = by_key.get((e["date"], frozenset(e["markets"])))
        if g:
            out.append((g, e))
    return out


def _candle_path(ticker: str) -> Path:
    return cache_dir() / "candles" / f"{ticker}.json.gz"


def candles(market: dict, start_utc: str, historical: bool, fetch_opts=None) -> list[dict]:
    """Hourly candles for one market from 13 hours before the scheduled start to the start.
    Cached once the market has settled (and the answer wasn't empty)."""
    path = _candle_path(market["ticker"])
    if path.exists():
        return json.loads(gzip.decompress(path.read_bytes()))
    start = util.parse_iso(start_utc)
    q = {"start_ts": int((start - timedelta(hours=13)).timestamp()), "end_ts": int(start.timestamp()),
         "period_interval": 60}
    url = (f"{API}/historical/markets/{market['ticker']}/candlesticks?{urlencode(q)}" if historical
           else f"{API}/series/{SERIES}/markets/{market['ticker']}/candlesticks?{urlencode(q)}")
    body = http.fetch(url, **(fetch_opts or {}))
    got = json.loads(body).get("candlesticks") or []
    if got and market.get("status") in ("finalized", "settled"):
        util.write_atomic(path, gzip.compress(json.dumps(got).encode()))
    return got


def _num(x) -> float | None:
    try:
        return float(x) if x is not None else None
    except (TypeError, ValueError):
        return None


def _field(d: dict | None, name: str):
    """A candle field: the historical endpoint says "close", the regular one "close_dollars"
    (and "volume" / "volume_fp")."""
    d = d or {}
    for key in (name, f"{name}_dollars", f"{name}_fp"):
        if d.get(key) is not None:
            return d[key]
    return None


def price_at(cs: list[dict], at: datetime) -> dict | None:
    """The market's price at a moment: the middle of the best bid and ask in the last candle
    that ended by then. None if that book was empty or the spread wider than 10 cents."""
    ts = at.timestamp()
    done = [c for c in cs if c.get("end_period_ts") and c["end_period_ts"] <= ts]
    if not done:
        return None
    c = max(done, key=lambda c: c["end_period_ts"])
    bid, ask = _num(_field(c.get("yes_bid"), "close")), _num(_field(c.get("yes_ask"), "close"))
    if bid is None or ask is None or bid <= 0 or ask >= 1 or ask < bid or round(ask - bid, 4) > 0.10:
        return None
    return {"at_utc": util.iso(datetime.fromtimestamp(c["end_period_ts"], timezone.utc)),
            "mid": (bid + ask) / 2, "bid": bid, "ask": ask,
            "last": _num(_field(c.get("price"), "close")), "volume": _num(_field(c, "volume"))}


def _save_close(conn, g: dict, m: dict, historical: bool, fetch_opts=None) -> bool:
    """Store a finished game's prices at puck drop and 6 h before, and commit (so the write
    lock is never held during a download). True if it had a close."""
    cs = candles(m, g["start_utc"], historical, fetch_opts)
    start = util.parse_iso(g["start_utc"])
    got = False
    for label, hours in MOMENTS.items():
        p = price_at(cs, start - timedelta(hours=hours))
        if p is None:
            continue
        conn.execute(
            "INSERT OR REPLACE INTO market_prices (game_id, source, moment, ticker, at_utc, p_home, bid, "
            "ask, last, volume, fetched_at) VALUES (?, 'kalshi', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (g["game_id"], label, m["ticker"], p["at_utc"], p["mid"], p["bid"], p["ask"], p["last"],
             p["volume"], util.iso(util.utcnow())))
        got |= label == "close"
    conn.commit()
    return got


def quote(m: dict) -> dict | None:
    """A market's price now: the middle of its best bid and ask (None if thin or empty)."""
    bid, ask = _num(m.get("yes_bid_dollars")), _num(m.get("yes_ask_dollars"))
    if bid is None or ask is None or bid <= 0 or ask >= 1 or ask < bid or round(ask - bid, 4) > 0.10:
        return None
    return {"p_home": round((bid + ask) / 2, 3), "bid": bid, "ask": ask}


def snapshot(conn, now: datetime) -> str:
    """The scheduler's job: save the current Kalshi price of the next few days' games (a new
    row only when it moves), and the closing price of games finished in the last 3 days."""
    lo, hi = (now - timedelta(days=3)).date().isoformat(), (now + timedelta(days=3)).date().isoformat()
    games = [dict(r) for r in conn.execute(
        "SELECT g.game_id, g.game_date, g.start_utc, g.home, g.away, g.game_type, g.state, g.home_score, "
        "EXISTS (SELECT 1 FROM market_prices m WHERE m.game_id = g.game_id AND m.source = 'kalshi' "
        "AND m.moment = 'close') AS has_close FROM games g WHERE g.game_date BETWEEN ? AND ?", (lo, hi))]
    upcoming = [g for g in games if g["state"] in ("FUT", "PRE") and g["start_utc"]
                and util.parse_iso(g["start_utc"]) > now]
    quoted = 0
    if upcoming:
        open_now = list_markets(False, lambda *_: None, QUICK, status="open")
        for g, e in match(events(open_now), upcoming):
            m = e["markets"][g["home"]]
            q = quote(m)
            if q is None:
                continue
            quoted += db.observe(conn, "market_quotes", {"game_id": g["game_id"], "source": "kalshi"},
                                 {"p_home": q["p_home"]}, {"bid": q["bid"], "ask": q["ask"], "ticker": m["ticker"]},
                                 util.iso(now))
        conn.commit()
    need = [g for g in games if g["state"] in ("OFF", "FINAL") and g["home_score"] is not None
            and not g["has_close"]]
    closed, failed = 0, 0
    if need:
        done = list_markets(False, lambda *_: None, QUICK,
                            min_close_ts=int((now - timedelta(days=4)).timestamp()))
        for g, e in match(events(done), need):
            m = e["markets"][g["home"]]
            if m.get("status") not in ("finalized", "settled"):
                continue
            try:
                closed += _save_close(conn, g, m, False, QUICK)
            except http.FetchError:
                failed += 1
    return (f"{len(upcoming)} upcoming games, {quoted} new prices; {closed} closing prices saved"
            + (f" ({failed} failed, tried again next run)" if failed else ""))


def save_prices(conn, log=print) -> dict:
    """Download (or read from the cache) each finished game's pre-game Kalshi prices and
    store them in market_prices. Returns counts."""
    from .. import model
    games = [g for g in model.load_games(conn) if g["home_score"] is not None]
    stats = {"markets": 0, "matched": 0, "priced": 0, "fetched": 0, "cached": 0}
    for historical in (True, False):
        evs = events(list_markets(historical, log))
        stats["markets"] += sum(len(e["markets"]) for e in evs.values())
        pairs = match(evs, games)
        stats["matched"] += len(pairs)
        for k, (g, e) in enumerate(pairs):
            m = e["markets"][g["home"]]
            if m.get("status") not in ("finalized", "settled"):
                continue
            cached = _candle_path(m["ticker"]).exists()
            try:
                stats["priced"] += _save_close(conn, g, m, historical)
            except http.FetchError as err:
                log(f"kalshi: {m['ticker']}: {err}")
                continue
            stats["cached" if cached else "fetched"] += 1
            if (k + 1) % 200 == 0:
                log(f"kalshi: {k + 1} of {len(pairs)} {'historical' if historical else 'current'} games")
        conn.commit()
    return stats
