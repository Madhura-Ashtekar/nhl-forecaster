"""The Report card screen (scope section 4.5): the pick record by confidence and by
trust level, a calibration chart, the comparison with the bookmakers, and the biggest
upsets. Only predictions saved before puck drop count; this season's earlier games are
shown separately, replayed walk-forward, until enough saved games pile up."""
from datetime import datetime

from . import report, util
from .standingspage import _shell
from .web import _ago, _e

SWITCH_AT = 200   # saved games needed before the chart and bands use them instead of the replay
MIN_FOR_GAP = 30  # games a trust level needs before its calibration gap means anything

REPORT_CSS = """
.big { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; }
.big .card b.n { display: block; font-size: 24px; font-weight: 600; }
.cal { position: relative; }
.cal svg { display: block; width: 100%; max-width: 420px; height: auto; margin: 0 auto; overflow: visible; }
.cal circle.pt { cursor: default; }
"""

CAL_JS = r"""
(function () {
  document.querySelectorAll('.cal').forEach(wrap => {
    const tip = wrap.querySelector('.tip');
    wrap.querySelectorAll('[data-tip]').forEach(c => {
      const show = () => {
        tip.textContent = '';
        c.dataset.tip.split('|').forEach((line, i) => {
          const d = document.createElement('div'); d.textContent = line; if (i === 0) d.className = 'when'; tip.appendChild(d);
        });
        tip.style.display = 'block';
        const r = wrap.getBoundingClientRect(), b = c.getBoundingClientRect();
        tip.style.left = Math.min(Math.max(0, b.left - r.left + 14), wrap.clientWidth - tip.offsetWidth) + 'px';
        tip.style.top = Math.max(0, b.top - r.top - 40) + 'px';
      };
      c.addEventListener('pointerenter', show);
      c.addEventListener('focus', show);
      c.addEventListener('pointerleave', () => tip.style.display = 'none');
      c.addEventListener('blur', () => tip.style.display = 'none');
    });
  });
})();
"""


def _p(x) -> str:
    return "–" if x is None else f"{100 * x:.1f}%"


def _calibration_chart(cal: list[dict], label: str) -> str:
    """Said (x) vs. happened (y), one dot per bucket with its range from luck, and the
    diagonal where they'd be equal."""
    W, H, m = 360, 300, {"l": 40, "r": 12, "t": 12, "b": 36}
    pw, ph = W - m["l"] - m["r"], H - m["t"] - m["b"]
    X = lambda p: m["l"] + p * pw
    Y = lambda p: m["t"] + (1 - p) * ph
    s = [f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="{_e(label)}">']
    for p in (0, 0.25, 0.5, 0.75, 1):
        s.append(f'<line x1="{X(0)}" x2="{X(1)}" y1="{Y(p):.1f}" y2="{Y(p):.1f}" stroke="var(--hair)"/>')
        s.append(f'<text x="{X(0) - 6}" y="{Y(p) + 4:.1f}" text-anchor="end" font-size="11" fill="var(--ink-2)">{int(100 * p)}%</text>')
        s.append(f'<text x="{X(p):.1f}" y="{H - 18}" text-anchor="middle" font-size="11" fill="var(--ink-2)">{int(100 * p)}%</text>')
    s.append(f'<text x="{X(0.5):.1f}" y="{H - 2}" text-anchor="middle" font-size="11" fill="var(--ink-2)">Model said (home team wins)</text>')
    s.append(f'<line x1="{X(0)}" y1="{Y(0)}" x2="{X(1)}" y2="{Y(1)}" stroke="var(--ink-2)" stroke-width="1.5" stroke-dasharray="6 4"/>')
    for c in cal:
        x, y = X(c["said"]), Y(c["won"])
        y0, y1 = Y(min(1, c["said"] + c["luck"])), Y(max(0, c["said"] - c["luck"]))
        s.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{y0:.1f}" y2="{y1:.1f}" stroke="var(--muted)" stroke-width="6" stroke-linecap="round"/>')
        tip = (f"Home chance {int(100 * c['lo'])}–{int(100 * c['hi'])}%|{c['n']} games: said {_p(c['said'])}, "
               f"happened {_p(c['won'])}|luck alone: ±{100 * c['luck']:.1f} points")
        s.append(f'<circle class="pt" cx="{x:.1f}" cy="{y:.1f}" r="5" fill="var(--accent)" stroke="var(--surface)" '
                 f'stroke-width="2" tabindex="0" data-tip="{_e(tip)}"/>')
    s.append("</svg>")
    return "".join(s)


def report_page(conn, now: datetime | None = None) -> str:
    now = now or util.utcnow()
    sv = report.saved(conn)
    at, rp = report.replayed()
    ss, rs = report.summary(sv), report.summary(rp)
    use_saved = len(sv) >= SWITCH_AT
    main_rows, main_label = (sv, "saved before puck drop") if use_saved else (rp, "this season, replayed")

    def headline(title, s, note):
        if not s["n"]:
            return f'<div class="card"><div class="sub">{_e(title)}</div><b class="n">–</b><div class="note">{note}</div></div>'
        return (f'<div class="card"><div class="sub">{_e(title)}</div><b class="n">{s["won"]} of {s["n"]}</b>'
                f'<div class="note">picks won ({100 * s["acc"]:.1f}%) · log loss {s["ll"]:.4f}. {note}</div></div>')
    heads = (headline("Saved before puck drop", ss, "These count. Logging started 14 Dec 2026.")
             + headline("This season, replayed", rs, "Each game predicted from the games before it, by "
                        "today's model (it knew the actual starting goalies). For context only."))

    def band_rows(rows):
        return {b["band"]: b for b in report.bands(rows)}
    bs, br = band_rows(sv), band_rows(rp)
    band_html = "".join(
        f'<tr><td>{_e(name)} <span class="sub">({int(100 * lo)}–{min(int(100 * hi), 100)}%)</span></td>'
        f'<td>{bs[name]["n"]}</td><td>{_p(bs[name]["said"])}</td><td>{_p(bs[name]["won"])}</td>'
        f'<td>{br[name]["n"]}</td><td>{_p(br[name]["said"])}</td><td>{_p(br[name]["won"])}</td></tr>'
        for name, lo, hi in report.BANDS)

    tr = report.by_trust(sv)
    trust_html = "".join(
        f'<tr><td>{t["level"]}</td><td>{t["n"]}</td><td>{_p(t.get("acc"))}</td>'
        f'<td>{"–" if not t["n"] else format(t["ll"], ".4f")}</td>'
        f'<td>{"–" if t["cal_gap"] is None or t["n"] < MIN_FOR_GAP else format(100 * t["cal_gap"], ".1f") + " pts"}</td>'
        f'<td>{"–" if t["move"] is None else format(100 * t["move"], ".1f") + " pts"} '
        f'<span class="sub">({t["n_move"]})</span></td></tr>' for t in tr)
    enough = all(t["n"] >= report.MIN_PER_LEVEL for t in tr)
    if enough:
        hi, lo = tr[0], tr[2]
        ok_cal = hi["cal_gap"] is not None and lo["cal_gap"] is not None and hi["cal_gap"] < lo["cal_gap"]
        ok_move = hi["move"] is not None and lo["move"] is not None and lo["move"] > hi["move"]
        verdict = ("Both checks pass." if ok_cal and ok_move else "One check passes." if ok_cal or ok_move else
                   "Neither check passes: the trust score needs a redesign (scope 6).")
    else:
        verdict = (f"Too few games to judge yet: scope 6 asks for High-trust picks to be better calibrated "
                   f"than Low-trust ones, and Low-trust ones to move more between morning and puck drop. "
                   f"The verdict appears once each level has {report.MIN_PER_LEVEL} games.")

    vb = report.vs_books(sv)
    if vb["n"]:
        books_html = (f'<table class="odds"><tr><th>On {vb["n"]} games with prices</th><th>Picks won</th><th>Log loss</th></tr>'
                      f'<tr><td>Model</td><td>{vb["model"]["won"]}</td><td>{vb["model"]["ll"]:.4f}</td></tr>'
                      f'<tr><td>Bookmakers (margin removed)</td><td>{vb["books"]["won"]}</td><td>{vb["books"]["ll"]:.4f}</td></tr>'
                      f'</table><div class="note">Same pick in {100 * vb["agree"]:.0f}% of games; average gap '
                      f'{100 * vb["mean_gap"]:.1f} points. Where they differed by 8 points or more ({vb["gap_n"]} '
                      f'games), the model was closer {vb["gap_model_better"]} times.</div>')
    else:
        books_html = '<div class="sub">No finished games with both a saved prediction and a bookmakers\' price yet.</div>'

    def upset_rows(rows, tag):
        out = []
        for u in report.upsets([dict(r) for r in rows], 8):
            win, lose = (u["home"], u["away"]) if u["home_won"] else (u["away"], u["home"])
            ws, ls = (u["home_score"], u["away_score"]) if u["home_won"] else (u["away_score"], u["home_score"])
            how = "" if u["how"] in (None, "REG") else f" ({u['how']})"
            out.append(f'<tr><td>{_e(u["date"])}</td><td>{_e(win)} beat {_e(lose)} {ws}–{ls}{how}</td>'
                       f'<td>{_p(u["winner_p"])}</td><td class="sub">{tag}</td></tr>')
        return out
    ups = upset_rows(sv, "saved") + upset_rows(rp, "replayed")
    cal = report.calibration(main_rows)
    chart = _calibration_chart(cal, f"Calibration, {main_label}") if cal else ""
    cal_rows = "".join(f'<tr><td>{int(100 * c["lo"])}–{int(100 * c["hi"])}%</td><td>{c["n"]}</td><td>{_p(c["said"])}</td>'
                       f'<td>{_p(c["won"])}</td><td>±{100 * c["luck"]:.1f}</td></tr>' for c in cal)
    body = f"""<div class="sub">Judged by whether the percentages come true at the right rate, not by
how many winners it picks (hockey's ceiling is about 60%). Replay updated {_ago(at, now) if at else "never"}.</div>
<div class="big" style="margin-top:10px">{heads}</div>
<h2>By confidence</h2>
<div class="card tbl"><div class="scroll"><table class="odds">
<tr><th>Model's pick</th><th>Saved: games</th><th>Said</th><th>Won</th><th>Replayed: games</th><th>Said</th><th>Won</th></tr>
{band_html}</table></div></div>
<h2>Calibration: when it said X%, did it happen X% of the time?</h2>
<div class="card cal">{chart}<div class="tip"></div>
<div class="note">{_e(main_label.capitalize())}. Each dot is a bucket of games; the grey bar is how far luck
alone would usually move it. Dots near the dashed line are well calibrated.</div>
<details class="note"><summary>The chart as a table</summary><table class="odds">
<tr><th>Home chance</th><th>Games</th><th>Said</th><th>Happened</th><th>± luck</th></tr>{cal_rows}</table></details></div>
<h2>By trust level (saved games)</h2>
<div class="card tbl"><div class="scroll"><table class="odds">
<tr><th>Trust at puck drop</th><th>Games</th><th>Picks won</th><th>Log loss</th><th>Calibration gap</th><th>Moved morning → puck drop</th></tr>
{trust_html}</table></div><div class="note">{_e(verdict)} Calibration gap: average distance between said and
happened across buckets (shown from {MIN_FOR_GAP} games). Moved: average change in the win chance from the day's first prediction to the last
one before puck drop, grouped by the morning's trust level (games counted in brackets).</div></div>
<h2>Against the bookmakers (saved games)</h2>
<div class="card tbl">{books_html}</div>
<h2>Biggest upsets</h2>
<div class="card tbl"><div class="scroll"><table class="odds"><tr><th>Date</th><th>Game</th><th>Winner's chance</th><th></th></tr>
{"".join(ups) or '<tr><td colspan="4" class="sub">None yet.</td></tr>'}</table></div></div>"""
    footer = ("<p>Saved: the last M2 prediction saved before puck drop (M1's before 14 Dec). Replayed: "
              "walk-forward, the backtest's way (BACKTEST.md), recomputed each morning. Bookmakers: DraftKings' "
              "last pre-game moneyline via the NHL feed.</p><p>Data: NHL. Personal, non-commercial use.</p>")
    return _shell("Report card", body, f"<script>{CAL_JS}</script>", footer=footer).replace(
        "</style>", REPORT_CSS + "</style>", 1).replace('<a href="/report">Report card</a>', '<a href="/standings">Standings</a>')
