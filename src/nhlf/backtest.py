"""Walk-forward backtest for the pre-game models (scope section 6).

Models: M2 (team ratings + starting goalies), the M1 team model it has to beat, Elo, and
"home team always".

- Settings are tuned on 2016-17 to 2020-21 (2015-16 only warms the ratings up).
- They are then frozen and judged on 2021-22 to 2025-26, and on this season so far.
- Every prediction uses only games from earlier dates.
- Only regular-season games are scored; playoff games still teach the ratings.
- The backtest knows who actually started in goal. Live, only Daily Faceoff's report is
  known before puck drop, so real use will look slightly worse (scope section 6).
"""
import json
import math
from dataclasses import asdict, fields, replace

from . import config, model, players, util

TUNE_SEASONS = range(20162017, 20202021 + 1, 10001)
TEST_SEASONS = range(20212022, 20252026 + 1, 10001)
EPS = 1e-9


def _ll(p: float, y: int) -> float:
    p = min(max(p, EPS), 1 - EPS)
    return -math.log(p if y else 1 - p)


def skater_records(games) -> dict:
    seasons = [g["season"] for g in games]
    return players.records(min(seasons), max(max(seasons), config.CURRENT_SEASON))


def run(games, team_params=None, elo_params=None, home_rate=0.54, m2_params=None, records=None):
    """Predict every game once. Returns a list of scored rows (finished regular-season
    games only). Each goal model also gets `<name>_reg`: its regulation home win,
    away win and overtime chances."""
    models = [model.TeamModel(team_params), model.Elo(elo_params)]
    if m2_params is not None:
        models.append(model.M2Model(m2_params, records if records is not None else skater_records(games)))
    rows = []
    for g, pred in model.walk(games, models):
        if g["home_score"] is None or g["game_type"] != 2:
            continue
        went_ot = g["last_period_type"] in ("OT", "SO")
        row = {
            "season": g["season"], "game_id": g["game_id"],
            "home_won": int(g["home_score"] > g["away_score"]), "went_ot": int(went_ot),
            "reg": "ot" if went_ot else ("home" if g["home_score"] > g["away_score"] else "away"),
            "elo": pred["elo"]["home"], "home_only": home_rate,
        }
        for name in ("team_v1", "m2"):
            if name in pred:
                t = pred[name]
                row[name] = t["home"]
                row[f"{name}_reg"] = {"home": t["home_reg"], "away": t["away_reg"], "ot": t["ot"]}
                row[f"{name}_x"] = t["log_ratio"]
        if "m2" in pred:
            row["m2_usual_goalies"] = pred["m2"]["p_home_usual_goalies"]
            row["m2_usual_lineups"] = pred["m2"]["p_home_usual_lineups"]
        rows.append(row)
    return rows


def score(rows, key: str) -> dict:
    n = len(rows)
    if not n:
        return {"n": 0}
    ll = sum(_ll(r[key], r["home_won"]) for r in rows) / n
    brier = sum((r[key] - r["home_won"]) ** 2 for r in rows) / n
    acc = sum(0.5 if r[key] == 0.5 else float((r[key] > 0.5) == bool(r["home_won"]))
              for r in rows) / n  # a 50% call counts as half right
    return {"n": n, "log_loss": ll, "brier": brier, "accuracy": acc}


def reg_log_loss(rows, key: str = "team_v1") -> float:
    """Log loss of the 3-way regulation result: home win / overtime / away win."""
    return sum(-math.log(max(r[f"{key}_reg"][r["reg"]], EPS)) for r in rows) / len(rows)


def objective(rows, key: str = "team_v1") -> float:
    return score(rows, key)["log_loss"] + reg_log_loss(rows, key)


def paired(rows, a: str, b: str) -> tuple[float, float]:
    """Mean per-game log loss of b minus a, and its standard error. Negative: b is better."""
    d = [_ll(r[b], r["home_won"]) - _ll(r[a], r["home_won"]) for r in rows]
    n = len(d)
    m = sum(d) / n
    return m, math.sqrt(sum((x - m) ** 2 for x in d) / (n - 1) / n)


def _in(rows, seasons):
    s = set(seasons)
    return [r for r in rows if r["season"] in s]


# Values tried for each setting during tuning (coordinate search, a few rounds).
TEAM_GRID = {
    "xg_weight": [0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 1.0],
    "k": [0.004, 0.005, 0.006, 0.007, 0.008, 0.009, 0.010, 0.012, 0.015, 0.02],
    "k_early": [0.0, 0.5, 1.0, 2.0, 3.0],
    "early_games": [5, 10, 15, 25, 40],
    "carry": [0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.85, 0.9, 0.95, 1.0],
    "home": [0.0, 0.02, 0.04, 0.06, 0.07, 0.08, 0.09, 0.10, 0.12, 0.15],
    "b2b": [0.0, 0.02, 0.04, 0.05, 0.06, 0.07, 0.08, 0.1, 0.12],
    "k_level": [0.0, 0.0002, 0.0005, 0.001, 0.002],
    "tie_boost": [1.0, 1.1, 1.2, 1.25, 1.3, 1.35, 1.4, 1.5, 1.6],
}
# The overtime split (ot_home, ot_skill) is not searched: it is fitted on games that reached
# overtime (fit_ot). Searched against the whole-game score it went to ot_skill 3.0,
# ot_home -0.3: worse than a coin flip on overtimes themselves (M3, LIVE_BACKTEST.md).
GOALIE_GRID = {
    "g_weight": [0.0, 0.5, 1.0, 1.5],
    "g_prior": [200, 400, 800, 1600, 3200],
    "g_memory": [200, 400, 800, 1600, 6400],
    "g_new": [-0.03, -0.015, 0.0],
    "g_usage": [0.9, 0.95, 0.98],
}
LINEUP_GRID = {
    "l_alpha": [0.0, 0.005, 0.01, 0.015, 0.02, 0.03],
    "l_beta": [0.0, 0.25, 0.5, 0.75, 1.0, 1.5],
    "l_shrink": [250, 500, 1000, 2000, 4000],
    "l_new": [-0.06, -0.04, -0.02, 0.0],
    # until 15 Dec 2026 this stopped at 0.95, and tuning picked the top value
    "l_usage": [0.8, 0.85, 0.9, 0.95, 0.97, 0.98, 0.99, 0.995, 0.998, 0.999, 0.9995],
}
ELO_GRID = {"k": [3, 4, 5, 6, 7, 8, 9, 10, 12, 15], "home": [10, 20, 25, 30, 35, 40, 50, 60],
            "carry": [0.4, 0.5, 0.6, 0.65, 0.7, 0.75, 0.8, 0.9]}


def _search(start, grid: dict, score_fn, rounds: int, log, label: str):
    """Coordinate search: try each value of each setting, keep any that scores better."""
    best, best_obj = start, score_fn(start)
    for rnd in range(rounds):
        changed = False
        for name, values in grid.items():
            for v in values:
                trial = replace(best, **{name: v})
                obj = score_fn(trial)
                if obj < best_obj - 1e-6:
                    best, best_obj, changed = trial, obj, True
        log(f"{label}, round {rnd + 1}: objective {best_obj:.5f}")
        if not changed:
            break
    return best


def _m2_walk(games, prm, records) -> list[dict]:
    """Like run(), M2 only (faster, for tuning)."""
    m2 = model.M2Model(prm, records)
    rows = []
    for g, pred in model.walk(games, [m2]):
        if g["home_score"] is None or g["game_type"] != 2 or g["season"] not in TUNE_SEASONS:
            continue
        went_ot = g["last_period_type"] in ("OT", "SO")
        t = pred["m2"]
        rows.append({"season": g["season"], "home_won": int(g["home_score"] > g["away_score"]),
                     "reg": "ot" if went_ot else ("home" if g["home_score"] > g["away_score"] else "away"),
                     "went_ot": int(went_ot), "m2_x": t["log_ratio"],
                     "m2": t["home"], "m2_reg": {"home": t["home_reg"], "away": t["away_reg"], "ot": t["ot"]}})
    return rows


def fit_ot(rows, key: str, seasons) -> tuple[float, float]:
    """The overtime split (ot_home, ot_skill) fitted on the games in `seasons` that went to
    overtime: who won, against x = log(home rate / away rate)."""
    a, b = model.fit_overtime([(r[f"{key}_x"], r["home_won"]) for r in _in(rows, seasons) if r["went_ot"]])
    return a, b


def with_ot(prm, rows, key: str, seasons):
    a, b = fit_ot(rows, key, seasons)
    return replace(prm, ot_home=round(a, 4), ot_skill=round(b, 4))


def tune_m2(games, team: model.TeamParams, rounds: int = 3, log=print) -> model.M2Params:
    """M2 keeps M1's team settings and tunes only its own (goalie and lineup) settings.
    (Re-tuning the team settings as well fit the tuning seasons better but did worse on
    the test seasons.)"""
    tune_games = [g for g in games if g["season"] <= max(TUNE_SEASONS)]
    records = skater_records(tune_games)
    start = replace(model.M2Params(**asdict(team)), l_alpha=0.01, l_beta=0.5)
    best = _search(start, {**GOALIE_GRID, **LINEUP_GRID},
                   lambda prm: objective(_m2_walk(tune_games, prm, records), "m2"), rounds, log, "M2")
    best = with_ot(best, _m2_walk(tune_games, best, records), "m2", TUNE_SEASONS)
    log(f"M2 overtime split: home edge {best.ot_home:+.3f}, strength weight {best.ot_skill:.2f}")
    return best


# Each part of M2 switched off in turn, to check that every part earns its place (scope 6).
PARTS = {
    "starting goalies": {"g_weight": 0.0},
    "lineups": {"l_alpha": 0.0, "l_beta": 0.0},
    "long lineup memory (vs. 0.95)": {"l_usage": 0.95},
}


def ablation(games, m2: model.M2Params, records) -> list[dict]:
    """For each part: how much worse M2 does without it (log loss per game, ± standard error)."""
    full = _rows_m2(games, m2, records)
    out = []
    for part, off in PARTS.items():
        rows = _rows_m2(games, replace(m2, **off), records)
        for label, seasons in (("test", TEST_SEASONS), ("now", [config.CURRENT_SEASON])):
            without, with_ = _in(rows, seasons), _in(full, seasons)
            d = [_ll(x["m2"], x["home_won"]) - _ll(y["m2"], y["home_won"]) for x, y in zip(without, with_)]
            if len(d) < 30:
                continue
            m = sum(d) / len(d)
            se = math.sqrt(sum((x - m) ** 2 for x in d) / (len(d) - 1) / len(d))
            out.append({"part": part, "seasons": label, "games": len(d), "change": m, "se": se})
    return out


def _rows_m2(games, prm, records):
    m = model.M2Model(prm, records)
    return [{"season": g["season"], "home_won": int(g["home_score"] > g["away_score"]), "m2": pred["m2"]["home"]}
            for g, pred in model.walk(games, [m]) if g["home_score"] is not None and g["game_type"] == 2]


def tune(games, rounds: int = 3, log=print):
    tune_games = [g for g in games if g["season"] <= max(TUNE_SEASONS)]
    fit = lambda prm: with_ot(prm, run(tune_games, prm), "team_v1", TUNE_SEASONS)
    best = fit(model.TeamParams())
    best = _search(best, TEAM_GRID,
                   lambda prm: objective(_in(run(tune_games, prm), TUNE_SEASONS)), rounds, log, "M1 team model")
    best = fit(best)
    log(f"M1 overtime split: home edge {best.ot_home:+.3f}, strength weight {best.ot_skill:.2f}")

    elo_best = model.EloParams()
    elo_obj = score(_in(run(tune_games, best, elo_best), TUNE_SEASONS), "elo")["log_loss"]
    for _ in range(rounds):
        changed = False
        for f in fields(model.EloParams):
            for v in ELO_GRID[f.name]:
                trial = replace(elo_best, **{f.name: v})
                obj = score(_in(run(tune_games, best, trial), TUNE_SEASONS), "elo")["log_loss"]
                if obj < elo_obj - 1e-6:
                    elo_best, elo_obj, changed = trial, obj, True
        if not changed:
            break
    tuned = _in(run(tune_games, best, elo_best), TUNE_SEASONS)
    home_rate = sum(r["home_won"] for r in tuned) / len(tuned)
    return best, elo_best, home_rate


PARAMS_PATH = config.DATA_DIR / "models" / "pregame_params.json"
OPENING_PATH = config.DATA_DIR / "models" / "opening.json"  # preseason.py writes it


def load_opening() -> dict:
    """season -> team -> the net strength Kalshi's preseason prices implied (preseason.py)."""
    if not OPENING_PATH.exists():
        return {}
    d = json.loads(OPENING_PATH.read_text())
    return {s: v["teams"] for s, v in d.items() if isinstance(v, dict) and v.get("teams")}


def save_params(team, elo, home_rate, test: dict | None = None, m2=None) -> None:
    """Save the tuned settings, plus the headline test results the web page quotes."""
    PARAMS_PATH.parent.mkdir(parents=True, exist_ok=True)
    old = json.loads(PARAMS_PATH.read_text()) if PARAMS_PATH.exists() else {}
    m2d = asdict(m2) if m2 else None
    if m2d:
        m2d.pop("opening", None)  # data, kept in opening.json
    d = {"team_v1": asdict(team), "elo": asdict(elo), "m2": m2d,
         "home_rate": home_rate, "tuned_at": util.iso(util.utcnow()),
         "tuned_on": [min(TUNE_SEASONS), max(TUNE_SEASONS)], "test": test}
    if old.get("season_pick"):  # this season's pick from `backtest-rolling` (re-run it after re-tuning)
        d["season_pick"] = old["season_pick"]
    util.write_atomic(PARAMS_PATH, json.dumps(d, indent=2).encode())


def test_summary() -> dict | None:
    if not PARAMS_PATH.exists():
        return None
    return json.loads(PARAMS_PATH.read_text()).get("test")


def _known(cls, d: dict) -> dict:
    """Only the settings this version of the code knows (the file may come from another)."""
    names = {f.name for f in fields(cls)}
    return {k: v for k, v in d.items() if k in names}


def load_params():
    """The tuned settings, or the defaults in model.py if `backtest` hasn't run yet."""
    if not PARAMS_PATH.exists():
        return model.TeamParams(), model.EloParams(), 0.54
    d = json.loads(PARAMS_PATH.read_text())
    return (model.TeamParams(**_known(model.TeamParams, d["team_v1"])),
            model.EloParams(**_known(model.EloParams, d["elo"])), d["home_rate"])


def load_m2_params(with_pick: bool = True) -> model.M2Params:
    """M2's tuned settings; before M2 is tuned, M1's settings plus the goalie defaults.
    with_pick: plus the changes `backtest-rolling` picked for this season (rolling.py). Use
    with_pick=False for anything scored on past seasons: the pick was chosen on them. After
    CURRENT_SEASON moves on, the old pick no longer applies until `backtest-rolling` runs.
    The market's opening strengths (opening.json) come along either way; they only count
    where open_w, part of a pick, is above 0."""
    team, _, _ = load_params()
    prm = None
    if PARAMS_PATH.exists():
        saved = json.loads(PARAMS_PATH.read_text())
        if saved.get("m2"):
            prm = model.M2Params(**_known(model.M2Params, saved["m2"]))
            pick = saved.get("season_pick")
            if with_pick and pick and pick.get("season") == config.CURRENT_SEASON:
                prm = replace(prm, **_known(model.M2Params, pick["changes"]))
    if prm is None:
        prm = model.M2Params(**{k: v for k, v in asdict(team).items() if k != "opening"})
    return replace(prm, opening=load_opening())


# ----- report -----

def calibration(rows, key: str, edges=(0, .1, .2, .3, .4, .5, .6, .7, .8, .9, 1.0001)):
    out = []
    for lo, hi in zip(edges, edges[1:]):
        b = [r for r in rows if lo <= r[key] < hi]
        if b:
            out.append((lo, hi, len(b), sum(r[key] for r in b) / len(b),
                        sum(r["home_won"] for r in b) / len(b)))
    return out


BANDS = [("Toss-up", .50, .55), ("Lean", .55, .60), ("Favourite", .60, .67),
         ("Strong favourite", .67, 1.01)]


def pick_bands(rows, key: str):
    out = []
    for name, lo, hi in BANDS:
        b = [(max(r[key], 1 - r[key]), r[key] >= 0.5, r["home_won"]) for r in rows]
        b = [(p, (h and y) or (not h and not y)) for p, h, y in b if lo <= p < hi]
        if b:
            out.append((name, lo, hi, len(b), sum(p for p, _ in b) / len(b),
                        sum(ok for _, ok in b) / len(b)))
    return out


def _pct(x: float) -> str:
    return f"{100 * x:.1f}%"


def report(rows, team, elo, home_rate, tune_rows, m2=None, parts=None, ot_use=None) -> str:
    test = _in(rows, TEST_SEASONS)
    now_rows = _in(rows, [config.CURRENT_SEASON])
    main = "m2" if m2 is not None else "team_v1"
    keys = ([("m2", "M2: team + starting goalies")] if m2 is not None else []) + [
        ("team_v1", "M1: team model"), ("elo", "Elo"), ("home_only", f"Home team always {_pct(home_rate)}")]
    L = []
    L.append(f"# Pre-game backtest ({'M2' if m2 is not None else 'M1'})\n")
    L.append(f"_Generated {util.iso(util.utcnow())} by `python3 -I run.py backtest`._\n")
    L.append("Walk-forward: every prediction uses only games from earlier dates. Settings were "
             "tuned on 2016‑17 → 2020‑21 and then frozen. Only regular-season games are "
             "scored. Lower log loss and Brier are better.\n")

    def table(title, subset):
        L.append(f"## {title}\n")
        L.append("| Model | Games | Log loss | Brier | Picked the winner |")
        L.append("|---|---:|---:|---:|---:|")
        for k, label in keys:
            sc = score(subset, k)
            L.append(f"| {label} | {sc['n']:,} | {sc['log_loss']:.4f} | {sc['brier']:.4f} | {_pct(sc['accuracy'])} |")
        L.append("")

    table("Test seasons: 2021‑22 → 2025‑26", test)
    if now_rows:
        table(f"This season so far ({config.CURRENT_SEASON // 10000}‑{str(config.CURRENT_SEASON)[-2:]})", now_rows)

    if m2 is not None:
        L.append("## Does M2 beat M1?\n")
        L.append("Change in log loss per game, M2 minus M1 (negative = M2 better), with its "
                 "standard error. A change smaller than about two standard errors could be luck.\n")
        L.append("| Games | Change | ± | Verdict |")
        L.append("|---|---:|---:|---|")
        gap = sorted(test, key=lambda r: -abs(r["m2_usual_goalies"] - r["m2"]))
        for label, sub in (("Test seasons", test), ("This season", now_rows),
                           ("Test seasons: the 10% of games where tonight's goalies moved M2 most",
                            gap[: len(gap) // 10])):
            if len(sub) < 30:
                continue
            m, se = paired(sub, "team_v1", "m2")
            verdict = ("better" if m < -2 * se else "worse" if m > 2 * se else
                       "better, but within luck" if m < 0 else "no better")
            L.append(f"| {label} ({len(sub):,}) | {m:+.5f} | {se:.5f} | {verdict} |")
        L.append("")
        for key, what in (("m2_usual_goalies", "Tonight's goalies vs. each team's usual ones"),
                          ("m2_usual_lineups", "Tonight's skaters vs. each team's usual lineup")):
            moved = [abs(r[key] - r["m2"]) for r in test]
            L.append(f"- {what} moved M2's win chance by {100 * sum(moved) / len(moved):.1f} points on "
                     f"average; by 2 points or more in {_pct(sum(x >= 0.02 for x in moved) / len(moved))} "
                     f"of games, and by 4 or more in {_pct(sum(x >= 0.04 for x in moved) / len(moved))}.")
        L.append("")
        if parts:
            L.append("### Does each part earn its place?\n")
            L.append("How much worse M2 does with one part switched off (log loss per game; "
                     "positive = the part helps). Scope section 6: a part that doesn't help is dropped.\n")
            L.append("| Part | Seasons | Games | Without it | ± |")
            L.append("|---|---|---:|---:|---:|")
            for x in parts:
                L.append(f"| {x['part'].capitalize()} | {'Test' if x['seasons'] == 'test' else 'This season'} "
                         f"| {x['games']:,} | {x['change']:+.5f} | {x['se']:.5f} |")
            L.append("")
            L.append("Tested and left out (14 Dec 2026), because neither helped on the tuning seasons:\n")
            L.append("- **Power play / penalty kill, team level**: goals split into even-strength and "
                     "power-play parts, each team's power play matched against the other's penalty kill. "
                     "Change on the test seasons: +0.00000 ± 0.00002 at every setting tried. The team "
                     "ratings already carry it.")
            L.append("- **Power play / penalty kill, player level**: each skater's on-ice vs. off-ice "
                     "expected goals on the power play and penalty kill, added to his lineup value. Best "
                     "setting: tuning seasons −0.00001, test −0.00013 ± 0.00007, this season +0.00009 "
                     "± 0.00033. Too small and too uncertain to keep (settings `l_pp`, `l_pk` stay 0).")
            L.append("- Special teams are still shown on the **Team** screen: who is on each unit and "
                     "each player's power-play and penalty-kill numbers.\n")
            half = math.log(0.5) / math.log(m2.l_usage)
            L.append("Changed on 15 Dec 2026: **lineup memory** (`l_usage`). Tonight's skaters used to be "
                     "measured against roughly the team's last 20 games (0.95, the highest value the "
                     "tuning tried). A regular out for weeks faded out of that usual lineup, so his "
                     "absence was only partly counted: after 13 games out, MacKinnon counted as half a "
                     f"regular. The values tried now go up to {max(LINEUP_GRID['l_usage'])}, and tuning on "
                     f"2016‑21 picked {m2.l_usage} (a game counts half after about {half:,.0f} team games; "
                     "0.998 to 0.9995 all score within 0.0001 of each other, 0.9998 is worse). The row "
                     "above shows what going back to 0.95 would cost. That long-memory lineup is a "
                     "baseline the team ratings learn around, so everything the app shows as \"vs. "
                     "usual\" (the lineup line, the Missing list, the trust flags, and the \"moved M2\" "
                     "line above) still compares tonight's skaters with the recent regulars (about the "
                     "last 20 games), and so does the model when no lineup is known.\n")

    L.append(f"## By season (log loss)\n")
    L.append("| Season | Games | " + " | ".join(label.split(":")[0] for k, label in keys) + f" | {main.upper() if main == 'm2' else 'M1'} picked |")
    L.append("|---|---:|" + "---:|" * (len(keys) + 1))
    for season in sorted({r["season"] for r in rows if r["season"] >= min(TEST_SEASONS)}):
        sub = _in(rows, [season])
        scores = [score(sub, k) for k, _ in keys]
        L.append(f"| {str(season)[:4]}‑{str(season)[-2:]} | {scores[0]['n']:,} | "
                 + " | ".join(f"{x['log_loss']:.4f}" for x in scores)
                 + f" | {_pct(score(sub, main)['accuracy'])} |")
    L.append("")

    name = "M2" if main == "m2" else "the model"
    L.append(f"## Calibration: when {name} said X%, did the home team win X% of the time?\n")
    L.append("Test seasons. The goal (scope section 6) is every bucket within ±3 points; "
             "small buckets are noisy, so the ± column shows the normal range from luck alone.\n")
    L.append("| Home win chance | Games | Model said | Happened | Gap | ± from luck |")
    L.append("|---|---:|---:|---:|---:|---:|")
    for lo, hi, n, pred, act in calibration(test, main):
        luck = 2 * math.sqrt(pred * (1 - pred) / n)
        L.append(f"| {int(lo * 100)}–{min(int(hi * 100), 100)}% | {n:,} | {_pct(pred)} | {_pct(act)} "
                 f"| {100 * (act - pred):+.1f} | {100 * luck:.1f} |")
    L.append("")

    L.append("## How often the pick won, by confidence\n")
    L.append("| Band | Games | Model said | Pick won |")
    L.append("|---|---:|---:|---:|")
    for bname, lo, hi, n, pred, act in pick_bands(test, main):
        L.append(f"| {bname} ({int(lo * 100)}–{min(int(hi * 100), 100)}%) | {n:,} | {_pct(pred)} | {_pct(act)} |")
    L.append("")

    ot_pred = sum(r[f"{main}_reg"]["ot"] for r in test) / len(test)
    ot_act = sum(r["went_ot"] for r in test) / len(test)
    L.append("## Overtime\n")
    L.append(f"- Predicted share of games going to overtime: {_pct(ot_pred)}; actual: {_pct(ot_act)}.")
    L.append(f"- 3-way regulation result (home / overtime / away) log loss: {reg_log_loss(test, main):.4f} "
             f"(guessing the average rates every game: {_naive_reg(tune_rows, test):.4f}).")
    prm = m2 if m2 is not None else team
    ots = [r for r in test if r["went_ot"]]
    sig = lambda z: 1 / (1 + math.exp(-z))
    ll_ot = sum(_ll(sig(prm.ot_home + prm.ot_skill * r[f"{main}_x"]), r["home_won"]) for r in ots) / len(ots)
    L.append(f"- Who wins once it's tied after regulation: a curve in the two teams' scoring rates, "
             f"fitted on the tuning seasons' overtimes (home edge {prm.ot_home:+.3f}, strength weight "
             f"{prm.ot_skill:.2f}). On the test seasons' {len(ots):,} overtimes: log loss {ll_ot:.4f}, "
             f"vs. {math.log(2):.4f} for a coin flip. Home teams won {_pct(sum(r['home_won'] for r in ots) / len(ots))} of them.")
    L.append("- Until 14 Dec this split was searched with the other settings against the whole-game "
             "score. That pushed it to strength weight 3.0 and home edge −0.3: log loss 0.7163 on the "
             "same overtimes, worse than a coin flip. Fitting it on overtimes instead made no "
             "measurable difference to the whole-game score (+0.00017 ± 0.00054 per game on the test "
             "seasons, with the other settings unchanged), and the pre-game chance now agrees with "
             "the live model's at puck drop.")
    if ot_use:
        u, n = ot_use
        L.append(f"- For daily use the split is refitted on every completed season ({n:,} overtimes): "
                 f"home edge {u.ot_home:+.3f}, strength weight {u.ot_skill:.2f}.")
    L.append("")

    L.append("## Tuned settings\n")
    L.append("```json")
    out = {"team_v1": asdict(team), "elo": asdict(elo), "home_rate": round(home_rate, 4)}
    if m2 is not None:
        out = {"m2": {k: v for k, v in asdict(m2).items() if k != "opening"}, **out}
    L.append(json.dumps(out, indent=2))
    L.append("```\n")
    L.append("## Caveats\n")
    tb, sb = pick_bands(_in(rows, TUNE_SEASONS), main), pick_bands(test, main)
    over = sum(n * (pred - act) for *_, n, pred, act in sb) / sum(n for *_, n, _, _ in sb)
    over_tune = sum(n * (pred - act) for *_, n, pred, act in tb) / sum(n for *_, n, _, _ in tb)
    way = lambda x: f"{abs(100 * x):.1f} points {'less' if x > 0 else 'more'} often"
    L.append(f"- In the test seasons the pick won {way(over)} than the model said, on average across "
             f"the bands (tuning seasons: {way(over_tune)}). The model wasn't adjusted for this: that "
             "would mean tuning on the test seasons. The report card (M5) keeps watching it on this "
             "season's games.")
    L.append("- The backtest knows who actually started in goal and who dressed. Live predictions "
             "only know Daily Faceoff's projected or confirmed starter and projected lineup. Measured "
             "on the test seasons (15 Dec 2026): with each team's previous-game lineup and usual "
             "goalies, M2 scores about 0.6615 (lead over M1 about 0.0016 instead of 0.0025); with no "
             "lineup at all, about 0.6631, no better than M1.")
    L.append("- The test seasons have been used for several decisions since they were first scored "
             "(keeping settings, the overtime split, the lineup memory), so they flatter the model a "
             "little. ROLLING.md scores a procedure seasons ahead; the saved predictions, stamped with "
             "a settings version, are the clean check from here on.")
    L.append("- The live model adds this season's pick from ROLLING.md (the luck fade) on top of the "
             "settings in this report.")
    L.append("- Skater values come from the two seasons before each game's season (MoneyPuck), so "
             "rookies and players who were hurt last season count as 'no record'.")
    L.append("- MoneyPuck's expected-goals model was built using these same seasons, so the "
             "test seasons aren't perfectly unseen. The effect should be small.")
    L.append("- No bookmakers' odds for past seasons (free sources only). Comparison with the "
             "market starts from 13 Dec 2026, when logging began.")
    return "\n".join(L) + "\n"


def _naive_reg(train, test) -> float:
    n = len(train)
    rates = {k: sum(r["reg"] == k for r in train) / n for k in ("home", "away", "ot")}
    return sum(-math.log(rates[r["reg"]]) for r in test) / len(test)
