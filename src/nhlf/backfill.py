"""One-off downloads of past seasons. Safe to stop and re-run: anything already on disk is skipped."""
import json
import logging
import zipfile
from datetime import date, timedelta

from . import config, db, http, jobs, util
from .sources import moneypuck as mp
from .sources import nhl

log = logging.getLogger(__name__)


def _season_id(start_year: int) -> int:
    return start_year * 10000 + start_year + 1   # 2015 -> 20152016


def season_games(start_year: int) -> list[dict]:
    """Every regular-season and playoff game of a season, found by walking the weekly schedule.
    Finished seasons are cached on disk."""
    sid = _season_id(start_year)
    current = sid == config.CURRENT_SEASON
    cache = config.HISTORY_DIR / "nhl" / "schedules" / f"{sid}.json"
    if cache.exists() and not current:
        return json.loads(cache.read_text())
    day = f"{start_year}-09-01"
    # Playoffs can run late (the 2020 bubble ended in late September).
    end = (util.et_date() + timedelta(days=7)).isoformat() if current else f"{start_year + 1}-10-31"
    found: dict[int, dict] = {}
    while day and day <= end:
        payload = json.loads(http.fetch(nhl.url(f"/schedule/{day}")))
        for g in nhl.parse_schedule_games(payload):
            if g["season"] == sid and g["game_type"] in (2, 3):
                found[g["game_id"]] = g
        nxt = payload.get("nextStartDate")
        day = nxt if nxt and nxt > day else (date.fromisoformat(day) + timedelta(days=7)).isoformat()
    games = sorted(found.values(), key=lambda g: g["game_id"])
    if not current:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(games))
    return games


def backfill_nhl(first: int, last: int, include_current: bool = True) -> None:
    years = list(range(first, last + 1))
    if include_current:
        years.append(config.CURRENT_SEASON // 10000)
    conn = db.connect()
    total_saved = 0
    for y in years:
        sid = _season_id(y)
        games = season_games(y)
        db.upsert_games(conn, games, util.iso(util.utcnow()))
        conn.commit()
        todo = [g for g in games if g["state"] == "OFF"
                and not nhl.pbp_path(sid, g["game_id"]).exists()]
        log.info("season %s: %d games, %d game feeds to download", sid, len(games), len(todo))
        for i, g in enumerate(todo, 1):
            try:
                jobs.save_pbp(sid, g["game_id"])
                total_saved += 1
            except (http.FetchError, json.JSONDecodeError) as e:
                log.warning("game %s skipped: %s", g["game_id"], e)
            if i % 200 == 0:
                log.info("season %s: %d/%d game feeds", sid, i, len(todo))
    conn.close()
    log.info("NHL history done: %d game feeds downloaded", total_saved)


def _download(url: str, dest, check) -> str:
    if dest.exists():
        return "kept"
    try:
        size = http.download(url, dest)
    except http.FetchError as e:
        if e.status == 404:
            return "not published"
        raise
    if not check(dest):
        dest.unlink()
        raise ValueError(f"{url} did not return the expected file")
    return f"{size / 1e6:.1f} MB"


def backfill_moneypuck(first: int, last: int) -> None:
    for y in range(first, last + 1):
        for kind in mp.SEASON_KINDS:
            for name in mp.SUMMARY_FILES:
                result = _download(mp.summary_url(y, kind, name), mp.summary_path(y, kind, name),
                                   mp.looks_like_csv)
                log.info("MoneyPuck %s %s %s: %s", y, kind, name, result)
        result = _download(mp.shots_url(y), mp.shots_path(y), zipfile.is_zipfile)
        log.info("MoneyPuck shots %s: %s", y, result)
    result = _download(mp.GAME_BY_GAME_URL, mp.game_by_game_path(), mp.looks_like_csv)
    log.info("MoneyPuck game-by-game team file: %s", result)
    log.info("MoneyPuck history done")
