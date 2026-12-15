"""The Standings and odds screen (scope section 4.4), plus the season-odds pieces the
Tonight and Team screens show: playoff and Cup odds, and how they have moved.

The odds come from season.py (10,000 simulated seasons a day). Dates before the daily
runs started were replayed afterwards from what was known on each date (season-history).
"""
import json
from datetime import date, datetime, timedelta

from . import config, util
from .web import CSS, _ago, _e

ODDS_CSS = """
.app { --s1: #257de0; --s2: #f47230; }
@media (prefers-color-scheme: dark) { .app { --s1: #338ced; --s2: #e76624; } }
table.odds { border-collapse: collapse; width: 100%; font-size: 13px; font-variant-numeric: tabular-nums; }
table.odds th { text-align: right; font-weight: 500; color: var(--ink-2); font-size: 11px; text-transform: uppercase;
  letter-spacing: .04em; padding: 6px 6px; border-bottom: 1px solid var(--hair); white-space: nowrap; vertical-align: bottom; }
table.odds td { text-align: right; padding: 5px 6px; border-bottom: 1px solid var(--hair); white-space: nowrap; }
table.odds th:first-child, table.odds td:first-child { text-align: left; }
table.odds tr.mine td:first-child a { font-weight: 700; }
table.odds td.bar { width: 92px; }
.pbar { display: flex; align-items: center; justify-content: flex-end; gap: 6px; }
.pbar span.track { display: inline-block; width: 44px; height: 6px; border-radius: 3px; background: var(--hair); position: relative; }
.pbar span.fill { position: absolute; left: 0; top: 0; bottom: 0; border-radius: 3px; background: var(--accent); }
.chg { color: var(--ink-2); }
svg.spark { display: block; margin-left: auto; }
.card.tbl { padding: 4px 8px 6px; }
.card.tbl h3 { font-size: 14px; margin: 8px 0 2px 6px; }
.oddsline { font-size: 13px; margin-top: 4px; }
.odds-chart { position: relative; }
.odds-chart .plot { width: 100%; outline: none; }
.odds-chart .plot:focus-visible { box-shadow: 0 0 0 2px var(--accent); border-radius: 6px; }
.odds-chart svg { display: block; overflow: visible; }
.legend { display: flex; flex-wrap: wrap; gap: 4px 14px; font-size: 12px; color: var(--ink-2); margin: 2px 0 6px; }
.legend i { display: inline-block; width: 12px; height: 3px; border-radius: 2px; vertical-align: middle; margin-right: 5px; }
.tip { position: absolute; pointer-events: none; background: var(--surface); border: 1px solid var(--ring);
  border-radius: 8px; padding: 6px 9px; font-size: 12px; box-shadow: 0 2px 8px rgba(0,0,0,.12);
  white-space: nowrap; display: none; z-index: 2; }
.tip .row { display: flex; align-items: center; gap: 6px; }
.tip .key { width: 12px; height: 3px; border-radius: 2px; }
.tip b { font-size: 14px; }
.tip .when { color: var(--ink-2); }
.bracket { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; align-items: stretch; }
.bracket .col { display: flex; flex-direction: column; gap: 6px; }
.bracket .cards { display: flex; flex-direction: column; gap: 10px; justify-content: space-around; flex: 1; }
.bracket .col h3 { font-size: 11px; text-transform: uppercase; letter-spacing: .04em; color: var(--ink-2); font-weight: 500; margin: 0; }
.series { border: 1px solid var(--hair); border-radius: 10px; padding: 6px 8px; font-size: 13px; background: var(--surface); }
.series .row { display: flex; justify-content: space-between; gap: 8px; padding: 2px 0; font-variant-numeric: tabular-nums; }
.series .row.out { color: var(--ink-2); }
.series .row b { font-weight: 600; }
.series .row .w { min-width: 1.2em; text-align: right; font-weight: 600; }
.series .row .p { color: var(--ink-2); min-width: 3.2em; text-align: right; }
.series.tbd { color: var(--ink-2); font-size: 12px; border-style: dashed; }
.series .state { font-size: 11px; color: var(--ink-2); margin-top: 2px; }
@media (max-width: 700px) { .bracket { grid-template-columns: 1fr; } }
@media (max-width: 560px) { .wide { display: none; } .pbar span.track { display: none; }
  table.odds td, table.odds th { padding: 5px 4px; } .long { display: none; } }
@media (min-width: 561px) { .short { display: none; } }
"""

ODDS_JS = r"""
(function () {
  const NS = 'http://www.w3.org/2000/svg';
  function el(name, attrs, parent) {
    const e = document.createElementNS(NS, name);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }
  const MON = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
  const day = s => new Date(s + 'T12:00:00Z');
  const fmtDay = s => { const d = day(s); return d.getUTCDate() + ' ' + MON[d.getUTCMonth()]; };
  const pct = p => p >= 0.995 ? '>99%' : p < 0.005 ? (p > 0 ? '<1%' : '0%') : Math.round(100 * p) + '%';
  document.querySelectorAll('.odds-chart').forEach(wrap => {
    const d = JSON.parse(wrap.querySelector('script[type="application/json"]').textContent);
    const box = wrap.querySelector('.plot'), tip = wrap.querySelector('.tip');
    let idx = d.dates.length - 1, svg, X, Y, cross, dots = [];
    function draw() {
      box.textContent = '';
      const W = Math.max(280, box.clientWidth), H = 220;
      const m = { l: 34, r: 74, t: 10, b: 26 };
      const pw = W - m.l - m.r, ph = H - m.t - m.b;
      const t0 = day(d.dates[0]).getTime(), t1 = day(d.dates[d.dates.length - 1]).getTime();
      X = i => m.l + (t1 > t0 ? (day(d.dates[i]).getTime() - t0) / (t1 - t0) : 1) * pw;
      Y = p => m.t + (1 - p) * ph;
      svg = el('svg', { width: W, height: H, role: 'img', 'aria-label': d.label }, box);
      [0, 0.25, 0.5, 0.75, 1].forEach(p => {
        el('line', { x1: m.l, x2: m.l + pw, y1: Y(p), y2: Y(p), stroke: 'var(--hair)', 'stroke-width': 1 }, svg);
        if (p === 0 || p === 0.5 || p === 1) {
          const t = el('text', { x: m.l - 6, y: Y(p) + 4, 'text-anchor': 'end', 'font-size': 11, fill: 'var(--ink-2)' }, svg);
          t.textContent = Math.round(100 * p) + '%';
        }
      });
      // month ticks: the 1st of each month in range
      d.dates.forEach((s, i) => {
        if (s.endsWith('-01') || i === 0) {
          const t = el('text', { x: X(i), y: H - 8, 'text-anchor': i === 0 ? 'start' : 'middle', 'font-size': 11, fill: 'var(--ink-2)' }, svg);
          t.textContent = i === 0 && !s.endsWith('-01') ? fmtDay(s) : MON[day(s).getUTCMonth()];
        }
      });
      const ends = [];
      d.series.forEach(s => {
        const pts = s.values.map((v, i) => v === null ? null : [X(i), Y(v)]);
        let path = '', pen = false;
        pts.forEach(q => { if (!q) { pen = false; return; } path += (pen ? 'L' : 'M') + q[0].toFixed(1) + ',' + q[1].toFixed(1); pen = true; });
        el('path', { d: path, fill: 'none', stroke: s.color, 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }, svg);
        const li = s.values.length - 1;
        if (s.values[li] !== null) {
          el('circle', { cx: X(li), cy: Y(s.values[li]), r: 4, fill: s.color, stroke: 'var(--surface)', 'stroke-width': 2 }, svg);
          ends.push({ y: Y(s.values[li]), text: s.short + ' ' + pct(s.values[li]) });
        }
      });
      // direct labels at the line ends, nudged apart when close
      ends.sort((a, b) => a.y - b.y);
      for (let i = 1; i < ends.length; i++) if (ends[i].y - ends[i - 1].y < 14) ends[i].y = ends[i - 1].y + 14;
      ends.forEach(e => {
        const t = el('text', { x: m.l + pw + 8, y: e.y + 4, 'font-size': 12, 'font-weight': 600, fill: 'var(--ink)' }, svg);
        t.textContent = e.text;
      });
      cross = el('line', { y1: m.t, y2: m.t + ph, stroke: 'var(--ink-2)', 'stroke-width': 1, visibility: 'hidden' }, svg);
      dots = d.series.map(s => el('circle', { r: 4, fill: s.color, stroke: 'var(--surface)', 'stroke-width': 2, visibility: 'hidden' }, svg));
      const hit = el('rect', { x: m.l, y: 0, width: pw, height: H, fill: 'transparent' }, svg);
      hit.addEventListener('pointermove', ev => {
        const r = svg.getBoundingClientRect(), x = ev.clientX - r.left;
        let best = 0;
        d.dates.forEach((_, i) => { if (Math.abs(X(i) - x) < Math.abs(X(best) - x)) best = i; });
        show(best);
      });
      hit.addEventListener('pointerleave', hide);
    }
    function show(i) {
      idx = Math.max(0, Math.min(d.dates.length - 1, i));
      const x = X(idx);
      cross.setAttribute('x1', x); cross.setAttribute('x2', x); cross.setAttribute('visibility', 'visible');
      tip.textContent = '';
      const div = (cls, text) => { const e = document.createElement('div'); e.className = cls; if (text) e.textContent = text; tip.appendChild(e); return e; };
      div('when', fmtDay(d.dates[idx]) + (d.replayed && d.dates[idx] < d.replayed ? ' (replayed)' : ''));
      const rows = d.series.map((s, k) => [s, k, s.values[idx]]).filter(r => r[2] !== null).sort((a, b) => b[2] - a[2]);
      d.series.forEach((s, k) => dots[k].setAttribute('visibility', 'hidden'));
      let top = Infinity;
      rows.forEach(([s, k, v]) => {
        dots[k].setAttribute('cx', x); dots[k].setAttribute('cy', Y(v)); dots[k].setAttribute('visibility', 'visible');
        top = Math.min(top, Y(v));
        const row = div('row');
        const key = document.createElement('span'); key.className = 'key'; key.style.background = s.color; row.appendChild(key);
        const b = document.createElement('b'); b.textContent = pct(v); row.appendChild(b);
        const n = document.createElement('span'); n.textContent = s.name; row.appendChild(n);
      });
      tip.style.display = 'block';
      const bw = box.clientWidth, tw = tip.offsetWidth;
      tip.style.left = Math.min(Math.max(0, x + 12), bw - tw) + 'px';
      tip.style.top = (box.offsetTop + Math.max(0, (top === Infinity ? 40 : top) - 30)) + 'px';
    }
    function hide() {
      if (cross) cross.setAttribute('visibility', 'hidden');
      dots.forEach(c => c.setAttribute('visibility', 'hidden'));
      tip.style.display = 'none';
    }
    box.addEventListener('keydown', ev => {
      if (ev.key === 'ArrowLeft') { show(idx - 1); ev.preventDefault(); }
      else if (ev.key === 'ArrowRight') { show(idx + 1); ev.preventDefault(); }
      else if (ev.key === 'Home') { show(0); ev.preventDefault(); }
      else if (ev.key === 'End') { show(d.dates.length - 1); ev.preventDefault(); }
      else if (ev.key === 'Escape') hide();
    });
    box.addEventListener('focus', () => show(idx));
    box.addEventListener('blur', hide);
    draw();
    let w = box.clientWidth;
    window.addEventListener('resize', () => { if (box.isConnected && box.clientWidth !== w) { w = box.clientWidth; draw(); } });
  });
})();
"""

DIVISION_ORDER = ("Pacific", "Central", "Atlantic", "Metropolitan")  # scope 4.4: Pacific first
SERIES_COLORS = ("var(--s1)", "var(--s2)")


def fmt(p: float | None) -> str:
    """A chance as HTML text: whole percent, one decimal below 10%, never a bare 0 or 100."""
    if p is None:
        return "–"
    if p >= 0.995:
        return "&gt;99%" if p < 1 else "100%"
    if p >= 0.095:
        return f"{100 * p:.0f}%"
    if p >= 0.001:
        return f"{100 * p:.1f}%"
    return "&lt;0.1%"   # 0 of 10,000 simulated seasons is still not impossible


def short(name: str) -> str:
    """A team's nickname for narrow screens: 'Vegas Golden Knights' -> 'Golden Knights'."""
    two = ("Golden Knights", "Maple Leafs", "Blue Jackets", "Red Wings")
    for t in two:
        if name.endswith(t):
            return t
    return name.split()[-1]


def latest(conn, season: int | None = None) -> tuple[str | None, dict[str, dict]]:
    season = season or config.CURRENT_SEASON
    r = conn.execute("SELECT MAX(run_date) FROM season_odds WHERE season = ?", (season,)).fetchone()
    if not r or not r[0]:
        return None, {}
    rows = {x["team"]: dict(x) for x in conn.execute(
        "SELECT * FROM season_odds WHERE season = ? AND run_date = ?", (season, r[0]))}
    return r[0], rows


def history(conn, teams=None, season: int | None = None) -> dict[str, list[dict]]:
    season = season or config.CURRENT_SEASON
    out: dict[str, list[dict]] = {}
    for x in conn.execute("SELECT run_date, team, p_playoffs, p_cup, proj_points, computed_at FROM season_odds "
                          "WHERE season = ? ORDER BY run_date", (season,)):
        if teams is None or x["team"] in teams:
            out.setdefault(x["team"], []).append(dict(x))
    return out


def first_live_run(conn, season: int | None = None) -> str | None:
    """The first date whose odds were computed that day (earlier dates were replayed)."""
    season = season or config.CURRENT_SEASON
    r = conn.execute("SELECT MIN(run_date) FROM season_odds WHERE season = ? AND substr(computed_at, 1, 10) "
                     "<= run_date", (season,)).fetchone()
    return r[0] if r else None


def change(hist: list[dict], days: int = 7) -> float | None:
    """Change in the playoff chance over the last `days` days."""
    if len(hist) < 2:
        return None
    last = date.fromisoformat(hist[-1]["run_date"])
    old = [h for h in hist if date.fromisoformat(h["run_date"]) <= last - timedelta(days=days)]
    return hist[-1]["p_playoffs"] - old[-1]["p_playoffs"] if old else None


def _chg(c: float | None) -> str:
    if c is None:
        return ""
    pts = round(100 * c)
    if pts == 0:
        return '<span class="chg">no change</span>'
    return f'<span class="chg">{"▲" if pts > 0 else "▼"} {abs(pts)}</span>'


def sparkline(values: list[float], w: int = 84, h: int = 22) -> str:
    if len(values) < 2:
        return ""
    n = len(values)
    pts = [(1 + (w - 6) * i / (n - 1), 2 + (h - 4) * (1 - v)) for i, v in enumerate(values)]
    path = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    x, y = pts[-1]
    return (f'<svg class="spark" width="{w}" height="{h}" aria-hidden="true">'
            f'<line x1="1" x2="{w - 5}" y1="{h / 2:.1f}" y2="{h / 2:.1f}" stroke="var(--hair)" stroke-width="1"/>'
            f'<polyline points="{path}" fill="none" stroke="var(--ink-2)" stroke-width="1.5" stroke-linejoin="round"/>'
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2.5" fill="var(--ink)"/></svg>')


def odds_chart(conn, teams: list[str], names: dict[str, str], label: str) -> str:
    """A line chart of the playoff chance over the season, one line per team (at most two
    colours: the featured teams, or one team), with a table view."""
    hist = history(conn, set(teams))
    dates = sorted({h["run_date"] for t in teams for h in hist.get(t, [])})
    if len(dates) < 2:
        return ""
    series = []
    for k, t in enumerate(teams):
        by = {h["run_date"]: h["p_playoffs"] for h in hist.get(t, [])}
        series.append({"name": names.get(t, t), "short": t, "color": SERIES_COLORS[k % 2],
                       "values": [by.get(d) for d in dates]})
    data = {"dates": dates, "series": series, "label": label, "replayed": first_live_run(conn)}
    legend = "".join(f'<span><i style="background:{s["color"]}"></i>{_e(s["name"])}</span>' for s in series) \
        if len(series) > 1 else ""
    rows = []
    for i, d in enumerate(dates):
        if i % 7 and i != len(dates) - 1:
            continue
        cells = "".join(f'<td>{fmt(s["values"][i])}</td>' for s in series)
        rows.append(f'<tr><td>{_e(_day(d))}</td>{cells}</tr>')
    head = "".join(f"<th>{_e(s['short'])}</th>" for s in series)
    replayed = data["replayed"]
    note = (f" Before {_e(_day(replayed))} the odds were replayed afterwards from what was known on each date."
            if replayed and replayed > dates[0] else "")
    return f"""<div class="card odds-chart">
<div class="legend">{legend}</div>
<div class="plot" tabindex="0" aria-label="{_e(label)}"></div><div class="tip"></div>
<script type="application/json">{json.dumps(data)}</script>
<div class="note">Chance of making the playoffs, from each day's 10,000 simulated seasons. Point at the
chart, or use the arrow keys, to read any day.{note}</div>
<details class="note"><summary>The chart as a table (weekly)</summary>
<table class="odds"><tr><th>Date</th>{head}</tr>{"".join(rows)}</table></details>
</div>"""


def _day(d: str) -> str:
    x = date.fromisoformat(d)
    return x.strftime("%-d %b")


def featured_line(conn, team: str) -> str:
    """One line for the Tonight and Team screens: playoff and Cup odds and the week's move
    (in the playoffs: the current series and the chance of winning it)."""
    run, rows = latest(conn)
    x = rows.get(team)
    if not x:
        return ""
    from . import playoffs
    mine = [s for s in playoffs.from_db(conn, config.CURRENT_SEASON) if team in (s["hi"], s["lo"])]
    if mine:
        s = mine[-1]
        opp = s["lo"] if s["hi"] == team else s["hi"]
        w, l = (s["wins_hi"], s["wins_lo"]) if s["hi"] == team else (s["wins_lo"], s["wins_hi"])
        if s["winner"]:
            state = f"{'beat' if s['winner'] == team else 'lost to'} {_e(opp)} {max(w, l)}–{min(w, l)}"
        else:
            lead = "leads" if w > l else "trails" if w < l else "tied"
            state = f"{lead} {_e(opp)} {w}–{l}" if w != l else f"tied {w}–{l} with {_e(opp)}"
            state += f" · {fmt(x[playoffs.NEXT[s['round']]])} to win the series"
        return (f'<div class="oddsline">{_e(playoffs.ROUND_NAMES[s["round"]])}: {state} · Cup {fmt(x["p_cup"])} · '
                f'<a href="/standings">Bracket</a></div>')
    c = change(history(conn, {team}).get(team, []))
    move = ""
    if c is not None:
        pts = round(100 * c)
        move = " (no change this week)" if pts == 0 else f" ({'up' if pts > 0 else 'down'} {abs(pts)} this week)"
    return (f'<div class="oddsline">Playoffs <b>{fmt(x["p_playoffs"])}</b>{move} · Cup {fmt(x["p_cup"])} · '
            f'projected {x["proj_points"]:.0f} pts · <a href="/standings">Standings</a></div>')


def team_section(conn, team: str, name: str) -> str:
    """The Team screen's season odds: the chart and every round."""
    run, rows = latest(conn)
    x = rows.get(team)
    if not x:
        return ""
    chart = odds_chart(conn, [team], {team: name}, f"{name}: chance of making the playoffs through the season")
    cells = "".join(f"<td>{fmt(x[k])}</td>" for k in ("p_playoffs", "p_division", "p_round2", "p_conf_final",
                                                     "p_final", "p_cup"))
    return f"""<h2>Season odds</h2>
<div class="card tbl"><div class="scroll"><table class="odds">
<tr><th>Projected points</th><th>Playoffs</th><th>Win division</th><th>2nd round</th><th>Conf. final</th><th>Final</th><th>Cup</th></tr>
<tr><td>{x["proj_points"]:.0f} <span class="sub">({x["points_lo"]}–{x["points_hi"]})</span></td>{cells}</tr>
</table></div></div>
{chart}"""


def standings_page(conn, now: datetime | None = None) -> str:
    now = now or util.utcnow()
    run, rows = latest(conn)
    names = {r["abbrev"]: r["name"] for r in conn.execute("SELECT abbrev, name FROM teams")}
    if not rows:
        body = '<div class="card sub">No season simulation yet: it runs each morning (or `python3 -I run.py run season`).</div>'
        return _shell("Standings and odds", body, "")
    hist = history(conn)
    divs: dict[str, list[dict]] = {}
    confs: dict[str, list[dict]] = {}
    div_conf = {r["abbrev"]: (r["division"], r["conference"]) for r in conn.execute(
        "SELECT abbrev, division, conference FROM teams")}
    for t, x in rows.items():
        d, c = div_conf.get(t, ("?", "?"))
        divs.setdefault(d, []).append(x)
        confs.setdefault(c, []).append(x)
    order = [d for d in DIVISION_ORDER if d in divs] + sorted(d for d in divs if d not in DIVISION_ORDER)

    def table(d: str) -> str:
        out = []
        for x in sorted(divs[d], key=lambda x: -x["proj_points"]):
            t = x["team"]
            h = hist.get(t, [])
            mine = t in config.FEATURED_TEAMS
            bar = (f'<span class="pbar">{fmt(x["p_playoffs"])}<span class="track"><span class="fill" '
                   f'style="width:{100 * x["p_playoffs"]:.0f}%"></span></span></span>')
            out.append(
                f'<tr{" class=\"mine\"" if mine else ""}><td><a class="team" href="/team?t={_e(t)}">'
                f'<span class="long">{_e(names.get(t, t))}</span><span class="short">{_e(short(names.get(t, t)))}</span></a></td>'
                f'<td class="wide">{x["gp"]}</td><td>{x["points"]}</td>'
                f'<td>{x["proj_points"]:.0f} <span class="sub wide">({x["points_lo"]}–{x["points_hi"]})</span></td>'
                f'<td class="bar">{bar}</td><td class="wide">{_chg(change(h))}</td>'
                f'<td class="wide">{fmt(x["p_division"])}</td><td>{fmt(x["p_cup"])}</td>'
                f'<td class="wide">{sparkline([y["p_playoffs"] for y in h])}</td></tr>')
        head = ('<tr><th>Team</th><th class="wide">GP</th><th>Pts</th><th><span class="long">Projected</span>'
                '<span class="short">Proj.</span></th><th>Playoffs</th>'
                '<th class="wide">This week</th><th class="wide">Win div.</th><th>Cup</th>'
                '<th class="wide">Season</th></tr>')
        return (f'<div class="card tbl"><h3>{_e(d)} Division</h3><div class="scroll"><table class="odds">{head}'
                f'{"".join(out)}</table></div></div>')

    def rounds(c: str) -> str:
        out = []
        for x in sorted(confs[c], key=lambda x: (-x["p_cup"], -x["p_playoffs"])):
            t = x["team"]
            cells = "".join(f"<td>{fmt(x[k])}</td>" for k in ("p_playoffs", "p_round2", "p_conf_final", "p_final", "p_cup"))
            out.append(f'<tr{" class=\"mine\"" if t in config.FEATURED_TEAMS else ""}><td><a class="team" '
                       f'href="/team?t={_e(t)}">{_e(names.get(t, t))}</a></td>{cells}</tr>')
        return (f'<details class="card tbl"><summary class="sub" style="padding:6px">{_e(c)} Conference: every round</summary>'
                f'<div class="scroll"><table class="odds"><tr><th>Team</th><th>Playoffs</th><th>2nd round</th>'
                f'<th>Conf. final</th><th>Final</th><th>Cup</th></tr>{"".join(out)}</table></div></details>')

    feat = [t for t in config.FEATURED_TEAMS if t in rows]
    chart = odds_chart(conn, feat, names, "Your teams: chance of making the playoffs through the season") if feat else ""
    sims = next(iter(rows.values()))["sims"]
    computed = max(x["computed_at"] for x in rows.values())
    left = conn.execute("SELECT COUNT(*) FROM games WHERE season = ? AND game_type = 2 AND home_score IS NULL",
                        (config.CURRENT_SEASON,)).fetchone()[0]
    conf_order = []
    for d in order:
        c = div_conf.get(divs[d][0]["team"], ("", ""))[1]
        if c not in conf_order:
            conf_order.append(c)
    po = bracket_html(conn, rows, names, div_conf)
    what = (f"{sims:,} simulated seasons from {_e(_day(run))} · {left} regular-season games left" if left else
            f"{sims:,} simulated playoffs from {_e(_day(run))}")
    body = (f'<div class="sub">{what} · '
            f'updated {_ago(computed, now)}.' + (" Projected points: average, and the 10–90% range." if left else "")
            + '</div>'
            + po
            + (f"<h2>Your teams</h2>{chart}" if chart else "")
            + "".join(f'<h2>{_e(c)} Conference</h2><div class="cards">'
                      + "".join(table(d) for d in order if div_conf.get(divs[d][0]["team"], ("", ""))[1] == c)
                      + "</div>" for c in conf_order)
            + "<h2>Every round</h2>" + "".join(rounds(c) for c in conf_order))
    return _shell("Standings and odds", body, f"<script>{ODDS_JS}</script>", footer=_footer())


def bracket_html(conn, rows: dict[str, dict], names: dict[str, str], div_conf: dict, season: int | None = None) -> str:
    """The real playoff bracket with each team's chance of winning its series (from the
    latest simulation: the chance of reaching the next round). Empty before the playoffs."""
    from . import playoffs
    sr = playoffs.from_db(conn, season or config.CURRENT_SEASON)
    if not sr:
        return ""

    def card(s: dict | None, tbd: str = "") -> str:
        if s is None:
            return f'<div class="series tbd">{_e(tbd)}</div>'
        out = []
        for t, w in ((s["hi"], s["wins_hi"]), (s["lo"], s["wins_lo"])):
            x = rows.get(t, {})
            done = s["winner"] is not None
            p = "" if done else fmt(x.get(playoffs.NEXT[s["round"]]))
            cls = ' class="row out"' if done and s["winner"] != t else ' class="row"'
            name = f'<a class="team" href="/team?t={_e(t)}">{_e(short(names.get(t, t)))}</a>'
            out.append(f'<div{cls}><span>{"<b>" + name + "</b>" if t in config.FEATURED_TEAMS else name}</span>'
                       f'<span><span class="w">{w}</span> <span class="p">{p}</span></span></div>')
        hi, lo = s["wins_hi"], s["wins_lo"]
        if s["winner"]:
            state = f"{short(names.get(s['winner'], s['winner']))} won {max(hi, lo)}–{min(hi, lo)}"
        elif hi + lo == 0:
            state = f"Starts {_day(s['start'])} · home ice {s['hi']}"
        else:
            state = f"Game {hi + lo + 1} next · home ice {s['hi']}"
        return f'<div class="series">{"".join(out)}<div class="state">{_e(state)}</div></div>'

    by_round: dict[int, list] = {}
    for s in sr:
        by_round.setdefault(s["round"], []).append(s)
    confs = sorted({c for _, c in div_conf.values()}, key=lambda c: 0 if c == "Western" else 1)

    def conf_of(s):
        return div_conf.get(s["hi"], ("", ""))[1]
    divisions = {t: dc for t, dc in div_conf.items()}
    first = playoffs.first_round(sr, divisions)
    parts = []
    for c in confs:
        r1 = [s for s in by_round.get(1, []) if conf_of(s) == c]
        order = first.get(c)
        if order:
            r1 = [next(s for s in r1 if (s["hi"], s["lo"]) == pair) for pair in order]
        r2 = [s for s in by_round.get(2, []) if conf_of(s) == c]
        r3 = [s for s in by_round.get(3, []) if conf_of(s) == c]
        # each second-round slot is fed by two first-round series
        slots2 = []
        for k in range(2):
            feed = r1[2 * k:2 * k + 2]
            teams = {t for s in feed for t in (s["hi"], s["lo"])}
            hit = next((s for s in r2 if s["hi"] in teams), None)
            slots2.append(card(hit, "Winners of " + " and ".join(f"{s['hi']}–{s['lo']}" for s in feed)))
        cards1 = "".join(card(s) for s in r1)
        cards3 = card(r3[0] if r3 else None, "Conference final")
        parts.append(f'<h3 style="margin:10px 0 4px">{_e(c)} Conference</h3><div class="bracket">'
                     f'<div class="col"><h3>First round</h3><div class="cards">{cards1}</div></div>'
                     f'<div class="col"><h3>Second round</h3><div class="cards">{"".join(slots2)}</div></div>'
                     f'<div class="col"><h3>Conference final</h3><div class="cards">{cards3}</div></div></div>')
    final = by_round.get(4, [])
    parts.append(f'<h3 style="margin:14px 0 4px">Stanley Cup Final</h3><div style="max-width:320px">'
                 f'{card(final[0] if final else None, "Conference champions")}</div>')
    return (f'<h2>Playoffs</h2><div class="card">{"".join(parts)}<div class="note">Games won, then each team\'s '
            f'chance of winning the series from the latest simulation (best of 7, home ice in games 1, 2, 5 '
            f'and 7, overtime to a goal).</div></div>')


def _footer() -> str:
    from . import season
    p = season.PARAMS_PATH
    test = json.loads(p.read_text()).get("test") if p.exists() else None
    bt = ""
    if test:
        bt = (f" On past seasons (2021‑22 → 2025‑26, replayed from ten dates each) the actual points "
              f"fell inside the 10–90% range {100 * test['inside']:.0f}% of the time; details in SEASON_BACKTEST.md.")
    return (f"<p>How it works: every remaining game is played out 10,000 times with the pre-game model "
            f"(M2: team ratings, home ice, back-to-backs, each team's usual goalies, and its latest lineup for "
            f"the next 10 games), with each team's true strength allowed to drift. Then the playoffs: top 3 "
            f"per division plus 2 wild cards, best of 7, overtime to a goal. Standings ties go by regulation "
            f"wins, then regulation + overtime wins, then wins.{bt}</p>"
            f"<p>Data: NHL (schedule, results). Personal, non-commercial use.</p>")


def _shell(title: str, body: str, scripts: str, footer: str = "") -> str:
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="1800">
<title>{_e(title)} · NHL Forecaster</title><style>{CSS}{ODDS_CSS}</style></head>
<body><div class="app"><main>
<header><h1>{_e(title)}</h1><nav><a href="/">← Tonight</a><a href="/report">Report card</a></nav></header>
{body}
<footer>{footer}</footer>
{scripts}
</main></div></body></html>"""
