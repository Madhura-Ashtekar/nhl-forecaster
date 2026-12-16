"""The logging jobs. Each one fetches one kind of data and records it. Each returns a short
summary line for the job log."""
import gzip
import json
import logging
import time
from datetime import timedelta

from . import config, db, http, live, predict, stats, util
from .sources import dailyfaceoff as dfo
from .sources import nhl

log = logging.getLogger(__name__)
DONE_STATES = ("FINAL", "OFF")


class Context:
    def __init__(self, conn, now=None):
        self.conn = conn
        self.fetcher = db.Fetcher(conn)
        self._now = now

    @property
    def now(self) -> str:
        return util.iso(self._now or util.utcnow())

    def nhl_json(self, path: str) -> dict:
        return json.loads(self.fetcher.get("nhl", nhl.url(path), self.now))

    def dfo_json(self, url: str) -> dict:
        return json.loads(self.fetcher.get("dfo", url, self.now, transform=dfo.extract_next_data))

    def slug_to_abbrev(self) -> dict[str, str]:
        return {r["dfo_slug"]: r["abbrev"] for r in
                self.conn.execute("SELECT abbrev, dfo_slug FROM teams WHERE dfo_slug IS NOT NULL")}

    def abbrev_to_slug(self) -> dict[str, str]:
        return {v: k for k, v in self.slug_to_abbrev().items()}


def refresh_teams(ctx: Context) -> str:
    """Build the NHL-code <-> Daily Faceoff page mapping, matching teams by full name."""
    standings = nhl.parse_standings(ctx.nhl_json("/standings/now"))
    seed_slug = ctx.abbrev_to_slug().get(config.FEATURED_TEAMS[0], "seattle-kraken")
    dfo_teams = dfo.parse_team_list(ctx.dfo_json(dfo.lines_url(seed_slug)))
    by_name = {util.norm_name(t["name"]): t for t in dfo_teams}
    unmatched = []
    for s in standings:
        d = by_name.get(util.norm_name(s["name"]))
        if d is None:
            unmatched.append(s["team"])
        ctx.conn.execute(
            "INSERT INTO teams (abbrev, name, division, conference, dfo_slug, dfo_short, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(abbrev) DO UPDATE SET name=excluded.name, "
            "division=excluded.division, conference=excluded.conference, "
            "dfo_slug=COALESCE(excluded.dfo_slug, teams.dfo_slug), "
            "dfo_short=COALESCE(excluded.dfo_short, teams.dfo_short), updated_at=excluded.updated_at",
            (s["team"], s["name"], s["division"], s["conference"],
             d and d["slug"], d and d["short"], ctx.now))
    if unmatched:
        raise RuntimeError(f"no Daily Faceoff page found for: {', '.join(unmatched)}")
    return f"{len(standings)} teams mapped"


STALE_DAYS_BACK = 14   # how far back to look for games that never got their final result
STALE_DAYS_PER_RUN = 3


def stale_days(conn, today) -> list[str]:
    """Earlier days (before yesterday) with games that never got marked finished, e.g.
    because the Mac slept through them. Newest first, a few per run, so a day that never
    resolves (a game the NHL dropped or moved) can't crowd out a newer missed one; it
    stops being asked about after STALE_DAYS_BACK days."""
    rows = conn.execute(
        """SELECT DISTINCT game_date FROM games
           WHERE game_type IN (2, 3) AND game_date >= ? AND game_date < ?
             AND state NOT IN ('OFF', 'FINAL', 'PPD', 'SUSP', 'CNCL')
           ORDER BY game_date DESC LIMIT ?""",
        ((today - timedelta(days=STALE_DAYS_BACK)).isoformat(), (today - timedelta(days=1)).isoformat(),
         STALE_DAYS_PER_RUN)).fetchall()
    return [r[0] for r in rows]


def sync_schedule(ctx: Context) -> str:
    """This week's schedule, plus yesterday's and today's results, and any earlier day
    whose results were missed."""
    today = util.et_date()
    games = nhl.parse_schedule_games(ctx.nhl_json(f"/schedule/{today}"))
    for d in stale_days(ctx.conn, today) + [(today - timedelta(days=1)).isoformat(), today.isoformat()]:
        games += nhl.parse_score_games(ctx.nhl_json(f"/score/{d}"))
    db.upsert_games(ctx.conn, games, ctx.now)
    return f"{len({g['game_id'] for g in games})} games updated"


def sync_season_schedule(ctx: Context) -> str:
    """The rest of this regular season, a week per request (for the season simulation)."""
    day, end, games = util.et_date().isoformat(), None, []
    for _ in range(40):
        payload = ctx.nhl_json(f"/schedule/{day}")
        end = end or payload.get("regularSeasonEndDate")
        games += [g for g in nhl.parse_schedule_games(payload) if g["game_type"] in (2, 3)]
        nxt = payload.get("nextStartDate")
        if not nxt or (end and nxt > end) or nxt <= day:
            break
        day = nxt
    db.upsert_games(ctx.conn, games, ctx.now)
    return f"{len(games)} games through {end}"


def load_season_teams(ctx: Context, season: int) -> str:
    """A finished season's divisions and final standings, from the NHL's standings on the
    last day of its regular season."""
    last = ctx.conn.execute("SELECT MAX(game_date) FROM games WHERE season = ? AND game_type = 2",
                            (season,)).fetchone()[0]
    rows = nhl.parse_standings(ctx.nhl_json(f"/standings/{last}"))
    ctx.conn.executemany(
        "INSERT OR REPLACE INTO season_teams (season, team, division, conference, points, division_rank, "
        "conference_rank, wildcard_rank) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [(season, r["team"], r["division"], r["conference"], r["points"], r["division_rank"],
          r["conference_rank"], r["wildcard_rank"]) for r in rows])
    return f"{season}: {len(rows)} teams"


def run_season(ctx: Context) -> str:
    """Each morning: the season and playoff odds, and the report card's replay."""
    from . import report, season
    return f"{season.run_today(ctx.conn)}; report card: {report.replay_current(ctx.conn)}"


def snapshot_kalshi(ctx: Context) -> str:
    """Kalshi's prices for the next few days' games, and closing prices of finished ones."""
    from . import preseason
    from .sources import kalshi
    now = util.parse_iso(ctx.now)
    out = kalshi.snapshot(ctx.conn, now)
    try:  # once a season, on opening day: the market's opening strengths (preseason.py)
        msg = preseason.update(ctx.conn, now, log=lambda *_: None, fetch_opts=kalshi.QUICK)
        if msg != "opening strengths up to date":
            out += "; " + msg
    except Exception as err:  # never let it cost the live prices above; logged, tried again next run
        out += f"; preseason prices not read ({type(err).__name__}: {err}), tried again next run"
    return out


def snapshot_odds(ctx: Context) -> str:
    """Today's betting prices. The feed only ever shows *now*, so this is the only way to keep
    a history of them. Records each poll (so gaps are visible) and each price change."""
    now = ctx.now
    try:
        meta, rows = nhl.parse_odds(ctx.nhl_json(f"/partner-game/{config.ODDS_COUNTRY}/now"))
        states = {}
        if meta["odds_date"]:
            score_games = nhl.parse_score_games(ctx.nhl_json(f"/score/{meta['odds_date']}"))
            db.upsert_games(ctx.conn, score_games, now)
            states = {g["game_id"]: g for g in score_games}
    except Exception as e:
        ctx.conn.execute("INSERT INTO odds_polls (polled_at, error) VALUES (?, ?)",
                         (now, str(e)[:500]))
        raise
    changed = 0
    for r in rows:
        st = states.get(r["game_id"], {})
        changed += db.observe(
            ctx.conn, "odds",
            key={"game_id": r["game_id"], "side": r["side"], "market": r["market"],
                 "qualifier": r["qualifier"]},
            value={"value": r["value"]},
            extra={"team": r["team"], "partner": meta["partner"], "game_state": st.get("state"),
                   "period": st.get("period"), "clock": st.get("clock"),
                   "away_score": st.get("away_score"), "home_score": st.get("home_score")},
            now=now)
    n_games = len({r["game_id"] for r in rows})
    ctx.conn.execute(
        "INSERT INTO odds_polls (polled_at, odds_date, partner, games, prices) VALUES (?, ?, ?, ?, ?)",
        (now, meta["odds_date"], meta["partner"], n_games, len(rows)))
    return f"{len(rows)} prices for {n_games} games, {changed} new or changed"


def _find_game_id(conn, game_date, team, opponent):
    if not (game_date and team and opponent):
        return None
    row = conn.execute(
        "SELECT game_id FROM games WHERE game_date = ? AND "
        "((home = ? AND away = ?) OR (home = ? AND away = ?))",
        (game_date, team, opponent, opponent, team)).fetchone()
    return row["game_id"] if row else None


def snapshot_goalies(ctx: Context) -> str:
    """Projected and confirmed starting goalies for today and tomorrow."""
    slug_map = ctx.slug_to_abbrev()
    today = util.et_date()
    reports = []
    for d in (today, today + timedelta(days=1)):
        reports += dfo.parse_goalies(ctx.dfo_json(dfo.goalies_url(d)), slug_map)
    unknown = sorted({r["dfo_team_slug"] for r in reports if not r["team"]})
    if unknown:
        log.warning("goalie page has teams we can't map: %s", unknown)
    changed = 0
    for r in reports:
        if not r["team"]:
            continue
        changed += db.observe(
            ctx.conn, "goalie_reports",
            key={"game_date": r["game_date"], "team": r["team"]},
            value={"goalie": r["goalie"], "status": r["status"], "news_at": r["news_at"]},
            extra={"start_utc": r["start_utc"], "opponent": r["opponent"], "is_home": r["is_home"],
                   "game_id": _find_game_id(ctx.conn, r["game_date"], r["team"], r["opponent"]),
                   "dfo_goalie_id": r["dfo_goalie_id"], "news": r["news"],
                   "news_source": r["news_source"]},
            now=ctx.now)
    return f"{len(reports) // 2} games, {changed} new or changed reports"


def snapshot_lineups(ctx: Context, teams: list[str]) -> str:
    """Projected lineups, special-teams units and injuries for the given teams."""
    to_slug = ctx.abbrev_to_slug()
    changed, failed = 0, []
    for abbrev in teams:
        slug = to_slug.get(abbrev)
        if not slug:
            failed.append(abbrev)
            continue
        try:
            header, players = dfo.parse_lineup(ctx.dfo_json(dfo.lines_url(slug)))
        except (http.FetchError, dfo.LayoutChanged, json.JSONDecodeError) as e:
            log.warning("lineup for %s failed: %s", abbrev, e)
            failed.append(abbrev)
            continue
        sha = dfo.lineup_fingerprint(players)
        last = ctx.conn.execute(
            "SELECT id, content_sha FROM lineup_snapshots WHERE team = ? ORDER BY id DESC LIMIT 1",
            (abbrev,)).fetchone()
        if last is not None and last["content_sha"] == sha:
            ctx.conn.execute("UPDATE lineup_snapshots SET last_seen = ? WHERE id = ?",
                             (ctx.now, last["id"]))
        else:
            cur = ctx.conn.execute(
                "INSERT INTO lineup_snapshots (team, dfo_updated_at, source_name, source_url, "
                "content_sha, players, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (abbrev, header["dfo_updated_at"], header["source_name"], header["source_url"],
                 sha, len(players), ctx.now, ctx.now))
            ctx.conn.executemany(
                "INSERT INTO lineup_players (snapshot_id, category, grp, position, player, "
                "dfo_player_id, jersey, injury_status, game_time_decision, news, news_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(cur.lastrowid, p["category"], p["grp"], p["position"], p["player"],
                  p["dfo_player_id"], p["jersey"], p["injury_status"], p["game_time_decision"],
                  p["news"], p["news_at"]) for p in players])
            changed += 1
        ctx.conn.commit()
    if teams and len(failed) == len(teams):
        raise RuntimeError(f"every lineup failed: {', '.join(failed)}")
    note = f", failed: {', '.join(failed)}" if failed else ""
    return f"{len(teams) - len(failed)} teams read, {changed} changed{note}"


def snapshot_standings(ctx: Context) -> str:
    rows = nhl.parse_standings(ctx.nhl_json("/standings/now"))
    day = util.et_date().isoformat()
    cols = ("games_played", "wins", "losses", "ot_losses", "points", "regulation_wins",
            "regulation_plus_ot_wins", "goals_for", "goals_against", "division", "conference",
            "division_rank", "conference_rank", "wildcard_rank", "league_rank")
    ctx.conn.executemany(
        f"INSERT OR REPLACE INTO standings_daily (snapshot_date, team, fetched_at, {', '.join(cols)}) "
        f"VALUES ({', '.join('?' * (len(cols) + 3))})",
        [(day, r["team"], ctx.now, *(r[c] for c in cols)) for r in rows])
    return f"{len(rows)} teams"


EDGE_FROM_HOUR = 10   # Eastern: give the NHL the night to load last night's tracking data
EDGE_DONE = ("OFF", "FINAL", "PPD", "SUSP", "CNCL")
EDGE_WAIT_DAYS = 7    # how far back an unfinished game still holds the snapshot back


def edge_through_date(conn, now) -> tuple[str | None, str]:
    """The day the next EDGE snapshot should cover: the last day of this season's regular-season
    games, if every game up to it is over. Returns (date or None, why not)."""
    et = now.astimezone(util.ET)
    if et.hour < EDGE_FROM_HOUR:
        return None, f"waiting until {EDGE_FROM_HOUR}:00 ET"
    yesterday = (et.date() - timedelta(days=1)).isoformat()
    week_ago = (et.date() - timedelta(days=EDGE_WAIT_DAYS)).isoformat()
    season = config.CURRENT_SEASON
    open_ = conn.execute(  # a game stuck in the feed for longer mustn't block every day after it
        f"SELECT COUNT(*) FROM games WHERE season = ? AND game_type = 2 AND game_date BETWEEN ? AND ? "
        f"AND (state IS NULL OR state NOT IN ({', '.join('?' * len(EDGE_DONE))}))",
        (season, week_ago, yesterday, *EDGE_DONE)).fetchone()[0]
    if open_:
        return None, f"{open_} games up to {yesterday} not over yet"
    last = conn.execute(
        "SELECT MAX(game_date) FROM games WHERE season = ? AND game_type = 2 AND game_date <= ? "
        "AND state IN ('OFF', 'FINAL')", (season, yesterday)).fetchone()[0]
    return (last, "") if last else (None, "no regular-season games played yet")


def _edge_team_ids(ctx: Context, teams: list[str]) -> dict[str, int]:
    """EDGE wants the NHL's numeric team ids: from earlier snapshots, else from the schedule
    (a few weeks of it, so a team with a week off is still found)."""
    from .sources import edge
    ids = {r["team"]: r["team_id"] for r in ctx.conn.execute(
        "SELECT team, team_id FROM edge_daily WHERE season = ? GROUP BY team",
        (config.CURRENT_SEASON,))}
    day = util.et_date().isoformat()
    for _ in range(4):
        if all(t in ids for t in teams):
            break
        payload = ctx.nhl_json(f"/schedule/{day}")
        ids = {**edge.team_ids(payload), **ids}
        nxt = payload.get("nextStartDate")
        if not nxt or nxt <= day:
            break
        day = nxt
    return ids


def snapshot_edge(ctx: Context) -> str:
    """Each morning after a night of games: every team's NHL EDGE season-to-date numbers
    (two requests a team). EDGE keeps no dated history, so this is the only way to know later
    what a team's numbers were on a given day. Skips days with no new games; a team that fails
    is tried again on the next run, the others are kept."""
    from .sources import edge
    through, why = edge_through_date(ctx.conn, util.parse_iso(ctx.now))
    if through is None:
        return f"not yet: {why}"
    season = config.CURRENT_SEASON
    teams = [r["abbrev"] for r in ctx.conn.execute("SELECT abbrev FROM teams ORDER BY abbrev")]
    have = {r["team"] for r in ctx.conn.execute(
        "SELECT team FROM edge_daily WHERE through_date = ?", (through,))}
    todo = [t for t in teams if t not in have]
    if not todo:
        return f"up to date (games through {through})"
    ids = _edge_team_ids(ctx, todo)
    played = {r["team"]: r["n"] for r in ctx.conn.execute(
        "SELECT team, COUNT(*) AS n FROM (SELECT home AS team FROM games WHERE season = ? AND "
        "game_type = 2 AND game_date <= ? AND state IN ('OFF', 'FINAL') UNION ALL SELECT away FROM "
        "games WHERE season = ? AND game_type = 2 AND game_date <= ? AND state IN ('OFF', 'FINAL')) "
        "GROUP BY team", (season, through, season, through))}
    failed = []
    for t in todo:
        try:
            if t not in ids:
                raise LookupError("no NHL team id")
            pages = [ctx.nhl_json(edge.path(k, ids[t], season)) for k in edge.KINDS]
            row = edge.parse(*pages)
        except Exception as e:  # noqa: BLE001  (logged; the team is tried again next run)
            log.warning("EDGE for %s not saved: %s", t, e)
            failed.append(t)
            continue
        ctx.conn.execute(
            f"INSERT OR REPLACE INTO edge_daily (through_date, team, season, team_id, games_played, "
            f"fetched_at, {', '.join(edge.COLUMNS)}) VALUES ({', '.join('?' * (len(edge.COLUMNS) + 6))})",
            (through, t, season, ids[t], played.get(t, 0), ctx.now, *(row[c] for c in edge.COLUMNS)))
    saved = len(todo) - len(failed)
    if failed:  # recorded as a failure so the scheduler tries the rest again in a few minutes
        raise RuntimeError(f"games through {through}: {saved} teams saved, failed: {', '.join(failed)}")
    return f"{saved} teams saved (games through {through})"


def archive_finished_games(ctx: Context, limit: int = 30) -> str:
    """Save the full play-by-play of this season's finished games (once each)."""
    rows = ctx.conn.execute(
        "SELECT game_id, season FROM games WHERE state = 'OFF' AND game_type IN (2, 3) "
        "AND season = ? ORDER BY game_id", (config.CURRENT_SEASON,)).fetchall()
    todo = [r for r in rows if not nhl.pbp_path(r["season"], r["game_id"]).exists()][:limit]
    failed = []
    for r in todo:  # one game the NHL won't serve mustn't hold up every game after it
        try:
            save_pbp(r["season"], r["game_id"])
        except Exception as e:  # noqa: BLE001  (logged and retried next run)
            log.warning("play-by-play for %s not saved: %s", r["game_id"], e)
            failed.append(r["game_id"])
    if todo and len(failed) == len(todo):
        raise RuntimeError(f"no play-by-play saved: {', '.join(map(str, failed))}")
    note = f", failed: {', '.join(map(str, failed))}" if failed else ""
    return f"{len(todo) - len(failed)} games saved{note}"


def save_pbp(season: int, game_id: int) -> None:
    body = http.fetch(nhl.pbp_url(game_id))
    json.loads(body)  # refuse to save anything that isn't JSON
    util.write_atomic(nhl.pbp_path(season, game_id), gzip.compress(body))


def refresh_stats(ctx: Context) -> str:
    """Team stats the model learns from: MoneyPuck's nightly shot file, or goals from our
    own play-by-play archive until MoneyPuck has a game."""
    return stats.refresh(ctx.conn)


def save_predictions(ctx: Context) -> str:
    return predict.save(ctx.conn)


# ----- live games (M3) -----

LIVE_EVERY = 20          # seconds between reads of one game's feed (the feed refreshes every ~19 s)
LIVE_STATES = ("LIVE", "CRIT")
STATE_COLS = ("t", "period", "clock", "game_state", "home_score", "away_score", "home_skaters",
              "away_skaters", "home_goalie_in", "away_goalie_in", "pp_side", "pp_left",
              "p_home", "p_home_if_home_next", "p_home_if_away_next")


def live_path(game_id: int):
    return config.RAW_DIR / "live" / f"{game_id}.json.gz"


def games_on(conn, now) -> list:
    """Games that are on now, or should have started and aren't marked finished."""
    return conn.execute(
        """SELECT game_id, season, away, home, state, start_utc FROM games
           WHERE game_type IN (2, 3) AND start_utc <= ? AND start_utc >= ?
             AND state NOT IN ('OFF', 'FINAL', 'PPD', 'SUSP', 'CNCL')""",
        (util.iso(now + timedelta(minutes=2)), util.iso(now - timedelta(hours=5)))).fetchall()


def poll_live(ctx: Context, until: float | None = None) -> str:
    """Read each live game's play-by-play every ~20 s until `until` (time.monotonic()),
    and record the live win chance, goals, penalties and pulled goalies."""
    until = until or time.monotonic() + 45
    fx = live.load_factors()
    reads = failed = 0
    games = set()
    while True:
        round_start = time.monotonic()
        rows = games_on(ctx.conn, util.utcnow())
        if not rows:
            break
        for r in rows:
            games.add(r["game_id"])
            try:
                poll_game(ctx.conn, r, fx)
                reads += 1
            except Exception:
                log.exception("live game %s", r["game_id"])
                failed += 1
            ctx.conn.commit()
        if round_start + LIVE_EVERY > until - 2:
            break   # the next round would run past the minute: the next tick's first round takes it
        time.sleep(max(0.0, round_start + LIVE_EVERY - time.monotonic()))
    if failed and not reads:
        raise RuntimeError(f"every live read failed ({failed})")
    return f"{len(games)} games, {reads} reads" + (f", {failed} failed" if failed else "")


def poll_game(conn, row, fx) -> dict | None:
    body = http.fetch(nhl.pbp_url(row["game_id"]), timeout=15, retries=1)
    pbp = json.loads(body)
    now = util.iso(util.utcnow())
    util.write_atomic(live_path(row["game_id"]), gzip.compress(body))
    state = pbp.get("gameState")
    hs, as_ = pbp["homeTeam"].get("score"), pbp["awayTeam"].get("score")
    clock = pbp.get("clock") or {}
    db.upsert_games(conn, [{"game_id": row["game_id"], "state": state, "home_score": hs, "away_score": as_,
                            "period": (pbp.get("periodDescriptor") or {}).get("number"),
                            "clock": clock.get("timeRemaining")}], now)
    if state in ("FUT", "PRE") or not pbp.get("plays"):
        return None
    inputs = live.inputs_for(conn, pbp, now, fx)
    cur = live.now_state(pbp, inputs, fx)
    cur["p_home"] = round(cur["p_home"], 4)
    cur["p_home_if_home_next"] = round(cur["p_home_if_home_next"], 4)
    cur["p_home_if_away_next"] = round(cur["p_home_if_away_next"], 4)
    last = conn.execute("SELECT * FROM live_states WHERE game_id = ? ORDER BY id DESC LIMIT 1",
                        (row["game_id"],)).fetchone()
    changed = last is None or any(last[c] != cur[c] for c in STATE_COLS if c not in (
        "t", "clock", "pp_left", "p_home", "p_home_if_home_next", "p_home_if_away_next")) \
        or abs(last["p_home"] - cur["p_home"]) >= 0.005 or (cur["t"] or 0) - (last["t"] or 0) >= 60
    if changed:
        conn.execute(f"INSERT INTO live_states (game_id, polled_at, {', '.join(STATE_COLS)}) "
                     f"VALUES (?, ?, {', '.join('?' * len(STATE_COLS))})",
                     [row["game_id"], now, *(cur[c] for c in STATE_COLS)])
    for m in live.curve(pbp, inputs, fx)["marks"]:
        if m.get("event_id") is None:
            continue
        conn.execute(
            "INSERT OR IGNORE INTO live_events (game_id, event_id, t, period, time_in_period, kind, side, "
            "home_score, away_score, detail, p_home_after, seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (row["game_id"], m["event_id"], m["t"], m["period"], m["time"], m["type"], m["side"],
             m["home_score"], m["away_score"],
             json.dumps({k: m.get(k) for k in ("who", "strength", "empty_net", "minutes", "desc") if m.get(k) is not None}),
             round(m["p_home"], 4), now))
    return cur
