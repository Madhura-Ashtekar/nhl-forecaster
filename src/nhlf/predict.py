"""Save pre-game predictions for upcoming games (scope section 6: a prediction counts only
if it was saved before the game).

Uses the same date-ordered loop as the backtest (model.walk), with the settings the
backtest tuned. A game's prediction changes when new results come in (ratings move) or a
starting goalie is reported or confirmed, and is frozen once the game starts.

Saved models: m2 (the one the app shows), team_v1 (M1, which M2 has to beat) and elo.
"""
import json
import math
from datetime import timedelta

from . import backtest, db, model, util

HORIZON = timedelta(days=3)


def report_status(status: str | None) -> str:
    """Daily Faceoff's wording -> confirmed / likely / projected."""
    s = (status or "").strip().lower()
    return s if s in ("confirmed", "likely") else "projected"


def goalie_reports(conn, game_ids, now) -> dict[int, dict[str, dict]]:
    """The latest starting-goalie report for each team in each game, as of `now`."""
    out: dict[int, dict[str, dict]] = {}
    if not game_ids:
        return out
    marks = ",".join("?" * len(game_ids))
    for r in conn.execute(
            f"""SELECT game_id, team, goalie, status FROM goalie_reports
                WHERE game_id IN ({marks}) AND first_seen <= ? ORDER BY id""",
            [*game_ids, util.iso(now)]):
        st = report_status(r["status"])
        out.setdefault(r["game_id"], {})[r["team"]] = {
            "name": r["goalie"], "status": st, "p": model.REPORT_CONFIDENCE[st]}
    return out


LINEUP_MAX_AGE = timedelta(days=3)


def projected_lineups(conn, teams, now) -> dict[str, dict]:
    """Each team's latest projected lineup from Daily Faceoff, as of `now`: skater names
    (four forward lines, three defence pairs) and anyone listed as a game-time decision.
    Lineups older than LINEUP_MAX_AGE are ignored."""
    out = {}
    stamp = util.iso(now)
    for team in teams:
        snap = conn.execute(
            "SELECT id, last_seen FROM lineup_snapshots WHERE team = ? AND first_seen <= ? "
            "ORDER BY id DESC LIMIT 1", (team, stamp)).fetchone()
        if snap is None or util.parse_iso(snap["last_seen"]) < now - LINEUP_MAX_AGE:
            continue
        rows = conn.execute(
            "SELECT player, grp, position, game_time_decision FROM lineup_players WHERE snapshot_id = ? "
            "AND category = 'ev' AND (grp LIKE 'f%' OR grp LIKE 'd%') ORDER BY grp, position",
            (snap["id"],)).fetchall()
        if len(rows) < 15:  # not a real lineup
            continue
        out[team] = {"skaters": [(r["player"], "D" if r["grp"].startswith("d") else "F") for r in rows],
                     "gtd": [r["player"] for r in rows if r["game_time_decision"]]}
    return out


def upcoming(conn, now=None) -> list[tuple[dict, dict]]:
    """(game, {model name: prediction}) for games that haven't started, in the next 3 days."""
    now = now or util.utcnow()
    team_p, elo_p, _ = backtest.load_params()
    games = model.load_games(conn)
    tm, elo = model.TeamModel(team_p), model.Elo(elo_p)
    m2 = model.M2Model(backtest.load_m2_params(), backtest.skater_records(games))
    soon = [g for g in games if g["home_score"] is None and g["start_utc"] and g["state"] in ("FUT", "PRE")
            and now < util.parse_iso(g["start_utc"]) <= now + HORIZON]
    reports = goalie_reports(conn, [g["game_id"] for g in soon], now)
    lineups = projected_lineups(conn, {g[s] for g in soon for s in ("home", "away")}, now)
    for g in soon:
        rep = reports.get(g["game_id"], {})
        g["starters"] = {side: rep[g[side]] for side in ("home", "away") if g[side] in rep}
        g["lineups"] = {side: [(None, n, pos) for n, pos in lineups[g[side]]["skaters"]]
                        for side in ("home", "away") if g[side] in lineups} or None
    soon_ids = {g["game_id"] for g in soon}
    out = []
    for g, pred in model.walk(games, [tm, elo, m2]):
        if g["game_id"] not in soon_ids:
            continue
        r = tm.ratings()
        effects = m2.goalie_effects(g)
        goalies = {}
        for side in ("home", "away"):
            rep = g["starters"].get(side)
            cases = m2.scenarios(g, side)
            top, top_w = max(cases, key=lambda c: c[1])
            info = m2.goalie_info(top if top not in (None, model.NEW_GOALIE) else None, g[side])
            goalies[side] = {
                "name": (rep or {}).get("name") or info.get("name"),
                "status": rep["status"] if rep else None, "id": info.get("id"),
                "starts": info.get("games", 0), "rating": round(info.get("rating", m2.p.g_new), 4),
                "usual": round(m2.usual_rating(g[side]), 4), "effect": round(effects[side], 4),
                "cases": [{"id": gid, "name": m2.names.get(gid), "p": round(w, 3)} for gid, w in cases],
            }
        lineup, lineup_eff = {}, m2.lineup_effects(g)
        for side in ("home", "away"):
            skaters = m2.tonight_skaters(g, side)
            lu = lineups.get(g[side])
            missing = [{"name": x["name"], "value": round(x["value"], 3), "share": x["share"],
                        "pts": round(_player_cost(m2, g, side, x), 4)} for x in m2.missing(g, side)]
            lineup[side] = {
                "projected": skaters is not None, "effect": round(lineup_eff[side], 4),
                "unmatched": [n for (_, n, _), pid in zip(g["lineups"][side], skaters) if pid is None]
                             if skaters else [],
                "gtd": lu["gtd"] if lu else [],
                "missing": sorted(missing, key=lambda x: -x["pts"])[:6],
            }
        lineup_effect = pred["m2"]["home"] - pred["m2"]["p_home_usual_lineups"]
        g["inputs"] = {
            "lineups": lineup, "lineup_effect_home": round(lineup_effect, 4),
            "home": {k: round(v, 3) for k, v in r[g["home"]].items()},
            "away": {k: round(v, 3) for k, v in r[g["away"]].items()},
            "home_b2b": g["home_b2b"], "away_b2b": g["away_b2b"],
            "elo": {"home": round(elo.r[g["home"]], 1), "away": round(elo.r[g["away"]], 1)},
            "goalies": goalies,
            "scenarios": [{"home_goalie": c["home_goalie"], "away_goalie": c["away_goalie"],
                           "weight": round(c["weight"], 3), "p_home": round(c["p_home"], 4)}
                          for c in pred["m2"]["cases"]],
            "p_home_usual_goalies": round(pred["m2"]["p_home_usual_goalies"], 4),
        }
        out.append((g, pred))
    return out


def _player_cost(m2, g, side, player) -> float:
    """Win chance this team loses without the player: tonight's lineup vs. the same lineup
    with him back in place of a typical fill-in (tonight's skaters who aren't regulars;
    a skater with no NHL record if there are none)."""
    skaters = m2.tonight_skaters(g, side)
    if not skaters:
        return 0.0
    share = m2.usual_lineup(g[side])
    fill = [m2.value(pid) for pid in skaters if share.get(pid, 0.0) < 0.5]
    fill_value = sum(fill) / len(fill) if fill else m2.p.l_new
    gain = (m2.value(player["id"]) - fill_value) * model.FULL_LINEUP / len(skaters)
    lam_h, lam_a = m2.rates(g)
    sign = 1 if side == "home" else -1
    k = math.exp(sign * model.LINEUP_SCALE * gain)
    p = m2.p
    now = model.outcome(lam_h, lam_a, p.tie_boost, p.ot_skill, p.ot_home)["home"]
    back = model.outcome(lam_h * k, lam_a / k, p.tie_boost, p.ot_skill, p.ot_home)["home"]
    return (back - now) * sign


def save(conn, now=None) -> str:
    now = now or util.utcnow()
    stamp = util.iso(now)
    games = upcoming(conn, now)
    new = 0
    for g, pred in games:
        for name in ("m2", "team_v1"):
            t = pred[name]
            new += db.observe(
                conn, "predictions", {"game_id": g["game_id"], "model": name},
                {"p_home": round(t["home"], 4), "p_home_reg": round(t["home_reg"], 4),
                 "p_away_reg": round(t["away_reg"], 4), "p_ot": round(t["ot"], 4),
                 "lam_home": round(t["lam_home"], 3), "lam_away": round(t["lam_away"], 3)},
                {"inputs": json.dumps(g["inputs"]) if name == "m2" else None}, stamp, refresh=("inputs",))
        new += db.observe(
            conn, "predictions", {"game_id": g["game_id"], "model": "elo"},
            {"p_home": round(pred["elo"]["home"], 4)}, {"inputs": None}, stamp)
    conn.commit()
    return f"{len(games)} upcoming games, {new} new or changed predictions"


def latest_main(conn, game_ids) -> dict[int, dict]:
    """The prediction the app shows: M2's, or M1's for games from before M2 existed."""
    out = latest(conn, game_ids, "team_v1")
    out.update(latest(conn, game_ids, "m2"))
    return out


def latest(conn, game_ids, model_name: str = "team_v1") -> dict[int, dict]:
    """The latest saved prediction for each game, made before its start."""
    if not game_ids:
        return {}
    marks = ",".join("?" * len(game_ids))
    rows = conn.execute(
        f"""SELECT p.* FROM predictions p JOIN games g USING (game_id)
            WHERE p.model = ? AND p.game_id IN ({marks})
              AND (g.start_utc IS NULL OR p.first_seen < g.start_utc)
            ORDER BY p.id""", [model_name, *game_ids]).fetchall()
    return {r["game_id"]: dict(r) for r in rows}  # later rows overwrite earlier ones
