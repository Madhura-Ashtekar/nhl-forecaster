"""Skater records for the lineup part of M2 (scope section 3a), from MoneyPuck's season
summaries.

For a game in season S, a skater's record combines the two seasons before S (the last one
counting double). Nothing from season S itself is used, so the backtest never sees the
future, and live predictions work the same way. The team ratings already follow this
season's form; the lineup part only asks who is in tonight's lineup compared with usual.

What's kept per skater, at 5-on-5:
- games and ice time, and his position's average ice time per game that season
- expected goals for and against while he was on the ice, and while he was on the bench
and on special teams:
- power play (5-on-4): ice time, and expected goals for while on the ice and on the bench
- penalty kill (4-on-5): ice time, and expected goals against while on the ice and on the bench
and in all situations (for the Team screen): goals and expected goals from his own shots,
penalties taken and drawn, ice time.

model.M2Model turns these into a value per game (see M2Model.skater_value).
"""
import csv
import logging

from .sources import moneypuck as mp

log = logging.getLogger(__name__)

COLUMNS = ("playerId", "position", "situation", "games_played", "icetime", "timeOnBench",
           "OnIce_F_xGoals", "OnIce_A_xGoals", "OffIce_F_xGoals", "OffIce_A_xGoals", "name",
           "I_F_goals", "I_F_xGoals", "penalties", "penaltiesDrawn")
WEIGHTS = (1.0, 0.5)  # last season, the one before
SUMMED = ("gp", "toi", "bench", "on_f", "on_a", "off_f", "off_a",
          "pp_toi", "pp_bench", "pp_on", "pp_off", "pk_toi", "pk_bench", "pk_on", "pk_off",
          "all_toi", "goals", "xgoals", "pen_taken", "pen_drawn")


def read_season(year: int) -> dict[int, dict]:
    """5-on-5 totals per skater for one regular season (year = the year it starts)."""
    path = mp.summary_path(year, "regular", "skaters")
    if not path.exists():
        return {}
    out = {}
    with open(path, newline="", encoding="utf-8") as f:
        rows = csv.DictReader(f)
        missing = [c for c in COLUMNS if c not in (rows.fieldnames or [])]
        if missing:
            raise mp.LayoutChanged(f"{path.name} ({year}): missing columns {missing}")
        special = {}
        for r in rows:
            if r["situation"] in ("5on4", "4on5", "all"):
                special.setdefault(int(r["playerId"]), {})[r["situation"]] = r
            if r["situation"] != "5on5":
                continue
            out[int(r["playerId"])] = {
                "name": r["name"], "pos": "D" if r["position"] == "D" else "F",
                "gp": float(r["games_played"]), "toi": float(r["icetime"]),
                "bench": float(r["timeOnBench"]),
                "on_f": float(r["OnIce_F_xGoals"]), "on_a": float(r["OnIce_A_xGoals"]),
                "off_f": float(r["OffIce_F_xGoals"]), "off_a": float(r["OffIce_A_xGoals"]),
            }
    for pid, sp in special.items():
        if pid not in out:
            continue
        pp, pk, al = sp.get("5on4"), sp.get("4on5"), sp.get("all")
        if al:
            out[pid].update(all_toi=float(al["icetime"]), goals=float(al["I_F_goals"]),
                            xgoals=float(al["I_F_xGoals"]), pen_taken=float(al["penalties"]),
                            pen_drawn=float(al["penaltiesDrawn"]))
        out[pid].update(
            pp_toi=float(pp["icetime"]) if pp else 0.0, pp_bench=float(pp["timeOnBench"]) if pp else 0.0,
            pp_on=float(pp["OnIce_F_xGoals"]) if pp else 0.0, pp_off=float(pp["OffIce_F_xGoals"]) if pp else 0.0,
            pk_toi=float(pk["icetime"]) if pk else 0.0, pk_bench=float(pk["timeOnBench"]) if pk else 0.0,
            pk_on=float(pk["OnIce_A_xGoals"]) if pk else 0.0, pk_off=float(pk["OffIce_A_xGoals"]) if pk else 0.0)
    return out


def _position_toi(season: dict[int, dict]) -> dict[str, float]:
    """Average 5-on-5 minutes per game for forwards and defencemen."""
    out = {}
    for pos in ("F", "D"):
        rows = [r for r in season.values() if r["pos"] == pos and r["gp"] > 0]
        gp = sum(r["gp"] for r in rows)
        out[pos] = sum(r["toi"] for r in rows) / gp / 60 if gp else 0.0
    return out


def records(first_season: int, last_season: int) -> dict[int, dict[int, dict]]:
    """{season (e.g. 20262027): {player id: combined record from the two seasons before}}."""
    years = range(first_season // 10000 - len(WEIGHTS), last_season // 10000)
    raw = {y: read_season(y) for y in years}
    avg = {y: _position_toi(raw[y]) for y in years if raw[y]}
    out = {}
    for start in range(first_season // 10000, last_season // 10000 + 1):
        season = start * 10000 + start + 1
        combined: dict[int, dict] = {}
        for back, w in enumerate(WEIGHTS, start=1):
            y = start - back
            for pid, r in raw.get(y, {}).items():
                c = combined.setdefault(pid, {"name": r["name"], "pos": r["pos"], "pos_toi_w": 0.0,
                                              **{k: 0.0 for k in SUMMED}})
                for k in SUMMED:
                    c[k] += w * r.get(k, 0.0)
                c["pos_toi_w"] += w * r["gp"] * avg[y][r["pos"]]
        for c in combined.values():
            c["pos_toi"] = c.pop("pos_toi_w") / c["gp"] if c["gp"] else 0.0
        out[season] = combined
    return out


def profile(r: dict | None) -> dict | None:
    """A skater's strengths and weaknesses for the Team screen (scope 3a), from his record.
    Every number is 'better than the rest of his team' when positive."""
    if not r or r["gp"] < 1 or r["toi"] <= 0:
        return None
    r = {**{k: 0.0 for k in SUMMED}, **r}   # older records may lack the special-teams fields

    def per60(on, on_t, off, off_t, sign=1):
        if on_t <= 0 or off_t <= 0:
            return None
        return sign * (on / on_t - off / off_t) * 3600

    return {
        "games": r["gp"], "minutes": r["toi"] / r["gp"] / 60,
        "attack": per60(r["on_f"], r["toi"], r["off_f"], r["bench"]),
        "defence": per60(r["on_a"], r["toi"], r["off_a"], r["bench"], -1),
        "pp": per60(r["pp_on"], r["pp_toi"], r["pp_off"], r["pp_bench"]) if r["pp_toi"] >= 60 * 20 else None,
        "pk": per60(r["pk_on"], r["pk_toi"], r["pk_off"], r["pk_bench"], -1) if r["pk_toi"] >= 60 * 20 else None,
        "pp_minutes": r["pp_toi"] / r["gp"] / 60, "pk_minutes": r["pk_toi"] / r["gp"] / 60,
        "finishing": (r["goals"] - r["xgoals"]) * 82 / r["gp"],
        "discipline": (r["pen_drawn"] - r["pen_taken"]) * 82 / r["gp"],
    }
