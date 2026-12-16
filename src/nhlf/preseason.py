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


def price_moment(day: str, first_start: str | None = None) -> datetime:
    """When the prices are read: noon UTC on opening day, or an hour before the first puck
    drop if that's earlier (an opener in Europe or Asia)."""
    noon = datetime.fromisoformat(day + "T12:00:00+00:00")
    if first_start:
        return min(noon, util.parse_iso(first_start) - timedelta(hours=1))
    return noon


def fetch_prices(season_: int, at: datetime, fetch_opts=None) -> dict[str, dict]:
    """team -> {bid, ask, prev, at_utc} for Kalshi's playoff market at `at`. A market can sit
    in either of Kalshi's two tiers (settled ones move to the historical one), so both are
    read and merged."""
    q = {"start_ts": int((at - timedelta(days=3)).timestamp()), "end_ts": int(at.timestamp()),
         "period_interval": 60}
    out = {}
    for historical in (True, False):
        for m in kalshi.list_markets(historical, lambda *_: None, fetch_opts, event_ticker=event_ticker(season_)):
            team = kalshi.team(m)
            if team in out:
                continue
            url = (f"{kalshi.API}/historical/markets/{m['ticker']}/candlesticks?{urlencode(q)}" if historical
                   else f"{kalshi.API}/series/{SERIES}/markets/{m['ticker']}/candlesticks?{urlencode(q)}")
            cs = json.loads(kalshi.http.fetch(url, **(fetch_opts or {}))).get("candlesticks") or []
            done = [c for c in cs if c.get("end_period_ts") and c["end_period_ts"] <= at.timestamp()]
            if not done:
                continue
            c = max(done, key=lambda c: c["end_period_ts"])
            out[team] = {
                "bid": kalshi._num(kalshi._field(c.get("yes_bid"), "close")),
                "ask": kalshi._num(kalshi._field(c.get("yes_ask"), "close")),
                "prev": kalshi._num(kalshi._field(c.get("price"), "previous")),
                "at_utc": util.iso(datetime.fromtimestamp(c["end_period_ts"], timezone.utc))}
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


def invert(s_model: dict[str, float], p_sim: dict[str, float], p_mkt: dict[str, float]) -> tuple[dict, float]:
    """Each team's target net strength: its own, moved by the gap between the market's playoff
    chance and the model's own simulated one (in log-odds), times beta, what one unit of
    log-odds is worth in net strength (from the slope of log-odds on strength across the
    teams). A team the market agrees with stays put, whatever its division, schedule or
    injuries did to its simulated chance. Centred on the model's average."""
    teams = [t for t in s_model if t in p_sim and t in p_mkt]
    _, slope = fit_line([s_model[t] for t in teams], [_logit(p_sim[t]) for t in teams])
    beta = 1 / slope
    target = {t: s_model[t] + beta * (_logit(p_mkt[t]) - _logit(p_sim[t])) for t in teams}
    centre = sum(target.values()) / len(teams) - sum(s_model[t] for t in teams) / len(teams)
    return {t: v - centre for t, v in target.items()}, beta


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
    # each team at full, usual strength: on opening day its recent regulars are last spring's
    # (injuries and all), and the market has priced this autumn's roster
    st = season.build(games, season_, day, divisions, m2prm=prm, records=records, replay=True,
                      usual_lineups=True)
    sims = {r["team"]: r["p_playoffs"] for r in season.summarize(st, season.run_sims(st, season.load_params(), SIMS))}
    target, beta = invert(s_model, sims, market)
    return {"teams": {t: round(v, 5) for t, v in target.items()},
            "model": {t: round(s_model[t], 5) for t in teams},
            "market_playoffs": {t: round(market[t], 4) for t in teams if t in market},
            "model_playoffs": {t: round(sims[t], 4) for t in teams},
            "beta": round(beta, 5)}


def _read() -> dict:
    p = backtest.OPENING_PATH
    return json.loads(p.read_text()) if p.exists() else {}


RETRY_EVERY = timedelta(hours=6)   # a season skipped for missing prices is tried again this often...
RETRY_FOR = timedelta(days=7)      # ...for this long after opening day, then left alone


def _due(entry: dict | None, now: datetime, at: datetime) -> bool:
    if entry is None:
        return True
    if entry.get("teams"):
        return False
    tried = util.parse_iso(entry.get("tried_at") or "2000-01-01T00:00:00Z")
    return now - tried >= RETRY_EVERY and now <= at + RETRY_FOR


def update(conn, now: datetime | None = None, log=print, force: bool = False, fetch_opts=None) -> str:
    """For every season from 2025-26 whose opening day has come, fetch Kalshi's playoff prices
    and work out the opening strengths, once (again with force). A season whose prices are
    incomplete is noted as skipped and tried again every few hours for a week."""
    now = now or util.utcnow()
    saved = _read()
    todo = []
    for s, day, first in conn.execute(
            """SELECT g.season, g.game_date, MIN(g.start_utc) FROM games g
               JOIN (SELECT season, MIN(game_date) AS d FROM games WHERE game_type = 2 AND season >= ?
                     GROUP BY season) f ON g.season = f.season AND g.game_date = f.d
               WHERE g.game_type = 2 GROUP BY g.season""", (FIRST_SEASON,)):
        at = price_moment(day, first)
        if now >= at and (force or _due(saved.get(str(s)), now, at)):
            todo.append((s, day, at))
    if not todo:  # the usual case, and cheap: nothing loaded
        return "opening strengths up to date"
    games = model.load_games(conn)
    divisions = season.divisions_now(conn)
    notes = []
    for s, day, at in todo:
        prices = fetch_prices(s, at, fetch_opts)
        raw = {t: chance(r) for t, r in prices.items()}
        raw = {t: p for t, p in raw.items() if p is not None and t in divisions}
        if len(raw) < len(divisions):
            why = f"only {len(raw)} of {len(divisions)} teams priced"
            saved[str(s)] = {"skipped": why, "tried_at": util.iso(now), "opening_day": day}
            util.write_atomic(backtest.OPENING_PATH, json.dumps(saved, indent=1).encode())
            notes.append(f"{s} skipped ({why})")
            log(f"preseason {s}: {why}; skipped")
            continue
        res = strengths(games, backtest.skater_records(games), s, day, divisions, normalise(raw))
        res.update(prices=prices, opening_day=day, priced_at=util.iso(at), made_at=util.iso(util.utcnow()))
        saved[str(s)] = res
        util.write_atomic(backtest.OPENING_PATH, json.dumps(saved, indent=1).encode())
        notes.append(f"{s} done")
        log(f"preseason {s}: opening strengths from Kalshi's playoff prices at {util.iso(at)}")
    return "opening strengths: " + "; ".join(notes)
