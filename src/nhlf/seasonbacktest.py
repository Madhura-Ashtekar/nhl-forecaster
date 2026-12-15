"""Season-odds backtest (scope section 6, "Season"): replay past seasons from the same
calendar dates and check the odds against what happened.

- Seasons with today's format (82 games, top 3 per division + 2 wild cards). 2019-20
  (stopped by the pandemic) and 2020-21 (56 games, realigned) are left out.
- Tuned on 2016-17 to 2018-19, judged on 2021-22 to 2025-26.
- From each start date, games on or after it are hidden from the model (results,
  goalies, lineups), exactly as they are unknown today.
- Scores: log loss and Brier on "made the playoffs" for every team; projected vs. actual
  points; how often the actual points fell inside the 10th-90th percentile range; and a
  log score for the whole points distribution. The settings are tuned on the sum of the
  two log scores (points, and made the playoffs): the points score uses every team's
  actual total, so it is less noisy than "made the playoffs" alone.
"""
import math
import os
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace

from . import config, db, model, season, util

TUNE = (20162017, 20172018, 20182019)
TEST = (20212022, 20222023, 20232024, 20242025, 20252026)
DATES = ("11-01", "11-15", "12-01", "12-15", "01-01", "01-15", "02-01", "02-15", "03-01", "03-15")
NOW_SD = (0.0, 0.04, 0.08)
DRIFT_SD = (0.0, 0.04, 0.08, 0.12, 0.16, 0.2, 0.24)
SHRINK = (0.0, 0.25, 0.5)
DRIFT_SCALED = (0.08, 0.12, 0.16, 0.2, 0.24, 0.28, 0.32, 0.4)   # over a whole season, scaled by the share left
TIE = 0.005   # tuning objective: how close the best time-scaled setting must be to be preferred
WINDOW = 2   # points log score: the chance of finishing within 2 points of the actual total, per point
TUNE_SIMS, TEST_SIMS = 1000, 4000
REPORT = config.ROOT / "SEASON_BACKTEST.md"
EPS = 1e-4


def start_date(s: int, md: str) -> str:
    year = s // 10000 if md >= "07-01" else s % 10000
    return f"{year}-{md}"


def truth(conn, s: int) -> dict:
    """What happened: final points, playoff teams, division winners, the Cup winner."""
    teams = {r["team"]: dict(r) for r in conn.execute("SELECT * FROM season_teams WHERE season = ?", (s,))}
    po = conn.execute("SELECT home, away, home_score, away_score, game_date FROM games WHERE season = ? "
                      "AND game_type = 3 AND home_score IS NOT NULL ORDER BY game_date, game_id", (s,)).fetchall()
    made = {x for r in po for x in (r["home"], r["away"])}
    last = po[-1]
    champ = last["home"] if last["home_score"] > last["away_score"] else last["away"]
    return {"points": {t: r["points"] for t, r in teams.items()}, "made": made, "champ": champ,
            "div_winner": {t for t, r in teams.items() if r["division_rank"] == 1},
            "divisions": {t: (r["division"], r["conference"]) for t, r in teams.items()}}


def _task(s: int, md: str, variants: list[tuple[str, season.SeasonParams, bool]], sims: int):
    """Build one start date of one season and run every variant on it."""
    conn = db.connect()
    games = model.load_games(conn)
    tr = truth(conn, s)
    as_of = start_date(s, md)
    st = season.build(games, s, as_of, tr["divisions"])
    eq = _equal(st)
    out = []
    for name, prm, equal in variants:
        acc = season.simulate(eq if equal else st, prm, sims, seed=(s % 10000) * 100 + DATES.index(md))
        out.append((name, prm, season.summarize(st, acc)))
    conn.close()
    pace = {t: st.pts[i] / max(1, st.gp[i]) * st.total_games for i, t in enumerate(st.teams)}
    return s, md, tr, out, pace, len(st.games)


def _equal(st: season.Setup) -> season.Setup:
    """The same season with every team equally good: what the standings and luck alone say."""
    avg_home_reg = sum(g[5][season.HALF] for g in st.games) / len(st.games)
    avg_away_reg = sum(g[6][season.HALF] - g[5][season.HALF] for g in st.games) / len(st.games)
    n = 2 * season.HALF + 1
    flat = ([avg_home_reg] * n, [avg_home_reg + avg_away_reg] * n, [0.5] * n)
    games = [(h, a, k, tau, 0.0, *flat) for h, a, k, tau, *_ in st.games]
    m = sum(v[0] for v in st.pair.values()) / len(st.pair)
    x = sum(v[1] for v in st.pair.values()) / len(st.pair)
    return replace(st, games=games, pair={k: (m, x) for k in st.pair})


def score(rows, tr) -> dict:
    ll = br = div_br = pts_se = inside = pts_ls = 0.0
    n = len(rows)
    for x in rows:
        y = x["team"] in tr["made"]
        p = min(max(x["p_playoffs"], EPS), 1 - EPS)
        ll -= math.log(p if y else 1 - p)
        br += (x["p_playoffs"] - y) ** 2
        d = x["team"] in tr["div_winner"]
        div_br += (x["p_division"] - d) ** 2
        actual = tr["points"][x["team"]]
        pts_se += (x["proj_points"] - actual) ** 2
        inside += x["points_lo"] <= actual <= x["points_hi"]
        h = x["hist"]
        sims = sum(h.values())
        near = sum(h.get(v, 0) for v in range(actual - WINDOW, actual + WINDOW + 1))
        pts_ls -= math.log(max(near, 0.5) / sims / (2 * WINDOW + 1))
    cup = next(x["p_cup"] for x in rows if x["team"] == tr["champ"])
    return {"n": n, "ll": ll, "brier": br, "div_brier": div_br, "pts_se": pts_se, "inside": inside, "pts_ls": pts_ls,
            "cup_ll": -math.log(max(cup, EPS)), "cup_p": cup}


def playoff_series(conn, seasons=TUNE + TEST) -> list[dict]:
    """Every past playoff series, with the model's chance for the team with home ice, from
    the ratings at the end of the regular season (what the season simulation uses)."""
    from collections import defaultdict
    from . import backtest
    games = model.load_games(conn)
    prm = backtest.load_m2_params(with_pick=False)  # past seasons
    records = backtest.skater_records(games)
    out = []
    for s in seasons:
        m2 = model.M2Model(prm, records)
        for _ in model.walk([g for g in games if g["season"] < s or (g["season"] == s and g["game_type"] == 2)], [m2]):
            pass

        def game_p(h, a):
            q = m2.predict({"game_id": 0, "home": h, "away": a, "home_b2b": 0, "away_b2b": 0, "game_type": 3,
                            "goalies": None, "starters": None, "lineups": None})
            return season.playoff_game((math.log(q["lam_home"]) + math.log(q["lam_away"])) / 2, q["log_ratio"],
                                       prm.tie_boost)
        by_pair = defaultdict(list)
        for g in games:
            if g["season"] == s and g["game_type"] == 3 and g["home_score"] is not None:
                by_pair[frozenset((g["home"], g["away"]))].append(g)
        for gs in by_pair.values():
            gs.sort(key=lambda g: (g["game_date"], g["game_id"]))
            hi, lo = gs[0]["home"], gs[0]["away"]
            wins = defaultdict(int)
            for g in gs:
                wins[g["home"] if g["home_score"] > g["away_score"] else g["away"]] += 1
            ph, pa = game_p(hi, lo), 1 - game_p(lo, hi)
            out.append({"season": s, "hi": hi, "lo": lo, "p": season.series_win(ph, pa),
                        "hi_won": int(wins[hi] > wins[lo]), "games": len(gs),
                        "home_won": sum(g["home_score"] > g["away_score"] for g in gs),
                        "p_games": sum(ph if g["home"] == hi else 1 - pa for g in gs)})
    return out


def _series_section(rows) -> list[str]:
    n = len(rows)
    ll = lambda p, y: -math.log(p if y else 1 - p)
    rate = sum(r["hi_won"] for r in rows) / n
    L = ["## Playoff series (scope M6)\n",
         f"Every playoff series in these {len({r['season'] for r in rows})} seasons ({n}), with the model's chance "
         "from the ratings at the end of the regular season.\n",
         "| Method | Log loss |", "|---|---:|",
         f"| Model | {sum(ll(r['p'], r['hi_won']) for r in rows) / n:.4f} |",
         f"| The team with home ice wins {100 * rate:.0f}% (what happened) | {sum(ll(rate, r['hi_won']) for r in rows) / n:.4f} |",
         f"| Coin flip | {math.log(2):.4f} |", "",
         "| Favourite's chance | Series | Said | Favourite won |", "|---|---:|---:|---:|"]
    fav = [(max(r["p"], 1 - r["p"]), r["hi_won"] if r["p"] >= 0.5 else 1 - r["hi_won"]) for r in rows]
    for lo, hi in ((0.5, 0.6), (0.6, 0.7), (0.7, 0.8), (0.8, 1.0)):
        b = [x for x in fav if lo <= x[0] < hi]
        if b:
            L.append(f"| {int(100 * lo)}–{int(100 * hi)}% | {len(b)} | {100 * sum(x[0] for x in b) / len(b):.1f}% "
                     f"| {100 * sum(x[1] for x in b) / len(b):.1f}% |")
    g = sum(r["games"] for r in rows)
    L.append(f"\nPlayoff games: home teams won {100 * sum(r['home_won'] for r in rows) / g:.1f}% of {g}; "
             f"the model said {100 * sum(r['p_games'] for r in rows) / g:.1f}% on average.\n")
    return L


def _add(a: dict, b: dict) -> dict:
    return {k: a.get(k, 0) + v for k, v in b.items()}


def _run(tasks, workers):
    if workers <= 1:
        return [_task(*t) for t in tasks]
    with ProcessPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(_task, *zip(*tasks)))


def run(log=print, workers: int | None = None) -> dict:
    workers = workers if workers is not None else min(8, os.cpu_count() or 1)
    grid = [(f"{a}/{b}/{c}", season.SeasonParams(a, b, c), False)
            for a in NOW_SD for b in DRIFT_SD for c in SHRINK]
    grid += [(f"{a}/{b}/0.0 scaled", season.SeasonParams(a, b, 0.0, True), False)
             for a in NOW_SD for b in DRIFT_SCALED]
    log(f"tuning: {len(TUNE)} seasons x {len(DATES)} dates x {len(grid)} settings, {TUNE_SIMS} seasons each")
    res = _run([(s, md, grid, TUNE_SIMS) for s in TUNE for md in DATES], workers)
    tot: dict[str, dict] = {}
    for s, md, tr, out, _, _ in res:
        for name, prm, rows in out:
            tot[name] = _add(tot.get(name, {}), score(rows, tr))
    tune_table = sorted(((name, t["ll"] / t["n"], t["brier"] / t["n"], t["inside"] / t["n"], t["pts_ls"] / t["n"])
                         for name, t in tot.items()), key=lambda x: x[4] + x[1])
    # Time-scaled drift is preferred when it is within TIE of the best on the tuning objective:
    # from November to March the two can't be told apart (SEASON_BACKTEST.md), and only the
    # scaled one goes to zero as the season runs out, which late-season and playoff odds need.
    obj = {name: ls + ll for name, ll, _, _, ls in tune_table}
    best_name = tune_table[0][0]
    scaled = min((n for n in obj if n.endswith("scaled")), key=obj.get)
    if obj[scaled] - obj[best_name] <= TIE:
        best_name = scaled
    best = next(prm for name, prm, _ in grid if name == best_name)
    row = next(x for x in tune_table if x[0] == best_name)
    log(f"chosen: {best_name} (points log score {row[4]:.4f}, playoff log loss {row[1]:.4f})")

    other_name = next(name for name, *_ in tune_table if name.endswith("scaled") != best_name.endswith("scaled"))
    other = next(prm for name, prm, _ in grid if name == other_name)
    log(f"best of the other drift kind: {other_name}")
    variants = [("Model, tuned", best, False),
                (f"Model, best {'constant' if best.time_scaled else 'time-scaled'} drift ({other_name.replace(' scaled', '')})",
                 other, False),
                ("Model, no uncertainty", season.SeasonParams(0.0, 0.0, 0.0), False),
                ("Standings + luck only", season.SeasonParams(0.0, 0.0, 0.0), True)]
    log(f"test: {len(TEST)} seasons x {len(DATES)} dates, {TEST_SIMS} seasons each")
    test = _run([(s, md, variants, TEST_SIMS) for s in TEST for md in DATES], workers)
    log("playoff series...")
    conn = db.connect()
    series_rows = playoff_series(conn)
    conn.close()
    summary = _write(best, tune_table, test, variants, series_rows)
    season.save_params(best, summary)
    return summary


def _write(best, tune_table, test, variants, series_rows=None) -> dict:
    names = [v[0] for v in variants]
    by_date = {md: {n: {} for n in names} for md in DATES}
    overall = {n: {} for n in names}
    pace = {}
    calib = {n: [[0, 0.0, 0] for _ in range(10)] for n in names}
    champs = []
    for s, md, tr, out, pc, left in test:
        for name, prm, rows in out:
            sc = score(rows, tr)
            by_date[md][name] = _add(by_date[md][name], sc)
            overall[name] = _add(overall[name], sc)
            for x in rows:
                b = min(9, int(x["p_playoffs"] * 10))
                c = calib[name][b]
                c[0] += 1
                c[1] += x["p_playoffs"]
                c[2] += x["team"] in tr["made"]
            if name == names[0] and md == "12-15":
                champs.append((s, tr["champ"], next(x["p_cup"] for x in rows if x["team"] == tr["champ"]),
                               sorted(rows, key=lambda x: -x["p_cup"])[0]))
        se = sum((pc[t] - tr["points"][t]) ** 2 for t in pc)
        pace[md] = _add(pace.get(md, {}), {"se": se, "n": len(pc)})

    L = [f"# Season-odds backtest (M4)\n",
         f"_Generated {util.iso(util.utcnow())} by `python3 -I run.py backtest-season`._\n",
         "Each past season is replayed from ten dates (the 1st and 15th of each month, Nov → Mar). "
         "From each date the model knows only the games before it, simulates the rest of the "
         "season and the playoffs, and is scored on what happened. Settings tuned on 2016‑17 → "
         "2018‑19, judged on 2021‑22 → 2025‑26 (2019‑20 and 2020‑21 had other formats).\n",
         "## Test seasons: all ten dates\n",
         "Per team per date. Lower log loss and Brier are better; \"inside the range\" should be about 80%.\n",
         "| Method | Made the playoffs: log loss | Brier | Won the division: Brier | Points: error (RMS) | Actual points inside the 10–90% range | Points log score |",
         "|---|---:|---:|---:|---:|---:|---:|"]
    for n in names:
        t = overall[n]
        L.append(f"| {n} | {t['ll'] / t['n']:.4f} | {t['brier'] / t['n']:.4f} | {t['div_brier'] / t['n']:.4f} "
                 f"| {math.sqrt(t['pts_se'] / t['n']):.1f} | {100 * t['inside'] / t['n']:.0f}% | {t['pts_ls'] / t['n']:.3f} |")
    pn = sum(v["n"] for v in pace.values())
    L.append(f"| Points pace (points per game so far × games) | – | – | – | "
             f"{math.sqrt(sum(v['se'] for v in pace.values()) / pn):.1f} | – | – |")
    L.append("")
    L.append("## By start date (made the playoffs, log loss; points error)\n")
    L.append("| From | " + " | ".join(names) + " | Points error, model | Points error, pace |")
    L.append("|---|" + "---:|" * (len(names) + 2))
    for md in DATES:
        row = by_date[md]
        cells = [f"{row[n]['ll'] / row[n]['n']:.4f}" for n in names]
        L.append(f"| {_md(md)} | " + " | ".join(cells)
                 + f" | {math.sqrt(row[names[0]]['pts_se'] / row[names[0]]['n']):.1f}"
                 + f" | {math.sqrt(pace[md]['se'] / pace[md]['n']):.1f} |")
    L.append("")
    L.append("## Calibration: when the model said X% to make the playoffs\n")
    L.append("Test seasons, all dates, tuned model.\n")
    L.append("| Said | Team-dates | Average said | Made it |")
    L.append("|---|---:|---:|---:|")
    for b, (n, sp, made) in enumerate(calib[names[0]]):
        if n:
            L.append(f"| {10 * b}–{10 * b + 10}% | {n} | {100 * sp / n:.1f}% | {100 * made / n:.1f}% |")
    L.append("")
    L.append("## The Cup, from 15 December\n")
    L.append("| Season | Champion | Its Cup chance | Model's favourite |")
    L.append("|---|---|---:|---|")
    for s, champ, p, fav in champs:
        L.append(f"| {str(s)[:4]}‑{str(s)[-2:]} | {champ} | {100 * p:.1f}% | {fav['team']} {100 * fav['p_cup']:.1f}% |")
    cup = overall[names[0]]
    L.append(f"\nAcross all test dates the champion's average Cup chance was {100 * cup['cup_p'] / (len(test)):.1f}% "
             f"(32 equal teams: 3.1%).\n")
    if series_rows:
        L += _series_section(series_rows)
    L.append("## Tuning (2016‑17 → 2018‑19)\n")
    L.append("Each team's strength vs. its rating now (sd) / how far it drifts by season end (sd), "
             "both on the log scale of the two teams' scoring rates / share of each team's gap to an "
             "average team gone by season end. \"scaled\": the drift is for a whole season and shrinks with "
             "the share of the season still to play (otherwise it is the same from any date). Sorted by the "
             "sum of the points log score and the playoffs log loss (lower is better).\n")
    L.append("| now / drift / shrink | Points log score | Playoffs: log loss | Brier | Points inside the 10–90% range |")
    L.append("|---|---:|---:|---:|---:|")
    for name, ll, br, inside, ls in tune_table[:10]:
        L.append(f"| {name} | {ls:.4f} | {ll:.4f} | {br:.4f} | {100 * inside:.0f}% |")
    nothing = next(x for x in tune_table if x[0] == "0.0/0.0/0.0")
    L.append(f"| … no uncertainty (0/0/0) | {nothing[4]:.4f} | {nothing[1]:.4f} | {nothing[2]:.4f} | {100 * nothing[3]:.0f}% |")
    L.append(f"\nChosen: now {best.now_sd}, drift {best.drift_sd}{' (over a whole season, scaled by the share left)' if best.time_scaled else ''}, shrink {best.shrink}. "
             f"Time-scaled drift is preferred when its best setting is within {TIE} of the best overall on the "
             "tuning objective: from November to March the two can't be told apart, and only the scaled one "
             "goes to zero as the season runs out, which late-season and playoff odds need.\n")
    L.append("## Notes\n")
    L.append("- Standings ties are broken by points, regulation wins, regulation + overtime wins and "
             "wins; after that a coin (head-to-head and goal difference aren't simulated).")
    L.append("- Past seasons have no Daily Faceoff lineups, so the backtest uses who dressed in each "
             "team's last game for its next 10 games; live runs use the latest projected lineup.")
    L.append("- Playoff series use each team's strength at the end of the simulated season, home "
             "ice in games 1, 2, 5 and 7, and overtime to the first goal.")
    REPORT.write_text("\n".join(L) + "\n")
    t = overall[names[0]]
    return {"playoff_log_loss": t["ll"] / t["n"], "playoff_brier": t["brier"] / t["n"],
            "points_log_score": t["pts_ls"] / t["n"],
            "points_rmse": math.sqrt(t["pts_se"] / t["n"]), "inside": t["inside"] / t["n"],
            "seasons": [TEST[0], TEST[-1]]}


def _md(md: str) -> str:
    m, d = md.split("-")
    return f"{int(d)} {['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][int(m) - 1]}"
