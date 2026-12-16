"""Season and playoff odds (scope 3e, milestone M4).

The rest of the season's real schedule is played out many times with the pre-game model
(M2, rated as of today), then the playoffs. Counting where each team ends up gives
projected points, the chance of making the playoffs, winning the division, reaching each
round and winning the Cup.

- Scoring: 2 points for a win, 1 for an overtime or shootout loss.
- Playoffs: the top 3 in each division plus 2 wild cards per conference. The division
  winner with more points plays the second wild card. Best of 7 (2-2-1-1-1), home ice to
  the team with the better record; playoff overtime is played to a goal (no shootout).
- Ties in the standings: points, then regulation wins, regulation plus overtime wins, then
  wins, as the NHL does. Head-to-head points and goal difference come next in the NHL's
  list; they are not simulated, so a coin decides instead (it rarely gets that far).
- Teams' true strengths are uncertain and drift: each simulated season shifts every team
  by a random amount now (sd `now_sd`) and lets it wander by the end of the season (sd
  `drift_sd`). Gaps between teams also shrink a little over the rest of the season
  (`shrink` by the last day): teams far from average tend to come back toward it. All
  three are tuned on past seasons (`backtest-season`). Without them the odds come out too
  confident (scope 3e).
- Injuries: each team's latest lineup (Daily Faceoff's projection, or else who dressed in
  its last game) counts for its next INJURY_GAMES games; after that, its usual lineup.
"""
import json
import math
import os
import random
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta

from . import backtest, config, model, util

SIMS = 10_000
STEP = 0.02          # width of one strength bucket (log ratio of the two scoring rates)
HALF = 40            # buckets each side of the game's own matchup: covers +-0.8
CHUNKS = 4           # the rest of the season is split in 4 for the drift
INJURY_GAMES = 10
FORMAT = (1, 1, 0, 0, 1, 0, 1)  # 2-2-1-1-1: 1 = the team with home ice is at home
PARAMS_PATH = config.DATA_DIR / "models" / "season_params.json"


@dataclass
class SeasonParams:
    now_sd: float = 0.08    # each team's true strength vs. its rating today (log rate ratio)
    drift_sd: float = 0.08  # how far a team's strength wanders by the end of the season
    shrink: float = 0.0     # share of the gap to an average team gone by the end of the season
    time_scaled: bool = False  # True: drift_sd is over a whole season, scaled by the share still to play


def load_params() -> SeasonParams:
    if PARAMS_PATH.exists():
        d = json.loads(PARAMS_PATH.read_text())
        return SeasonParams(**{k: v for k, v in d["params"].items() if k in SeasonParams.__dataclass_fields__})
    return SeasonParams()


def save_params(prm: SeasonParams, test: dict | None = None) -> None:
    util.write_atomic(PARAMS_PATH, json.dumps({"params": asdict(prm), "tuned_at": util.iso(util.utcnow()),
                                               "test": test}, indent=2).encode())


@dataclass
class Setup:
    """Everything one simulation needs: the table so far, the games left (each with its
    win chances for every strength bucket), and what a playoff game between any two teams
    looks like at the end of the season."""
    season: int
    as_of: str                       # ET date: games before it count as played
    teams: list[str]
    division: list[int]
    conference: list[int]
    divisions: list[str]
    conferences: list[str]
    gp: list[int]
    pts: list[int]
    rw: list[int]
    row: list[int]
    w: list[int]
    games: list[tuple] = field(default_factory=list)
    # each game: (home, away, chunk, how far into the rest of the season (0-1), matchup minus
    # home ice, home regulation win by bucket, home + away regulation win, home wins overtime)
    pair: dict = field(default_factory=dict)          # (i, j) -> (log mean rate, log ratio) with i at home
    tie_boost: float = 1.3
    home_edge: float = 0.0           # home ice on the log ratio of scoring rates
    so_share: float = 0.33           # share of overtimes that end in a shootout
    total_games: int = 82
    left: float = 1.0                # share of the regular season still to play (by days)
    # the playoffs so far (playoff mode): {i, j} -> (team with home ice, its wins, the other's wins),
    # and per conference its four first-round series in bracket order, once they're known
    series: dict = field(default_factory=dict)
    bracket: dict = field(default_factory=dict)


# ----- the table so far -----

def result_points(g: dict) -> tuple[str, str, str]:
    """(winner, loser, how): how is REG, OT or SO."""
    home_won = g["home_score"] > g["away_score"]
    win, lose = (g["home"], g["away"]) if home_won else (g["away"], g["home"])
    return win, lose, g["last_period_type"] or "REG"


def table(games: list[dict], teams: list[str]) -> dict[str, dict]:
    """Points, regulation wins, regulation + overtime wins and wins from finished games."""
    t = {x: {"gp": 0, "pts": 0, "rw": 0, "row": 0, "w": 0, "otl": 0} for x in teams}
    for g in games:
        if g["home_score"] is None or g["game_type"] != 2:
            continue
        win, lose, how = result_points(g)
        for x in (win, lose):
            t[x]["gp"] += 1
        t[win]["pts"] += 2
        t[win]["w"] += 1
        if how == "REG":
            t[win]["rw"] += 1
        if how in ("REG", "OT"):
            t[win]["row"] += 1
        if how in ("OT", "SO"):
            t[lose]["pts"] += 1
            t[lose]["otl"] += 1
    return t


def rank_key(pts, rw, row, w) -> float:
    return ((pts * 100 + rw) * 100 + row) * 100 + w


# ----- setup -----

def _blind(g: dict) -> dict:
    g = dict(g)
    for k in ("home_score", "away_score", "last_period_type", "home_xg", "away_xg", "home_g", "away_g"):
        g[k] = None
    g["goalies"] = g["lineups"] = None
    g["state"] = "FUT"
    return g


def _so_share(games: list[dict], season: int) -> float:
    ot = [g for g in games if g["game_type"] == 2 and g["home_score"] is not None
          and season - 30003 <= g["season"] < season and g["last_period_type"] in ("OT", "SO")]
    return sum(g["last_period_type"] == "SO" for g in ot) / len(ot) if len(ot) > 100 else 0.33



def injury_shift(m2: model.M2Model, team: str, skaters: list) -> float:
    """Change to the log ratio of scoring rates (home minus away) from the team's latest
    lineup, for its next few games. The predictions for future games already measure the
    team's recent regulars against its usual lineup (lineup_delta with no lineup), so only
    the latest lineup's difference from those recent regulars is added here."""
    return 2 * model.LINEUP_SCALE * (m2.lineup_delta(team, skaters) - m2.lineup_delta(team, None))

def build(all_games: list[dict], season: int, as_of: str, divisions: dict[str, tuple[str, str]],
          m2prm=None, records=None, latest_lineups: dict | None = None, replay: bool = True,
          usual_lineups: bool = False) -> Setup:
    """Set up a simulation of `season` from `as_of` (an ET date).

    replay=True (the backtest): games on or after as_of are hidden from the model even if
    they were played. replay=False (today): every finished game counts, the rest are
    simulated; as_of is just the label.

    divisions: team -> (division, conference).
    latest_lineups: team -> skater ids (or (id, name, position) triples) to use for its
    next INJURY_GAMES games; teams not listed use who dressed in their last game."""
    m2prm = m2prm or backtest.load_m2_params(with_pick=season == config.CURRENT_SEASON)
    games = []
    for g in all_games:
        if g["season"] > season:
            continue
        if g["season"] == season and g["game_type"] == 3:
            # playoff games so far teach the model; later ones are simulated
            if g["home_score"] is None or (replay and g["game_date"] >= as_of):
                continue
        elif replay and g["season"] == season and g["game_date"] >= as_of:
            g = _blind(g)
        games.append(g)
    if records is None:
        records = backtest.skater_records(games)
    teams = sorted(divisions)
    idx = {t: i for i, t in enumerate(teams)}
    divs = sorted({d for d, _ in divisions.values()})
    confs = sorted({c for _, c in divisions.values()})
    played = [g for g in games if g["season"] == season and g["home_score"] is not None]
    tab = table(played, teams)
    future = [g for g in games if g["season"] == season and g["game_type"] == 2 and g["home_score"] is None]
    future_ids = {g["game_id"] for g in future}
    last_lineup: dict[str, list] = {}

    m2 = model.M2Model(m2prm, records)
    m2.unknown_lineup_is_usual = usual_lineups  # every future game with each team's usual lineup
    preds = {}
    for g, pred in model.walk(games, [m2]):
        if g["game_id"] in future_ids:
            preds[g["game_id"]] = pred["m2"]
        elif g["season"] == season and g.get("lineups"):
            for side in ("home", "away"):
                last_lineup[g[side]] = [pid for pid, _, _ in g["lineups"][side]]

    # injuries: the latest lineup vs. the recent regulars, for each team's next few games
    inj = {}
    for t in teams:
        lu = (latest_lineups or {}).get(t) or last_lineup.get(t)
        if not lu:
            inj[t] = 0.0
            continue
        if isinstance(lu[0], tuple):
            fake = {"home": t, "lineups": {"home": lu}}
            lu = m2.tonight_skaters(fake, "home")
        inj[t] = injury_shift(m2, t, lu)

    if future:
        first, last = date.fromisoformat(min(g["game_date"] for g in future)), date.fromisoformat(
            max(g["game_date"] for g in future))
    span = max(1, (last - first).days + 1) if future else 1
    seen = Counter()
    rows = []
    for g in sorted(future, key=lambda g: (g["game_date"], g["game_id"])):
        p = preds[g["game_id"]]
        h, a = g["home"], g["away"]
        shift = (inj[h] if seen[h] < INJURY_GAMES else 0.0) - (inj[a] if seen[a] < INJURY_GAMES else 0.0)
        seen[h] += 1
        seen[a] += 1
        x0 = p["log_ratio"] + shift
        m = (math.log(p["lam_home"]) + math.log(p["lam_away"])) / 2
        c1, c2, ot = _game_table(m, x0, m2prm)
        days = (date.fromisoformat(g["game_date"]) - first).days
        chunk = min(CHUNKS - 1, days * CHUNKS // span)
        rows.append((idx[h], idx[a], chunk, days / span, x0 - m2prm.home, c1, c2, ot))

    pair = {}
    for i, ti in enumerate(teams):
        for j, tj in enumerate(teams):
            if i != j:
                fake = {"game_id": 0, "home": ti, "away": tj, "home_b2b": 0, "away_b2b": 0,
                        "game_type": 3, "goalies": None, "starters": None, "lineups": None}
                p = m2.predict(fake)
                pair[(i, j)] = ((math.log(p["lam_home"]) + math.log(p["lam_away"])) / 2, p["log_ratio"])

    days = sorted({g["game_date"] for g in all_games if g["season"] == season and g["game_type"] == 2})
    left = 1.0
    if days:
        d0, d1 = date.fromisoformat(days[0]), date.fromisoformat(days[-1])
        left = min(1.0, max(0.0, ((d1 - date.fromisoformat(as_of)).days + 1) / ((d1 - d0).days + 1)))
        if not future:
            left = 0.0
    from . import playoffs
    po = [g for g in all_games if g["season"] == season and g["game_type"] == 3
          and not (replay and g["game_date"] >= as_of)]
    sr = playoffs.series(po)
    real = {frozenset((idx[x["hi"]], idx[x["lo"]])): (idx[x["hi"]], x["wins_hi"], x["wins_lo"]) for x in sr}
    bracket = {confs.index(c): [(idx[h], idx[a]) for h, a in pairs]
               for c, pairs in playoffs.first_round(sr, divisions).items()}

    n_games = Counter()
    for g in all_games:
        if g["season"] == season and g["game_type"] == 2:
            n_games[g["home"]] += 1
            n_games[g["away"]] += 1
    return Setup(season=season, as_of=as_of, teams=teams,
                 division=[divs.index(divisions[t][0]) for t in teams],
                 conference=[confs.index(divisions[t][1]) for t in teams],
                 divisions=divs, conferences=confs,
                 gp=[tab[t]["gp"] for t in teams], pts=[tab[t]["pts"] for t in teams],
                 rw=[tab[t]["rw"] for t in teams], row=[tab[t]["row"] for t in teams],
                 w=[tab[t]["w"] for t in teams], games=rows, pair=pair,
                 tie_boost=m2prm.tie_boost, home_edge=m2prm.home, so_share=_so_share(all_games, season),
                 total_games=max(n_games.values()) if n_games else 82, left=left,
                 series=real, bracket=bracket)


def _game_table(m: float, x0: float, prm) -> tuple[list, list, list]:
    c1, c2, ot = [], [], []
    for k in range(-HALF, HALF + 1):
        x = x0 + k * STEP
        lh, la = math.exp(m + x / 2), math.exp(m - x / 2)
        o = model.outcome(lh, la, prm.tie_boost, prm.ot_skill, prm.ot_home)
        c1.append(o["home_reg"])
        c2.append(o["home_reg"] + o["away_reg"])
        ot.append(o["home_ot"])
    return c1, c2, ot


# ----- playoffs -----

def series_win(p_home: float, p_away: float, wins: int = 0, losses: int = 0) -> float:
    """Chance the team with home ice wins a best-of-7: p_home is its chance in a home game,
    p_away in an away game; wins and losses so far (its own)."""
    if wins >= 4 or losses >= 4:
        return 1.0 if wins >= 4 else 0.0
    states = {(wins, losses): 1.0}
    win = 0.0
    for at_home in FORMAT[wins + losses:]:
        p = p_home if at_home else p_away
        nxt: dict = {}
        for (a, b), q in states.items():
            if a + 1 == 4:
                win += q * p
            else:
                nxt[(a + 1, b)] = nxt.get((a + 1, b), 0.0) + q * p
            if b + 1 < 4:
                nxt[(a, b + 1)] = nxt.get((a, b + 1), 0.0) + q * (1 - p)
        states = nxt
    return win


def playoff_game(m: float, x: float, tie_boost: float) -> float:
    """Home team's chance in a playoff game: regulation as usual, then overtime to a goal,
    won by whoever scores first (rate lam_h vs. lam_a)."""
    lh, la = math.exp(m + x / 2), math.exp(m - x / 2)
    o = model.outcome(lh, la, tie_boost, 0.0, 0.0)
    return o["home_reg"] + o["ot"] * lh / (lh + la)


# ----- the simulation -----

def _empty_acc(n_teams: int) -> dict:
    z = lambda: [0] * n_teams
    return {"sims": 0, "pts_sum": [0.0] * n_teams, "hist": [Counter() for _ in range(n_teams)],
            "playoffs": z(), "division": z(), "round2": z(), "conf_final": z(), "final": z(), "cup": z()}


def simulate(st: Setup, prm: SeasonParams, n: int, seed: int) -> dict:
    """Play the rest of the season and the playoffs n times. Returns counts."""
    rnd = random.Random(seed)
    r, gauss = rnd.random, rnd.gauss
    T, C = len(st.teams), CHUNKS
    acc = _empty_acc(T)
    top, inv, mid = 2 * HALF, 1 / STEP, HALF + 0.5
    # shrinking gaps: a fixed shift per game, in buckets
    games = [(h * C + k, a * C + k, h, a, mid - prm.shrink * tau * dev * inv, c1, c2, ot)
             for h, a, k, tau, dev, c1, c2, ot in st.games]
    pair = {k: (m, x - prm.shrink * (x - st.home_edge)) for k, (m, x) in st.pair.items()}
    so = st.so_share
    step_sd = prm.drift_sd * (math.sqrt(st.left) if prm.time_scaled else 1.0) / math.sqrt(C)
    if not st.games:
        step_sd = 0.0   # the regular season is over: no more drift before the playoffs
    divs = [[t for t in range(T) if st.division[t] == d] for d in range(len(st.divisions))]
    confs = [[d for d in range(len(st.divisions)) if st.conference[divs[d][0]] == c]
             for c in range(len(st.conferences))]
    series_cache: dict = {}

    def series(i, j, key, end):
        real = st.series.get(frozenset((i, j)))
        if real:
            hi, wins, losses = real
            lo = j if hi == i else i
        else:
            hi, lo = (i, j) if key[i] > key[j] else (j, i)
            wins = losses = 0
        if wins >= 4 or losses >= 4:
            return hi if wins >= 4 else lo
        d = end[hi] - end[lo]
        b = int(d * inv + (0.5 if d >= 0 else -0.5))
        ck = (hi, lo, b, wins, losses)
        p = series_cache.get(ck)
        if p is None:
            m1, x1 = pair[(hi, lo)]
            m2_, x2 = pair[(lo, hi)]
            p = series_win(playoff_game(m1, x1 + b * STEP, st.tie_boost),
                           1 - playoff_game(m2_, x2 - b * STEP, st.tie_boost), wins, losses)
            series_cache[ck] = p
        return hi if r() < p else lo

    for _ in range(n):
        off = []
        for t in range(T):
            v = gauss(0.0, prm.now_sd) if prm.now_sd else 0.0
            for k in range(C):
                if step_sd:
                    v += gauss(0.0, step_sd)
                off.append(v)
        pts, rw, row, w = st.pts[:], st.rw[:], st.row[:], st.w[:]
        for hk, ak, h, a, base, c1, c2, ot in games:
            i = int((off[hk] - off[ak]) * inv + base)
            if i < 0:
                i = 0
            elif i > top:
                i = top
            x = r()
            if x < c1[i]:
                pts[h] += 2; w[h] += 1; rw[h] += 1; row[h] += 1
            elif x < c2[i]:
                pts[a] += 2; w[a] += 1; rw[a] += 1; row[a] += 1
            else:
                if r() < ot[i]:
                    win, lose = h, a
                else:
                    win, lose = a, h
                pts[win] += 2; w[win] += 1; pts[lose] += 1
                if r() >= so:
                    row[win] += 1
        key = [((pts[t] * 100 + rw[t]) * 100 + row[t]) * 100 + w[t] + r() for t in range(T)]
        end = [off[t * C + C - 1] for t in range(T)]
        for t in range(T):
            acc["pts_sum"][t] += pts[t]
            acc["hist"][t][pts[t]] += 1
        champs = []
        for ci, cdivs in enumerate(confs):
            tops = []
            for d in cdivs:
                order = sorted(divs[d], key=lambda t: -key[t])
                tops.append(order[:3])
                acc["division"][order[0]] += 1
            real = st.bracket.get(ci)
            if real:   # the playoffs have started: the real first round
                pairs = real
            else:
                taken = set(tops[0] + tops[1])
                rest = sorted((t for d in cdivs for t in divs[d] if t not in taken), key=lambda t: -key[t])
                wc1, wc2 = rest[0], rest[1]
                a, b = tops
                if key[a[0]] < key[b[0]]:
                    a, b = b, a
                pairs = [(a[0], wc2), (a[1], a[2]), (b[0], wc1), (b[1], b[2])]
            for pr in pairs:
                for t in pr:
                    acc["playoffs"][t] += 1
            r1 = [series(x, y, key, end) for x, y in pairs]
            for t in r1:
                acc["round2"][t] += 1
            r2 = [series(r1[0], r1[1], key, end), series(r1[2], r1[3], key, end)]
            for t in r2:
                acc["conf_final"][t] += 1
            champ = series(r2[0], r2[1], key, end)
            acc["final"][champ] += 1
            champs.append(champ)
        acc["cup"][series(champs[0], champs[1], key, end)] += 1
        acc["sims"] += 1
    return acc


def _merge(parts: list[dict]) -> dict:
    out = parts[0]
    for p in parts[1:]:
        out["sims"] += p["sims"]
        for k in ("pts_sum", "playoffs", "division", "round2", "conf_final", "final", "cup"):
            out[k] = [x + y for x, y in zip(out[k], p[k])]
        for h, ph in zip(out["hist"], p["hist"]):
            h.update(ph)
    return out


def run_sims(st: Setup, prm: SeasonParams, n: int = SIMS, seed: int = 1) -> dict:
    """Simulate n seasons (10,000 take a few seconds; no need to split them up)."""
    return simulate(st, prm, n, seed)


def _percentile(hist: Counter, q: float) -> int:
    total, cum = sum(hist.values()), 0
    for v in sorted(hist):
        cum += hist[v]
        if cum >= q * total:
            return v
    return max(hist)


def summarize(st: Setup, acc: dict) -> list[dict]:
    n = acc["sims"]
    out = []
    for i, t in enumerate(st.teams):
        out.append({
            "team": t, "division": st.divisions[st.division[i]], "conference": st.conferences[st.conference[i]],
            "gp": st.gp[i], "points": st.pts[i], "rw": st.rw[i], "row": st.row[i], "w": st.w[i],
            "proj_points": acc["pts_sum"][i] / n,
            "points_lo": _percentile(acc["hist"][i], 0.1), "points_hi": _percentile(acc["hist"][i], 0.9),
            "hist": acc["hist"][i],
            **{f"p_{k}": acc[k][i] / n for k in ("playoffs", "division", "round2", "conf_final", "final", "cup")},
        })
    return out


# ----- today's run -----

def divisions_now(conn) -> dict[str, tuple[str, str]]:
    return {r["abbrev"]: (r["division"], r["conference"]) for r in conn.execute(
        "SELECT abbrev, division, conference FROM teams WHERE division IS NOT NULL")}


def latest_lineups(conn, now) -> dict[str, list]:
    """Daily Faceoff's latest projected lineup for each team, as (None, name, position)."""
    from . import predict
    teams = [r[0] for r in conn.execute("SELECT abbrev FROM teams")]
    return {t: [(None, n, pos) for n, pos in lu["skaters"]]
            for t, lu in predict.projected_lineups(conn, teams, now).items()}


def run_today(conn, n: int = SIMS, now=None) -> str:
    """Simulate the rest of this season from today and save the odds (season_odds)."""
    now = now or util.utcnow()
    as_of = util.et_date(now).isoformat()
    games = model.load_games(conn)
    # labelled by the first day with games still to play
    left = [g["game_date"] for g in games if g["season"] == config.CURRENT_SEASON and g["game_type"] == 2
            and g["home_score"] is None]
    as_of = max(as_of, min(left)) if left else as_of
    st = build(games, config.CURRENT_SEASON, as_of, divisions_now(conn),
               latest_lineups=latest_lineups(conn, now), replay=False)
    if not any(g["season"] == config.CURRENT_SEASON and g["game_type"] == 2 for g in games):
        return "no schedule yet"
    if not st.games and cup_decided(st):
        return "the Cup has been won: nothing left to simulate"
    acc = run_sims(st, load_params(), n)
    rows = save(conn, st, acc)
    best = max(rows, key=lambda x: x["p_cup"])
    return f"{acc['sims']} seasons from {as_of}, {len(st.games)} games left; Cup favourite {best['team']} {100 * best['p_cup']:.0f}%"


def cup_decided(st: Setup) -> bool:
    """True once a team has won four rounds."""
    rounds = Counter()
    for key, (hi, w, l) in st.series.items():
        if w >= 4 or l >= 4:
            winner = hi if w >= 4 else next(t for t in key if t != hi)
            rounds[winner] += 1
    return any(n >= 4 for n in rounds.values())


def save(conn, st: Setup, acc: dict, computed_at: str | None = None) -> list[dict]:
    rows = summarize(st, acc)
    stamp = computed_at or util.iso(util.utcnow())
    conn.executemany(
        "INSERT OR REPLACE INTO season_odds (run_date, season, team, sims, gp, points, proj_points, "
        "points_lo, points_hi, p_playoffs, p_division, p_round2, p_conf_final, p_final, p_cup, computed_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(st.as_of, st.season, x["team"], acc["sims"], x["gp"], x["points"], round(x["proj_points"], 2),
          x["points_lo"], x["points_hi"], x["p_playoffs"], x["p_division"], x["p_round2"],
          x["p_conf_final"], x["p_final"], x["p_cup"], stamp) for x in rows])
    return rows


def _replay_one(day: str, n: int):
    from . import db
    conn = db.connect()
    try:
        games = model.load_games(conn)
        st = build(games, config.CURRENT_SEASON, day, divisions_now(conn))
        return st, simulate(st, load_params(), n, seed=int(day.replace("-", "")))
    finally:
        conn.close()


def replay_history(conn, first: str, last: str, n: int = 4000, workers: int | None = None) -> str:
    """This season's odds for past dates, replayed from what was known on each date (games
    before it; lineups from who dressed). Fills the odds-over-time charts. Rows saved this
    way have computed_at after their run_date."""
    days = []
    d = date.fromisoformat(first)
    while d.isoformat() <= last:
        days.append(d.isoformat())
        d += timedelta(days=1)
    workers = workers if workers is not None else min(8, os.cpu_count() or 1)
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for st, acc in ex.map(_replay_one, days, [n] * len(days)):
            save(conn, st, acc)
            conn.commit()
    return f"{len(days)} days replayed, {days[0]} to {days[-1]}"
