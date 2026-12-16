"""The web app: the Tonight screen. Standard library only.

`python3 -I run.py serve` opens it on this Mac at http://localhost:8765. With --lan it also
answers phones and laptops on the home network, and refuses anyone else. It only reads
the database; the logger keeps writing to it.
"""
import html
import ipaddress
import logging
import socket
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import json

from . import backtest, config, model, players, predict, trust, util

log = logging.getLogger(__name__)
GAP_FLAG = trust.GAP_FLAG  # model and bookmakers this far apart (in win chance) gets highlighted


# ----- data -----

def connect_ro() -> sqlite3.Connection:
    conn = sqlite3.connect(f"{config.DB_PATH.as_uri()}?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def local_tz():
    """The Mac's time zone with its daylight-saving rules (America/Los_Angeles here), so a
    game after the clocks change shows its real local time. Falls back to today's offset."""
    import os
    from zoneinfo import ZoneInfo
    name = os.environ.get("TZ") or os.path.realpath("/etc/localtime").partition("zoneinfo/")[2]
    try:
        return ZoneInfo(name) if name else datetime.now().astimezone().tzinfo
    except (KeyError, ValueError, OSError):
        return datetime.now().astimezone().tzinfo


def american_to_prob(v: float) -> float:
    return -v / (-v + 100) if v < 0 else 100 / (v + 100)


def market(conn, game_id: int, start_utc: str | None) -> dict | None:
    """The bookmakers' last pre-game moneyline (overtime included), with their margin
    taken out so the two sides add up to 100%."""
    prices = {}
    for side in ("home", "away"):
        r = conn.execute(
            """SELECT value, partner FROM odds WHERE game_id = ? AND side = ?
                 AND market = 'MONEY_LINE_2_WAY' AND (? IS NULL OR first_seen < ?)
               ORDER BY id DESC LIMIT 1""", (game_id, side, start_utc, start_utc)).fetchone()
        if r is None or r["value"] is None:
            return None
        prices[side] = (r["value"], r["partner"])
    ih, ia = (american_to_prob(prices[s][0]) for s in ("home", "away"))
    return {"p_home": ih / (ih + ia), "home_price": prices["home"][0],
            "away_price": prices["away"][0], "partner": prices["home"][1]}


QUOTE_FRESH_HOURS = 3  # an older live price (the Mac slept, the job failed) isn't shown


def kalshi_price(conn, game_id: int, start_utc: str | None, now: datetime | None = None) -> float | None:
    """Kalshi's home-win price: the closing price (the hour before the start) once it's been
    read back after the game; before that, the latest live price (the middle of its bid and
    ask) saved before puck drop, if it was still current within the last few hours."""
    r = conn.execute("SELECT p_home FROM market_prices WHERE game_id = ? AND source = 'kalshi' "
                     "AND moment = 'close'", (game_id,)).fetchone()
    if r is not None:
        return r["p_home"]
    r = conn.execute(
        """SELECT p_home, last_seen FROM market_quotes WHERE game_id = ? AND source = 'kalshi'
             AND (? IS NULL OR first_seen < ?) ORDER BY id DESC LIMIT 1""",
        (game_id, start_utc, start_utc)).fetchone()
    if r is None:
        return None
    upto = now or util.utcnow()
    if start_utc:
        upto = min(upto, util.parse_iso(start_utc))
    if util.parse_iso(r["last_seen"]) < upto - timedelta(hours=QUOTE_FRESH_HOURS):
        return None
    return r["p_home"]


def goalies(conn, game_id: int) -> dict[str, dict]:
    out = {}
    for r in conn.execute(
            "SELECT team, goalie, status FROM goalie_reports WHERE game_id = ? ORDER BY id",
            (game_id,)):
        out[r["team"]] = {"name": r["goalie"], "status": r["status"]}  # latest wins
    return out


def _team_names(conn) -> dict[str, str]:
    return {r["abbrev"]: r["name"] for r in conn.execute("SELECT abbrev, name FROM teams")}


def _game(conn, g: sqlite3.Row, names, preds, elo) -> dict:
    d = dict(g)
    d["away_name"] = names.get(g["away"], g["away"])
    d["home_name"] = names.get(g["home"], g["home"])
    d["pred"] = preds.get(g["game_id"])
    d["elo"] = elo.get(g["game_id"])
    d["market"] = market(conn, g["game_id"], g["start_utc"])
    d["kalshi"] = kalshi_price(conn, g["game_id"], g["start_utc"])
    d["goalies"] = goalies(conn, g["game_id"])
    d["inputs"] = json.loads(d["pred"]["inputs"]) if d["pred"] and d["pred"].get("inputs") else {}
    d["trust"] = trust.assess(d["pred"], d["market"], g["home"], g["away"])
    d["start_local"] = util.parse_iso(g["start_utc"]).astimezone(local_tz()) if g["start_utc"] else None
    lv = conn.execute("SELECT * FROM live_states WHERE game_id = ? ORDER BY id DESC LIMIT 1",
                      (g["game_id"],)).fetchone()
    d["live"] = dict(lv) if lv else None
    d["series"] = series_label(conn, g) if g["game_type"] == 3 else ""
    return d


def series_label(conn, g) -> str:
    """For a playoff game: the round, the game number and the series score before it,
    e.g. "Second round, game 3 · COL leads 2–0"."""
    from . import playoffs
    rows = [dict(r) for r in conn.execute(
        "SELECT game_id, game_date, home, away, home_score, away_score, state FROM games WHERE season = ? "
        "AND game_type = 3 AND ((home = ? AND away = ?) OR (home = ? AND away = ?)) ORDER BY game_date, game_id",
        (g["season"], g["home"], g["away"], g["away"], g["home"]))]
    before = [r for r in rows if (r["game_date"], r["game_id"]) < (g["game_date"], g["game_id"])]
    for r in before:
        if r["state"] not in ("OFF", "FINAL"):
            r["home_score"] = r["away_score"] = None
    rnd = next((s["round"] for s in playoffs.from_db(conn, g["season"])
                if {s["hi"], s["lo"]} == {g["home"], g["away"]}), None)
    w = {g["home"]: 0, g["away"]: 0}
    for r in before:
        if r["home_score"] is not None:
            w[r["home"] if r["home_score"] > r["away_score"] else r["away"]] += 1
    a, b = sorted(w, key=lambda t: -w[t])
    state = f"tied {w[a]}–{w[b]}" if w[a] == w[b] else f"{a} leads {w[a]}–{w[b]}"
    name = playoffs.ROUND_NAMES.get(rnd, "Playoffs")
    return f"{name}, game {len(before) + 1} · {state}"


def games_on(conn, day: date) -> list[dict]:
    """Games starting on `day` in the Mac's local time zone."""
    tz = local_tz()
    lo = datetime.combine(day, time(0), tz).astimezone(timezone.utc)
    hi = lo + timedelta(days=1)
    rows = conn.execute(
        "SELECT * FROM games WHERE game_type IN (2, 3) AND start_utc >= ? AND start_utc < ? "
        "ORDER BY start_utc, game_id", (util.iso(lo), util.iso(hi))).fetchall()
    ids = [r["game_id"] for r in rows]
    preds, elo = predict.latest_main(conn, ids), predict.latest(conn, ids, "elo")
    names = _team_names(conn)
    return [_game(conn, r, names, preds, elo) for r in rows]


def featured(conn, now: datetime) -> list[dict]:
    """Each featured team: standing, plus its current or next game."""
    names = _team_names(conn)
    out = []
    for team in config.FEATURED_TEAMS:
        st = conn.execute("SELECT * FROM standings_daily WHERE team = ? "
                          "ORDER BY snapshot_date DESC LIMIT 1", (team,)).fetchone()
        g = conn.execute(
            """SELECT * FROM games WHERE (home = ? OR away = ?) AND game_type IN (2, 3)
                 AND state NOT IN ('OFF', 'FINAL') AND start_utc >= ?
               ORDER BY start_utc LIMIT 1""",
            (team, team, util.iso(now - timedelta(hours=6)))).fetchone()
        game = None
        if g:
            game = _game(conn, g, names, predict.latest_main(conn, [g["game_id"]]),
                         predict.latest(conn, [g["game_id"]], "elo"))
        from .standingspage import featured_line
        out.append({"team": team, "name": names.get(team, team), "odds": featured_line(conn, team),
                    "standing": dict(st) if st else None, "game": game})
    return out


def updated_at(conn) -> dict[str, str | None]:
    def one(sql):
        r = conn.execute(sql).fetchone()
        return r[0] if r else None
    return {"odds": one("SELECT MAX(polled_at) FROM odds_polls WHERE error IS NULL"),
            "predictions": one("SELECT MAX(last_seen) FROM predictions"),
            "goalies": one("SELECT MAX(last_seen) FROM goalie_reports")}


# ----- page -----

CSS = """
.app { color-scheme: light;
  --surface: #ffffff; --page: #f9f9f9; --ink: #191919; --ink-2: #666666;
  --accent: #257de0; --muted: #c2c2c2; --hair: #e7e7e7; --ring: rgba(11,11,11,0.10);
  --flag-bg: #fff4dc; --flag-ink: #6b4a00; --good: #006c10; --bad: #b3261e; }
@media (prefers-color-scheme: dark) { .app { color-scheme: dark;
  --surface: #191919; --page: #0b0b0b; --ink: #efefef; --ink-2: #9c9c9c;
  --accent: #338ced; --muted: #474747; --hair: #303030; --ring: rgba(255,255,255,0.10);
  --flag-bg: #3a2c05; --flag-ink: #fbd27a; --good: #53c556; --bad: #ff8a80; } }
* { box-sizing: border-box; }
body { margin: 0; }
.app { background: var(--page); color: var(--ink); min-height: 100vh;
  font: 15px/1.4 system-ui, -apple-system, "Segoe UI", sans-serif; }
main { max-width: 760px; margin: 0 auto; padding: 16px 14px 40px; }
header { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
h1 { font-size: 22px; margin: 0; }
h2 { font-size: 13px; font-weight: 600; text-transform: uppercase; letter-spacing: .04em;
  color: var(--ink-2); margin: 22px 0 8px; }
nav a { color: var(--accent); text-decoration: none; margin-left: 12px; font-size: 14px; }
.sub { color: var(--ink-2); font-size: 13px; }
.cards { display: grid; gap: 10px; }
.featured { grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); }
.card { background: var(--surface); border: 1px solid var(--ring); border-radius: 10px; padding: 12px 14px; }
.card .top { display: flex; justify-content: space-between; gap: 8px; font-size: 13px; color: var(--ink-2); }
.team-line { display: grid; grid-template-columns: 1fr auto auto auto; align-items: baseline; gap: 4px 14px; margin-top: 8px; }
.team-line .name { font-weight: 500; overflow-wrap: anywhere; }
a.team { color: inherit; text-decoration: none; }
a.team:hover { text-decoration: underline; }
.scroll { overflow-x: auto; }
table.roster { border-collapse: collapse; width: 100%; font-size: 13px; font-variant-numeric: tabular-nums; }
table.roster th { text-align: right; font-weight: 500; color: var(--ink-2); font-size: 11px; text-transform: uppercase;
  letter-spacing: .04em; padding: 6px 6px; border-bottom: 1px solid var(--hair); white-space: nowrap; }
table.roster td { text-align: right; padding: 5px 6px; border-bottom: 1px solid var(--hair); white-space: nowrap; }
table.roster th:nth-child(-n+2), table.roster td:nth-child(-n+2) { text-align: left; }
table.roster tr.gap td { border-top: 1px solid var(--muted); }
.units { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; }
.units .card { font-size: 14px; }
.units b { display: block; font-size: 12px; color: var(--ink-2); font-weight: 600; margin-bottom: 4px; }
ul.plain { margin: 0; padding-left: 18px; }
.note { font-size: 12px; color: var(--ink-2); margin-top: 6px; }
.team-line .pick { font-weight: 700; }
.team-line .num { font-variant-numeric: tabular-nums; text-align: right; min-width: 44px; }
.team-line .mkt { color: var(--ink-2); }
.colhead { font-size: 11px; color: var(--ink-2); text-transform: uppercase; letter-spacing: .04em; }
.split { display: flex; gap: 2px; height: 8px; margin: 10px 0 4px; }
.split span { border-radius: 4px; }
.split .fav { background: var(--accent); }
.split .dog { background: var(--muted); }
.goalies { font-size: 13px; color: var(--ink-2); margin-top: 6px; }
.meta { font-size: 13px; color: var(--ink-2); margin-top: 4px; }
.trust { font-size: 13px; margin-top: 6px; }
.trust summary { cursor: pointer; color: var(--ink-2); }
.trust summary b { color: var(--ink); font-weight: 600; }
.trust ul { margin: 4px 0 0; padding-left: 18px; color: var(--ink-2); }
.flag { display: inline-block; margin-top: 8px; padding: 3px 8px; border-radius: 6px;
  background: var(--flag-bg); color: var(--flag-ink); font-size: 13px; }
.result-ok { color: var(--good); font-weight: 600; }
.result-miss { color: var(--bad); font-weight: 600; }
.live { color: var(--accent); font-weight: 600; }
.standing { font-size: 14px; margin-top: 2px; }
.standing .sub a, .note a, .meta a { color: var(--accent); text-decoration: none; }
footer { margin-top: 28px; font-size: 12px; color: var(--ink-2); }
footer p { margin: 4px 0; }
"""


def _e(s) -> str:
    return html.escape(str(s if s is not None else ""))


def _pct(p: float | None) -> str:
    return "–" if p is None else f"{round(100 * p)}%"


def _price(v: float | None) -> str:
    return "" if v is None else (f"+{v:.0f}" if v > 0 else f"{v:.0f}").replace("-", "−")


def _clock(dt: datetime | None) -> str:
    return dt.strftime("%-I:%M %p").lower() if dt else "time tbd"


def _status(g: dict) -> str:
    st = g["state"]
    if st in ("LIVE", "CRIT"):
        per = {1: "1st", 2: "2nd", 3: "3rd"}.get(g["period"], "OT" if (g["period"] or 0) > 3 else "")
        return (f'<span class="live">Live · {_e(g["away_score"])}–{_e(g["home_score"])}'
                f'{" · " + per if per else ""}{" " + _e(g["clock"]) if g["clock"] else ""}</span>')
    if st in ("OFF", "FINAL") and g["home_score"] is not None:
        extra = f' ({g["last_period_type"]})' if g["last_period_type"] in ("OT", "SO") else ""
        return f"Final · {_e(g['away_score'])}–{_e(g['home_score'])}{extra}"
    if st in ("PPD", "SUSP", "CNCL"):
        return {"PPD": "Postponed", "SUSP": "Suspended", "CNCL": "Cancelled"}[st]
    return _clock(g["start_local"])


def _goalie(g: dict, team: str) -> str:
    """Tonight's goalie as reported, and what he's worth vs. the team's usual goaltending."""
    r = g["goalies"].get(team)
    side = "home" if team == g["home"] else "away"
    gl = (g.get("inputs") or {}).get("goalies", {}).get(side, {})
    if not r or not r["name"]:
        return f"{team}: not reported yet"
    word = predict.report_status(r["status"])
    effect = ""
    eff = gl.get("effect")
    if eff is not None and abs(eff) >= 0.01:
        effect = f", {'+' if eff > 0 else '−'}{abs(round(100 * eff))} pts vs. usual"
    return f"{team}: {_e(r['name'])} ({_e(word)}{effect})"


def _short(name: str | None) -> str:
    return (name or "").split()[-1] if name else ""


def _lineups(g: dict) -> str:
    """Who's out, and what tonight's lineups are worth vs. usual, for each team."""
    lu = (g.get("inputs") or {}).get("lineups")
    if not lu:
        return ""
    parts = []
    for side in ("away", "home"):
        x = lu.get(side) or {}
        if not x.get("projected") and not x.get("last_game"):
            continue
        out = [m for m in x.get("missing", []) if m["pts"] >= 0.005]
        eff = x.get("effect", 0.0)
        if abs(eff) < 0.01 and not out:
            continue
        pts = round(100 * eff)
        text = f"{_e(g[side])} " + (f"{'+' if pts > 0 else '−'}{abs(pts)} pts vs. usual" if pts else "about usual")
        if x.get("last_game"):
            text += " if it dresses as last game"
        if out:
            lasts = [_short(m["name"]) for m in out[:4]]
            text += " (out: " + ", ".join(
                f"{_e(m['name'] if lasts.count(_short(m['name'])) > 1 else _short(m['name']))}"
                f"{' (now ' + _e(m['now_with']) + ')' if m.get('now_with') else ''}"
                f"{' −' + str(round(100 * m['pts'])) if m['pts'] >= 0.01 else ''}" for m in out[:4]) + ")"
        parts.append(text)
    return f'<div class="goalies">Lineups: {" · ".join(parts)}</div>' if parts else ""


def _luck(g: dict) -> str:
    """Teams whose recent goals ran well ahead of (or behind) their expected goals: the
    model takes back part of that run, and says how much it moved the team's chance."""
    lk = (g.get("inputs") or {}).get("luck")
    if not lk:
        return ""
    parts = []
    for side in ("away", "home"):
        x = lk.get(side) or {}
        pts = round(100 * x.get("effect", 0.0))
        if not pts:
            continue
        net = x.get("for", 0.0) - x.get("against", 0.0)
        word = "above" if net > 0 else "below"
        parts.append(f"{_e(g[side])} {abs(net):.1f} goals a game {word} expected over its last "
                     f"{x.get('games', 0)} ({'+' if pts > 0 else '−'}{abs(pts)} pts)")
    return f'<div class="goalies">Recent luck: {" · ".join(parts)}</div>' if parts else ""


def _trust(g: dict, p: float | None) -> str:
    t = g.get("trust")
    if not t or p is None or g["state"] not in ("FUT", "PRE"):
        return ""
    h_pick = p >= 0.5
    team = g["home"] if h_pick else g["away"]
    lo, hi = (t["low"], t["high"]) if h_pick else (1 - t["high"], 1 - t["low"])
    rng = (f"goalie news could move {_e(team)} to {round(100 * lo)}–{round(100 * hi)}%"
           if round(100 * hi) - round(100 * lo) >= 1 else "no goalie change expected before puck drop")
    items = [f"<li>{_e(f)}</li>" for f in t["flags"]]
    notes = [f"<li class=\"sub\">{_e(f)}</li>" for f in t.get("notes", [])]
    for w in t["what_if"]:
        ph = w["p_home"] if h_pick else 1 - w["p_home"]
        items.append(f"<li>If {_e(w['goalie'])} starts for {_e(w['team'])}: {_e(team)} {_pct(ph)}</li>")
    if not items:
        items.append("<li>Both starting goalies confirmed and nothing flagged in the lineups</li>")
    return (f'<details class="trust"><summary>Trust: <b>{_e(t["level"])}</b> · {rng}</summary>'
            f'<ul>{"".join(items + notes)}</ul></details>')


def game_card(g: dict, label: str | None = None) -> str:
    p = g["pred"]["p_home"] if g["pred"] else None
    m = g["market"]
    kp = g.get("kalshi")
    h_pick = p is not None and p >= 0.5
    rows = []
    for side in ("away", "home"):
        mine = None if p is None else (p if side == "home" else 1 - p)
        mk = None if m is None else (m["p_home"] if side == "home" else 1 - m["p_home"])
        is_pick = p is not None and (h_pick == (side == "home"))
        price = _price(m[f"{side}_price"]) if m else ""
        kx = None if kp is None else (kp if side == "home" else 1 - kp)
        rows.append(
            f'<span class="name{" pick" if is_pick else ""}"><a class="team" href="/team?t={_e(g[side])}">'
            f'{_e(g[side + "_name"])}</a>{" (home)" if side == "home" else ""}</span>'
            f'<span class="num{" pick" if is_pick else ""}">{_pct(mine)}</span>'
            f'<span class="num mkt" title="{_e(price)}">{_pct(mk)}</span>'
            f'<span class="num mkt">{_pct(kx)}</span>')
    head = ('<span></span><span class="num colhead">Model</span>'
            '<span class="num colhead">Books</span><span class="num colhead">Kalshi</span>')
    split = ""
    if p is not None:
        a, h = 1 - p, p
        split = (f'<div class="split" role="img" aria-label="Model: {_e(g["away_name"])} {_pct(a)}, '
                 f'{_e(g["home_name"])} {_pct(h)}">'
                 f'<span class="{"dog" if h_pick else "fav"}" style="flex:{a:.4f}"></span>'
                 f'<span class="{"fav" if h_pick else "dog"}" style="flex:{h:.4f}"></span></div>')
    started = g["state"] not in ("FUT", "PRE")
    meta = []
    if g["pred"]:
        meta.append(f"Goes to overtime: {_pct(g['pred']['p_ot'])}")
    elif started:
        meta.append("No prediction was saved before puck drop")
    if g["elo"]:
        meta.append(f"Elo: {_e(g['home'])} {_pct(g['elo']['p_home'])}")
    if m:
        meta.append(f"Books: {_e(m['partner'])} {_price(m['away_price'])} / {_price(m['home_price'])}")
    else:
        meta.append("No bookmakers' price saved before puck drop" if started
                    else "Bookmakers' prices not posted yet")
    flag = ""
    if p is not None and m and abs(p - m["p_home"]) >= GAP_FLAG:
        side = g["home"] if p > m["p_home"] else g["away"]
        flag = (f'<div class="flag">⚠ Model and bookmakers differ by '
                f'{round(100 * abs(p - m["p_home"]))} points (model likes {_e(side)} more)</div>')
    result = ""
    if g["state"] in ("OFF", "FINAL") and g["home_score"] is not None and p is not None and p != 0.5:
        ok = (g["home_score"] > g["away_score"]) == h_pick
        result = (' · <span class="result-ok">✓ pick won</span>' if ok
                  else ' · <span class="result-miss">✗ pick lost</span>')
    live_line = ""
    if started:
        lv = g.get("live")
        link = f'<a href="/game?id={g["game_id"]}">Game page</a>'
        if lv and g["state"] in ("LIVE", "CRIT") and lv["p_home"] is not None:
            ph = lv["p_home"]
            lead, pv = (g["home"], ph) if ph >= 0.5 else (g["away"], 1 - ph)
            live_line = f'<div class="meta"><span class="live">Live chance: {_e(lead)} {_pct(pv)}</span> · {link}</div>'
        else:
            live_line = f'<div class="meta">{link}{" (win chance through the game)" if g["state"] in ("OFF", "FINAL") else ""}</div>'
    return f"""<div class="card">
  <div class="top"><span>{_e(label) + " · " if label else ""}{_status(g)}{result}</span>
  <span>{_e(g["away"])} @ {_e(g["home"])}</span></div>
  {f'<div class="meta">{_e(g["series"])}</div>' if g.get("series") else ""}
  <div class="team-line">{head}{"".join(rows)}</div>
  {split}
  <div class="goalies">Goalies: {_goalie(g, g["away"])} · {_goalie(g, g["home"])}</div>
  {_lineups(g)}
  {_luck(g)}
  {_trust(g, p)}
  <div class="meta">{" · ".join(meta)}</div>
  {live_line}
  {flag}
</div>"""


def _day_label(game: dict, today: date) -> str:
    d = game["start_local"].date() if game["start_local"] else None
    if d == today:
        return "Tonight"
    if d == today + timedelta(days=1):
        return "Tomorrow"
    return d.strftime("%a %-d %b") if d else ""


def featured_card(f: dict, today: date) -> str:
    st = f["standing"]
    line = ""
    if st:
        line = (f'{st["wins"]}-{st["losses"]}-{st["ot_losses"]}, {st["points"]} pts in '
                f'{st["games_played"]} games · {_ordinal(st["division_rank"])} in the {_e(st["division"])}')
    game = game_card(f["game"], _day_label(f["game"], today)) if f["game"] else \
        '<div class="card sub">No upcoming game in the schedule yet.</div>'
    return f"""<div><div class="standing"><b><a class="team" href="/team?t={_e(f["team"])}">{_e(f["name"])}</a></b>
  <span class="sub">{line} · <a href="/team?t={_e(f["team"])}">Team page</a></span></div>{f.get("odds", "")}{game}</div>"""


def _ordinal(n) -> str:
    if n is None:
        return "–"
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _ago(ts: str | None, now: datetime) -> str:
    if not ts:
        return "never"
    s = (now - util.parse_iso(ts)).total_seconds()
    return "just now" if s < 90 else f"{int(s // 60)} min ago" if s < 5400 else \
        (lambda t: t.strftime("%-d %b %-I:%M ") + t.strftime("%p").lower())(util.parse_iso(ts).astimezone(local_tz()))


def _backtest_line() -> str:
    t = backtest.test_summary()
    if not t:
        return "Run `python3 -I run.py backtest` to see how it does on past seasons."
    a, b = (str(x) for x in t["seasons"])
    key = "m2" if "m2" in t else "team_v1"
    return (f"Backtest, {a[:4]}‑{a[-2:]} → {b[:4]}‑{b[-2:]}: picked {100 * t[key]['accuracy']:.1f}% "
            f"of winners over {t[key]['n']:,} games (Elo {100 * t['elo']['accuracy']:.1f}%, "
            f"home team {100 * t['home_only']['accuracy']:.1f}%). Details in BACKTEST.md.")


def tonight_page(conn, day: date | None = None, now: datetime | None = None) -> str:
    now = now or util.utcnow()
    today = now.astimezone(local_tz()).date()
    day = day or today
    games = games_on(conn, day)
    feat = featured(conn, now) if day == today else []
    up = updated_at(conn)
    title = "Tonight" if day == today else day.strftime("%A %-d %B %Y")
    subtitle = f' <span class="sub">{_e(day.strftime("%a %-d %b"))}</span>' if day == today else ""
    prev_d, next_d = day - timedelta(days=1), day + timedelta(days=1)
    nav = (f'<a href="/?date={prev_d.isoformat()}">← {prev_d.strftime("%a %-d")}</a>'
           + ("" if day == today else '<a href="/">Today</a>')
           + f'<a href="/?date={next_d.isoformat()}">{next_d.strftime("%a %-d")} →</a>'
           + '<a href="/standings">Standings</a><a href="/report">Report card</a>')
    feat_html = ""
    if feat:
        feat_html = ('<h2>Your teams</h2><div class="cards featured">'
                     + "".join(featured_card(f, today) for f in feat) + "</div>")
    if games:
        games_html = "".join(game_card(g) for g in games)
    else:
        games_html = '<div class="card sub">No games on this day.</div>'
    live = any(g["state"] in ("LIVE", "CRIT") for g in games)
    refresh = (f'<meta http-equiv="refresh" content="{20 if live else 60}">' if live or day == today else "")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{refresh}<title>{_e(title)} · NHL Forecaster</title><style>{CSS}</style></head>
<body><div class="app"><main>
<header><h1>{_e(title)}{subtitle}</h1><nav>{nav}</nav></header>
<div class="sub">Win chances include overtime and shootouts. "Books" is the bookmakers' price with their margin removed; "Kalshi" is the prediction market's (the middle of its bid and ask).</div>
{feat_html}
<h2>{len(games)} game{"s" if len(games) != 1 else ""}</h2>
<div class="cards">{games_html}</div>
<footer>
<p>Updated: predictions {_ago(up["predictions"], now)} · odds {_ago(up["odds"], now)} · goalies {_ago(up["goalies"], now)}.</p>
<p>Pre-game: model M2 (team ratings, home ice, back-to-backs, starting goalies, and tonight's
lineups vs. each team's usual). Earlier games show M1's pick (M2 started 14 Dec). During a game:
the live chance from the score, time, strength and pulled goalies, read every ~20 seconds
(Game page).
{_backtest_line()}</p>
<p>Data: NHL (schedule, scores, odds from DraftKings via the NHL feed), MoneyPuck (expected goals),
Daily Faceoff (goalies, lineups), Kalshi (prediction-market prices). Personal, non-commercial use.</p>
</footer></main></div></body></html>"""


# ----- team page -----

_RECORDS: dict = {}


def skater_records() -> dict[int, dict]:
    """This season's skater records (players.py), re-read when MoneyPuck's files change."""
    year = config.CURRENT_SEASON // 10000
    paths = [players.mp.summary_path(y, "regular", "skaters") for y in (year - 1, year - 2)]
    key = tuple(p.stat().st_mtime if p.exists() else 0 for p in paths)
    if _RECORDS.get("key") != key:
        _RECORDS.update(key=key, data=players.records(config.CURRENT_SEASON, config.CURRENT_SEASON)
                        .get(config.CURRENT_SEASON, {}))
    return _RECORDS["data"]


def _name_index(conn, team: str) -> dict[str, int]:
    """Normalised name -> NHL id, for skaters who have dressed for this team (recent first)."""
    out = {}
    for r in conn.execute(
            """SELECT x.player_id, x.name FROM game_skaters x JOIN games g USING (game_id)
               WHERE g.season >= ? AND ((x.side = 'home' AND g.home = ?) OR (x.side = 'away' AND g.away = ?))
               ORDER BY g.game_id""", (config.CURRENT_SEASON - 10001, team, team)):
        out[util.norm_name(r["name"])] = r["player_id"]
    return out


def _find_id(name: str, index: dict[str, int], records: dict[int, dict]) -> int | None:
    key = util.norm_name(name)
    if key in index:
        return index[key]
    last = util.norm_name(name.split()[-1])
    hits = {pid for n, pid in index.items() if n.endswith(last)}
    if len(hits) == 1:
        return hits.pop()
    by_record = [pid for pid, r in records.items() if util.norm_name(r["name"]) == key]
    return by_record[0] if len(by_record) == 1 else None


def _pts(p: float) -> str:
    n = max(1, round(100 * p))
    return f"{n} pt" if n == 1 else f"{n} pts"


def _num(x, digits=1, scale=1.0) -> str:
    if x is None:
        return "–"
    v = round(x * scale, digits)
    if v == 0:
        return "0" if digits == 0 else f"{0:.{digits}f}"
    return (f"{v:+.{digits}f}").replace("-", "−")


def _goalie_record(conn, name: str) -> str:
    """Saves vs. expected over this season and last (MoneyPuck), as a share of expected goals."""
    r = conn.execute(
        """SELECT COUNT(*) n, SUM(x.xga) xga, SUM(x.ga) ga FROM goalie_games x JOIN games g USING (game_id)
           WHERE g.season >= ? AND x.xga IS NOT NULL AND x.goalie = ?""",
        (config.CURRENT_SEASON - 10001, name)).fetchone()
    if not r or not r["n"] or not r["xga"]:
        return "no NHL games in the last two seasons"
    share = (r["ga"] - r["xga"]) / r["xga"]
    return (f"{r['n']} games in the last two seasons, let in {abs(100 * share):.1f}% "
            f"{'fewer' if share <= 0 else 'more'} goals than expected from the shots he faced")


def opening_note(team: str) -> str:
    """Where the market and the model had the team at the start of this season, when this
    season's settings open part of the way to the market (preseason.py)."""
    from . import backtest
    w = backtest.load_m2_params().open_w
    if not w or not backtest.OPENING_PATH.exists():
        return ""
    d = json.loads(backtest.OPENING_PATH.read_text()).get(str(config.CURRENT_SEASON)) or {}
    mk, mine = (d.get("market_playoffs") or {}).get(team), (d.get("model_playoffs") or {}).get(team)
    if mk is None or mine is None:
        return ""
    how = "half way" if abs(w - 0.5) < 1e-9 else f"{round(100 * w)}% of the way"
    return (f'<p class="sub">Season start: Kalshi put {_e(team)}\'s chance of making the playoffs at '
            f'{_pct(mk)}; the model\'s own ratings said {_pct(mine)}. The model opened {how} between '
            f'the two, and results have moved it since.</p>')


def team_page(conn, team: str, now: datetime | None = None) -> str | None:
    now = now or util.utcnow()
    row = conn.execute("SELECT * FROM teams WHERE abbrev = ?", (team,)).fetchone()
    if row is None:
        return None
    name = row["name"]
    st = conn.execute(
        "SELECT * FROM standings_daily WHERE team = ? ORDER BY snapshot_date DESC LIMIT 1", (team,)).fetchone()
    standing = ""
    if st:
        standing = (f'{st["wins"]}-{st["losses"]}-{st["ot_losses"]}, {st["points"]} pts in {st["games_played"]} games · '
                    f'{_ordinal(st["division_rank"])} in the {_e(st["division"])}')
    names = _team_names(conn)
    g = conn.execute(
        """SELECT * FROM games WHERE (home = ? OR away = ?) AND game_type IN (2, 3)
             AND state NOT IN ('OFF', 'FINAL') AND start_utc >= ? ORDER BY start_utc LIMIT 1""",
        (team, team, util.iso(now - timedelta(hours=6)))).fetchone()
    game, side, inputs = None, None, {}
    if g:
        game = _game(conn, g, names, predict.latest_main(conn, [g["game_id"]]),
                     predict.latest(conn, [g["game_id"]], "elo"))
        side = "home" if g["home"] == team else "away"
        inputs = game["inputs"]
    today = now.astimezone(local_tz()).date()
    game_html = game_card(game, _day_label(game, today)) if game else \
        '<div class="card sub">No upcoming game in the schedule yet.</div>'

    snap = conn.execute("SELECT * FROM lineup_snapshots WHERE team = ? ORDER BY id DESC LIMIT 1", (team,)).fetchone()
    lineup = conn.execute("SELECT * FROM lineup_players WHERE snapshot_id = ?", (snap["id"],)).fetchall() if snap else []
    records = skater_records()
    index = _name_index(conn, team)
    m = model.M2Model(backtest.load_m2_params())
    costs = {util.norm_name(x["name"] or ""): x for x in (inputs.get("lineups", {}).get(side, {}).get("missing", []) if side else [])}

    def player_row(r, label, gap=False):
        pid = _find_id(r["player"], index, records)
        rec = records.get(pid) if pid else None
        pr = players.profile(rec)
        value = m.skater_value(rec) if rec else None
        cells = [label, _e(r["player"]) + (" <span class=\"sub\">(game-time decision)</span>" if r["game_time_decision"] else "")]
        if pr:
            cells += [f'{pr["minutes"]:.1f}', _num(pr["attack"], 2), _num(pr["defence"], 2), _num(pr["pp"], 1),
                      _num(pr["pk"], 1), _num(pr["finishing"], 1), _num(pr["discipline"], 0), _num(value, 1, 82)]
        else:
            cells += ["–"] * 7 + ['<span class="sub">no record</span>']
        return f'<tr{" class=\"gap\"" if gap else ""}>' + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"

    order = {"lw": 0, "c": 1, "rw": 2, "ld": 0, "rd": 1}
    ev = sorted([r for r in lineup if r["category"] == "ev" and r["grp"] and r["grp"][0] in "fd"],
                key=lambda r: (r["grp"][0] == "d", r["grp"], order.get(r["position"], 9)))
    rows, last_grp = [], None
    for r in ev:
        label = f'{r["grp"].upper()} {r["position"].upper()}'
        rows.append(player_row(r, label, gap=last_grp is not None and r["grp"] != last_grp))
        last_grp = r["grp"]
    head = ("<tr><th>Line</th><th>Player</th><th>5v5 min</th><th>Attack</th><th>Defence</th><th>PP</th>"
            "<th>PK</th><th>Finishing</th><th>Discipline</th><th>Value</th></tr>")
    table = (f'<div class="scroll"><table class="roster">{head}{"".join(rows)}</table></div>' if rows
             else '<div class="card sub">No projected lineup logged yet.</div>')

    def unit(cat, grp, title):
        ps = [r["player"] for r in lineup if r["category"] == cat and r["grp"] == grp]
        return f'<div class="card"><b>{title}</b>{_e(", ".join(ps)) if ps else "–"}</div>' if ps else ""
    units = "".join(unit(c, gname, t) for c, gname, t in (("pp", "pp1", "Power play, unit 1"), ("pp", "pp2", "Power play, unit 2"),
                                                       ("pk", "pk1", "Penalty kill, unit 1"), ("pk", "pk2", "Penalty kill, unit 2")))
    goalies_html = "".join(
        f'<li>{_e(r["player"])} <span class="sub">({"usual starter" if r["position"] == "g1" else "backup"}): '
        f'{_e(_goalie_record(conn, r["player"]))}</span></li>'
        for r in sorted([r for r in lineup if r["grp"] == "g"], key=lambda r: r["position"]))

    out_rows = []
    for r in [r for r in lineup if r["category"] == "oi"]:
        c = costs.pop(util.norm_name(r["player"] or ""), None)
        cost = f" · costs about {_pts(c['pts'])} tonight" if c and c["pts"] >= 0.005 else ""
        status = {"ir": "injured reserve", "dtd": "day-to-day", "out": "out", "ltir": "long-term injured reserve"}.get(
            (r["injury_status"] or "").lower(), r["injury_status"] or "out")
        news = f'<div class="note">{_e((r["news"] or "")[:220])}</div>' if r["news"] else ""
        out_rows.append(f"<li>{_e(r['player'])} <span class=\"sub\">({_e(status)}{cost})</span>{news}</li>")
    lu_now = inputs.get("lineups", {}).get(side, {}) if side else {}
    where = "last game's lineup" if lu_now.get("last_game") else "projected lineup"
    for c in costs.values():
        if c["pts"] >= 0.005:
            why = f"now with {_e(c['now_with'])}" if c.get("now_with") else f"usually plays, not in the {where}"
            out_rows.append(f"<li>{_e(c['name'])} <span class=\"sub\">({why} · "
                            f"costs about {_pts(c['pts'])} tonight)</span></li>")
    lu_side = inputs.get("lineups", {}).get(side, {}) if side else {}
    effect = ""
    if lu_side.get("projected"):
        pts = round(100 * lu_side.get("effect", 0.0))
        effect = (f"<p class=\"sub\">Tonight's projected lineup vs. {_e(team)}'s usual: "
                  f"{(('+' if pts > 0 else '−') + str(abs(pts)) + ' points of win chance') if pts else 'about the same'}.</p>")
    updated = f"Daily Faceoff, updated {_ago(snap['last_seen'], now)}" if snap else "Daily Faceoff"
    from .standingspage import ODDS_CSS, ODDS_JS, team_section
    season_html = team_section(conn, team, name)
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(name)} · NHL Forecaster</title><style>{CSS}{ODDS_CSS}</style></head>
<body><div class="app"><main>
<header><h1>{_e(name)}</h1><nav><a href="/">← Tonight</a><a href="/standings">Standings</a></nav></header>
<div class="sub">{standing}</div>
<h2>Next game</h2>
{game_html}
{season_html}
{opening_note(team)}
<h2>Out of the lineup</h2>
<div class="card">{effect}{"<ul class='plain'>" + "".join(out_rows) + "</ul>" if out_rows else "<span class='sub'>Nobody listed.</span>"}</div>
<h2>Projected lineup <span class="sub" style="text-transform:none;letter-spacing:0;font-weight:400">({updated})</span></h2>
{table}
<div class="note">From the last two seasons (MoneyPuck; last season counts double). Positive is better than
the rest of his team. <b>Attack</b> / <b>Defence</b>: expected goals for / against per 60 minutes at 5-on-5,
with him on the ice vs. on the bench. <b>PP</b> / <b>PK</b>: the same on the power play / penalty kill
(blank with under 20 minutes). <b>Finishing</b>: goals minus expected goals from his shots, per 82 games
(mostly luck). <b>Discipline</b>: penalties drawn minus taken, per 82 games. <b>Value</b>: what M2 counts
him as, in goals per 82 games vs. an average player at his position.</div>
<h2>Special teams</h2>
<div class="units">{units or '<div class="card sub">No units listed.</div>'}</div>
<h2>Goalies</h2>
<div class="card"><ul class="plain">{goalies_html or "<li class='sub'>None listed.</li>"}</ul></div>
<footer><p>Data: Daily Faceoff (lineups, injuries), MoneyPuck (player and goalie records), NHL. Personal, non-commercial use.</p></footer>
<script>{ODDS_JS}</script>
</main></div></body></html>"""


# ----- server -----

def allowed(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_private or ip.is_link_local


class Handler(BaseHTTPRequestHandler):
    server_version = "nhl-forecaster"

    def do_GET(self):
        if not allowed(self.client_address[0]):
            self.send_error(403, "Home network only")
            return
        url = urlparse(self.path)
        if url.path == "/health":
            return self._send(200, "ok", "text/plain")
        if url.path == "/team":
            t = (parse_qs(url.query).get("t") or [""])[0].upper()
            conn = connect_ro()
            try:
                body = team_page(conn, t) if t.isalpha() and len(t) <= 4 else None
            finally:
                conn.close()
            if body is None:
                return self.send_error(404, "No such team")
            return self._send(200, body, "text/html; charset=utf-8")
        if url.path == "/game":
            from . import gamepage
            q = (parse_qs(url.query).get("id") or [""])[0]
            conn = connect_ro()
            try:
                body = gamepage.game_page(conn, int(q)) if q.isdigit() else None
            finally:
                conn.close()
            if body is None:
                return self.send_error(404, "No such game")
            return self._send(200, body, "text/html; charset=utf-8")
        if url.path in ("/standings", "/report"):
            conn = connect_ro()
            try:
                if url.path == "/standings":
                    from .standingspage import standings_page
                    body = standings_page(conn)
                else:
                    from .reportpage import report_page
                    body = report_page(conn)
            finally:
                conn.close()
            return self._send(200, body, "text/html; charset=utf-8")
        if url.path != "/":
            return self.send_error(404)
        day = None
        q = parse_qs(url.query).get("date")
        if q:
            try:
                day = date.fromisoformat(q[0])
            except ValueError:
                return self.send_error(400, "date must look like 2026-12-14")
        conn = connect_ro()
        try:
            body = tonight_page(conn, day)
        finally:
            conn.close()
        self._send(200, body, "text/html; charset=utf-8")

    def _send(self, status: int, body: str, ctype: str) -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        log.debug("%s %s", self.client_address[0], fmt % args)


def lan_addresses() -> list[str]:
    out = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))  # no packet is sent; this just picks the LAN interface
        out.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    host = socket.gethostname()
    if host:
        out.append(host if host.endswith(".local") else f"{host}.local")
    return out


def serve(port: int = 8765, lan: bool = False) -> None:
    host = "0.0.0.0" if lan else "127.0.0.1"
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"NHL Forecaster: http://localhost:{port}", flush=True)
    if lan:
        for a in lan_addresses():
            print(f"  on your home Wi-Fi: http://{a}:{port}", flush=True)
    httpd.serve_forever()
