"""Blind test (`blind-test --days 5`): how today's model does on recent games when it
predicts them without their results, and how sure it was.

Step 1, predict. Walk every game since 2015 in date order. Each day in the window is
predicted from a copy of its games with the result taken out (score, how it ended,
expected goals, goalies' goals allowed, relief goalies); only after the whole day is
predicted do the models learn that day's results, as the app does overnight. Each game is
predicted twice:
- morning: starting goalies unknown (each team's usual goalies, weighted by their share
  of recent starts) and skaters as in each team's previous game (the app's stand-in when
  no lineup is projected). The trust level comes from how far the goalies could move it,
  the way TRUST_BACKTEST.md does it.
- puck drop: the actual starters and the skaters who dressed (both known at warm-ups).
The predictions go to data/blind/<first>_<last>.json, which holds no results; its
SHA-256 is printed so the file can be shown unchanged.

Step 2, prove nothing leaked (scramble test). For each day in the window, every result
from that day on is replaced with a made-up one (winner flipped, random scores, expected
goals and goalie numbers, a fake relief goalie added) and the walk is run again; that day's
predictions must come out identical to the last digit. As a control, making up the
results of the earlier days in the window must change the last day's predictions, which
shows the test can catch a leak.

Step 3, score. Read the locked file back, look up the results in the database, and write
BLIND_TEST.md.

Nothing here was tuned on these games: the settings come from 2016-21 (BACKTEST.md), the
overtime split and this season's pick (ROLLING.md) from seasons before this one (though the
menu the pick comes from was written after experiments that included this season), and skater
values from the two seasons before this one. The window is small: this is first a leak
check; BACKTEST.md and ROLLING.md measure skill.
"""
import hashlib
import json
import math
import random
from pathlib import Path
from datetime import date, timedelta

from . import backtest, config, model, predict, report, trust, trustbacktest, util

OUT_DIR = config.DATA_DIR / "blind"
REPORT = config.ROOT / "BLIND_TEST.md"
HIDDEN = ("home_score", "away_score", "last_period_type", "home_xg", "away_xg", "home_g", "away_g")


# ----- step 1: predict -----

def window(conn, days: int, last: str | None = None) -> tuple[str, str]:
    """The last `days` days up to the latest day whose regular-season games are all over."""
    if last is None:
        last = conn.execute(
            """SELECT MAX(game_date) FROM games WHERE game_type = 2 AND game_date <= ? AND game_date NOT IN
                 (SELECT game_date FROM games WHERE game_type = 2 AND state NOT IN ('OFF', 'FINAL'))""",
            (util.et_date().isoformat(),)).fetchone()[0]
    first = (date.fromisoformat(last) - timedelta(days=days - 1)).isoformat()
    return first, last


def blind(g: dict) -> dict:
    """The game as it looked at puck drop: no result, starters only."""
    b = dict(g, state="FUT", **{k: None for k in HIDDEN})
    if g.get("goalies"):
        b["goalies"] = {side: [{"id": x["id"], "name": x["name"], "started": 1, "xga": None, "ga": None}
                               for x in xs if x["started"]] for side, xs in g["goalies"].items()}
    return b


def predict_window(games: list[dict], first: str, last: str, log=print, m2_params=None,
                   records=None) -> list[dict]:
    team_p, elo_p, home_rate = backtest.load_params()
    m1, elo = model.TeamModel(team_p), model.Elo(elo_p)
    m2 = model.M2Model(m2_params or backtest.load_m2_params(),
                       records if records is not None else backtest.skater_records(games))
    models = [m1, elo, m2]
    games = [g for g in games if g["game_date"] <= last]
    out, i = [], 0
    prev_lineup = {}  # team -> skaters in its latest finished game (for the morning prediction)
    while i < len(games):
        day = games[i]["game_date"]
        j = i
        while j < len(games) and games[j]["game_date"] == day:
            j += 1
        batch = games[i:j]
        for m in models:
            if m.season != batch[0]["season"]:
                m.new_season(batch[0]["season"])
        if day >= first:
            for g in batch:
                if g["game_type"] != 2 or g["home_score"] is None:
                    continue
                b = blind(g)
                puck = m2.predict(b)
                morning_g = dict(b, goalies=None, starters=None,
                                 lineups={side: prev_lineup[g[side]] for side in ("home", "away")
                                          if g[side] in prev_lineup} or None)
                morning = m2.predict(morning_g)
                t = trust.assess({"p_home": morning["home"],
                                  "inputs": json.dumps(trustbacktest._inputs(m2, morning_g, morning))},
                                 None, g["home"], g["away"])
                flags = [f for f in t["flags"] if not f.startswith("Starting goalie not confirmed")]
                half = max(morning["home"] - t["low"], t["high"] - morning["home"])
                starters = {side: m2.goalie_info(m2.scenarios(b, side)[0][0], g[side]).get("name")
                            for side in ("home", "away")}
                out.append({
                    "game_id": g["game_id"], "date": day, "start_utc": g["start_utc"],
                    "home": g["home"], "away": g["away"],
                    "p_home": round(puck["home"], 4), "p_ot": round(puck["ot"], 4),
                    "morning": round(morning["home"], 4), "low": round(t["low"], 4), "high": round(t["high"], 4),
                    "level": trust.level(half, len(flags)), "flags": flags,
                    "goalies": starters,
                    "m1": round(m1.predict(b)["home"], 4), "elo": round(elo.predict(b)["home"], 4),
                    "home_rate": home_rate,
                })
        for g in batch:  # the day is over: now the models learn its results
            for m in models:
                m.update(g)
            if g["home_score"] is not None and g.get("lineups"):
                for side in ("home", "away"):
                    if len(g["lineups"].get(side) or []) >= 15:
                        prev_lineup[g[side]] = g["lineups"][side]
        i = j
    log(f"predicted {len(out)} games from {first} to {last} without their results")
    return out


def lock(rows: list[dict], first: str, last: str) -> tuple[str, str]:
    """Write the predictions (no results in them) and return the path and its SHA-256."""
    for r in rows:
        assert not set(r) & set(HIDDEN), "a result leaked into the predictions"
    data = json.dumps({"made_at": util.iso(util.utcnow()), "first": first, "last": last, "games": rows},
                      indent=1).encode()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / f"{first}_{last}.json"
    util.write_atomic(path, data)
    return str(path), hashlib.sha256(data).hexdigest()


# ----- step 2: scramble test -----

def scramble(games: list[dict], from_day: str, seed: int) -> list[dict]:
    """A copy where every result from `from_day` on is made up: the winner flipped, random
    scores, expected goals and goalie numbers, and a fake relief goalie. What is known
    before puck drop stays: the schedule, who started in goal, who dressed."""
    rnd = random.Random(seed)
    out = []
    for g in games:
        if g["game_date"] < from_day or g["home_score"] is None:
            out.append(g)
            continue
        lo, hi = sorted(rnd.sample(range(8), 2))
        h, a = (lo, hi) if g["home_score"] > g["away_score"] else (hi, lo)
        f = dict(g, home_score=h, away_score=a, home_g=h, away_g=a,
                 last_period_type=rnd.choice(["REG", "OT", "SO"]),
                 home_xg=rnd.uniform(0.5, 5), away_xg=rnd.uniform(0.5, 5))
        if g.get("goalies"):
            f["goalies"] = {side: [dict(x, xga=rnd.uniform(0.5, 5), ga=rnd.randint(0, 7)) for x in xs]
                            + [{"id": 8_400_000 + rnd.randrange(100), "name": "Made-up Relief", "started": 0,
                                "xga": 1.0, "ga": 3}]
                            for side, xs in g["goalies"].items()}
        out.append(f)
    return out


def _max_diff(a: list[dict], b: list[dict]) -> float:
    keys = ("p_home", "p_ot", "morning", "low", "high", "m1", "elo")
    return max((abs(x[k] - y[k]) for x, y in zip(a, b) for k in keys), default=0.0)


def leak_check(games, rows, first, last, records, log=print) -> dict:
    """Each day's predictions must not change when that day's and later results are made up."""
    days = sorted({r["date"] for r in rows})
    out = []
    for n, day in enumerate(days):
        fake = predict_window(scramble(games, day, seed=n + 1), first, day, log=lambda *_: None, records=records)
        got, want = [r for r in fake if r["date"] == day], [r for r in rows if r["date"] == day]
        same = got == want
        out.append({"day": day, "games": len(want), "identical": same, "max_diff": _max_diff(got, want)})
        log(f"scramble {day}: {len(want)} predictions {'identical' if same else 'CHANGED'}")
    # control: made-up results from the window's first day must change the last day's predictions
    prev = days[0]
    fake = predict_window(scramble(games, prev, seed=99), first, days[-1], log=lambda *_: None, records=records)
    got = [r for r in fake if r["date"] == days[-1]]
    want = [r for r in rows if r["date"] == days[-1]]
    control = {"day": days[-1], "from": prev, "changed": got != want, "max_diff": _max_diff(got, want)}
    log(f"control: results from {prev} on made up -> {days[-1]} predictions "
        f"{'changed' if control['changed'] else 'did NOT change'} (up to {100 * control['max_diff']:.1f} pts)")
    return {"days": out, "control": control, "passed": all(d["identical"] for d in out) and control["changed"]}


# ----- step 3: score -----

def results(conn, rows: list[dict]) -> list[dict]:
    from .web import market
    ids = [r["game_id"] for r in rows]
    saved = predict.latest_main(conn, ids)
    out = []
    for r in rows:
        g = conn.execute("SELECT home_score, away_score, last_period_type FROM games WHERE game_id = ?",
                         (r["game_id"],)).fetchone()
        mk = market(conn, r["game_id"], r["start_utc"])
        sv = saved.get(r["game_id"])
        out.append(dict(r, home_score=g["home_score"], away_score=g["away_score"], how=g["last_period_type"],
                        home_won=int(g["home_score"] > g["away_score"]),
                        books=mk["p_home"] if mk else None,
                        saved=sv["p_home"] if sv else None, saved_model=sv["model"] if sv else None))
    return out


def pick(p: float) -> float:
    return max(p, 1 - p)


def right(p: float, y: int) -> bool:
    return (p >= 0.5) == bool(y)


def how_many_right(probs: list[float]) -> list[float]:
    """Chance of exactly k right picks, if each pick wins as often as the model said."""
    dist = [1.0]
    for q in probs:
        nxt = [0.0] * (len(dist) + 1)
        for k, x in enumerate(dist):
            nxt[k] += x * (1 - q)
            nxt[k + 1] += x * q
        dist = nxt
    return dist


def score(rs: list[dict], key: str) -> dict:
    rs = [r for r in rs if r.get(key) is not None]
    n = len(rs)
    if not n:
        return {"n": 0}
    return {"n": n, "right": sum(right(r[key], r["home_won"]) for r in rs),
            "ll": sum(report.ll(r[key], r["home_won"]) for r in rs) / n,
            "brier": sum((r[key] - r["home_won"]) ** 2 for r in rs) / n}


def _pct(x, d=0):
    return "–" if x is None else f"{100 * x:.{d}f}%"


def _team_pick(r, key="p_home"):
    p = r[key]
    return (r["home"], p) if p >= 0.5 else (r["away"], 1 - p)


def write(rs: list[dict], path: str, digest: str, first: str, last: str, leak: dict,
          before: list[dict] | None = None) -> str:
    n = len(rs)
    s = {k: score(rs, k) for k in ("p_home", "morning", "m1", "elo", "home_rate")}
    exp_right = sum(pick(r["p_home"]) for r in rs)
    dist = how_many_right([pick(r["p_home"]) for r in rs])
    got = s["p_home"]["right"]
    at_most = sum(dist[:got + 1])
    at_least = sum(dist[got:])
    ot = [r for r in rs if r["how"] in ("OT", "SO")]
    reg_lost = sum(r["how"] == "REG" and not right(r["p_home"], r["home_won"]) for r in rs)
    d = [report.ll(r["p_home"], r["home_won"]) - report.ll(r["elo"], r["home_won"]) for r in rs]
    md = sum(d) / n
    se = math.sqrt(sum((x - md) ** 2 for x in d) / (n - 1) / n) if n > 1 else 0.0

    L = [f"# Blind test: {first} to {last}", "",
         f"Generated by `python3 -I run.py blind-test`. {n} regular-season games.", "",
         "**How it was run.** Today's model walked through every game since 2015 in date order. Each day in "
         "the window was predicted from a copy of its games with the results taken out (score, how it ended, "
         "expected goals, goalies' goals allowed); only after the whole day was predicted did the model learn "
         "that day's results, as the app does overnight. Each game was predicted in the **morning** (starting "
         "goalies unknown; skaters as in each team's previous game) and at **puck drop** (the actual starters and who dressed, both known at warm-ups). "
         f"The predictions were written to `{Path(path).relative_to(config.ROOT)}` before any result was "
         f"read (SHA-256 `{digest[:16]}…`). Nothing was tuned on these games: the settings come from 2016–21, "
         "the overtime split and this season's pick (ROLLING.md) from seasons before this one, skater values "
         "from the two seasons before this one. A window this small is first of all a leak check: "
         "BACKTEST.md and ROLLING.md are the measures of skill.", "",
         "## How it did", "",
         "Picks are the puck-drop predictions. Log loss: lower is better; a coin flip scores 0.693.", "",
         "| Method | Picks right | Log loss | Brier |", "|---|---:|---:|---:|"]
    for key, name in (("p_home", "**Model (M2), puck drop**"), ("morning", "Model, morning (goalies unknown, last game's skaters)"),
                      ("m1", "Team-only model (M1)"), ("elo", "Elo"), ("home_rate", "Home team always")):
        x = s[key]
        L.append(f"| {name} | {x['right']} of {n} ({_pct(x['right'] / n)}) | {x['ll']:.4f} | {x['brier']:.4f} |")
    bk = [r for r in rs if r["books"] is not None]
    if bk:
        sb, sm = score(bk, "books"), score(bk, "p_home")
        L.append(f"| Bookmakers (only the {len(bk)} games with logged prices) | {sb['right']} of {len(bk)} | "
                 f"{sb['ll']:.4f} | {sb['brier']:.4f} |")
        L.append(f"| Model on those same {len(bk)} games | {sm['right']} of {len(bk)} | {sm['ll']:.4f} | "
                 f"{sm['brier']:.4f} |")
    L += ["",
          f"- **Expected vs. actual:** from its own percentages the model expected about {exp_right:.1f} right; "
          f"it got {got}. With these percentages, {got} or fewer happens {_pct(at_most)} of the time and {got} or "
          f"more {_pct(at_least)}, so this is {'normal' if min(at_most, at_least) > 0.1 else 'unusual'} luck.",
          f"- **Model vs. Elo:** {md:+.4f} ± {se:.4f} log loss per game (negative means the model was better). "
          f"On {n} games that's {'within noise' if abs(md) < 2 * se else 'more than noise in this window'}; "
          "the 6,560-game backtest in BACKTEST.md is the real measure.",
          f"- **Overtime and shootouts:** {len(ot)} of {n} games went past regulation. In regulation, the "
          f"model's pick lost {reg_lost} times.", "",
          "## Checks for leakage", "",
          "**What the model is given for each game:** the date and teams, home ice, back-to-backs (from the "
          "schedule), who started in goal and which skaters dressed (both known at warm-ups), and everything "
          "from earlier days. Not the score, how it ended, expected goals, the goalies' goals allowed, or "
          "relief goalies (a relief appearance usually means the starter was pulled).", "",
          "**Settings:** the tuned settings come from a walk that stops at the end of 2020–21; the overtime "
          "split and this season's pick (ROLLING.md) from completed seasons before this one. But the menu the "
          "pick comes from, the luck fade included, was written after experiments that took in this season, "
          "these days among them. Skater values use only the two seasons before this one.", "",
          "**Scramble test.** For each day, every result from that day on was replaced with a made-up one (winner "
          "flipped, random scores, expected goals and goalie numbers, a fake relief goalie) and the whole walk "
          "was run again. If anything about a game's result reached its prediction, the prediction would move.",
          "", "| Day | Games | Predictions after making up that day's and later results |", "|---|---:|---|"]
    for d_ in leak["days"]:
        verdict = ("identical to the last digit" if d_["identical"]
                   else f"CHANGED by up to {100 * d_['max_diff']:.2f} pts")
        L.append(f"| {d_['day']} | {d_['games']} | {verdict} |")
    c = leak["control"]
    L += ["",
          f"**Control:** making up the results of the earlier days instead (from {c['from']} on) "
          f"{'did change' if c['changed'] else 'did NOT change'} the {c['day']} predictions, by up to "
          f"{100 * c['max_diff']:.1f} points. So the model does learn from results, and the test above (which "
          "asks for identical predictions, so even a 0.0001-point move would show) would have caught a leak.",
          ""]
    if before:
        sb = score(before, "p_home")
        early_a = score([r for r in rs if r["date"] < last], "p_home")
        early_b = score([r for r in before if r["date"] < last], "p_home")
        L += ["**Settings from before 15 Dec.** The changes of 15 Dec (the lineup memory, then the luck fade) "
              "were made after looking at 14 Dec's misses and at recent seasons, so it's fair to ask whether they "
              "were shaped by these games. With the model as it was before them, the same blind test gives "
              f"{sb['right']} of {sb['n']} right, log loss {sb['ll']:.4f} (today's: {s['p_home']['right']} of {n}, "
              f"{s['p_home']['ll']:.4f}). Leaving out {last}, the day that was reviewed: before "
              f"{early_b['right']} of {early_b['n']}, {early_b['ll']:.4f}; today's {early_a['right']} of "
              f"{early_a['n']}, {early_a['ll']:.4f}.", ""]
    L += ["## How sure it was, and how often it was right", "",
          "| Model's pick was | Games | It said (avg) | Picks right |", "|---|---:|---:|---:|"]
    for b in report.bands(rs):
        if b["n"]:
            L.append(f"| {b['band']} ({100 * b['lo']:.0f}–{100 * b['hi']:.0f}%) | {b['n']} | {_pct(b['said'], 1)} | "
                     f"{_pct(b['won'], 1)} |")
    L += ["", "With a handful of games per row, a few points either way is luck; the backtest checks these on "
              "thousands of games.", "",
          "## Trust score (morning)", "",
          "Trust here covers what can be replayed for past games: how far the unknown starting goalies could move "
          "the %, and a likely starter with under 10 NHL starts. The live app also flags lineups, game-time "
          "decisions and gaps with the bookmakers, which aren't saved for most of these days.", "",
          "| Trust | Games | Picks right | Avg pick | Moved by puck drop (avg) | Puck drop inside the range |",
          "|---|---:|---:|---:|---:|---:|"]
    for level in ("High", "Medium", "Low"):
        b = [r for r in rs if r["level"] == level]
        if not b:
            continue
        inside = sum(r["low"] - 1e-9 <= r["p_home"] <= r["high"] + 1e-9 for r in b)
        L.append(f"| {level} | {len(b)} | {sum(right(r['p_home'], r['home_won']) for r in b)} of {len(b)} | "
                 f"{_pct(sum(pick(r['p_home']) for r in b) / len(b), 1)} | "
                 f"{100 * sum(abs(r['p_home'] - r['morning']) for r in b) / len(b):.1f} pts | {inside} of {len(b)} |")
    L += ["", "## Day by day", "", "| Day | Games | Expected right | Right |", "|---|---:|---:|---:|"]
    for day in sorted({r["date"] for r in rs}):
        b = [r for r in rs if r["date"] == day]
        L.append(f"| {day} | {len(b)} | {sum(pick(r['p_home']) for r in b):.1f} | "
                 f"{sum(right(r['p_home'], r['home_won']) for r in b)} |")
    L += ["", "## Every game", "",
          "| Day | Game | Morning | Puck drop pick | Trust | Bookmakers | Final | |",
          "|---|---|---:|---|---|---:|---|---|"]
    for r in rs:
        t, p = _team_pick(r)
        tm, pm = _team_pick(r, "morning")
        books = "–"
        if r["books"] is not None:
            tb, pb = _team_pick(r, "books")
            books = f"{tb} {_pct(pb)}"
        how = "" if r["how"] == "REG" else f" ({r['how']})"
        final = f"{r['away']} {r['away_score']}–{r['home_score']} {r['home']}{how}"
        mark = "✓" if right(r["p_home"], r["home_won"]) else "✗"
        L.append(f"| {r['date'][5:]} | {r['away']} @ {r['home']} | {tm} {_pct(pm)} | **{t} {_pct(p)}** | "
                 f"{r['level']} | {books} | {final} | {mark} |")
    live = [r for r in rs if r["saved"] is not None]
    if live:
        L += ["", "## Compared with what the app saved live", "",
              f"{len(live)} of these games also have a prediction the app saved before puck drop (logging began "
              "14 Dec). The live one used the code of that day; the blind one uses today's.", "",
              "| Game | Saved live | Blind test | Final |", "|---|---:|---:|---|"]
        for r in live:
            t1, p1 = _team_pick(r, "saved")
            t2, p2 = _team_pick(r)
            L.append(f"| {r['away']} @ {r['home']} | {t1} {_pct(p1)} ({r['saved_model']}) | {t2} {_pct(p2)} | "
                     f"{r['away']} {r['away_score']}–{r['home_score']} {r['home']} |")
    L.append("")
    text = "\n".join(L)
    REPORT.write_text(text)
    return text


# The lineup settings before the change made on 15 Dec 2026 (after reviewing 14 Dec's games).
BEFORE_15_DEC = {"l_usage": 0.95, "l_alpha": 0.01, "l_new": -0.02, "ot_skill": 0.8062, "ot_home": -0.0356}


def run(conn, days: int = 5, last: str | None = None, log=print) -> dict:
    from dataclasses import replace
    first, last = window(conn, days, last)
    games = model.load_games(conn)
    records = backtest.skater_records(games)
    rows = predict_window(games, first, last, log, records=records)
    path, digest = lock(rows, first, last)
    log(f"locked {len(rows)} predictions in {path} (SHA-256 {digest})")
    leak = leak_check(games, rows, first, last, records, log)
    before = predict_window(games, first, last, lambda *_: None,
                            m2_params=replace(backtest.load_m2_params(with_pick=False), **BEFORE_15_DEC),
                            records=records)
    raw = open(path, "rb").read()
    assert hashlib.sha256(raw).hexdigest() == digest, "the locked file changed"
    rs = results(conn, json.loads(raw)["games"])
    write(rs, path, digest, first, last, leak, results(conn, before))
    s = score(rs, "p_home")
    return {"first": first, "last": last, "n": s["n"], "right": s["right"], "ll": s["ll"],
            "expected": sum(pick(r["p_home"]) for r in rs), "path": path, "sha256": digest,
            "leak_passed": leak["passed"]}
