"""Re-tune every season: does picking settings from recent seasons beat fixed settings?

`backtest` tunes once, on 2016-17 to 2020-21, and tests on the five seasons after. But
hockey drifts: since 2021-22 the model does better taking back part of recent luck, and
since 2022-23 trusting expected goals more. So this tests a procedure instead of one set of
settings: each summer, look at a short menu of variants of today's settings, keep the one
that scored best on every season so far, and use it for the next season.

Every variant's predictions are made blind and walk-forward (results hidden until the day is
over, as in blindtest.py), and a season's pick uses only the seasons before it, so the
scores for 2021-22 onward are fair. The menu was written by hand after earlier experiments
looked at those seasons, so treat the gain as an upper estimate (ROLLING.md says so too).

Since Kalshi's prices are saved (`kalshi`, from 2025-26), a season with market prices before
it is picked differently: by how closely each variant matched the market's closing price
(cross-entropy) on those seasons, rather than by results. The market's price is a far less
noisy target than win/loss, and on 2025-27 it picked better than results did (MARKET.md).
Without market data the pick falls back to results.

The pick for this season is saved in data/models/pregame_params.json ("season_pick") and
applied on top of the tuned settings (backtest.load_m2_params). Run `backtest-rolling` again
after `backtest`, since the menu varies whatever `backtest` tuned.
"""
import json
import math
from dataclasses import asdict, replace

from . import backtest, blindtest, config, model, util

FIRST = 20162017          # the first season scored (2015-16 only warms the ratings up)
FIRST_PICKED = 20212022   # the first season whose pick is scored (earlier ones are in backtest's tuning set)

# name -> changes to today's tuned M2 settings
MENU = {
    "today's settings": {},
    "xG weight 0.5": {"xg_weight": 0.5},
    "xG weight 0.7": {"xg_weight": 0.7},
    "xG weight 1.0": {"xg_weight": 1.0},
    "learning rate 0.006": {"k": 0.006},
    "learning rate 0.011": {"k": 0.011},
    "home ice 0.05": {"home": 0.05},
    "home ice 0.07": {"home": 0.07},
    "goalie weight 1.0": {"g_weight": 1.0},
    "goalie weight 2.0": {"g_weight": 2.0},
    "on-ice impact 0.5": {"l_beta": 0.5},
    "on-ice impact 1.0": {"l_beta": 1.0},
    "luck fade 20 games, 0.1": {"luck_games": 20, "luck_c": 0.1},
    "luck fade 20 games, 0.2": {"luck_games": 20, "luck_c": 0.2},
    "luck fade 10 games, 0.1": {"luck_games": 10, "luck_c": 0.1},
    "xG weight 0.5 + luck fade 20, 0.1": {"xg_weight": 0.5, "luck_games": 20, "luck_c": 0.1},
    "xG weight 0.7 + luck fade 20, 0.1": {"xg_weight": 0.7, "luck_games": 20, "luck_c": 0.1},
}
BASE = "today's settings"
LUCK = {"luck_games": 20, "luck_c": 0.1}
# More variants for the market rule only (the results rule keeps MENU, so its record since
# 2021-22 is unchanged). Written after seeing that the model rated home teams higher than the
# market on 2025-27, so ROLLING.md flags the market rule's gain as an upper estimate too.
MARKET_EXTRAS = {
    "home ice 0.03": {"home": 0.03},
    "home ice 0.05 + luck fade": {"home": 0.05, **LUCK},
    "home ice 0.07 + luck fade": {"home": 0.07, **LUCK},
    "goalie weight 1.0 + luck fade": {"g_weight": 1.0, **LUCK},
    "on-ice impact 0.5 + luck fade": {"l_beta": 0.5, **LUCK},
    "luck fade 20 games, 0.05": {"luck_games": 20, "luck_c": 0.05},
    "learning rate 0.011 + luck fade": {"k": 0.011, **LUCK},
    "learning rate 0.006 + luck fade": {"k": 0.006, **LUCK},
    # opening ratings from Kalshi's preseason playoff prices (preseason.py), from 2025-26
    "luck fade + market opening 0.5": {**LUCK, "open_w": 0.5},
    "home ice 0.07 + luck fade + market opening 0.25": {"home": 0.07, **LUCK, "open_w": 0.25},
    "home ice 0.07 + luck fade + market opening 0.5": {"home": 0.07, **LUCK, "open_w": 0.5},
    "home ice 0.07 + luck fade + market opening 0.75": {"home": 0.07, **LUCK, "open_w": 0.75},
    # controls: plain regression to the mean over the summer, no market (a fair rival to the opening)
    "home ice 0.07 + luck fade + carry 0.9": {"home": 0.07, **LUCK, "carry": 0.9},
    "home ice 0.07 + luck fade + carry 0.8": {"home": 0.07, **LUCK, "carry": 0.8},
}
ALL = {**MENU, **MARKET_EXTRAS}


def _ll(p: float, y: int) -> float:
    p = min(max(p, 1e-9), 1 - 1e-9)
    return -math.log(p if y else 1 - p)


def predict_all(games, base: model.M2Params, records, menu=ALL) -> list[dict]:
    """Blind, walk-forward home win chance from every variant, for every finished
    regular-season game from FIRST on: {game_id, season, hw, <variant>: p}."""
    models = {name: model.M2Model(replace(base, **ch), records) for name, ch in menu.items()}
    rows, i = [], 0
    while i < len(games):
        day = games[i]["game_date"]
        j = i
        while j < len(games) and games[j]["game_date"] == day:
            j += 1
        batch = games[i:j]
        for m in models.values():
            if m.season != batch[0]["season"]:
                m.new_season(batch[0]["season"])
        for g in batch:  # every prediction for the day before any of the day's results
            if g["game_type"] == 2 and g["home_score"] is not None and g["season"] >= FIRST:
                b = blindtest.blind(g)
                row = {"game_id": g["game_id"], "season": g["season"],
                       "hw": int(g["home_score"] > g["away_score"])}
                for name, m in models.items():
                    row[name] = m.predict(b)["home"]
                rows.append(row)
        for g in batch:
            for m in models.values():
                m.update(g)
        i = j
    return rows


def season_scores(rows, names) -> dict:
    """(season, variant) -> (summed log loss, games)."""
    out = {}
    for r in rows:
        for k in names:
            s, n = out.get((r["season"], k), (0.0, 0))
            out[(r["season"], k)] = (s + _ll(r[k], r["hw"]), n + 1)
    return out


def pick(scores, names, before: int) -> str:
    """The variant with the lowest log loss over every scored season before `before`."""
    prior = {s for s, _ in scores if s < before}
    return min(names, key=lambda k: (sum(scores[(s, k)][0] for s in prior), k != BASE))


def _ce(p: float, q: float) -> float:
    """Cross-entropy of a prediction p against the market's probability q."""
    p = min(max(p, 1e-9), 1 - 1e-9)
    return -(q * math.log(p) + (1 - q) * math.log(1 - p))


def market_prices(conn) -> dict[int, float]:
    return {r["game_id"]: r["p_home"] for r in conn.execute(
        "SELECT game_id, p_home FROM market_prices WHERE source = 'kalshi' AND moment = 'close'")}


def market_scores(rows, prices, names) -> dict:
    """(season, variant) -> (summed cross-entropy against the market's closing price, games)."""
    out = {}
    for r in rows:
        q = prices.get(r["game_id"])
        if q is None:
            continue
        for k in names:
            tot, n = out.get((r["season"], k), (0.0, 0))
            out[(r["season"], k)] = (tot + _ce(r[k], q), n + 1)
    return out


MIN_MARKET_GAMES = 500  # a season needs this many priced games to teach


def market_pick(mscores, names, before: int) -> str | None:
    """The variant closest to the market over every season before `before` that has enough
    market prices; None if there's no such season."""
    prior = {s for s, k in mscores if s < before and k == BASE and mscores[(s, k)][1] >= MIN_MARKET_GAMES}
    if not prior:
        return None
    return min(names, key=lambda k: (sum(mscores[(s, k)][0] for s in prior), k != BASE))


def market_check(rows, mscores, picks: dict) -> dict:
    """For each season the market rule could pick (market data before it): its pick, and the
    change in log loss on that season's results against the results rule's pick."""
    out = {}
    for s in sorted({r["season"] for r in rows}):
        mp = market_pick(mscores, list(ALL), s)
        if mp is None or s not in picks:
            continue
        mean, se, n = _change(rows, s, mp, picks[s])
        out[s] = {"pick": mp, "results_pick": picks[s], "change": mean, "se": se, "n": n}
    return out


def _change(rows, season, a, b) -> tuple[float, float, int]:
    d = [_ll(r[a], r["hw"]) - _ll(r[b], r["hw"]) for r in rows if r["season"] == season]
    n = len(d)
    mean = sum(d) / n
    return mean, (math.sqrt(sum((x - mean) ** 2 for x in d) / (n - 1) / n) if n > 1 else 0.0), n


def market_reverse(rows, mscores, picks: dict) -> dict:
    """A check backwards in time: taught on the later seasons' market prices, scored on an
    earlier season's results (against that season's results pick)."""
    msea = sorted({s for s, k in mscores if k == BASE and mscores[(s, k)][1] >= MIN_MARKET_GAMES})
    out = {}
    for s in msea:
        later = [t for t in msea if t > s]
        if not later or s not in picks:
            continue
        mp = min(ALL, key=lambda k: (sum(mscores[(t, k)][0] for t in later), k != BASE))
        mean, se, n = _change(rows, s, mp, picks[s])
        out[s] = {"pick": mp, "taught_on": later, "results_pick": picks[s], "change": mean, "se": se, "n": n}
    return out


def without_opening(name: str) -> str | None:
    """The variant with the same changes as `name` but no market opening, if there is one."""
    ch = ALL.get(name) or {}
    if not ch.get("open_w"):
        return None
    rest = {k: v for k, v in ch.items() if k != "open_w"}
    return next((k for k, v in ALL.items() if v == rest), BASE if not rest else None)


def opening_alone(rows, picks: dict) -> dict:
    """What the market opening adds by itself: each season's pick against the same settings
    without it (the checks above compare against the results rule's pick, so they also count
    the other changes)."""
    out = {}
    for s, k in picks.items():
        other = without_opening(k)
        if other:
            mean, se, n = _change(rows, s, k, other)
            out[s] = {"pick": k, "without": other, "change": mean, "se": se, "n": n}
    return out


def evaluate(rows, names=None) -> dict:
    names = names or list(MENU)
    scores = season_scores(rows, names)
    seasons = sorted({s for s, _ in scores})
    picks = {s: pick(scores, names, s) for s in seasons if s >= FIRST_PICKED}
    diffs = [_ll(r[picks[r["season"]]], r["hw"]) - _ll(r[BASE], r["hw"]) for r in rows if r["season"] in picks]
    n = len(diffs)
    mean = sum(diffs) / n
    se = math.sqrt(sum((d - mean) ** 2 for d in diffs) / (n - 1) / n)
    by_season = {}
    for s in picks:
        d = [_ll(r[picks[s]], r["hw"]) - _ll(r[BASE], r["hw"]) for r in rows if r["season"] == s]
        by_season[s] = (sum(d) / len(d), len(d))
    return {"names": names, "scores": scores, "seasons": seasons, "picks": picks,
            "change": mean, "se": se, "n": n, "by_season": by_season}


def _season(s: int) -> str:
    return f"{str(s)[:4]}-{str(s)[6:]}"


def report(ev: dict, base: model.M2Params) -> str:
    sc, names, seasons = ev["scores"], ev["names"], ev["seasons"]
    cur = config.CURRENT_SEASON
    done = [s for s in seasons if s < cur]
    this_pick = ev.get("this_season") or pick(sc, names, cur)
    results_pick = pick(sc, names, cur)
    L = ["# Re-tuning every season", "",
         f"_Written by `python3 -I run.py backtest-rolling` on {util.iso(util.utcnow())[:10]}._", "",
         "`backtest` tunes the model once, on 2016-17 to 2020-21. This report tests a different procedure: "
         "each summer, try a short menu of variants of those settings and keep the one with the lowest log "
         "loss over all seasons so far. Every prediction is blind and walk-forward, and each season's pick "
         "uses only earlier seasons.", "",
         "## Does it help?", "",
         f"Over {_season(min(ev['picks']))} to {_season(max(ev['picks']))} ({ev['n']} games), the picked "
         f"variant changed log loss by **{ev['change']:+.4f} per game (± {ev['se']:.4f})** compared with "
         f"keeping today's settings all along (lower is better).", "",
         "| Season | Picked (from the seasons before) | Change vs today's settings | Games |",
         "|---|---|---|---|"]
    for s, k in ev["picks"].items():
        d, n = ev["by_season"][s]
        L.append(f"| {_season(s)}{' (so far)' if s == cur else ''} | {k} | {d:+.4f} | {n} |")
    ms, mc = ev.get("market_scores") or {}, ev.get("market_check") or {}
    if this_pick == results_pick:
        L += ["", f"**In use for {_season(cur)}:** {this_pick} "
              f"(best over {_season(min(done))} to {_season(max(done))})."]
    else:
        L += ["", f"**In use for {_season(cur)}:** {this_pick}, taught by the market (next section). "
              f"Picked on results, it would be {results_pick} (best over {_season(min(done))} to "
              f"{_season(max(done))})."]
    L += ["", "Caveat: the menu was written after earlier experiments had looked at the seasons since 2021-22 "
          "(the luck fade came from one), so this gain is an upper estimate. The fair check is the "
          "seasons still to come: this season after today, and next season.", ""]
    msea = sorted({s for s, k in ms if k == BASE})
    if msea:
        L += ["## Taught by the market", "",
              "Kalshi's closing prices exist from 2025-26 (`kalshi`, MARKET.md). A market price is a much less "
              "noisy target than a win or a loss, so for a season with market prices before it, the pick is "
              "the variant whose chances came closest to the market's (lowest cross-entropy; the menu above "
              f"plus {len(MARKET_EXTRAS)} combinations). Every variant's chances are still blind and walk-forward.", "",
              "| Variant | " + " | ".join(f"{_season(s)} ({ms[(s, BASE)][1]} games)" for s in msea) + " |",
              "|---|" + "---|" * len(msea)]
        ranked = sorted(ALL, key=lambda k: sum(ms[(s, k)][0] / ms[(s, k)][1] for s in msea))
        for k in ranked[:8] + ([BASE] if BASE not in ranked[:8] else []):
            L.append(f"| {k} | " + " | ".join(f"{ms[(s, k)][0] / ms[(s, k)][1]:.5f}" for s in msea) + " |")
        L += ["", "Cross-entropy against the market's price, the 8 closest variants and today's settings "
              "(the market against itself would score its own entropy, the floor)."]
        for s, c in mc.items():
            L += ["", f"**Checked on {_season(s)}'s results{' so far' if s == cur else ''}** ({c['n']} games): "
                  f"the market's pick ({c['pick']}) changed log loss by **{c['change']:+.4f} per game "
                  f"(± {c['se']:.4f})** compared with the results rule's pick ({c['results_pick']})."]
        for s, c in (ev.get("market_reverse") or {}).items():
            L += ["", f"Backwards in time, as a second check: taught on "
                  f"{', '.join(_season(t) for t in c['taught_on'])}'s prices, the market picks {c['pick']}; "
                  f"on {_season(s)}'s results that changes log loss by {c['change']:+.4f} (± {c['se']:.4f}) "
                  f"against that season's results pick ({c['results_pick']}), over {c['n']} games."]
        alone = ev.get("opening_alone") or {}
        if alone:
            L += ["", "**The market opening by itself**, against the same settings without it:"]
            for s, c in sorted(alone.items()):
                L.append(f"- {_season(s)}{' so far' if s == cur else ''}: {c['change']:+.4f} per game "
                         f"(± {c['se']:.4f}) over {c['n']} games ({c['pick']} vs {c['without']})")
            L += ["", "The carry variants are a fair rival: they pull every team toward average over the "
                  "summer, with no market at all. Picking by closeness to the market favours any variant that "
                  "borrows the market's own preseason view, so these results checks matter more than the "
                  "cross-entropy table."]
        L += ["", "Caveat: the extra variants were written after seeing, on 2025-27, that the model rated home "
              "teams higher than the market did and fell furthest behind it in October (hence the market "
              "opening, preseason.py). The forward check is one part-season so far. Treat the gain as "
              "promising, not proven, until more of this season is in.", ""]
    L += [
          "## Every variant, season by season", "",
          "Log loss for today's settings; for every other variant, the change from it (negative = better).", "",
          "| Variant | " + " | ".join(_season(s)[2:] for s in seasons) + " |",
          "|---|" + "---|" * len(seasons)]
    for k in names:
        cells = []
        for s in seasons:
            tot, n = sc[(s, k)]
            if k == BASE:
                cells.append(f"{tot / n:.4f}")
            else:
                cells.append(f"{(tot - sc[(s, BASE)][0]) / n:+.4f}")
        L.append(f"| {k} | " + " | ".join(cells) + " |")
    L += ["", "What the variants change (model.py, M2Params): `xg_weight` is the share of expected goals "
          "(vs actual goals) the ratings learn from; `k` how far one game moves a rating; `home` home ice; "
          "`g_weight` how much the starting goalie counts; `l_beta` how much a skater's on-ice impact counts; "
          "the luck fade takes back part of each team's recent goals minus expected goals.", "",
          f"Base settings: tuned by `backtest` on {_season(min(backtest.TUNE_SEASONS))} to "
          f"{_season(max(backtest.TUNE_SEASONS))}, with the overtime split refitted on every completed season "
          "(the same for every variant).", "",
          "```json", json.dumps({k: v for k, v in asdict(base).items() if k != "opening"}, indent=2),
          "```", ""]
    return "\n".join(L)


def save_pick(season: int, name: str, changes: dict, ev: dict, rule: str = "results") -> None:
    """Save this season's pick, and every past season's (for checks that need the settings
    a past season would have had, like MARKET.md)."""
    d = json.loads(backtest.PARAMS_PATH.read_text())
    past = {str(s): {"variant": k, "changes": ALL[k], "rule": "results"} for s, k in ev["picks"].items()}
    for s, c in (ev.get("market_check") or {}).items():
        past[str(s)] = {"variant": c["pick"], "changes": ALL[c["pick"]], "rule": "market"}
    d["season_pick"] = {"season": season, "variant": name, "changes": changes, "rule": rule,
                        "chosen_on": [min(ev["seasons"]), max(s for s in ev["seasons"] if s < season)],
                        "rolling_change": ev["change"], "rolling_se": ev["se"],
                        "past": past, "made_at": util.iso(util.utcnow())}
    util.write_atomic(backtest.PARAMS_PATH, json.dumps(d, indent=2).encode())


def run(conn, log=print) -> dict:
    games = model.load_games(conn)
    base = backtest.load_m2_params(with_pick=False)
    records = backtest.skater_records(games)
    log(f"walking {len(ALL)} variants over every season since {_season(FIRST)} ...")
    rows = predict_all(games, base, records)
    ev = evaluate(rows)
    ev["market_scores"] = market_scores(rows, market_prices(conn), list(ALL))
    ev["market_check"] = market_check(rows, ev["market_scores"], ev["picks"])
    cur = config.CURRENT_SEASON
    name = market_pick(ev["market_scores"], list(ALL), cur)
    rule = "market"
    if name is None:
        name, rule = pick(ev["scores"], ev["names"], cur), "results"
    ev["this_season"] = name
    ev["market_reverse"] = market_reverse(rows, ev["market_scores"], ev["picks"])
    alone = {s: c["pick"] for s, c in ev["market_check"].items()}
    alone.update({s: c["pick"] for s, c in ev["market_reverse"].items()})
    ev["opening_alone"] = opening_alone(rows, alone)
    save_pick(cur, name, ALL[name], ev, rule)
    (config.ROOT / "ROLLING.md").write_text(report(ev, base))
    return ev
