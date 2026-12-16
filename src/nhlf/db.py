"""SQLite database: schema and small helpers.

Observation tables (odds, goalie_reports, lineup_snapshots) keep one row per *distinct*
value: a new row when something changes, otherwise only last_seen moves forward. That keeps
the full history of every change without storing the same value thousands of times.
"""
import gzip
import hashlib
import re
import sqlite3
from pathlib import Path
from urllib.parse import urlparse

from . import config, http

SCHEMA = """
CREATE TABLE IF NOT EXISTS fetches (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,             -- nhl | dfo | moneypuck
    url TEXT NOT NULL,
    fetched_at TEXT NOT NULL,         -- UTC
    sha256 TEXT,
    raw_path TEXT,                    -- set only when the content changed since the last fetch
    error TEXT
);
CREATE INDEX IF NOT EXISTS fetches_by_url ON fetches(url, id);

CREATE TABLE IF NOT EXISTS teams (
    abbrev TEXT PRIMARY KEY,          -- NHL code, used everywhere in this database
    name TEXT, division TEXT, conference TEXT,
    dfo_slug TEXT, dfo_short TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS games (
    game_id INTEGER PRIMARY KEY,
    season INTEGER, game_type INTEGER,  -- game_type 1 preseason, 2 regular season, 3 playoffs
    game_date TEXT,                     -- Eastern-time date
    start_utc TEXT,
    away TEXT, home TEXT, state TEXT,   -- FUT, PRE, LIVE, CRIT, FINAL, OFF
    away_score INTEGER, home_score INTEGER, period INTEGER, clock TEXT,
    last_period_type TEXT,              -- REG, OT, SO
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS games_by_date ON games(game_date);

CREATE TABLE IF NOT EXISTS odds_polls (
    id INTEGER PRIMARY KEY,
    polled_at TEXT NOT NULL, odds_date TEXT, partner TEXT, games INTEGER, prices INTEGER,
    error TEXT
);
CREATE INDEX IF NOT EXISTS odds_polls_by_time ON odds_polls(polled_at);

CREATE TABLE IF NOT EXISTS odds (
    id INTEGER PRIMARY KEY,
    game_id INTEGER NOT NULL, side TEXT NOT NULL, team TEXT,
    market TEXT NOT NULL,              -- MONEY_LINE_2_WAY, MONEY_LINE_3_WAY, PUCK_LINE, OVER_UNDER, ...
    qualifier TEXT NOT NULL DEFAULT '', -- e.g. -1.5, O5.5, Draw
    value REAL,                        -- American odds
    partner TEXT,
    -- game situation when this price was first seen
    game_state TEXT, period INTEGER, clock TEXT, away_score INTEGER, home_score INTEGER,
    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS odds_by_key ON odds(game_id, side, market, qualifier, id);

CREATE TABLE IF NOT EXISTS goalie_reports (
    id INTEGER PRIMARY KEY,
    game_date TEXT NOT NULL, start_utc TEXT, game_id INTEGER,
    team TEXT NOT NULL, opponent TEXT, is_home INTEGER,
    goalie TEXT, dfo_goalie_id INTEGER,
    status TEXT,                       -- Daily Faceoff's wording, e.g. Confirmed, Likely, Unconfirmed
    news TEXT, news_source TEXT, news_at TEXT,
    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS goalie_by_key ON goalie_reports(game_date, team, id);

CREATE TABLE IF NOT EXISTS lineup_snapshots (
    id INTEGER PRIMARY KEY,
    team TEXT NOT NULL, dfo_updated_at TEXT, source_name TEXT, source_url TEXT,
    content_sha TEXT NOT NULL, players INTEGER,
    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS lineup_by_team ON lineup_snapshots(team, id);

CREATE TABLE IF NOT EXISTS lineup_players (
    snapshot_id INTEGER NOT NULL REFERENCES lineup_snapshots(id),
    category TEXT,                     -- ev (even strength), pp, pk, oi (injured / out)
    grp TEXT,                          -- f1-f4, d1-d3, g, pp1, pp2, pk1, pk2, ir
    position TEXT,                     -- lw, c, rw, ld, rd, g, ...
    player TEXT, dfo_player_id INTEGER, jersey INTEGER,
    injury_status TEXT,                -- e.g. ir, dtd
    game_time_decision INTEGER,
    news TEXT, news_at TEXT
);
CREATE INDEX IF NOT EXISTS lineup_players_by_snapshot ON lineup_players(snapshot_id);

CREATE VIEW IF NOT EXISTS injury_reports AS
SELECT s.team, s.first_seen, s.last_seen, p.player, p.position, p.injury_status,
       p.game_time_decision, p.news, p.news_at
FROM lineup_players p JOIN lineup_snapshots s ON s.id = p.snapshot_id
WHERE p.category = 'oi' OR p.injury_status IS NOT NULL OR p.game_time_decision = 1;

CREATE TABLE IF NOT EXISTS standings_daily (
    snapshot_date TEXT NOT NULL, team TEXT NOT NULL, fetched_at TEXT NOT NULL,
    games_played INTEGER, wins INTEGER, losses INTEGER, ot_losses INTEGER, points INTEGER,
    regulation_wins INTEGER, regulation_plus_ot_wins INTEGER,
    goals_for INTEGER, goals_against INTEGER,
    division TEXT, conference TEXT,
    division_rank INTEGER, conference_rank INTEGER, wildcard_rank INTEGER, league_rank INTEGER,
    PRIMARY KEY (snapshot_date, team)
);

-- One row per finished game: the inputs the team model learns from (see stats.py).
CREATE TABLE IF NOT EXISTS game_stats (
    game_id INTEGER PRIMARY KEY,
    home_xg REAL, away_xg REAL,        -- MoneyPuck expected goals: regulation, no empty-net shots
    home_g INTEGER, away_g INTEGER,    -- goals, same rules
    source TEXT NOT NULL,              -- moneypuck, or nhl (goals only, until MoneyPuck has it)
    updated_at TEXT NOT NULL
);

-- Pre-game predictions. A new row only when a prediction changes; the one that counts
-- for a game is the last row first seen before puck drop.
CREATE TABLE IF NOT EXISTS predictions (
    id INTEGER PRIMARY KEY,
    game_id INTEGER NOT NULL,
    model TEXT NOT NULL,                -- team_v1 (M1 team model), elo (baseline)
    p_home REAL NOT NULL,               -- P(home team wins), overtime and shootout included
    p_home_reg REAL, p_away_reg REAL, p_ot REAL,  -- regulation: home win, away win, tied
    lam_home REAL, lam_away REAL,       -- expected regulation goals (no empty-net goals)
    inputs TEXT,                        -- JSON: what the prediction was based on
    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS predictions_by_game ON predictions(game_id, model, id);

-- Each goalie's games: who started, expected goals faced and goals allowed (see stats.py).
CREATE TABLE IF NOT EXISTS goalie_games (
    game_id INTEGER NOT NULL,
    side TEXT NOT NULL,                 -- home | away: the team he played for
    goalie_id INTEGER NOT NULL,         -- NHL player id
    goalie TEXT,                        -- name
    started INTEGER NOT NULL,           -- 1: in net for his team's first shot against
    xga REAL,                           -- expected goals faced: regulation, no empty net (NULL until MoneyPuck has the game)
    ga INTEGER,                         -- goals allowed, same rules
    source TEXT NOT NULL,               -- moneypuck, or nhl (no xga) until MoneyPuck has it
    updated_at TEXT NOT NULL,
    PRIMARY KEY (game_id, side, goalie_id)
);

-- Skaters who dressed for each finished game (from the NHL play-by-play's roster).
CREATE TABLE IF NOT EXISTS game_skaters (
    game_id INTEGER NOT NULL,
    side TEXT NOT NULL,                 -- home | away
    player_id INTEGER NOT NULL,         -- NHL player id (MoneyPuck uses the same ids)
    name TEXT,
    position TEXT,                      -- C, L, R, D
    PRIMARY KEY (game_id, side, player_id)
);

-- Live games (M3). The pre-game scoring rates the live model starts from, recomputed with
-- the players actually dressed and the goalies actually in net.
CREATE TABLE IF NOT EXISTS live_inputs (
    game_id INTEGER NOT NULL,
    home_goalie INTEGER, away_goalie INTEGER,   -- NHL ids of the goalies these rates assume
    lam_home REAL, lam_away REAL,               -- expected regulation goals (M2)
    p_ot_home REAL,                             -- home's chance once regulation ends tied
    p_home_pre REAL,                            -- M2's win chance with these inputs
    computed_at TEXT NOT NULL,
    PRIMARY KEY (game_id, home_goalie, away_goalie)
);

-- The live win chance as it was computed, one row each time anything changed.
CREATE TABLE IF NOT EXISTS live_states (
    id INTEGER PRIMARY KEY,
    game_id INTEGER NOT NULL,
    polled_at TEXT NOT NULL,
    t INTEGER, period INTEGER, clock TEXT, game_state TEXT,
    home_score INTEGER, away_score INTEGER,
    home_skaters INTEGER, away_skaters INTEGER, home_goalie_in INTEGER, away_goalie_in INTEGER,
    pp_side TEXT, pp_left INTEGER,             -- who is on the power play, seconds left
    p_home REAL, p_home_if_home_next REAL, p_home_if_away_next REAL
);
CREATE INDEX IF NOT EXISTS live_states_by_game ON live_states(game_id, id);

-- Goals, penalties and pulled goalies, as seen live (built so alerts can be added later).
CREATE TABLE IF NOT EXISTS live_events (
    game_id INTEGER NOT NULL,
    event_id INTEGER NOT NULL,
    t INTEGER, period INTEGER, time_in_period TEXT,
    kind TEXT, side TEXT, home_score INTEGER, away_score INTEGER,
    detail TEXT,                               -- JSON
    p_home_after REAL,
    seen_at TEXT NOT NULL,
    PRIMARY KEY (game_id, event_id)
);

CREATE TABLE IF NOT EXISTS loaded_files (
    path TEXT PRIMARY KEY, mtime REAL NOT NULL, games INTEGER, loaded_at TEXT NOT NULL
);

-- Each season's divisions and final standings (past seasons: from the NHL's final standings).
CREATE TABLE IF NOT EXISTS season_teams (
    season INTEGER NOT NULL, team TEXT NOT NULL,
    division TEXT, conference TEXT,
    points INTEGER, division_rank INTEGER, conference_rank INTEGER, wildcard_rank INTEGER,
    PRIMARY KEY (season, team)
);

-- Season and playoff odds, one row per team per simulation date (season.py).
CREATE TABLE IF NOT EXISTS season_odds (
    run_date TEXT NOT NULL,             -- ET date: games before it count as played
    season INTEGER NOT NULL, team TEXT NOT NULL,
    sims INTEGER, gp INTEGER, points INTEGER,
    proj_points REAL, points_lo INTEGER, points_hi INTEGER,   -- mean; 10th and 90th percentile
    p_playoffs REAL, p_division REAL, p_round2 REAL, p_conf_final REAL, p_final REAL, p_cup REAL,
    computed_at TEXT NOT NULL,
    PRIMARY KEY (run_date, team)
);

-- prediction-market prices for a game at a moment before it ("close": the hour before the
-- scheduled start; "6h": six hours before). p_home: the middle of the home team's bid and ask.
CREATE TABLE IF NOT EXISTS market_prices (
    game_id INTEGER NOT NULL, source TEXT NOT NULL, moment TEXT NOT NULL,
    ticker TEXT, at_utc TEXT, p_home REAL, bid REAL, ask REAL, last REAL, volume REAL, fetched_at TEXT,
    PRIMARY KEY (game_id, source, moment)
);
-- live prediction-market prices of upcoming games, a new row each time the price moves
CREATE TABLE IF NOT EXISTS market_quotes (
    id INTEGER PRIMARY KEY,
    game_id INTEGER NOT NULL, source TEXT NOT NULL, p_home REAL, bid REAL, ask REAL, ticker TEXT,
    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS market_quotes_by_game ON market_quotes(game_id, source, id);
-- NHL EDGE season-to-date team totals, saved each morning (sources/edge.py). EDGE keeps no
-- dated history, so these rows are the only record of what a team's numbers were on a day.
-- through_date: the last day of regular-season games they include.
CREATE TABLE IF NOT EXISTS edge_daily (
    through_date TEXT NOT NULL, team TEXT NOT NULL, season INTEGER NOT NULL,
    team_id INTEGER NOT NULL, games_played INTEGER, fetched_at TEXT NOT NULL,
    bursts_20 REAL, bursts_22 REAL, speed_max REAL, distance REAL, shots_90 REAL, shot_speed_max REAL,
    shots REAL, shots_high REAL, shooting_pct REAL, oz_all REAL, nz_all REAL, dz_all REAL,
    oz_es REAL, nz_es REAL, dz_es REAL, oz_pp REAL, dz_pp REAL, oz_pk REAL,
    dz_pk REAL, sat_diff REAL, sog_diff REAL,
    PRIMARY KEY (through_date, team)
);
CREATE TABLE IF NOT EXISTS job_runs (
    job TEXT PRIMARY KEY,
    last_started TEXT, last_ok TEXT, last_error TEXT, last_error_at TEXT, last_result TEXT,
    runs INTEGER NOT NULL DEFAULT 0, failures INTEGER NOT NULL DEFAULT 0
);
"""


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or config.DB_PATH
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    return conn


def observe(conn, table: str, key: dict, value: dict, extra: dict, now: str, refresh=()) -> bool:
    """Record an observation. Inserts a row if `value` differs from the latest row for `key`,
    otherwise just moves last_seen forward. The `extra` columns named in `refresh` are
    brought up to date on that row too: details that explain the value but aren't part of
    it (a prediction's inputs: a game-time decision settled, say, without moving the %).
    Returns True when a new row was inserted."""
    where = " AND ".join(f"{k} IS ?" for k in key)
    row = conn.execute(
        f"SELECT id, {', '.join(value)} FROM {table} WHERE {where} ORDER BY id DESC LIMIT 1",
        list(key.values())).fetchone()
    if row is not None and all(row[k] == v for k, v in value.items()):
        sets = ", ".join(["last_seen = ?"] + [f"{c} = ?" for c in refresh])
        conn.execute(f"UPDATE {table} SET {sets} WHERE id = ?",
                     (now, *(extra[c] for c in refresh), row["id"]))
        return False
    cols = {**key, **value, **extra, "first_seen": now, "last_seen": now}
    conn.execute(
        f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
        list(cols.values()))
    return True


GAME_COLS = ("season", "game_type", "game_date", "start_utc", "away", "home", "state",
             "away_score", "home_score", "period", "clock", "last_period_type")


def upsert_games(conn, games: list[dict], now: str) -> None:
    """Insert or update games. A missing field never wipes out a value we already have."""
    sets = ", ".join(f"{c} = COALESCE(excluded.{c}, games.{c})" for c in GAME_COLS)
    conn.executemany(
        f"INSERT INTO games (game_id, {', '.join(GAME_COLS)}, updated_at) "
        f"VALUES ({', '.join('?' * (len(GAME_COLS) + 2))}) "
        f"ON CONFLICT(game_id) DO UPDATE SET {sets}, updated_at = excluded.updated_at",
        [[g["game_id"], *(g.get(c) for c in GAME_COLS), now] for g in games])


class Fetcher:
    """Fetches a URL, logs it in `fetches`, and keeps a compressed copy when the content changed."""

    def __init__(self, conn):
        self.conn = conn

    def get(self, source: str, url: str, now: str, transform=None) -> bytes:
        try:
            body = http.fetch(url)
            content = transform(body) if transform else body
        except Exception as e:
            self.conn.execute(
                "INSERT INTO fetches (source, url, fetched_at, error) VALUES (?, ?, ?, ?)",
                (source, url, now, str(e)[:500]))
            raise
        self._record(source, url, now, content)
        return content

    def _record(self, source: str, url: str, now: str, content: bytes) -> None:
        sha = hashlib.sha256(content).hexdigest()
        prev = self.conn.execute(
            "SELECT sha256 FROM fetches WHERE url = ? AND sha256 IS NOT NULL ORDER BY id DESC LIMIT 1",
            (url,)).fetchone()
        raw_path = None
        if prev is None or prev[0] != sha:
            slug = re.sub(r"[^A-Za-z0-9]+", "_", urlparse(url).path).strip("_")[:80]
            rel = Path(source) / now[:10] / f"{now[11:19].replace(':', '')}_{slug}.gz"
            dest = config.RAW_DIR / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(gzip.compress(content))
            raw_path = str(rel)
        self.conn.execute(
            "INSERT INTO fetches (source, url, fetched_at, sha256, raw_path) VALUES (?, ?, ?, ?, ?)",
            (source, url, now, sha, raw_path))
