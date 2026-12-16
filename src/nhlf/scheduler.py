"""Decides which jobs are due and runs them. `tick` is meant to run every minute
(from launchd, or from `run.py loop`).

How often each job runs depends on what's happening:
- live:    a game is on
- pregame: no game on, but the next one starts within 12 hours
- quiet:   nothing soon
"""
import fcntl
import logging
import shutil
import subprocess
import time
from datetime import datetime, timedelta

from . import config, db, jobs, util

log = logging.getLogger(__name__)

LIVE_STATES = {"LIVE", "CRIT"}
DONE_STATES = {"FINAL", "OFF", "PPD", "SUSP", "CNCL"}  # nothing more to follow today
MIN = 60
SLACK = 10                # seconds of tolerance for a tick arriving a little early
RETRY_FAILED_AFTER = 10 * MIN
STAY_LIMIT = 6 * 60 * MIN  # longest one tick stays to follow live games


def game_phase(now: datetime, games: list[dict]) -> tuple[str, datetime | None]:
    """Returns (phase, start of the next game that hasn't started)."""
    live = False
    upcoming = []
    for g in games:
        if not g.get("start_utc"):
            continue
        start = util.parse_iso(g["start_utc"])
        state = g.get("state")
        if state in LIVE_STATES or (state not in DONE_STATES
                                    and start <= now <= start + timedelta(hours=4)):
            live = True
        if start > now and state not in DONE_STATES:
            upcoming.append(start)
    next_start = min(upcoming) if upcoming else None
    if live:
        return "live", next_start
    if next_start and next_start - now <= timedelta(hours=12):
        return "pregame", next_start
    return "quiet", next_start


def cadences(phase: str, teams_to_play: list[str]) -> dict[str, int | None]:
    """Seconds between runs of each job. None means don't run now."""
    busy = phase in ("live", "pregame")
    return {
        "teams": 7 * 24 * 60 * MIN,
        "schedule": 60 * MIN if busy else 6 * 60 * MIN,
        "odds": {"live": 1 * MIN, "pregame": 5 * MIN, "quiet": 60 * MIN}[phase],
        "kalshi": {"live": 15 * MIN, "pregame": 15 * MIN, "quiet": 3 * 60 * MIN}[phase],
        "goalies": 15 * MIN if busy else 3 * 60 * MIN,
        "standings": 3 * 60 * MIN,
        "lineups_today": 60 * MIN if busy and teams_to_play else None,
        "archive_games": 30 * MIN,
        "stats": 2 * 60 * MIN,
        "predict": 15 * MIN if busy else 60 * MIN,
        "lineups_all": 24 * 60 * MIN,
        "live": 0 if phase == "live" else None,   # every tick, reading each game every ~20 s
        "season_schedule": None if phase == "live" else 24 * 60 * MIN,
        "edge": None if phase == "live" else 60 * MIN,   # the job itself waits for the morning
    }


SEASON_FROM_HOUR = 4  # Eastern: last night's late games are over


def season_due(run, now: datetime, phase: str) -> bool:
    """The season simulation: once a day, after last night's games, never during a game
    (it takes the tick a few seconds). It runs again after a failure (RETRY_FAILED_AFTER)."""
    if phase == "live":
        return False
    et = now.astimezone(util.ET)
    if run is None or run["last_started"] is None:
        return True
    failed = run["last_ok"] is None or run["last_ok"] < run["last_started"]
    if failed:
        return is_due(run, RETRY_FAILED_AFTER, now)
    last = util.parse_iso(run["last_ok"]).astimezone(util.ET)
    morning = et.replace(hour=SEASON_FROM_HOUR, minute=0, second=0, microsecond=0)
    return et >= morning and last < morning


def is_due(run, interval: int | None, now: datetime) -> bool:
    if interval is None:
        return False
    if run is None or run["last_started"] is None:
        return True
    since = (now - util.parse_iso(run["last_started"])).total_seconds()
    failed = run["last_ok"] is None or run["last_ok"] < run["last_started"]
    wait = min(interval, RETRY_FAILED_AFTER) if failed else interval
    return since >= wait - SLACK


def _games_around(conn, now: datetime) -> list[dict]:
    today = util.et_date(now)
    days = [(today + timedelta(days=d)).isoformat() for d in (-1, 0, 1)]
    return [dict(r) for r in conn.execute(
        "SELECT game_id, start_utc, state, away, home, game_date FROM games "
        "WHERE game_date IN (?, ?, ?) AND game_type IN (1, 2, 3)", days)]


def _teams_still_to_play(games: list[dict], now: datetime) -> list[str]:
    today = util.et_date(now).isoformat()
    teams = set()
    for g in games:
        if (g["game_date"] == today and g["state"] not in DONE_STATES and g["start_utc"]
                and util.parse_iso(g["start_utc"]) > now):
            teams.update((g["away"], g["home"]))
    return sorted(t for t in teams if t)


def run_job(conn, name: str, fn, *args) -> bool:
    started = util.iso(util.utcnow())
    conn.execute("INSERT INTO job_runs (job) VALUES (?) ON CONFLICT(job) DO NOTHING", (name,))
    conn.execute("UPDATE job_runs SET last_started = ?, runs = runs + 1 WHERE job = ?",
                 (started, name))
    conn.commit()
    t0 = time.monotonic()
    try:
        result = fn(*args)
    except Exception as e:
        # Keep what the job recorded before failing (e.g. the failed odds poll, so the gap shows).
        conn.commit()
        log.exception("job %s failed", name)
        conn.execute("UPDATE job_runs SET last_error = ?, last_error_at = ?, failures = failures + 1 "
                     "WHERE job = ?", (f"{type(e).__name__}: {e}"[:500], util.iso(util.utcnow()), name))
        conn.commit()
        return False
    conn.execute("UPDATE job_runs SET last_ok = ?, last_result = ? WHERE job = ?",
                 (util.iso(util.utcnow()), result, name))
    conn.commit()
    log.info("%s: %s (%.1fs)", name, result, time.monotonic() - t0)
    return True


def _keep_awake(seconds: int) -> None:
    caffeinate = shutil.which("caffeinate")
    if caffeinate:
        subprocess.Popen([caffeinate, "-i", "-t", str(seconds)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)


def tick() -> str:
    """Run every job that's due. Only one tick runs at a time."""
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(config.LOCK_PATH, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "previous tick still running"
        conn = db.connect()
        try:
            return _stay(conn)
        finally:
            conn.close()


def _code_stamp() -> float:
    return max(p.stat().st_mtime for p in (config.ROOT / "src" / "nhlf").rglob("*.py"))


def _stay(conn) -> str:
    """One pass of every due job; while a game is on, keep going a minute at a time.

    launchd starts the next tick a minute after this one ends, so a tick that ended after
    each minute would leave a gap of a minute or more between live reads. Staying keeps
    reads every ~20 s for the whole game. It ends when no game is on, when the code
    changes (so the next tick runs the new code), or after STAY_LIMIT."""
    started, code = time.monotonic(), _code_stamp()
    while True:
        minute = time.monotonic()
        summary, phase = _tick(conn, minute + MIN)
        if phase != "live" or not jobs.games_on(conn, util.utcnow()):
            return summary
        if _code_stamp() != code:
            return summary + "; code changed, handing back to launchd"
        if time.monotonic() - started > STAY_LIMIT:
            return summary + "; stayed long enough, handing back to launchd"
        log.info("tick: %s; staying for live games", summary)
        time.sleep(max(0.0, minute + MIN - time.monotonic()))


def _tick(conn, live_until: float | None = None) -> tuple[str, str]:
    live_until = live_until or time.monotonic() + 50
    ctx = jobs.Context(conn)
    runs = {r["job"]: r for r in conn.execute("SELECT * FROM job_runs")}
    now = util.utcnow()

    # Team mapping and schedule come first: everything else depends on them.
    have_teams = conn.execute("SELECT COUNT(*) FROM teams WHERE dfo_slug IS NOT NULL").fetchone()[0]
    teams_every = RETRY_FAILED_AFTER if have_teams < 32 else cadences("quiet", [])["teams"]
    if is_due(runs.get("teams"), teams_every, now):
        run_job(conn, "teams", jobs.refresh_teams, ctx)
    games = _games_around(conn, now)
    phase, _ = game_phase(now, games)
    schedule_every = 30 * MIN if not games else cadences(phase, [])["schedule"]
    if is_due(runs.get("schedule"), schedule_every, now):
        run_job(conn, "schedule", jobs.sync_schedule, ctx)
        games = _games_around(conn, now)

    phase, next_start = game_phase(now, games)
    to_play = _teams_still_to_play(games, now)
    every = cadences(phase, to_play)
    ran = []
    plan = [
        ("odds", jobs.snapshot_odds, (ctx,)),
        ("kalshi", jobs.snapshot_kalshi, (ctx,)),
        ("goalies", jobs.snapshot_goalies, (ctx,)),
        ("standings", jobs.snapshot_standings, (ctx,)),
        ("lineups_today", jobs.snapshot_lineups, (ctx, to_play)),
        ("archive_games", jobs.archive_finished_games, (ctx,)),
        ("stats", jobs.refresh_stats, (ctx,)),       # after archive: needs last night's games
        ("predict", jobs.save_predictions, (ctx,)),  # after stats: uses them
        ("season_schedule", jobs.sync_season_schedule, (ctx,)),
        ("season", jobs.run_season, (ctx,)),         # after results, predictions and schedule
        ("edge", jobs.snapshot_edge, (ctx,)),
        ("lineups_all", jobs.snapshot_lineups,
         (ctx, [r["abbrev"] for r in conn.execute("SELECT abbrev FROM teams ORDER BY abbrev")])),
        ("live", jobs.poll_live, (ctx, live_until)),  # last: uses what's left of the minute
    ]
    for name, fn, args in plan:
        due = (season_due(runs.get(name), util.utcnow(), phase) if name == "season"
               else is_due(runs.get(name), every[name], util.utcnow()))
        if due:
            run_job(conn, name, fn, *args)
            ran.append(name)

    soon = next_start is not None and next_start - util.utcnow() <= timedelta(hours=2)
    if config.KEEP_AWAKE_DURING_GAMES and (phase == "live" or soon):
        _keep_awake(150)  # a little longer than one tick, renewed every tick
    return f"phase={phase}; ran: {', '.join(ran) or 'nothing due'}", phase


def loop() -> None:
    """Tick once a minute in the foreground (an alternative to launchd)."""
    while True:
        try:
            log.info("tick: %s", tick())
        except Exception:
            log.exception("tick failed")
        time.sleep(60 - (time.time() % 60))
