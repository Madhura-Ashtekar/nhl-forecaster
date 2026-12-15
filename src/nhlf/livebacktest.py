"""Backtest of the live win chance (scope section 6, "Live"), written to LIVE_BACKTEST.md.

- The in-game factors (live.estimate) are learned from 2015-16 to 2020-21 only, and the
  matchup uncertainty (sigma) is chosen on 2016-17 to 2020-21. The test seasons
  (2021-22 to 2025-26) are untouched, as in the pre-game backtest.
- Pre-game rates come from M2's walk-forward predictions with the players who actually
  dressed and the goalies who actually started.
- Judged at the start of every minute of regulation of every regular-season game: log
  loss of the home team's win chance against who won, calibration, and common states.
- Afterwards the factors are re-learned from every completed season and saved for live use.
"""
import gzip
import json
import math
from dataclasses import replace

from . import config, ingame, live, util
from .backtest import TEST_SEASONS, TUNE_SEASONS

REPORT = config.ROOT / "LIVE_BACKTEST.md"
SIGMAS = (0.0, 0.1, 0.15, 0.2, 0.25)
TEST_CASE = 2026020529  # Anaheim 4 - Toronto 3, 13 Dec 2026 (scope 3d)


def _ll(p: float, y: int) -> float:
    p = min(max(p, 1e-6), 1 - 1e-6)
    return -math.log(p if y else 1 - p)


def evaluate(games, rates, fx, variant: str, every: int = 1) -> list[tuple]:
    """[(game_id, t, diff, p_home, home_won, home_skaters, away_skaters, pulled_side)] for each
    snapshot; pulled_side is "home"/"away" when the trailing team's goalie is out late."""
    out = []
    for g in games:
        r = rates.get(g["game_id"])
        if r is None:
            continue
        lh, la, pre = r
        if variant == "pregame":
            game = None
        elif variant == "equal":
            m = (lh + la) / 2
            game = live.Blend(replace(fx, ot_a=0.0, ot_b=0.0), m, m, sigma=0.0)
        elif variant == "no_sigma":
            game = live.Blend(fx, lh, la, sigma=0.0)
        else:
            game = live.Blend(fx, lh, la)
        for t, d, hg, ag, segs, *_ in g["snapshots"][::every]:
            if game is None:
                p = pre
            elif variant in ("equal", "score_time"):
                p = game.value(t, d)
            else:
                p = game.win(t, d, [tuple(x) for x in segs], bool(hg), bool(ag))
            pulled = None
            if t >= live.PULL_FROM:
                pulled = "home" if not hg and d < 0 else "away" if not ag and d > 0 else None
            hs, as_ = (segs[0][1], segs[0][2]) if segs else (5, 5)
            out.append((g["game_id"], t, d, p, g["home_won"], hs, as_, pulled))
    return out


def mean_ll(rows) -> float:
    return sum(_ll(r[3], r[4]) for r in rows) / len(rows)


def paired(a, b) -> tuple[float, float]:
    """Mean per-game change in log loss going from a to b, and its standard error."""
    per: dict[int, list[float]] = {}
    for x, y in zip(a, b):
        per.setdefault(x[0], []).append(_ll(y[3], y[4]) - _ll(x[3], x[4]))
    m = [sum(v) / len(v) for v in per.values()]
    mu = sum(m) / len(m)
    se = math.sqrt(sum((v - mu) ** 2 for v in m) / (len(m) - 1) / len(m)) if len(m) > 1 else 0.0
    return mu, se


def calibration(rows) -> list[tuple]:
    out = []
    for lo in range(0, 100, 10):
        b = [r for r in rows if lo <= 100 * r[3] < lo + 10 or (lo == 90 and r[3] >= 1)]
        if b:
            out.append((lo, 100 * sum(r[3] for r in b) / len(b), 100 * sum(r[4] for r in b) / len(b), len(b)))
    return out


def _home(r):
    return r[3], r[4]


def _side(r, side):
    """The chance and the result from one team's side."""
    return (r[3], r[4]) if side == "home" else (1 - r[3], 1 - r[4])


def _pp_side(r):
    return "home" if r[5] > r[6] else "away" if r[6] > r[5] else None


STATES = [
    # (name, whose chance, picks the moments and returns (said, happened) from that side)
    ("Tied, start of the 3rd", "home", lambda r: _home(r) if r[1] == 2400 and r[2] == 0 else None),
    ("Tied, 10 minutes left", "home", lambda r: _home(r) if r[1] == 3000 and r[2] == 0 else None),
    ("Home up 1, 10 minutes left", "home", lambda r: _home(r) if r[1] == 3000 and r[2] == 1 else None),
    ("Away up 1, 10 minutes left", "home", lambda r: _home(r) if r[1] == 3000 and r[2] == -1 else None),
    ("Home up 1, 2 minutes left", "home", lambda r: _home(r) if r[1] == 3480 and r[2] == 1 else None),
    ("Away up 1, 2 minutes left", "home", lambda r: _home(r) if r[1] == 3480 and r[2] == -1 else None),
    ("Home up 2, 5 minutes left", "home", lambda r: _home(r) if r[1] == 3300 and r[2] == 2 else None),
    ("Power play (5‑on‑4), tied, 3rd period", "team on the power play",
     lambda r: _side(r, _pp_side(r)) if r[2] == 0 and r[1] >= 2400 and abs(r[5] - r[6]) == 1 and _pp_side(r) else None),
    ("5‑on‑3, any score", "team with two extra",
     lambda r: _side(r, _pp_side(r)) if abs(r[5] - r[6]) == 2 else None),
    ("Goalie pulled, down by 1", "team that pulled it",
     lambda r: _side(r, r[7]) if r[7] and abs(r[2]) == 1 else None),
    ("Goalie pulled, down by 2", "team that pulled it",
     lambda r: _side(r, r[7]) if r[7] and abs(r[2]) == 2 else None),
]


def _special(r) -> bool:
    return r[5] != r[6] or (r[5], r[6]) != (5, 5) or r[7] is not None


def run(log=print) -> dict:
    conn_rates = None
    from . import db
    conn = db.connect()
    log("reading game timelines (cached)...")
    games = ingame.history(config.HISTORY_DIR / "nhl" / "pbp", config.DATA_DIR / "models" / "ingame.json.gz")
    log("M2's pre-game rates for every game (walk-forward)...")
    rates = live.pregame_history(conn)
    first_test = min(TEST_SEASONS)
    learn = [g for g in games if g["season"] < first_test]
    fx = live.estimate(learn, rates=rates)
    reg = lambda seasons: [g for g in games if g["season"] in seasons and g["game_type"] == 2]
    tune, test = reg(TUNE_SEASONS), reg(TEST_SEASONS)
    now = reg([config.CURRENT_SEASON])

    log("choosing the matchup uncertainty on the tuning seasons...")
    sigma_rows = []
    for s in SIGMAS:
        f = replace(fx, sigma=s)
        sigma_rows.append((s, mean_ll(evaluate(tune, rates, f, "full", every=3))))
        log(f"  sigma {s}: {sigma_rows[-1][1]:.5f}")
    best_sigma = min(sigma_rows, key=lambda x: x[1])[0]
    fx = replace(fx, sigma=best_sigma)

    log("test seasons...")
    variants = ("pregame", "equal", "score_time", "no_sigma") + (("full",) if best_sigma else ())
    R = {v: evaluate(test, rates, fx, v) for v in variants}
    N = {v: evaluate(now, rates, fx, v) for v in variants}
    if not best_sigma:
        R["full"], N["full"] = R["no_sigma"], N["no_sigma"]

    # overtime split: M2's own vs. the refit
    from .backtest import load_m2_params
    prm = load_m2_params(with_pick=False)  # past seasons
    ot_rows = [(math.log(rates[g["game_id"]][0] / rates[g["game_id"]][1]), g["home_won"])
               for g in test if g["game_id"] in rates and g["reg_diff"] == 0]
    ot_ll = {}
    for name, a, b in (("M2's overtime split", prm.ot_home, prm.ot_skill), ("Refit on past overtimes", fx.ot_a, fx.ot_b),
                       ("Coin flip", 0.0, 0.0)):
        ot_ll[name] = sum(_ll(1 / (1 + math.exp(-(a + b * x))), y) for x, y in ot_rows) / max(1, len(ot_rows))

    # the test case
    case = _test_case(conn, fx)

    books = odds_comparison(conn, fx)
    _write(fx, sigma_rows, best_sigma, R, N, ot_ll, len(ot_rows), case, books)

    log("re-learning the factors from every completed season for live use...")
    final_fx = live.estimate([g for g in games if g["season"] < config.CURRENT_SEASON], rates=rates)
    final_fx = replace(final_fx, sigma=best_sigma)
    util.write_atomic(live.factors_path(), json.dumps(final_fx.to_json()).encode())
    return {"sigma": best_sigma, "test": mean_ll(R["full"]), "report": str(REPORT)}


def _finished_pbp(season: int, game_id: int) -> dict | None:
    from .sources import nhl
    from . import jobs
    for path in (nhl.pbp_path(season, game_id), jobs.live_path(game_id)):
        if path.exists():
            pbp = json.loads(gzip.decompress(path.read_bytes()))
            if pbp.get("gameState") in ("OFF", "FINAL"):
                return pbp
    return None


def _inputs(conn, pbp, fx) -> dict | None:
    """Pre-game rates with the players who dressed and the goalies who started."""
    net = live.goalies_in_net(pbp)
    got = live.pregame_rates(conn, [{"game_id": pbp["id"], "home_goalie": net["home"]["starter"],
                                     "away_goalie": net["away"]["starter"], "skaters": live.dressed(pbp)}], fx)
    return next(iter(got.values()), None)


def odds_comparison(conn, fx) -> dict:
    """The live chance vs. the bookmakers' in-game moneyline (margin taken out) at each
    moment a new live price was logged, for finished games."""
    rows = conn.execute(
        """SELECT o.game_id, o.side, o.value, o.period, o.clock, o.away_score, o.home_score, o.first_seen,
                  g.season, g.away, g.home
           FROM odds o JOIN games g USING (game_id)
           WHERE o.market = 'MONEY_LINE_2_WAY' AND o.game_state IN ('LIVE', 'CRIT') AND o.value
             AND g.state IN ('OFF', 'FINAL')
           ORDER BY o.game_id, o.first_seen, o.id""").fetchall()
    by_game: dict[int, list] = {}
    for r in rows:
        by_game.setdefault(r["game_id"], []).append(r)
    out, skipped = [], 0
    from .web import american_to_prob
    for gid, rs in by_game.items():
        pbp = _finished_pbp(rs[0]["season"], gid)
        inp = _inputs(conn, pbp, fx) if pbp else None
        if inp is None:
            skipped += len(rs)
            continue
        won = int(pbp["homeTeam"]["score"] > pbp["awayTeam"]["score"])
        last: dict[str, float] = {}
        moments: dict[str, object] = {}
        for r in rs:
            last[r["side"]] = american_to_prob(r["value"])
            if {"home", "away"} <= set(last):
                moments[r["first_seen"]] = (r, last["home"] / (last["home"] + last["away"]))
        for r, books in moments.values():
            m = live.chance_at(pbp, inp, fx, r["period"] or 0, r["clock"])
            if m is None or (m["home_score"], m["away_score"]) != (r["home_score"], r["away_score"]):
                skipped += 1   # past the end, or the logged score doesn't match the play-by-play
                continue
            out.append({"game_id": gid, "game": f"{r['away']} @ {r['home']}", "period": r["period"],
                        "clock": r["clock"], "score": f"{r['away_score']}–{r['home_score']}",
                        "model": m["p_home"], "books": books, "home_won": won})
    return {"rows": out, "skipped": skipped}


def _test_case(conn, fx) -> list[tuple] | None:
    from .sources import nhl
    path = nhl.pbp_path(20262027, TEST_CASE)
    if not path.exists():
        return None
    pbp = json.loads(gzip.decompress(path.read_bytes()))
    inp = _inputs(conn, pbp, fx)
    if inp is None:
        return None
    cv = live.curve(pbp, inp, fx)
    rows = [("Puck drop", "0–0", cv["points"][0][1])]
    for m in cv["marks"]:
        if m["type"] in ("goal", "pull") or (m["type"] == "penalty" and m["t"] in (2196, 2200)):
            what = {"goal": f"Goal {'TOR' if m['side'] == 'home' else 'ANA'}",
                    "penalty": f"Penalty {'TOR' if m['side'] == 'home' else 'ANA'}",
                    "pull": f"{'TOR' if m['side'] == 'home' else 'ANA'} pulls the goalie"}[m["type"]]
            per = {1: "1st", 2: "2nd", 3: "3rd"}.get(m["period"], "OT")
            rows.append((f"{per} {m['time']}: {what}", f"{m['away_score']}–{m['home_score']}", m["p_home"]))
    return rows


def _pct(p) -> str:
    return f"{100 * p:.0f}%"


def _write(fx, sigma_rows, sigma, R, N, ot_ll, n_ot, case, books) -> None:
    L = ["# Live win chance: backtest\n",
         f"_Written {util.iso(util.utcnow())} by `python3 -I run.py backtest-live`._\n",
         "How it's judged: at the start of every minute of regulation of every regular-season game, the home "
         "team's chance of winning (overtime and shootouts included) against who actually won. In-game "
         "factors are learned from 2015‑16 → 2020‑21; settings are chosen on 2016‑17 → 2020‑21; "
         "2021‑22 → 2025‑26 is the test, untouched. Lower log loss is better.\n",
         "## Does each part earn its place?\n",
         "| Version | Test log loss | This season |",
         "|---|---:|---:|"]
    labels = {
        "pregame": "Pre-game chance only (ignores the score)",
        "equal": "Score and time; both teams equal",
        "score_time": "+ pre-game team strength (M2)",
        "no_sigma": "+ power plays, 5‑on‑3s, pulled goalies",
        "full": f"+ uncertain team strength (sigma {sigma})",
    }
    shown = ("pregame", "equal", "score_time", "no_sigma") + (("full",) if sigma else ())
    for v in shown:
        L.append(f"| {labels[v]} | {mean_ll(R[v]):.4f} | {mean_ll(N[v]):.4f} |")
    L.append("")
    L.append("Each step vs. the one before (change in log loss per game; negative = better; ± one standard error):\n")
    L.append("| Step | Test | This season |")
    L.append("|---|---:|---:|")
    for a, b in zip(shown[1:], shown[2:]):
        t, n = paired(R[a], R[b]), paired(N[a], N[b])
        L.append(f"| {labels[b]} | {t[0]:+.5f} ± {t[1]:.5f} | {n[0]:+.5f} ± {n[1]:.5f} |")
    pen = [r for r in R["no_sigma"] if _special(r)]
    pen_base = [r for r, s in zip(R["score_time"], R["no_sigma"]) if _special(s)]
    t = paired(pen_base, pen)
    L.append("")
    L.append(f"Power plays and pulled goalies only matter while they're on, so averaged over every minute "
             f"they look small. In the {len(pen):,} moments with a team short-handed, at 4‑on‑4 or with a "
             f"goalie pulled, they change log loss by {t[0]:+.5f} ± {t[1]:.5f}.\n")
    L.append("Tested and left out (14 Dec 2026):\n")
    if not sigma:
        L.append("- **Uncertain team strength**: averaging the play-out over each team being a little stronger "
                 "or weaker than predicted (sigma, on the log scale of scoring). No help on the tuning seasons, "
                 "so it's off:\n")
        L.append("  | sigma | Tuning log loss (every 3rd minute) |")
        L.append("  |---:|---:|")
        for sg, v in sigma_rows:
            L.append(f"  | {sg} | {v:.5f}{' ← chosen' if sg == sigma else ''} |")
        L.append("")
    L.append("- **In-game shots nudging each team's scoring rate**: worse at every strength tried "
             "(+0.0100 ± 0.0027 log loss with a strong nudge, +0.0003 ± 0.0006 with a weak one). "
             "Trailing teams shoot more, so shots point the wrong way.")
    L.append("- **Re-weighting the matchup by the goals so far**: no better than the plain matchup on the "
             "tuning seasons.\n")
    if sigma:
        L.append("Uncertain team strength, chosen on the tuning seasons:\n")
        L.append("| sigma | Tuning log loss (every 3rd minute) |")
        L.append("|---:|---:|")
        for sg, v in sigma_rows:
            L.append(f"| {sg} | {v:.5f}{' ← chosen' if sg == sigma else ''} |")
        L.append("")
    L.append("## Calibration (test seasons)\n")
    L.append("When it said X%, how often did the home team win?\n")
    L.append("| Said | Average said | Happened | Moments |")
    L.append("|---|---:|---:|---:|")
    for lo, said, hap, n in calibration(R["full"]):
        L.append(f"| {lo}–{lo + 10}% | {said:.1f}% | {hap:.1f}% | {n:,} |")
    worst = max(abs(s - h) for _, s, h, _ in calibration(R["full"]))
    L.append(f"\nWorst bucket: {worst:.1f} points off (scope: within ±3).\n")
    L.append("## Common states (test seasons)\n")
    L.append("| State | Whose chance | Said | Happened | Moments |")
    L.append("|---|---|---:|---:|---:|")
    for name, whose, f in STATES:
        b = [x for x in map(f, R["full"]) if x]
        if b:
            L.append(f"| {name} | {whose} | {100 * sum(x[0] for x in b) / len(b):.1f}% | "
                     f"{100 * sum(x[1] for x in b) / len(b):.1f}% | {len(b):,} |")
    L.append("")
    L.append("## Overtime\n")
    L.append(f"Who wins once regulation ends tied ({n_ot:,} test-season games):\n")
    L.append("| Split | Log loss |")
    L.append("|---|---:|")
    for k, v in ot_ll.items():
        L.append(f"| {k} | {v:.4f} |")
    L.append(f"\nThe live model uses its refit (home edge {fx.ot_a:+.3f}, strength weight {fx.ot_b:.2f}). "
             "Since 14 Dec M2's split is also fitted on past overtimes, so the two agree at puck drop; "
             "before that it was tuned against the whole-game score and was too sure of the favourite "
             "in overtime (log loss 0.7163).\n")
    if case:
        L.append("## Test case: Anaheim 4 – Toronto 3, 13 Dec 2026 (scope 3d)\n")
        L.append("Toronto at home. Toronto's chance just after each moment:\n")
        L.append("| Moment | ANA–TOR | Toronto |")
        L.append("|---|---|---:|")
        for what, score, p in case:
            L.append(f"| {what} | {score} | {_pct(p)} |")
        L.append("\nWhat the scope asks: a sharp move toward Anaheim on the 5‑on‑3 before the goal; Toronto back "
                 "near even at 3–3; a steep drop after the 13:51 goal. See the rows above.\n")
    L.append("## Against the bookmakers' live odds\n")
    br = books["rows"]
    if not br:
        L.append("No live bookmaker prices logged for a finished game yet. They're logged every minute "
                 "during games (since 13 Dec 2026); re-run `backtest-live` to fill this in.\n")
    else:
        n_games = len({r["game_id"] for r in br})
        gap = sum(abs(r["model"] - r["books"]) for r in br) / len(br)
        ll_m = sum(_ll(r["model"], r["home_won"]) for r in br) / len(br)
        ll_b = sum(_ll(r["books"], r["home_won"]) for r in br) / len(br)
        L.append(f"Each time the bookmakers changed their in-game moneyline (their margin taken out), the live "
                 f"model's chance at the same moment, replayed from the play-by-play. So far: {len(br)} moments "
                 f"in {n_games} finished games ({books['skipped']} left out: past the final whistle, or the "
                 f"logged score didn't match the play-by-play). Too few games to say which is better yet; "
                 f"this grows every game night.\n")
        L.append(f"- Average gap between the two: {100 * gap:.1f} points")
        L.append(f"- Log loss on these moments: model {ll_m:.3f}, bookmakers {ll_b:.3f} "
                 f"(moments within a game aren't independent)\n")
        L.append("| Game | When | Score | Model (home) | Bookmakers (home) |")
        L.append("|---|---|---|---:|---:|")
        for r in br[-40:]:
            per = {1: "1st", 2: "2nd", 3: "3rd"}.get(r["period"], "OT")
            L.append(f"| {r['game']} | {per}, {r['clock']} left | {r['score']} | {_pct(r['model'])} | {_pct(r['books'])} |")
        L.append("")
    L.append("## In-game factors learned\n")
    for k, name in (("5,5,1,1", "5‑on‑5"), ("5,4,1,1", "Power play (5‑on‑4)"), ("4,5,1,1", "Short-handed (4‑on‑5)"),
                    ("5,3,1,1", "5‑on‑3"), ("4,4,1,1", "4‑on‑4"), ("5,5,0,1", "Own goalie pulled"),
                    ("5,5,1,0", "Other team's goalie pulled (empty net)")):
        if k in fx.strength:
            L.append(f"- {name}: scores at {fx.strength[k]:.2f}× the average rate")
    L.append("")
    util.write_atomic(REPORT, "\n".join(L).encode())
