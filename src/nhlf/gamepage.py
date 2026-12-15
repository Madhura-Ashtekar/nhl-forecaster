"""The Game screen (scope section 4.2): the live win chance through a game, with goals,
power plays and pulled goalies marked, the current state, and the next-goal swing.

The curve is replayed from the latest copy of the game's play-by-play (the live poller's
copy while a game is on, the archive afterwards), with the same model the poller uses.
"""
import gzip
import json
from datetime import datetime, timedelta

from . import live, predict, util
from .sources import nhl
from .web import CSS, _ago, _e, _pct, _status, _team_names, american_to_prob, local_tz

_INPUTS: dict = {}
_FX: dict = {}


def factors() -> live.Factors:
    path = live.factors_path()
    key = path.stat().st_mtime if path.exists() else None
    if _FX.get("key") != key or "fx" not in _FX:
        _FX.update(key=key, fx=live.load_factors())
    return _FX["fx"]


def load_pbp(game: dict) -> tuple[dict | None, str | None, float | None]:
    """(play-by-play, where it came from, when it was saved) - the newest copy we have."""
    from .jobs import live_path
    best = None
    for path, source in ((live_path(game["game_id"]), "live"), (nhl.pbp_path(game["season"], game["game_id"]), "archive")):
        if path.exists():
            m = path.stat().st_mtime
            if best is None or m > best[2]:
                best = (path, source, m)
    if best is None:
        return None, None, None
    try:
        return json.loads(gzip.decompress(best[0].read_bytes())), best[1], best[2]
    except (OSError, ValueError):
        return None, None, None


def inputs(conn, pbp: dict, fx: live.Factors) -> dict | None:
    """The pre-game rates for the goalies in net: saved by the live poller, else worked out
    here (a couple of seconds, once per game and goalie pair; kept in memory)."""
    net = live.goalies_in_net(pbp)
    h, a = net["home"]["current"], net["away"]["current"]
    row = conn.execute("SELECT * FROM live_inputs WHERE game_id = ? AND home_goalie IS ? AND away_goalie IS ?",
                       (pbp["id"], h, a)).fetchone()
    if row:
        return dict(row)
    key = (pbp["id"], h, a)
    if key not in _INPUTS:
        if h is None or a is None:
            pre = conn.execute("SELECT * FROM predictions WHERE game_id = ? AND model = 'm2' ORDER BY id DESC LIMIT 1",
                               (pbp["id"],)).fetchone()
            if pre is None or not pre["lam_home"]:
                return None
            _INPUTS[key] = {"lam_home": pre["lam_home"], "lam_away": pre["lam_away"], "p_home_pre": pre["p_home"]}
        else:
            got = live.pregame_rates(conn, [{"game_id": pbp["id"], "home_goalie": h, "away_goalie": a,
                                             "skaters": live.dressed(pbp)}], fx)
            if key not in got:
                return None
            _INPUTS[key] = got[key]
    return _INPUTS[key]


def books_now(conn, game_id: int, now: datetime, fresh_minutes: int = 5) -> dict | None:
    """The bookmakers' current in-game moneyline, margin taken out: {p_home, partner, seen}.
    None unless a live price was read in the last few minutes."""
    rows = conn.execute(
        """SELECT side, value, partner, last_seen FROM odds WHERE id IN (
             SELECT MAX(id) FROM odds WHERE game_id = ? AND market = 'MONEY_LINE_2_WAY'
             AND game_state IN ('LIVE', 'CRIT') GROUP BY side)""", (game_id,)).fetchall()
    by = {r["side"]: r for r in rows if r["value"]}
    if set(by) != {"home", "away"}:
        return None
    seen = min(by["home"]["last_seen"], by["away"]["last_seen"])
    if (now - util.parse_iso(seen)).total_seconds() > 60 * fresh_minutes:
        return None
    ph, pa = american_to_prob(by["home"]["value"]), american_to_prob(by["away"]["value"])
    return {"p_home": ph / (ph + pa), "partner": by["home"]["partner"], "seen": seen}


def _period_name(per: int, playoffs: bool = False) -> str:
    if per <= 3:
        return {1: "1st", 2: "2nd", 3: "3rd"}[per]
    if playoffs:
        return f"OT{per - 3}" if per > 4 else "OT"
    return "OT" if per == 4 else "Shootout"


def _when(t: int, playoffs: bool = False) -> str:
    """Game seconds -> '2nd 16:40' (time into the period, as the NHL feed counts it)."""
    if t < 3600:
        per, inside = t // 1200 + 1, t % 1200
    else:
        length = 1200 if playoffs else 300
        per, inside = 4 + (t - 3600) // length, (t - 3600) % length
    return f"{_period_name(per, playoffs)} {inside // 60}:{inside % 60:02d}"


def _event_text(m: dict, names: dict, home: str, away: str) -> str:
    team = home if m["side"] == "home" else away
    if m["type"] == "goal":
        extra = []
        if m.get("empty_net"):
            extra.append("empty net")
        if m.get("strength") and m["strength"] not in ("5v5", "3v3"):
            a, b = (int(x) for x in m["strength"].split("v"))
            extra.append("power play" if a > b else "short-handed" if a < b else m["strength"].replace("v", "-on-"))
        return f"Goal {team}" + (f": {m['who']}" if m.get("who") else "") + (f" ({', '.join(extra)})" if extra else "")
    if m["type"] == "penalty":
        what = (m.get("desc") or "").replace("-", " ")
        return f"Penalty {team}" + (f": {m['who']}" if m.get("who") else "") + \
            f", {m.get('minutes', 2)} min" + (f" ({what})" if what else "")
    if m["type"] == "pull":
        return f"{team} pulls the goalie"
    return m["type"]


GAME_CSS = """
.now { display: grid; grid-template-columns: 1fr auto auto; gap: 4px 16px; align-items: baseline; margin-top: 6px; }
.now .score { font-size: 22px; font-weight: 600; text-align: right; min-width: 28px; }
.now .chance { font-size: 22px; font-weight: 600; text-align: right; min-width: 56px; }
.now .lead { font-weight: 700; }
.state { font-size: 14px; margin-top: 8px; }
.chart-card { position: relative; }
.legend { display: flex; flex-wrap: wrap; gap: 4px 14px; font-size: 12px; color: var(--ink-2); margin: 2px 0 6px; }
.legend i { display: inline-block; vertical-align: middle; margin-right: 5px; }
.legend .sw { width: 12px; height: 12px; border-radius: 3px; }
.legend .dot { width: 9px; height: 9px; border-radius: 50%; background: var(--ink-2); }
.legend .ring { width: 9px; height: 9px; border-radius: 50%; border: 2px solid var(--ink-2); box-sizing: border-box; }
.legend .bar { width: 14px; height: 6px; border-radius: 2px; background: var(--ink-2); }
#chart { width: 100%; outline: none; }
#chart:focus-visible { box-shadow: 0 0 0 2px var(--accent); border-radius: 6px; }
#chart svg { display: block; overflow: visible; }
.tip { position: absolute; pointer-events: none; background: var(--surface); border: 1px solid var(--ring);
  border-radius: 8px; padding: 6px 9px; font-size: 12px; box-shadow: 0 2px 8px rgba(0,0,0,.12);
  white-space: nowrap; display: none; z-index: 2; }
.tip .row { display: flex; align-items: center; gap: 6px; }
.tip .key { width: 12px; height: 2px; border-radius: 1px; }
.tip b { font-size: 14px; }
.tip .when, .tip .ev { color: var(--ink-2); }
table.events { border-collapse: collapse; width: 100%; font-size: 13px; }
table.events th { text-align: left; font-weight: 500; color: var(--ink-2); font-size: 11px; text-transform: uppercase;
  letter-spacing: .04em; padding: 6px 6px; border-bottom: 1px solid var(--hair); white-space: nowrap; }
table.events td { padding: 5px 6px; border-bottom: 1px solid var(--hair); vertical-align: top; }
table.events td.n { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
table.events th.n { text-align: right; }
table.events tr.goal td { font-weight: 600; }
.app { --home: #257de0; --away: #f47230; }
@media (prefers-color-scheme: dark) { .app { --home: #338ced; --away: #e76624; } }
"""

CHART_JS = r"""
(function () {
  const box = document.getElementById('chart');
  if (!box) return;
  const d = JSON.parse(document.getElementById('gdata').textContent);
  const tip = document.getElementById('tip');
  const NS = 'http://www.w3.org/2000/svg';
  let idx = d.points.length - 1, svg, X, Y, cross, focusDot;
  function el(name, attrs, parent) {
    const e = document.createElementNS(NS, name);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }
  function when(t) {
    let per, inside;
    if (t < 3600) { per = Math.floor(t / 1200) + 1; inside = t % 1200; }
    else { const L = d.playoffs ? 1200 : 300; per = 4 + Math.floor((t - 3600) / L); inside = (t - 3600) % L; }
    const name = per <= 3 ? ['1st', '2nd', '3rd'][per - 1] : (d.playoffs ? (per > 4 ? 'OT' + (per - 3) : 'OT') : 'OT');
    return name + ' ' + Math.floor(inside / 60) + ':' + String(inside % 60).padStart(2, '0');
  }
  function draw() {
    box.textContent = '';
    const W = Math.max(280, box.clientWidth), H = 268;
    const m = { l: 6, r: 70, t: 14, b: 50 };
    const pw = W - m.l - m.r, ph = H - m.t - m.b;
    const T = d.maxT;
    X = t => m.l + (t / T) * pw;
    Y = p => m.t + (1 - p) * ph;
    svg = el('svg', { width: W, height: H, role: 'img',
      'aria-label': 'Win chance through the game; the table below has the same information' }, box);
    const defs = el('defs', {}, svg);
    const top = el('clipPath', { id: 'ctop' }, defs); el('rect', { x: 0, y: 0, width: W, height: Y(0.5) }, top);
    const bot = el('clipPath', { id: 'cbot' }, defs); el('rect', { x: 0, y: Y(0.5), width: W, height: H }, bot);
    // gridlines: period boundaries and the top / bottom of the scale
    const periods = [];
    for (let s = 0; s < T; s += (s < 3600 ? 1200 : (d.playoffs ? 1200 : 300))) periods.push(s);
    periods.forEach((s, i) => {
      if (i > 0) el('line', { x1: X(s), x2: X(s), y1: m.t, y2: m.t + ph, stroke: 'var(--hair)', 'stroke-width': 1 }, svg);
      const e = i + 1 < periods.length ? periods[i + 1] : T;
      const lab = el('text', { x: (X(s) + X(e)) / 2, y: H - 6, 'text-anchor': 'middle', 'font-size': 11, fill: 'var(--ink-2)' }, svg);
      lab.textContent = when(s).split(' ')[0];
    });
    [0, 1].forEach(p => el('line', { x1: m.l, x2: m.l + pw, y1: Y(p), y2: Y(p), stroke: 'var(--hair)', 'stroke-width': 1 }, svg));
    // who's favoured: a wash between the line and 50%
    const pts = d.points.map(([t, p]) => [X(t), Y(p)]);
    const line = 'M' + pts.map(q => q[0].toFixed(1) + ',' + q[1].toFixed(1)).join('L');
    const area = line + 'L' + pts[pts.length - 1][0].toFixed(1) + ',' + Y(0.5) + 'L' + pts[0][0].toFixed(1) + ',' + Y(0.5) + 'Z';
    el('path', { d: area, fill: 'var(--home)', 'fill-opacity': 0.12, 'clip-path': 'url(#ctop)' }, svg);
    el('path', { d: area, fill: 'var(--away)', 'fill-opacity': 0.12, 'clip-path': 'url(#cbot)' }, svg);
    // 50% reference line
    el('line', { x1: m.l, x2: m.l + pw, y1: Y(0.5), y2: Y(0.5), stroke: 'var(--ink-2)', 'stroke-width': 1.5, 'stroke-dasharray': '6 4' }, svg);
    // the win chance
    el('path', { d: line, fill: 'none', stroke: 'var(--ink)', 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }, svg);
    // power plays: a lane under the plot, in the colour of the team with the extra skater
    const laneY = m.t + ph + 8;
    d.pp.forEach(([a, b, side, adv]) => {
      const h = adv > 1 ? 10 : 6;
      el('rect', { x: X(a), y: laneY + (10 - h) / 2, width: Math.max(2, X(b) - X(a)), height: h, rx: 2,
        fill: side === 'home' ? 'var(--home)' : 'var(--away)' }, svg);
    });
    const lt = el('text', { x: m.l + pw + 8, y: laneY + 9, 'font-size': 11, fill: 'var(--ink-2)' }, svg);
    lt.textContent = 'Power play';
    // goals (filled) and pulled goalies (ring), with a surface ring so they stay clear of the line
    d.marks.forEach(mk => {
      if (mk.type !== 'goal' && mk.type !== 'pull') return;
      const c = mk.side === 'home' ? 'var(--home)' : 'var(--away)';
      const x = X(mk.t), y = Y(mk.p);
      if (mk.type === 'goal') el('circle', { cx: x, cy: y, r: 5, fill: c, stroke: 'var(--surface)', 'stroke-width': 2 }, svg);
      else { el('circle', { cx: x, cy: y, r: 6, fill: 'var(--surface)' }, svg);
             el('circle', { cx: x, cy: y, r: 4.5, fill: 'var(--surface)', stroke: c, 'stroke-width': 2 }, svg); }
    });
    // right-hand labels: the scale's ends, 50%, and where the line ends now
    const last = d.points[d.points.length - 1];
    const endY = Y(last[1]);
    function rlabel(y, text, strong) {
      const t = el('text', { x: m.l + pw + 8, y: y + 4, 'font-size': strong ? 13 : 11,
        'font-weight': strong ? 600 : 400, fill: strong ? 'var(--ink)' : 'var(--ink-2)' }, svg);
      t.textContent = text;
    }
    const endText = d.final ? (last[1] > 0.5 ? d.home + ' won' : d.away + ' won')
                            : (last[1] >= 0.5 ? d.home + ' ' + Math.round(100 * last[1]) + '%' : d.away + ' ' + Math.round(100 * (1 - last[1])) + '%');
    if (Math.abs(endY - Y(1)) > 14) rlabel(Y(1), d.home + ' 100%');
    if (Math.abs(endY - Y(0)) > 14) rlabel(Y(0), d.away + ' 100%');
    if (Math.abs(endY - Y(0.5)) > 14) rlabel(Y(0.5), 'Even 50%');
    el('circle', { cx: X(last[0]), cy: endY, r: 4, fill: 'var(--ink)', stroke: 'var(--surface)', 'stroke-width': 2 }, svg);
    rlabel(endY, endText, true);
    // crosshair layer
    cross = el('line', { y1: m.t, y2: m.t + ph, stroke: 'var(--ink-2)', 'stroke-width': 1, visibility: 'hidden' }, svg);
    focusDot = el('circle', { r: 4, fill: 'var(--ink)', stroke: 'var(--surface)', 'stroke-width': 2, visibility: 'hidden' }, svg);
    const hit = el('rect', { x: m.l, y: 0, width: pw, height: H, fill: 'transparent' }, svg);
    hit.addEventListener('pointermove', ev => {
      const r = svg.getBoundingClientRect();
      const t = ((ev.clientX - r.left) - m.l) / pw * T;
      let best = 0;
      d.points.forEach(([pt], i) => { if (Math.abs(pt - t) < Math.abs(d.points[best][0] - t)) best = i; });
      show(best);
    });
    hit.addEventListener('pointerleave', hide);
  }
  function show(i) {
    idx = Math.max(0, Math.min(d.points.length - 1, i));
    const [t, p] = d.points[idx];
    const x = X(t), y = Y(p);
    cross.setAttribute('x1', x); cross.setAttribute('x2', x); cross.setAttribute('visibility', 'visible');
    focusDot.setAttribute('cx', x); focusDot.setAttribute('cy', y); focusDot.setAttribute('visibility', 'visible');
    tip.textContent = '';
    const div = (cls, text) => { const e = document.createElement('div'); e.className = cls; if (text) e.textContent = text; tip.appendChild(e); return e; };
    let score = [0, 0];
    d.marks.forEach(mk => { if (mk.type === 'goal' && mk.t <= t) score = [mk.away_score, mk.home_score]; });
    div('when', when(t) + ' · ' + d.away + ' ' + score[0] + '–' + score[1] + ' ' + d.home);
    [[d.home, p, 'var(--home)'], [d.away, 1 - p, 'var(--away)']].forEach(([name, v, c]) => {
      const row = div('row');
      const k = document.createElement('span'); k.className = 'key'; k.style.background = c; row.appendChild(k);
      const b = document.createElement('b'); b.textContent = Math.round(100 * v) + '%'; row.appendChild(b);
      const n = document.createElement('span'); n.textContent = name; row.appendChild(n);
    });
    d.marks.filter(mk => Math.abs(mk.t - t) <= 2).forEach(mk => div('ev', mk.text));
    tip.style.display = 'block';
    const bw = box.clientWidth, tw = tip.offsetWidth;
    tip.style.left = Math.min(Math.max(0, x + 12), bw - tw) + 'px';
    tip.style.top = (box.offsetTop + Math.max(0, y - 30)) + 'px';
  }
  function hide() {
    if (cross) { cross.setAttribute('visibility', 'hidden'); focusDot.setAttribute('visibility', 'hidden'); }
    tip.style.display = 'none';
  }
  box.addEventListener('keydown', ev => {
    if (ev.key === 'ArrowLeft') { show(idx - 1); ev.preventDefault(); }
    else if (ev.key === 'ArrowRight') { show(idx + 1); ev.preventDefault(); }
    else if (ev.key === 'Home') { show(0); ev.preventDefault(); }
    else if (ev.key === 'End') { show(d.points.length - 1); ev.preventDefault(); }
    else if (ev.key === 'Escape') hide();
  });
  box.addEventListener('focus', () => show(idx));
  box.addEventListener('blur', hide);
  draw();
  let w = box.clientWidth;
  window.addEventListener('resize', () => { if (box.isConnected && box.clientWidth !== w) { w = box.clientWidth; draw(); } });
})();
"""

REFRESH_JS = r"""
(function () {
  // while the game is on (or about to start): fetch the page again and swap in the new
  // content. The page says how often in <main data-refresh>; a finished game says nothing.
  function again() {
    const ms = +(document.querySelector('main').dataset.refresh || 0);
    if (!ms) return;
    setTimeout(async () => {
      try {
        const r = await fetch(location.href, { cache: 'no-store' });
        if (r.ok) {
          const doc = new DOMParser().parseFromString(await r.text(), 'text/html');
          const fresh = doc.querySelector('main');
          if (fresh) {
            document.querySelector('main').replaceWith(fresh);
            fresh.querySelectorAll('script').forEach(s => { const n = document.createElement('script'); n.text = s.text; if (s.type) n.type = s.type; if (s.id) n.id = s.id; s.replaceWith(n); });
          }
        }
      } catch (e) { /* keep showing what we have */ }
      again();
    }, ms);
  }
  again();
})();
"""


def game_page(conn, game_id: int, now: datetime | None = None) -> str | None:
    now = now or util.utcnow()
    g = conn.execute("SELECT * FROM games WHERE game_id = ?", (game_id,)).fetchone()
    if g is None:
        return None
    g = dict(g)
    names = _team_names(conn)
    home, away = g["home"], g["away"]
    hn, an = names.get(home, home), names.get(away, away)
    start = util.parse_iso(g["start_utc"]).astimezone(local_tz()) if g["start_utc"] else None
    g["start_local"] = start
    pre = predict.latest_main(conn, [game_id]).get(game_id)
    fx = factors()
    pbp, source, saved_at = load_pbp(g)
    playoffs = g["game_type"] == 3
    started = pbp is not None and pbp.get("gameState") not in ("FUT", "PRE") and pbp.get("plays")
    title = f"{away} @ {home}"
    when = start.strftime("%a %-d %b, %-I:%M %p").replace("AM", "am").replace("PM", "pm") if start else ""

    body, data_json, live_now = "", None, False
    if not started:
        p = pre["p_home"] if pre else None
        body = f"""<div class="card"><div class="sub">Starts {_e(when)}. The live chart appears here once the game is on.</div>
<div class="now"><span></span><span class="colhead">&nbsp;</span><span class="colhead" style="text-align:right">Before the game</span>
<span>{_e(an)}</span><span></span><span class="chance">{_pct(1 - p if p is not None else None)}</span>
<span>{_e(hn)} (home)</span><span></span><span class="chance">{_pct(p)}</span></div></div>"""
    else:
        inp = inputs(conn, pbp, fx)
        if inp is None:
            body = '<div class="card sub">No pre-game prediction for this game, so no live chance.</div>'
        else:
            cur = live.now_state(pbp, inp, fx)
            cv = live.curve(pbp, inp, fx)
            live_now = not cur["final"]
            if live_now and cur["t"] > cv["points"][-1][0]:
                cv["points"].append((cur["t"], cur["p_home"]))   # up to the clock, not just the last event
            p = cur["p_home"]
            lead_home = p >= 0.5
            hs, as_ = cur["home_score"], cur["away_score"]
            # state line
            bits = []
            if cur["final"]:
                lpt = g.get("last_period_type")
                bits.append("Final" + (f" ({lpt})" if lpt in ("OT", "SO") else ""))
            else:
                per = _period_name(cur["period"], playoffs)
                if cur["in_intermission"]:
                    bits.append(f"Intermission after the {per}")
                else:
                    bits.append(f"{per}, {cur['clock']} left" if cur.get("clock") else per)
                if cur["pp_side"]:
                    team = hn if cur["pp_side"] == "home" else an
                    sk = sorted((cur["home_skaters"], cur["away_skaters"]), reverse=True)
                    left = cur["pp_left"]
                    bits.append(f"{_e(team)} power play ({sk[0]}-on-{sk[1]})"
                                + (f", {left // 60}:{left % 60:02d} left" if left else ""))
                for side, nm in (("home", hn), ("away", an)):
                    if not cur[f"{side}_goalie_in"] and cur["t"] >= live.PULL_FROM:
                        bits.append(f"{_e(nm)} has pulled the goalie")
            swing = ""
            if not cur["final"]:
                swing = (f'<div class="state">Next goal: if {_e(home)} scores, {_e(home)} {_pct(cur["p_home_if_home_next"])} · '
                         f'if {_e(away)} scores, {_e(home)} {_pct(cur["p_home_if_away_next"])}</div>')
            p_pre = pre["p_home"] if pre else inp.get("p_home_pre")
            pre_line = (f"Before the game: {_e(home)} {_pct(p_pre)}"
                        + (" (saved before puck drop)" if pre else " (worked out afterwards; none was saved before the game)"))
            bk = None if cur["final"] else books_now(conn, game_id, now)
            if bk:
                fav, fp = (home, bk["p_home"]) if bk["p_home"] >= 0.5 else (away, 1 - bk["p_home"])
                pre_line += (f'<br>Bookmakers now: {_e(fav)} {_pct(fp)} ({_e(bk["partner"] or "NHL feed")}, '
                             f'their margin taken out; read {_e(_ago(bk["seen"], now))})')
            if cur["final"]:
                upd = "Replayed from the NHL play-by-play."
            else:
                ts = util.iso(datetime.fromtimestamp(saved_at, tz=util.utcnow().tzinfo)) if saved_at else None
                upd = f"Updated {_ago(ts, now)} from the NHL feed; this page checks every 10 seconds."
            chance_head = "" if cur["final"] else "Win chance"
            rows = []
            for side, nm, sc, pv in (("away", an, as_, 1 - p), ("home", hn, hs, p)):
                lead = (side == "home") == lead_home
                chance = ("Won" if lead else "") if cur["final"] else _pct(pv)
                rows.append(f'<span class="{"lead" if lead else ""}"><a class="team" href="/team?t={_e(g[side])}">{_e(nm)}</a>'
                            f'{" (home)" if side == "home" else ""}</span>'
                            f'<span class="score">{_e(sc)}</span>'
                            f'<span class="chance{" lead" if lead else ""}">{chance}</span>')
            marks = [{**m, "text": _event_text(m, {}, home, away), "t": m["t"], "p": m["p_home"]} for m in cv["marks"]]
            max_t = max(3600, cv["points"][-1][0])
            if not cur["final"] and cur["t"] < 3600:
                max_t = 3600
            data = {"points": [[t, round(v, 4)] for t, v in cv["points"]], "marks": marks,
                    "pp": [list(x) for x in cv["power_plays"]], "home": home, "away": away,
                    "maxT": max_t, "final": cur["final"], "playoffs": playoffs}
            data_json = json.dumps(data).replace("</", "<\\/")
            ev_rows = []
            for m in marks:
                ev_rows.append(f'<tr class="{m["type"]}"><td>{_e(_when(m["t"], playoffs))}</td><td>{_e(m["text"])}</td>'
                               f'<td class="n">{m["away_score"]}–{m["home_score"]}</td><td class="n">{_pct(m["p"])}</td></tr>')
            minute_rows = []
            for t, v in cv["points"]:
                if t % 300 == 0:
                    minute_rows.append(f'<tr><td>{_e(_when(t, playoffs))}</td><td class="n">{_pct(v)}</td>'
                                       f'<td class="n">{_pct(1 - v)}</td></tr>')
            body = f"""<div class="card">
<div class="sub">{" · ".join(bits)}</div>
<div class="now"><span></span><span class="colhead" style="text-align:right">Goals</span><span class="colhead" style="text-align:right">{chance_head}</span>
{"".join(rows)}</div>
{swing}
<div class="state sub">{pre_line}</div>
<div class="note">{_e(upd)}</div>
</div>
<h2>Win chance through the game</h2>
<div class="card chart-card">
<div class="legend"><span><i class="sw" style="background:var(--home)"></i>{_e(home)}</span>
<span><i class="sw" style="background:var(--away)"></i>{_e(away)}</span>
<span><i class="dot"></i>Goal</span><span><i class="ring"></i>Goalie pulled</span>
<span><i class="bar"></i>Power play (taller: 5-on-3)</span></div>
<div id="chart" tabindex="0" aria-describedby="chart-help"></div>
<div id="tip" class="tip"></div>
<div class="note" id="chart-help">The line is {_e(home)}'s chance of winning (overtime and shootouts included);
the shading shows who is favoured. Point at the chart, or use the arrow keys, to read any moment.</div>
<noscript><div class="note">The chart needs JavaScript; the tables below have the same numbers.</div></noscript>
</div>
<h2>Goals, penalties and pulled goalies</h2>
<div class="scroll"><table class="events"><tr><th>When</th><th>What happened</th><th class="n">{_e(away)}–{_e(home)}</th>
<th class="n">{_e(home)} after</th></tr>{"".join(ev_rows) or '<tr><td colspan="4" class="sub">Nothing yet.</td></tr>'}</table></div>
<details class="note"><summary>Every five minutes (the chart as a table)</summary>
<table class="events"><tr><th>When</th><th class="n">{_e(home)}</th><th class="n">{_e(away)}</th></tr>{"".join(minute_rows)}</table>
</details>"""
    scripts = ""
    if data_json:
        scripts = f'<script type="application/json" id="gdata">{data_json}</script><script>{CHART_JS}</script>'
    soon = not started and start is not None and start - now.astimezone(start.tzinfo) <= timedelta(hours=3)
    every = 10000 if live_now else 60000 if soon else 0   # the page takes ~20 ms to build
    refresh = f"<script>{REFRESH_JS}</script>" if every else ""
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(title)} · NHL Forecaster</title><style>{CSS}{GAME_CSS}</style></head>
<body><div class="app"><main{f' data-refresh="{every}"' if every else ""}>
<header><h1>{_e(an)} @ {_e(hn)}</h1><nav><a href="/">← Tonight</a><a href="/standings">Standings</a></nav></header>
<div class="sub">{_e(when)}</div>
{body}
<footer><p>How the live chance works: each team's pre-game scoring rate (M2, with the players who dressed
and the goalies in net), played out from the current score, time and strength using how goals have come
in ~15,000 past games: score and time effects, power plays, 5-on-3s, pulled goalies. A tie after regulation
goes to overtime and a shootout. Details in LIVE_BACKTEST.md.</p>
<p>Data: NHL play-by-play. Personal, non-commercial use.</p></footer>
{scripts}
</main></div>{refresh}</body></html>"""
