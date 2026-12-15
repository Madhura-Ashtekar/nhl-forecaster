"""MoneyPuck (moneypuck.com): free expected-goals data. Credit MoneyPuck when using it."""
import csv
import io
import zipfile
from pathlib import Path

from .. import config

SUMMARY_FILES = ("teams", "skaters", "goalies", "lines")
SEASON_KINDS = ("regular", "playoffs")


def base_dir() -> Path:
    return config.HISTORY_DIR / "moneypuck"


def summary_url(season_start: int, kind: str, name: str) -> str:
    return f"{config.MONEYPUCK_DATA}/seasonSummary/{season_start}/{kind}/{name}.csv"


def summary_path(season_start: int, kind: str, name: str) -> Path:
    return base_dir() / "seasonSummary" / str(season_start) / kind / f"{name}.csv"


def shots_url(season_start: int) -> str:
    return f"{config.MONEYPUCK_DOWNLOADS}/shots_{season_start}.zip"


def shots_path(season_start: int) -> Path:
    return base_dir() / "shots" / f"shots_{season_start}.zip"


GAME_BY_GAME_URL = f"{config.MONEYPUCK_DATA}/careers/gameByGame/all_teams.csv"


def game_by_game_path() -> Path:
    return base_dir() / "gameByGame" / "all_teams.csv"


def looks_like_csv(path: Path) -> bool:
    with open(path, "rb") as f:
        head = f.read(200).lstrip().lower()
    return not head.startswith((b"<!doctype", b"<html")) and b"," in head


class LayoutChanged(ValueError):
    """MoneyPuck's file no longer has the columns we read."""


SHOT_COLUMNS = ("game_id", "period", "isHomeTeam", "xGoal", "goal", "shotOnEmptyNet",
                "time", "goalieIdForShot", "goalieNameForShot")


def parse_shots(path: Path, season_start: int) -> dict[int, dict]:
    """Per-game team totals only (see parse_shot_file)."""
    return parse_shot_file(path, season_start)[0]


def parse_shot_file(path: Path, season_start: int) -> tuple[dict[int, dict], dict[int, list[dict]]]:
    """Read one season's shots file.

    Returns
    - games: {game_id: {home_xg, away_xg, home_g, away_g}}: expected goals (xG) and goals
      for each side;
    - goalies: {game_id: [{side, goalie_id, goalie, started, xga, ga}]}: each goalie who
      faced a shot, the side he played for, the expected goals he faced and the goals he
      allowed. `started` marks the one in net for his team's first shot against.

    Only regulation (periods 1-3), and never shots at an empty net: those say more about
    the score than about how good a team or goalie is."""
    games: dict[int, dict] = {}
    seen: dict[int, dict] = {}  # game -> (side, goalie id) -> totals
    with zipfile.ZipFile(path) as z:
        name = next(n for n in z.namelist() if n.endswith(".csv"))
        with z.open(name) as raw:
            rows = csv.reader(io.TextIOWrapper(raw, encoding="utf-8", newline=""))
            header = next(rows)
            col = {h: i for i, h in enumerate(header)}
            missing = [c for c in SHOT_COLUMNS if c not in col]
            if missing:
                raise LayoutChanged(f"{path.name}: missing columns {missing}")
            gid_i, per_i, home_i, xg_i, goal_i, en_i, t_i, gk_i, gkn_i = (col[c] for c in SHOT_COLUMNS)
            for r in rows:
                if int(float(r[per_i])) > 3 or float(r[en_i]) == 1:
                    continue
                gid = season_start * 1_000_000 + int(float(r[gid_i]))
                g = games.setdefault(gid, {"home_xg": 0.0, "away_xg": 0.0, "home_g": 0, "away_g": 0})
                shooter = "home" if float(r[home_i]) == 1 else "away"
                xg, goal = float(r[xg_i]), int(float(r[goal_i]))
                g[f"{shooter}_xg"] += xg
                g[f"{shooter}_g"] += goal
                gk = int(float(r[gk_i] or 0))
                if gk <= 0:
                    continue
                side = "away" if shooter == "home" else "home"
                t = float(r[t_i] or 0)
                s = seen.setdefault(gid, {}).setdefault(
                    (side, gk), {"goalie": r[gkn_i] or None, "xga": 0.0, "ga": 0, "first": t})
                s["xga"] += xg
                s["ga"] += goal
                s["first"] = min(s["first"], t)
    goalies = {}
    for gid, by in seen.items():
        first = {}
        for (side, gk), s in by.items():
            if side not in first or s["first"] < by[(side, first[side])]["first"]:
                first[side] = gk
        goalies[gid] = [{"side": side, "goalie_id": gk, "goalie": s["goalie"],
                         "started": int(first[side] == gk), "xga": s["xga"], "ga": s["ga"]}
                        for (side, gk), s in by.items()]
    return games, goalies
