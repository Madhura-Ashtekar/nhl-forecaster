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


def _ll(p: float, y: int) -> float:
    p = min(max(p, 1e-9), 1 - 1e-9)
    return -math.log(p if y else 1 - p)


def predict_all(games, base: model.M2Params, records, menu=MENU) -> list[dict]:
    """Blind, walk-forward home win chance from every variant, for every finished
    regular-season game from FIRST on: {season, hw, <variant>: p}."""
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
                row = {"season": g["season"], "hw": int(g["home_score"] > g["away_score"])}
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
    this_pick = pick(sc, names, cur)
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
    L += ["", f"**In use for {_season(cur)}:** {this_pick} "
          f"(best over {_season(min(done))} to {_season(max(done))}).", "",
          "Caveat: the menu was written after earlier experiments had looked at the seasons since 2021-22 "
          "(the luck fade came from one), so this gain is an upper estimate. The fair check is the "
          "seasons still to come: this season after today, and next season.", "",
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
          "```json", json.dumps({k: v for k, v in asdict(base).items()}, indent=2), "```", ""]
    return "\n".join(L)


def save_pick(season: int, name: str, changes: dict, ev: dict) -> None:
    d = json.loads(backtest.PARAMS_PATH.read_text())
    d["season_pick"] = {"season": season, "variant": name, "changes": changes,
                        "chosen_on": [min(ev["seasons"]), max(s for s in ev["seasons"] if s < season)],
                        "rolling_change": ev["change"], "rolling_se": ev["se"],
                        "made_at": util.iso(util.utcnow())}
    util.write_atomic(backtest.PARAMS_PATH, json.dumps(d, indent=2).encode())


def run(conn, log=print) -> dict:
    games = model.load_games(conn)
    base = backtest.load_m2_params(with_pick=False)
    records = backtest.skater_records(games)
    log(f"walking {len(MENU)} variants over every season since {_season(FIRST)} ...")
    rows = predict_all(games, base, records)
    ev = evaluate(rows)
    cur = config.CURRENT_SEASON
    name = pick(ev["scores"], ev["names"], cur)
    save_pick(cur, name, MENU[name], ev)
    (config.ROOT / "ROLLING.md").write_text(report(ev, base))
    ev["this_season"] = name
    return ev
