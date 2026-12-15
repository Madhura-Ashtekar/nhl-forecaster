"""Model vs. the market (`kalshi`, MARKET.md): how M2's pre-game win chance compares with
Kalshi's price for the same games, and whether a blend of the two beats either.

The model's predictions are blind and walk-forward (blindtest.predict_window: each day
predicted before any of its results is known), with the settings the app uses this
season. Two pairs are compared:
- puck drop: the model with the actual starting goalies and lineups, vs. Kalshi's price in
  the hour before the scheduled start (the market knows the confirmed starters by then);
- morning: the model with the usual goalies and each team's previous lineup, vs. Kalshi's
  price six hours before the start.

The blend (logit of the win chance: (1 - w) x market + w x model) has its weight chosen on
2025-26 and is scored on 2026-27, and the other way round.
"""
import json
import math
from dataclasses import replace

from . import backtest, blindtest, config, model, util

EPS = 1e-9
FIRST_DAY = "2025-10-01"


def _ll(p: float, y: int) -> float:
    p = min(max(p, EPS), 1 - EPS)
    return -math.log(p if y else 1 - p)


def _logit(p: float) -> float:
    p = min(max(p, 1e-6), 1 - 1e-6)
    return math.log(p / (1 - p))


def _sig(z: float) -> float:
    return 1 / (1 + math.exp(-z))


def blend(market: float, mine: float, w: float) -> float:
    return _sig((1 - w) * _logit(market) + w * _logit(mine))


def season_settings(seasons) -> dict[int, tuple[str, dict]]:
    """season -> (variant, changes): the settings re-tuning gave each season, from the seasons
    before it (ROLLING.md, saved in season_pick["past"]); this season's pick otherwise."""
    pick = json.loads(backtest.PARAMS_PATH.read_text()).get("season_pick") or {}
    past = pick.get("past") or {}
    out = {}
    for s in seasons:
        if str(s) in past:
            out[s] = (past[str(s)]["variant"], past[str(s)]["changes"])
        else:
            out[s] = (pick.get("variant", "today's settings"), pick.get("changes", {}))
    return out


def rows(conn) -> list[dict]:
    """One row per finished regular-season game with a Kalshi price at puck drop."""
    games = model.load_games(conn)
    finished = [g for g in games if g["home_score"] is not None and g["game_date"] >= FIRST_DAY]
    if not finished:
        return []
    last = max(g["game_date"] for g in finished)
    base = backtest.load_m2_params(with_pick=False)
    settings = season_settings(sorted({g["season"] for g in finished}))
    preds = []
    for changes in {json.dumps(c, sort_keys=True) for _, c in settings.values()}:
        wanted = {s for s, (_, c) in settings.items() if json.dumps(c, sort_keys=True) == changes}
        got = blindtest.predict_window(games, FIRST_DAY, last, lambda *_: None,
                                       m2_params=replace(base, **json.loads(changes)))
        by_id = {g["game_id"]: g["season"] for g in finished}
        preds += [p for p in got if by_id.get(p["game_id"]) in wanted]
    prices = {}
    for r in conn.execute("SELECT game_id, moment, p_home FROM market_prices WHERE source = 'kalshi'"):
        prices.setdefault(r["game_id"], {})[r["moment"]] = r["p_home"]
    by_id = {g["game_id"]: g for g in finished}
    out = []
    for p in preds:
        mk = prices.get(p["game_id"], {})
        g = by_id.get(p["game_id"])
        if "close" not in mk or g is None:
            continue
        out.append({"game_id": p["game_id"], "date": p["date"], "season": g["season"], "home": g["home"],
                    "away": g["away"], "hw": int(g["home_score"] > g["away_score"]),
                    "model": p["p_home"], "morning": p["morning"], "m1": p["m1"], "elo": p["elo"],
                    "home_rate": p["home_rate"], "market": mk["close"], "market_6h": mk.get("6h"),
                    "on_hour": util.parse_iso(g["start_utc"]).minute == 0})
    return out


def score(rs, key) -> dict:
    n = len(rs)
    if not n:
        return {"n": 0}
    ll = sum(_ll(r[key], r["hw"]) for r in rs) / n
    brier = sum((r[key] - r["hw"]) ** 2 for r in rs) / n
    right = sum((r[key] >= 0.5) == bool(r["hw"]) for r in rs)
    return {"n": n, "ll": ll, "brier": brier, "right": right}


def paired(rs, a, b) -> tuple[float, float]:
    """Mean of (log loss of a - log loss of b) and its standard error."""
    d = [_ll(r[a], r["hw"]) - _ll(r[b], r["hw"]) for r in rs]
    n = len(d)
    if n < 2:
        return 0.0, 0.0
    m = sum(d) / n
    return m, math.sqrt(sum((x - m) ** 2 for x in d) / (n - 1) / n)


def best_weight(rs, market="market", mine="model") -> float:
    ws = [i / 20 for i in range(21)]
    return min(ws, key=lambda w: sum(_ll(blend(r[market], r[mine], w), r["hw"]) for r in rs))


def _season(s: int) -> str:
    return f"{str(s)[:4]}–{str(s)[6:]}"


def _pct(x: float) -> str:
    return f"{100 * x:.1f}%"


def verdict(d: float, se: float) -> str:
    if d > 2 * se:
        return "the market is better"
    if d < -2 * se:
        return "the model is better"
    if d > se:
        return "the market is ahead, within the noise"
    if d < -se:
        return "the model is ahead, within the noise"
    return "no clear difference"


def report(rs: list[dict]) -> tuple[str, str]:
    seasons = sorted({r["season"] for r in rs})
    settings = season_settings(seasons)
    n = len(rs)
    L = ["# The model vs. the market (Kalshi)", "",
         f"_Written by `python3 -I run.py kalshi` on {util.iso(util.utcnow())[:10]}._", "",
         "Kalshi is a regulated prediction market whose NHL game-winner contracts (overtime and shootouts "
         "included) trade up to puck drop. Its price is the crowd's win chance. This compares it with the model "
         "on every regular-season game since 2025–26 that has a Kalshi price, "
         f"{n} games.", "",
         "The model's numbers are blind and walk-forward: each day predicted before any of its results was "
         "known, with settings tuned on 2016–21 plus what re-tuning picked for each season from the seasons "
         "before it (ROLLING.md): "
         + "; ".join(f"{_season(s)}: {settings[s][0]}" for s in seasons)
         + ". The market price is the middle of the best bid and ask in the hour before the scheduled "
         "start (\"6 h\": six hours before). Log loss: lower is better; a coin flip scores 0.693.", ""]
    L += ["## Head to head", "",
          "| Method | Season | Games | Picks right | Log loss | Brier |", "|---|---|---:|---:|---:|---:|"]
    pairs = [("market", "**Kalshi, the hour before**"), ("model", "**Model, puck drop**"),
             ("market_6h", "Kalshi, 6 h before"), ("morning", "Model, morning"),
             ("m1", "Team-only model (M1)"), ("elo", "Elo"), ("home_rate", "Home team always")]
    for key, name in pairs:
        for s in seasons + [None]:
            sub = [r for r in rs if (s is None or r["season"] == s) and r.get(key) is not None]
            x = score(sub, key)
            if not x["n"]:
                continue
            L.append(f"| {name} | {_season(s) if s else 'both'} | {x['n']} | {x['right']} ({_pct(x['right'] / x['n'])}) "
                     f"| {x['ll']:.4f} | {x['brier']:.4f} |")
    d, se = paired(rs, "model", "market")
    six = [r for r in rs if r["market_6h"] is not None]
    d6, se6 = paired(six, "morning", "market_6h")
    hour = [r for r in rs if r["on_hour"]]
    dh, seh = paired(hour, "model", "market")
    L += ["", f"- **Puck drop:** the model's log loss minus the market's is **{d:+.4f} per game (± {se:.4f})** "
          f"over {n} games ({verdict(d, se)}).",
          f"- **Games starting on the hour only** (there the price is from the hour just before puck drop; "
          f"for a :30 start it's 30–45 minutes earlier): {dh:+.4f} (± {seh:.4f}) over {len(hour)} games "
          f"({verdict(dh, seh)}).",
          f"- **Morning vs. 6 h before:** {d6:+.4f} (± {se6:.4f}) over {len(six)} games ({verdict(d6, se6)}).",
          "- For scale: the model's whole lead over Elo on the test seasons is about 0.004 per game.", ""]

    # disagreements
    big = [r for r in rs if abs(r["model"] - r["market"]) >= 0.07]
    if big:
        db, sb = paired(big, "model", "market")
        model_side = sum((r["model"] > r["market"]) == bool(r["hw"]) for r in big)
        L += ["## When they disagree", "",
              f"In {len(big)} games ({_pct(len(big) / n)}) the model and the market were 7 points or more apart. "
              f"The team the model rated higher than the market won {model_side} of them ({_pct(model_side / len(big))}). "
              f"Log loss there: model minus market {db:+.4f} (± {sb:.4f}).", "",
              f"Average gap between the two: {100 * sum(abs(r['model'] - r['market']) for r in rs) / n:.1f} points; "
              f"they picked the same winner in {sum((r['model'] >= .5) == (r['market'] >= .5) for r in rs)} of {n} games.", ""]

    # blend
    L += ["## Does blending help?", "",
          "The blend works on the log-odds of each: (1 − w) × market + w × model. The weight is chosen on one "
          "season and scored on the other, so the scores are fair.", "",
          "| Weight chosen on | w | Scored on | Games | Blend log loss | Market alone | Blend minus market |",
          "|---|---:|---|---:|---:|---:|---|"]
    blend_res = []
    for fit_s in seasons:
        for test_s in seasons:
            if fit_s == test_s:
                continue
            w = best_weight([r for r in rs if r["season"] == fit_s])
            test = [dict(r, blend=blend(r["market"], r["model"], w)) for r in rs if r["season"] == test_s]
            if not test:
                continue
            db_, sb_ = paired(test, "blend", "market")
            blend_res.append((fit_s, w, test_s, db_, sb_))
            L.append(f"| {_season(fit_s)} | {w:.2f} | {_season(test_s)} | {len(test)} | "
                     f"{score(test, 'blend')['ll']:.4f} | {score(test, 'market')['ll']:.4f} | {db_:+.4f} ± {sb_:.4f} |")
    w_all = best_weight(rs)
    L += ["", f"Best weight on both seasons together (in-sample, for reference): w = {w_all:.2f}."]
    if blend_res and all(w <= 0.1 for _, w, _, _, _ in blend_res):
        L += ["", "Chosen on either season, the model's weight is close to zero: mixed with the market's "
              "price, the model adds nothing the market doesn't already know. Its value is in explaining "
              "a number (goalies, lineups, luck), not in beating the market. What the market did teach it: "
              "a smaller home edge (ROLLING.md, \"Taught by the market\")."]
    L += [""]

    # calibration
    L += ["## Calibration: when each said X%, how often did that team win?", "",
          "Grouped by the favourite's chance.", "",
          "| Favourite's chance | Market: games | Market said | Won | Model: games | Model said | Won |",
          "|---|---:|---:|---:|---:|---:|---:|"]
    for lo, hi in ((.5, .55), (.55, .6), (.6, .65), (.65, .7), (.7, 1.01)):
        cells = []
        for key in ("market", "model"):
            b = [r for r in rs if lo <= max(r[key], 1 - r[key]) < hi]
            if b:
                said = sum(max(r[key], 1 - r[key]) for r in b) / len(b)
                won = sum((r[key] >= .5) == bool(r["hw"]) for r in b) / len(b)
                cells += [str(len(b)), _pct(said), _pct(won)]
            else:
                cells += ["0", "–", "–"]
        L.append(f"| {int(100 * lo)}–{min(100, int(100 * hi))}% | " + " | ".join(cells) + " |")
    L += ["", "## Caveats", "",
          "- The model's settings were tuned on 2016–21 and its menu of variants was written after looking at "
          "seasons that include these, so the model side is, if anything, flattered.",
          "- Neither pair knows exactly the same things. At puck drop the model knows who actually dressed "
          "and started (from the box score); the market's price an hour before usually knows the starting "
          "goalies but not always the scratches. In the morning pair the model uses each team's usual goalies "
          "and last lineup, while the market six hours before often already knows the confirmed starters. "
          "So the first pair leans the model's way and the second the market's.",
          "- Kalshi's mid price has no bookmaker margin to remove, but a thin book can sit a point or two off; "
          "games whose spread was wider than 10 cents are left out.",
          "- Two seasons is about 1,800 games: enough to see a gap of 0.005 per game, not 0.001.", ""]
    summary = (f"{n} games: model minus market {d:+.4f} log loss per game (± {se:.4f}); "
               + "; ".join(f"blend w={w:.2f} from {_season(f)} on {_season(t)}: {x:+.4f} ± {s_:.4f} vs market"
                           for f, w, t, x, s_ in blend_res))
    return "\n".join(L), summary


def run(conn) -> dict:
    rs = rows(conn)
    if not rs:
        text, summary = "# The model vs. the market (Kalshi)\n\nNo games with Kalshi prices yet.\n", "no games"
    else:
        text, summary = report(rs)
    (config.ROOT / "MARKET.md").write_text(text)
    return {"rows": rs, "summary": summary}
