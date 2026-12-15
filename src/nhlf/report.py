"""The report card's numbers (scope section 4.5): how the pre-game picks have done.

Two sources, never mixed:
- saved: predictions saved before puck drop (the predictions table). Only these count
  (scope section 6). Logging started on 14 Dec 2026.
- replayed: this season's earlier games, predicted walk-forward by today's model (each
  game from the games before it, as the backtest does), for context until enough saved
  games pile up. Recomputed nightly (`replay_current`), saved to REPLAY_PATH.
"""
import json
import math
from datetime import timedelta

from . import backtest, config, model, predict, trust, util

REPLAY_PATH = config.DATA_DIR / "models" / "season_replay.json"
BANDS = (("Toss-up", 0.50, 0.55), ("Lean", 0.55, 0.60), ("Favourite", 0.60, 0.67), ("Strong favourite", 0.67, 1.01))
MIN_PER_LEVEL = 100   # games per trust level before the trust check gives a verdict (scope 6)


def ll(p: float, y: int) -> float:
    p = min(max(p, 1e-9), 1 - 1e-9)
    return -math.log(p if y else 1 - p)


def _finished(conn, season: int) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM games WHERE season = ? AND game_type IN (2, 3) AND state IN ('OFF', 'FINAL') "
        "AND home_score IS NOT NULL ORDER BY start_utc, game_id", (season,))]


def saved(conn, season: int | None = None) -> list[dict]:
    """Every finished game with a prediction saved before puck drop."""
    from .web import market
    season = season or config.CURRENT_SEASON
    games = _finished(conn, season)
    preds = predict.latest_main(conn, [g["game_id"] for g in games])
    out = []
    for g in games:
        p = preds.get(g["game_id"])
        if not p:
            continue
        mk = market(conn, g["game_id"], g["start_utc"])
        tr = trust.assess(p, mk, g["home"], g["away"]) or {}
        # the first prediction of the day (within 18 h of puck drop): how far it moved by puck drop
        start = util.parse_iso(g["start_utc"])
        first = conn.execute(
            "SELECT * FROM predictions WHERE game_id = ? AND model = ? AND first_seen < ? AND first_seen >= ? "
            "ORDER BY id LIMIT 1", (g["game_id"], p["model"], g["start_utc"],
                                     util.iso(start - timedelta(hours=18)))).fetchone()
        first_level = None
        if first:
            mk0 = market(conn, g["game_id"], first["first_seen"])
            first_level = (trust.assess(dict(first), mk0, g["home"], g["away"]) or {}).get("level")
        out.append({
            "game_id": g["game_id"], "date": g["game_date"], "home": g["home"], "away": g["away"],
            "home_score": g["home_score"], "away_score": g["away_score"], "how": g["last_period_type"],
            "home_won": int(g["home_score"] > g["away_score"]), "p_home": p["p_home"], "model": p["model"],
            "books": mk["p_home"] if mk else None, "level": tr.get("level"),
            "first_level": first_level, "move": abs(p["p_home"] - first["p_home"]) if first else None,
        })
    return out


def replay_current(conn) -> str:
    """Walk-forward predictions for this season's finished regular-season games (today's
    settings; the actual starting goalies and lineups, as in the backtest)."""
    games = model.load_games(conn)
    team, elo, home_rate = backtest.load_params()
    rows = backtest.run(games, team, elo, home_rate, backtest.load_m2_params(), backtest.skater_records(games))
    cur = {g["game_id"]: g for g in games if g["season"] == config.CURRENT_SEASON}
    out = []
    for r in rows:
        g = cur.get(r["game_id"])
        if g is None:
            continue
        out.append({"game_id": g["game_id"], "date": g["game_date"], "home": g["home"], "away": g["away"],
                    "home_score": g["home_score"], "away_score": g["away_score"], "how": g["last_period_type"],
                    "home_won": r["home_won"], "p_home": round(r["m2"], 4), "elo": round(r["elo"], 4)})
    util.write_atomic(REPLAY_PATH, json.dumps({"computed_at": util.iso(util.utcnow()), "rows": out}).encode())
    return f"{len(out)} games replayed"


def replayed() -> tuple[str | None, list[dict]]:
    if not REPLAY_PATH.exists():
        return None, []
    d = json.loads(REPLAY_PATH.read_text())
    return d["computed_at"], d["rows"]


def summary(rows: list[dict], key: str = "p_home") -> dict:
    n = len(rows)
    if not n:
        return {"n": 0}
    won = sum((r[key] >= 0.5) == bool(r["home_won"]) for r in rows)
    return {"n": n, "won": won, "acc": won / n, "ll": sum(ll(r[key], r["home_won"]) for r in rows) / n,
            "brier": sum((r[key] - r["home_won"]) ** 2 for r in rows) / n}


def bands(rows: list[dict]) -> list[dict]:
    out = []
    for name, lo, hi in BANDS:
        b = [r for r in rows if lo <= max(r["p_home"], 1 - r["p_home"]) < hi]
        said = sum(max(r["p_home"], 1 - r["p_home"]) for r in b)
        won = sum((r["p_home"] >= 0.5) == bool(r["home_won"]) for r in b)
        out.append({"band": name, "lo": lo, "hi": min(hi, 1.0), "n": len(b),
                    "said": said / len(b) if b else None, "won": won / len(b) if b else None})
    return out


def calibration(rows: list[dict], edges=(0, .2, .3, .4, .5, .6, .7, .8, 1.0001)) -> list[dict]:
    """Home win chance in buckets: what the model said vs. what happened."""
    out = []
    for lo, hi in zip(edges, edges[1:]):
        b = [r for r in rows if lo <= r["p_home"] < hi]
        if not b:
            continue
        said = sum(r["p_home"] for r in b) / len(b)
        out.append({"lo": lo, "hi": min(hi, 1.0), "n": len(b), "said": said,
                    "won": sum(r["home_won"] for r in b) / len(b),
                    "luck": 2 * math.sqrt(said * (1 - said) / len(b))})
    return out


def by_trust(rows: list[dict]) -> list[dict]:
    out = []
    for level in ("High", "Medium", "Low"):
        b = [r for r in rows if r["level"] == level]
        moved = [r["move"] for r in rows if r["first_level"] == level and r["move"] is not None]
        s = summary(b)
        cal = None
        if b:  # calibration error: |said - happened| in 10-point buckets, weighted by games
            cal = sum(c["n"] * abs(c["said"] - c["won"]) for c in calibration(b)) / len(b)
        out.append({"level": level, **s, "cal_gap": cal,
                    "move": sum(moved) / len(moved) if moved else None, "n_move": len(moved)})
    return out


def vs_books(rows: list[dict]) -> dict:
    b = [r for r in rows if r["books"] is not None]
    if not b:
        return {"n": 0}
    gap = [r for r in b if abs(r["p_home"] - r["books"]) >= trust.GAP_FLAG]
    return {"n": len(b), "model": summary(b), "books": summary(b, "books"),
            "agree": sum((r["p_home"] >= 0.5) == (r["books"] >= 0.5) for r in b) / len(b),
            "gap_n": len(gap), "gap_model_better": sum(ll(r["p_home"], r["home_won"]) < ll(r["books"], r["home_won"])
                                                       for r in gap),
            "mean_gap": sum(abs(r["p_home"] - r["books"]) for r in b) / len(b)}


def upsets(rows: list[dict], n: int = 10) -> list[dict]:
    """The games whose winner had the smallest chance before the game."""
    for r in rows:
        r["winner_p"] = r["p_home"] if r["home_won"] else 1 - r["p_home"]
    return sorted(rows, key=lambda r: r["winner_p"])[:n]
