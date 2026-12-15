"""Per-game stats the models learn from: teams (game_stats) and goalies (goalie_games).

- History: MoneyPuck's shot files, downloaded by `backfill`. Each file is read once, and
  again only if it changes.
- This season: MoneyPuck updates its shot file about once a night. We download it only
  when it has changed.
- Finished games MoneyPuck hasn't published yet get goals (and who started in goal)
  from our NHL play-by-play archive, until MoneyPuck catches up.
"""
import email.utils
import gzip
import json
import logging
import zipfile

from . import config, http, util
from .sources import moneypuck as mp
from .sources import nhl

log = logging.getLogger(__name__)

_UPSERT = """
INSERT INTO game_stats (game_id, home_xg, away_xg, home_g, away_g, source, updated_at)
VALUES (:game_id, :home_xg, :away_xg, :home_g, :away_g, :source, :updated_at)
ON CONFLICT(game_id) DO UPDATE SET
    home_xg = excluded.home_xg, away_xg = excluded.away_xg,
    home_g = excluded.home_g, away_g = excluded.away_g,
    source = excluded.source, updated_at = excluded.updated_at
"""


_GOALIE_INSERT = """
INSERT OR REPLACE INTO goalie_games (game_id, side, goalie_id, goalie, started, xga, ga, source, updated_at)
VALUES (:game_id, :side, :goalie_id, :goalie, :started, :xga, :ga, :source, :updated_at)
"""

# Bump when parse_shot_file starts reading something new, so every file is read again once.
PARSE_VERSION = 2


def _save_goalies(conn, game_id: int, rows: list[dict], source: str, now: str) -> None:
    conn.execute("DELETE FROM goalie_games WHERE game_id = ?", (game_id,))
    conn.executemany(_GOALIE_INSERT, [{"game_id": game_id, **r, "source": source, "updated_at": now}
                                      for r in rows])


def download_current_season() -> bool:
    """Download this season's shot file if MoneyPuck has a newer one. True if it changed."""
    year = config.CURRENT_SEASON // 10000
    path = mp.shots_path(year)
    since = email.utils.formatdate(path.stat().st_mtime, usegmt=True) if path.exists() else None
    size = http.download(mp.shots_url(year), path, if_modified_since=since)
    if size is None:
        return False
    if not zipfile.is_zipfile(path):
        path.unlink()
        raise mp.LayoutChanged(f"{path.name} is not a zip file")
    log.info("MoneyPuck shots %s: %.1f MB", year, size / 1e6)
    return True


def load_shot_files(conn, now: str) -> int:
    """Read every shot file that is new or changed. Returns the number of games read."""
    total = 0
    for year in range(config.HISTORY_FIRST_SEASON, config.CURRENT_SEASON // 10000 + 1):
        path = mp.shots_path(year)
        if not path.exists():
            continue
        key = f"{path.relative_to(config.ROOT)}#v{PARSE_VERSION}"
        mtime = path.stat().st_mtime
        row = conn.execute("SELECT mtime FROM loaded_files WHERE path = ?", (key,)).fetchone()
        if row and row["mtime"] == mtime:
            continue
        games, goalies = mp.parse_shot_file(path, year)
        conn.executemany(_UPSERT, [{"game_id": gid, **g, "source": "moneypuck", "updated_at": now}
                                   for gid, g in games.items()])
        for gid, rows in goalies.items():
            _save_goalies(conn, gid, rows, "moneypuck", now)
        conn.execute("INSERT OR REPLACE INTO loaded_files (path, mtime, games, loaded_at) "
                     "VALUES (?, ?, ?, ?)", (key, mtime, len(games), now))
        conn.commit()
        log.info("%s: %d games", path.name, len(games))
        total += len(games)
    return total


def fill_from_pbp(conn, now: str) -> int:
    """Goals-only stats, and who started in goal, for finished games that MoneyPuck
    hasn't published yet."""
    rows = conn.execute(
        "SELECT g.game_id, g.season FROM games g LEFT JOIN game_stats s USING (game_id) "
        "WHERE g.state = 'OFF' AND g.game_type IN (2, 3) AND s.game_id IS NULL").fetchall()
    filled = 0
    for r in rows:
        path = nhl.pbp_path(r["season"], r["game_id"])
        if not path.exists():
            continue
        home_g, away_g = nhl.regulation_goals(json.loads(gzip.decompress(path.read_bytes())))
        conn.execute(_UPSERT, {"game_id": r["game_id"], "home_xg": None, "away_xg": None,
                               "home_g": home_g, "away_g": away_g, "source": "nhl",
                               "updated_at": now})
        filled += 1
    rows = conn.execute(
        "SELECT g.game_id, g.season FROM games g WHERE g.state = 'OFF' AND g.game_type IN (2, 3) "
        "AND NOT EXISTS (SELECT 1 FROM goalie_games x WHERE x.game_id = g.game_id)").fetchall()
    for r in rows:
        path = nhl.pbp_path(r["season"], r["game_id"])
        if path.exists():
            _save_goalies(conn, r["game_id"], nhl.goalie_games(json.loads(gzip.decompress(path.read_bytes()))),
                          "nhl", now)
    conn.commit()
    return filled


def fill_rosters(conn) -> int:
    """Who dressed, for finished games whose play-by-play we have and haven't read yet."""
    rows = conn.execute(
        "SELECT g.game_id, g.season FROM games g WHERE g.state = 'OFF' AND g.game_type IN (2, 3) "
        "AND NOT EXISTS (SELECT 1 FROM game_skaters x WHERE x.game_id = g.game_id)").fetchall()
    done = 0
    for r in rows:
        path = nhl.pbp_path(r["season"], r["game_id"])
        if not path.exists():
            continue
        skaters = nhl.dressed_skaters(json.loads(gzip.decompress(path.read_bytes())))
        conn.executemany(
            "INSERT OR REPLACE INTO game_skaters (game_id, side, player_id, name, position) "
            "VALUES (?, ?, ?, ?, ?)",
            [(r["game_id"], x["side"], x["player_id"], x["name"], x["position"]) for x in skaters])
        done += 1
        if done % 2000 == 0:
            conn.commit()
    conn.commit()
    return done


def refresh(conn, now: str | None = None, download: bool = True) -> str:
    now = now or util.iso(util.utcnow())
    note = ""
    if download:
        try:
            note = "new MoneyPuck file; " if download_current_season() else "MoneyPuck unchanged; "
        except http.FetchError as e:  # keep going with what we have
            log.warning("MoneyPuck download failed: %s", e)
            note = "MoneyPuck download failed; "
    read = load_shot_files(conn, now)
    filled = fill_from_pbp(conn, now)
    rosters = fill_rosters(conn)
    waiting = conn.execute("SELECT COUNT(*) FROM game_stats WHERE source = 'nhl'").fetchone()[0]
    return f"{note}{read} games read from shot files, {filled} filled from NHL feed, " \
           f"{rosters} rosters read, {waiting} waiting for MoneyPuck"
