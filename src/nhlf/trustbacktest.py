"""Checks the trust score's goalie part on past seasons (scope section 6), writing
TRUST_BACKTEST.md.

The full trust score needs inputs that only exist from 14 Dec 2026 on (goalie reports,
projected lineups, bookmakers' prices); the Report card checks it on those games as they
pile up. Who starts in goal is its biggest source of movement, and that part can be
replayed: for every past game, M2 predicts it twice from the same information,

- morning: starters unknown, each team's usual goalies weighted by their recent share of
  starts (the widest case: in practice a morning report often narrows it);
- puck drop: the actual starters, as in the backtest.

The trust level is computed the app's way (trust.assess) from the morning prediction's
goalie scenarios and the flags that exist for past games (a starter with few NHL starts,
a team with few games). The checks:

1. Low trust moves more between morning and puck drop than High trust.
2. The likely range is honest: the puck-drop chance lands inside it.
3. High trust is at least as well calibrated as Low trust.
"""
import json
import math

from . import backtest, config, model, report, trust

REPORT = config.ROOT / "TRUST_BACKTEST.md"
SEASONS = backtest.TEST_SEASONS


def _inputs(m2, g, pred) -> dict:
    """The parts of predict.py's saved inputs that trust.assess reads."""
    gl = {}
    for side in ("home", "away"):
        cases = m2.scenarios(g, side)
        top = max(cases, key=lambda c: c[1])[0]
        info = m2.goalie_info(top if top not in (None, model.NEW_GOALIE) else None, g[side])
        gl[side] = {"name": info.get("name") or "?", "status": "likely", "starts": info.get("games", 0)}
    return {"goalies": gl, "lineups": {},
            "home": {"games": m2.gp.get(g["home"], 0)}, "away": {"games": m2.gp.get(g["away"], 0)},
            "scenarios": [{"weight": c["weight"], "p_home": c["p_home"]} for c in pred["cases"]]}


def rows(games: list[dict]) -> list[dict]:
    m2 = model.M2Model(backtest.load_m2_params(with_pick=False), backtest.skater_records(games))  # past seasons
    out = []
    for g, pred in model.walk(games, [m2]):
        if g["season"] not in SEASONS or g["game_type"] != 2 or g["home_score"] is None:
            continue
        morning_g = dict(g, goalies=None, starters=None)
        morning = m2.predict(morning_g)
        t = trust.assess({"p_home": morning["home"], "inputs": json.dumps(_inputs(m2, morning_g, morning))},
                         None, g["home"], g["away"])
        # the app's flag for unconfirmed starters is always on in the morning; leave it out
        # so the level reflects the size of the goalie question, which is what's tested
        flags = [f for f in t["flags"] if not f.startswith("Starting goalie not confirmed")]
        half = max(morning["home"] - t["low"], t["high"] - morning["home"])
        level = trust.level(half, len(flags))
        out.append({"season": g["season"], "home_won": int(g["home_score"] > g["away_score"]),
                    "morning": morning["home"], "puck": pred["m2"]["home"], "low": t["low"], "high": t["high"],
                    "level": level, "flags": len(flags), "early": bool(t["notes"])})
    return out


def _cal_gap(rs, key) -> float:
    rr = [dict(r, p_home=r[key]) for r in rs]
    return sum(c["n"] * abs(c["said"] - c["won"]) for c in report.calibration(rr)) / len(rs)


def summarize(rs: list[dict]) -> list[dict]:
    out = []
    for level in ("High", "Medium", "Low"):
        b = [r for r in rs if r["level"] == level]
        if not b:
            out.append({"level": level, "n": 0})
            continue
        moves = sorted(abs(r["puck"] - r["morning"]) for r in b)
        inside = sum(r["low"] - 1e-9 <= r["puck"] <= r["high"] + 1e-9 for r in b) / len(b)
        out.append({"level": level, "n": len(b), "share": len(b) / len(rs),
                    "move": sum(moves) / len(b), "move90": moves[int(0.9 * (len(b) - 1))],
                    "half": sum(max(r["morning"] - r["low"], r["high"] - r["morning"]) for r in b) / len(b),
                    "inside": inside,
                    "ll_morning": sum(report.ll(r["morning"], r["home_won"]) for r in b) / len(b),
                    "ll_puck": sum(report.ll(r["puck"], r["home_won"]) for r in b) / len(b),
                    "cal_morning": _cal_gap(b, "morning"), "cal_puck": _cal_gap(b, "puck"),
                    "luck": _luck(b)})
    return out


def _luck(rs) -> float:
    """The calibration gap luck alone would give these games (simulated outcomes)."""
    import random
    rnd = random.Random(7)
    gaps = []
    for _ in range(200):
        fake = [dict(r, home_won=int(rnd.random() < r["puck"])) for r in rs]
        gaps.append(_cal_gap(fake, "puck"))
    return sum(gaps) / len(gaps)


def run(log=print) -> dict:
    from .db import connect
    conn = connect()
    games = model.load_games(conn)
    rs = rows(games)
    s = summarize(rs)
    by = {x["level"]: x for x in s}
    hi = by["High"]
    lo = by["Low"] if by["Low"]["n"] >= report.MIN_PER_LEVEL else by["Medium"]   # the least trusted with enough games
    early = [r for r in rs if r["early"]]
    rest = [r for r in rs if not r["early"]]
    mv = lambda b: sum(abs(r["puck"] - r["morning"]) for r in b) / len(b)
    move_ok = hi["n"] and lo["n"] and lo["move"] > hi["move"]
    cal_ok = hi["n"] and lo["n"] and hi["cal_puck"] - hi["luck"] <= lo["cal_puck"] - lo["luck"] + 0.005
    L = ["# Trust score: the goalie part on past seasons\n",
         f"Generated by `python3 -I run.py backtest-trust`. Test seasons {SEASONS[0] // 10000}-"
         f"{str(SEASONS[0] % 10000)[2:]} to {SEASONS[-1] // 10000}-{str(SEASONS[-1] % 10000)[2:]}, {len(rs):,} games.\n",
         "Each game is predicted twice by M2 from the same information: in the **morning** with the starters "
         "unknown (each team's usual goalies, weighted by their recent share of starts; no morning report, so "
         "this is the widest case) and at **puck drop** with the actual starters. The trust level comes from the "
         "morning prediction, the app's way: High when the likely range is within ±3 points and nothing is "
         "flagged, Medium within ±7 and at most one flag, Low otherwise. The one flag that exists for past "
         "games is a likely starter with under 10 NHL starts (a team with under 10 games is a note, not a "
         "flag: see below). The app's \"starter not confirmed\" flag is left out here (it is always on in a "
         "morning without reports).\n",
         "| Trust (morning) | Games | Share | Range ± | Moved by puck drop | 90% moved less than | Puck drop inside range |",
         "|---|---:|---:|---:|---:|---:|---:|"]
    for x in s:
        if x["n"]:
            L.append(f"| {x['level']} | {x['n']:,} | {100 * x['share']:.0f}% | {100 * x['half']:.1f} pts | "
                     f"{100 * x['move']:.1f} pts | {100 * x['move90']:.1f} pts | {100 * x['inside']:.1f}% |")
    L += ["", "| Trust (morning) | Log loss, morning | Log loss, puck drop | Calibration gap, puck drop | "
          "Gap from luck alone |", "|---|---:|---:|---:|---:|"]
    for x in s:
        if x["n"]:
            L.append(f"| {x['level']} | {x['ll_morning']:.4f} | {x['ll_puck']:.4f} | {100 * x['cal_puck']:.1f} pts | "
                     f"{100 * x['luck']:.1f} pts |")
    L += ["", "## Verdict\n",
          (f"Low trust has only {by['Low']['n']} games here (goalie uncertainty alone rarely reaches ±7 "
           "points; live, Low comes mostly from unconfirmed goalies, lineups and the bookmakers), so "
           "the checks compare High with Medium.\n" if lo is not by["Low"] else ""),
          f"1. {lo['level']} trust moves more than High trust: **{'yes' if move_ok else 'no'}** "
          f"({100 * lo['move']:.1f} vs {100 * hi['move']:.1f} points on average).",
          f"2. The likely range is honest: the puck-drop chance was inside it in "
          f"{100 * sum(r['low'] - 1e-9 <= r['puck'] <= r['high'] + 1e-9 for r in rs) / len(rs):.1f}% of games "
          "(outside when an unlikely pairing started, such as both backups, or a goalie from outside the "
          "team's recent rotation).",
          f"3. High trust at least as well calibrated as {lo['level']} trust, after allowing for luck: "
          f"**{'yes' if cal_ok else 'no'}** ({100 * hi['cal_puck']:.1f} pts with {100 * hi['luck']:.1f} expected from "
          f"luck, vs {100 * lo['cal_puck']:.1f} with {100 * lo['luck']:.1f}).",
          "",
          "## Early season: a note, not a flag\n",
          f"The app used to lower trust when a team had played under 10 games. On the {len(early):,} such games "
          f"here the % moved {100 * mv(early):.2f} points by puck drop (others: {100 * mv(rest):.2f}), and its "
          f"calibration gap was {100 * _cal_gap(early, 'puck'):.1f} points with {100 * _luck(early):.1f} expected "
          f"from luck alone. Early-season games are harder (log loss "
          f"{sum(report.ll(r['puck'], r['home_won']) for r in early) / len(early):.4f} vs "
          f"{sum(report.ll(r['puck'], r['home_won']) for r in rest) / len(rest):.4f}), but the model already "
          "hedges for it, so since 15 Dec 2026 it is shown as a note and no longer lowers the level.",
          "",
          "Log loss differs between levels mostly because the games differ (a big goalie question tends to come "
          "with a lopsided matchup or a backup in net), so it is shown for the morning-to-puck-drop gain within "
          "each level, not to compare levels.",
          "",
          "What this does not cover: projected lineups, game-time decisions and the bookmakers' prices, which "
          "exist only from 14 Dec 2026 on. The Report card runs the full checks on saved predictions once each "
          f"level has {report.MIN_PER_LEVEL} games."]
    REPORT.write_text("\n".join(L) + "\n")
    log(f"wrote {REPORT.name}")
    return {"levels": s, "move_ok": bool(move_ok), "cal_ok": bool(cal_ok)}
