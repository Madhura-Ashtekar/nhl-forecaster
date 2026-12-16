"""Opening ratings from the market (`kalshi`; the scheduled `kalshi` job each new season).

October is the model's worst month against the market (MARKET.md): its ratings carry last
season over the summer, while the market knows the trades, signings and injuries. Kalshi
trades "Will <team> make the playoffs?" for every team before the season starts. This turns
those prices into team strengths the model understands, and the model starts each season
part of the way there (open_w; how far is picked by re-tuning, ROLLING.md).

For a season:
1. Kalshi's playoff prices at noon UTC on opening day (the middle of each bid and ask),
   with every team's log-odds shifted by one amount so the chances add up to 16 qualifiers
   (the prices carry a little overround).
2. The model with today's tuned settings (no pick), walked to opening day: each team's net
   strength (attack minus defence).
3. The season simulated from opening day with that model (season.py): its own playoff
   chances. A straight line through the 32 teams' (log-odds of making it, net strength)
   says how strength maps to playoff chances, schedule and division included on average.
4. The market's chances through that line: the strength the market implies, centred.

Kalshi's preseason playoff markets exist from 2025-26 (the 2024-25 ones opened mid-season).
"""
import json
import math
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from . import backtest, config, model, season, util
from .sources import kalshi

FIRST_SEASON = 20252026
SERIES = "KXNHLPLAYOFF"
QUALIFIERS = 16
SIMS = 4000
CLIP = 0.01  # playoff chances are kept within 1%-99% before taking log-odds


def event_ticker(season_: int) -> str:
    return f"{SERIES}-{str(season_)[-2:]}"   # 20262027 -> KXNHLPLAYOFF-27


def opening_day(games: list[dict], season_: int) -> str | None:
    days = [g["game_date"] for g in games if g["season"] == season_ and g["game_type"] == 2]
    return min(days) if days else None


def price_moment(day: str) -> datetime:
    """Noon UTC on opening day: before any game, and the moment the prices are read."""
    return datetime.fromisoformat(day + "T12:00:00+00:00")


def fetch_prices(season_: int, day: str, fetch_opts=None) -> dict[str, dict]:
    """team -> {bid, ask, prev, at_utc} for Kalshi's playoff market at noon UTC on `day`."""
    at = price_moment(day)
    q = {"start_ts": int((at - timedelta(days=3)).timestamp()), "end_ts": int(at.timestamp()),
         "period_interval": 60}
    out = {}
    for historical in (True, False):
        ms = kalshi.list_markets(historical, lambda *_: None, fetch_opts, event_ticker=event_ticker(season_))
        for m in ms:
            url = (f"{kalshi.API}/historical/markets/{m['ticker']}/candlesticks?{urlencode(q)}" if historical
                   else f"{kalshi.API}/series/{SERIES}/markets/{m['ticker']}/candlesticks?{urlencode(q)}")
            cs = json.loads(kalshi.http.fetch(url, **(fetch_opts or {}))).get("candlesticks") or []
            done = [c for c in cs if c.get("end_period_ts") and c["end_period_ts"] <= at.timestamp()]
            if not done:
                continue
            c = max(done, key=lambda c: c["end_period_ts"])
            out[kalshi.team(m)] = {
                "bid": kalshi._num(kalshi._field(c.get("yes_bid"), "close")),
                "ask": kalshi._num(kalshi._field(c.get("yes_ask"), "close")),
                "prev": kalshi._num(kalshi._field(c.get("price"), "previous")),
                "at_utc": util.iso(datetime.fromtimestamp(c["end_period_ts"], timezone.utc))}
        if out:
            break
    return out


def _logit(p: float) -> float:
    p = min(max(p, CLIP), 1 - CLIP)
    return math.log(p / (1 - p))


def _sig(z: float) -> float:
    return 1 / (1 + math.exp(-z))


def chance(r: dict) -> float | None:
    """A market's playoff chance: the middle of its bid and ask, or its last trade's price."""
    bid, ask = r.get("bid"), r.get("ask")
    if bid is not None and ask is not None and 0 < bid < ask < 1 and round(ask - bid, 4) <= 0.15:
        return (bid + ask) / 2
    return r.get("prev")


def normalise(raw: dict[str, float], n: int = QUALIFIERS) -> dict[str, float]:
    """Shift every team's log-odds by one amount so the chances add up to n."""
    lo, hi = -5.0, 5.0
    for _ in range(80):
        c = (lo + hi) / 2
        if sum(_sig(_logit(p) + c) for p in raw.values()) > n:
            hi = c
        else:
            lo = c
    c = (lo + hi) / 2
    return {t: _sig(_logit(p) + c) for t, p in raw.items()}


def fit_line(xs: list[float], ys: list[float]) -> tuple[float, float]:
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sum((x - mx) ** 2 for x in xs)
    return my - b * mx, b


def strengths(games, records, season_: int, day: str, divisions: dict, market: dict[str, float],
              prm: model.M2Params | None = None) -> dict:
    """The net strength the market's playoff chances imply, on the model's scale."""
    prm = prm or replace(backtest.load_m2_params(with_pick=False), open_w=0.0)
    teams = sorted(divisions)
    m = model.M2Model(prm, records)
    for _ in model.walk([g for g in games if g["game_date"] < day], [m]):
        pass
    m.new_season(season_)
    s_model = {t: m.att.get(t, 0.0) - m.dfn.get(t, 0.0) for t in teams}
    st = season.build(games, season_, day, divisions, m2prm=prm, records=records, replay=True)
    sims = {r["team"]: r["p_playoffs"] for r in season.summarize(st, season.run_sims(st, season.load_params(), SIMS))}
    a, b = fit_line([_logit(sims[t]) for t in teams], [s_model[t] for t in teams])
    implied = {t: a + b * _logit(market[t]) for t in teams if t in market}
    centre = sum(implied.values()) / len(implied) - sum(s_model[t] for t in implied) / len(implied)
    return {"teams": {t: round(v - centre, 5) for t, v in implied.items()},
            "model": {t: round(s_model[t], 5) for t in teams},
            "market_playoffs": {t: round(market[t], 4) for t in teams if t in market},
            "model_playoffs": {t: round(sims[t], 4) for t in teams},
            "map": [round(a, 5), round(b, 5)]}


def _read() -> dict:
    p = backtest.OPENING_PATH
    return json.loads(p.read_text()) if p.exists() else {}


def update(conn, now: datetime | None = None, log=print, force: bool = False, fetch_opts=None) -> str:
    """For every season from 2025-26 whose opening day has come (noon UTC), fetch Kalshi's
    playoff prices and work out the opening strengths, once (or again with force)."""
    now = now or util.utcnow()
    games = model.load_games(conn)
    saved = _read()
    divisions = season.divisions_now(conn)
    done = []
    for s in sorted({g["season"] for g in games if g["season"] >= FIRST_SEASON}):
        day = opening_day(games, s)
        if not day or now < price_moment(day) or (str(s) in saved and not force):
            continue
        prices = fetch_prices(s, day, fetch_opts)
        raw = {t: chance(r) for t, r in prices.items()}
        raw = {t: p for t, p in raw.items() if p is not None and t in divisions}
        if len(raw) < len(divisions):
            log(f"preseason {s}: only {len(raw)} of {len(divisions)} teams priced; skipped")
            continue
        market = normalise(raw)
        records = backtest.skater_records(games)
        res = strengths(games, records, s, day, divisions, market)
        res.update(prices=prices, opening_day=day, made_at=util.iso(util.utcnow()))
        saved[str(s)] = res
        util.write_atomic(backtest.OPENING_PATH, json.dumps(saved, indent=1).encode())
        done.append(s)
        log(f"preseason {s}: opening strengths from Kalshi's playoff prices on {day}")
    return f"opening strengths for {', '.join(map(str, done))}" if done else "opening strengths up to date"
