"""Live win probability (scope section 3d): the chance each team wins from any moment.

How it works:
- Each team scores at its own rate. The rates start from the pre-game model (M2's
  expected regulation goals for each side, with the players actually dressed and the
  goalies actually in net).
- How goals come in-game is learned from past seasons (ingame.py): by time of game and
  score (trailing teams push, leading teams sit back, and late on a trailing team pulls
  its goalie, which brings both more goals and empty-net goals), and by strength
  (power plays, 5-on-3s, 4-on-4, a pulled goalie).
- The rest of regulation is played out exactly (a step every 5 seconds), from the current
  score, time and strength; penalties being served switch to the power-play rates until
  they end. A tie after regulation goes to overtime and a shootout (M2's overtime split);
  in the playoffs, 20-minute periods until someone scores.
- The pre-game rates are estimates, so the play-out is averaged over three versions of
  the matchup: as predicted, and each team about `sigma` stronger (Gauss-Hermite
  weights). Without this the live chance is a little too sure of itself.
- Tested and left out: in-game shots nudging each team's rate (trailing teams shoot
  more, so it made things worse), and re-weighting the three versions by the goals so
  far (no better than the plain average).

Nothing here reads the network; live polling is in jobs.py.
"""
import math
from dataclasses import asdict, dataclass

from . import ingame
from .model import fit_overtime  # noqa: F401  (also used as live.fit_overtime)

STEP = 5                       # seconds per step of the play-out
STEPS = ingame.REG_SECONDS // STEP
MAX_DIFF = 7                   # score differences beyond this are treated as this
BUCKET = 10                    # seconds per bucket of the learned time-and-score table
CAP = 3                        # score states learned: -3..3 (bigger leads behave like 3)
LATE = 3300                    # last 5 minutes: finer smoothing (goalie pulls)
PULL_FROM = 3240               # a goalie out before the last 6 minutes is a delayed penalty, not a pull


@dataclass
class LiveParams:
    smooth: float = 150.0      # seconds: smoothing of the time-and-score table before LATE
    smooth_late: float = 30.0  # ...and in the last five minutes
    shots_prior: float = 0.0   # in-game shots nudge: the pre-game rate counts as this many minutes
                               # of shots (0 = off; smaller = shots matter more)


@dataclass
class Factors:
    """Learned from past games: goal rates relative to the league's average (all
    situations, empty-net goals left out, so that 1.0 = the pre-game model's rate)."""
    by_time: dict          # own score diff (-CAP..CAP) -> list of factors per BUCKET of game time
    strength: dict         # "own skaters,opp skaters,own goalie in,opp goalie in" -> factor
    ot_home: float         # share of regular-season overtimes/shootouts won by the home team
    playoff_ot: float      # 5-on-5 factor for playoff overtime
    games: int
    seasons: list
    # who wins a regular-season overtime/shootout: logistic in log(home rate / away rate),
    # fitted on past overtimes (M2's own split turned out too confident for this)
    ot_a: float = 0.0
    ot_b: float = 0.0
    sigma: float = 0.15    # uncertainty in the matchup (log scale), chosen on the tuning seasons

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict) -> "Factors":
        d = dict(d)
        d["by_time"] = {int(k): v for k, v in d["by_time"].items()}
        return cls(**d)


def estimate(games: list[dict], params: LiveParams | None = None,
             rates: dict[int, tuple[float, float]] | None = None) -> Factors:
    """Learn the factors from ingame.extract() results (regular season and playoffs).
    rates: pre-game scoring rates by game id, for the overtime split."""
    p = params or LiveParams()
    n = ingame.REG_SECONDS // BUCKET
    expo = {d: [0.0] * n for d in range(-CAP, CAP + 1)}
    goals = {d: [0.0] * n for d in range(-CAP, CAP + 1)}
    st_expo, st_goals = {}, {}
    total_t = total_g = 0.0
    ot_games = ot_home = 0
    for g in games:
        for t0, t1, d, hs, as_, hg, ag in g["segments"]:
            for side, dd in ((1, d), (0, -d)):
                dd = max(-CAP, min(CAP, dd))
                t = t0
                while t < t1:
                    e = min(t1, (t // BUCKET + 1) * BUCKET)
                    expo[dd][t // BUCKET] += e - t
                    t = e
                own, opp = ((hs, hg), (as_, ag)) if side else ((as_, ag), (hs, hg))
                k = f"{own[0]},{opp[0]},{own[1]},{opp[1]}"
                st_expo[k] = st_expo.get(k, 0.0) + (t1 - t0)
            if hg and ag:
                total_t += 2 * (t1 - t0)
        for t, side, d, hs, as_, hg, ag in g["goals"]:
            dd = max(-CAP, min(CAP, d if side else -d))
            goals[dd][min(t, ingame.REG_SECONDS - 1) // BUCKET] += 1
            own, opp = ((hs, hg), (as_, ag)) if side else ((as_, ag), (hs, hg))
            k = f"{own[0]},{opp[0]},{own[1]},{opp[1]}"
            st_goals[k] = st_goals.get(k, 0.0) + 1
            if hg and ag:
                total_g += 1
        if g["game_type"] == 2 and g["reg_diff"] == 0:
            ot_games += 1
            ot_home += g["home_won"]
    avg = total_g / total_t  # goals per second per team, both goalies in

    by_time = {}
    for d in range(-CAP, CAP + 1):
        f = []
        for i in range(n):
            t = i * BUCKET
            w = p.smooth_late if t >= LATE else p.smooth
            lo, hi = max(0, i - int(w // BUCKET)), min(n, i + int(w // BUCKET) + 1)
            if t < LATE:
                hi = min(hi, LATE // BUCKET)  # don't smooth late-game pulls into earlier minutes
            if t >= LATE:
                lo = max(lo, LATE // BUCKET)
            ex = sum(expo[d][lo:hi])
            gl = sum(goals[d][lo:hi])
            # shrink thin cells toward the tied rate at the same time
            prior_ex = 1800.0
            tied = sum(goals[0][lo:hi]) / max(1.0, sum(expo[0][lo:hi]))
            f.append(((gl + prior_ex * tied) / (ex + prior_ex)) / avg)
        by_time[d] = f
    strength = {k: st_goals.get(k, 0.0) / v / avg for k, v in st_expo.items() if v >= 3600 * 2}
    ot_rows = [(math.log(rates[g["game_id"]][0] / rates[g["game_id"]][1]), g["home_won"])
               for g in games if rates and g["game_id"] in rates and g["game_type"] == 2 and g["reg_diff"] == 0]
    ot_a, ot_b = fit_overtime(ot_rows) if len(ot_rows) > 200 else (0.0, 0.0)
    return Factors(by_time=by_time, strength=strength,
                   ot_home=ot_home / ot_games if ot_games else 0.5,
                   playoff_ot=strength.get("5,5,1,1", 0.9),
                   games=len(games), seasons=sorted({g["season"] for g in games}), ot_a=ot_a, ot_b=ot_b)


def _factor(fx: Factors, t: int, own_diff: int) -> float:
    d = max(-CAP, min(CAP, own_diff))
    return fx.by_time[d][min(t, ingame.REG_SECONDS - 1) // BUCKET]


def _strength(fx: Factors, own_sk: int, opp_sk: int, own_g: bool, opp_g: bool) -> float:
    k = f"{own_sk},{opp_sk},{int(own_g)},{int(opp_g)}"
    if k in fx.strength:
        return fx.strength[k]
    # rare combinations: build from the parts
    base = fx.strength.get(f"{own_sk},{opp_sk},1,1") or fx.strength.get("5,5,1,1", 0.9)
    ev = fx.strength.get("5,5,1,1", 0.9)
    if not own_g:
        base *= fx.strength.get("5,5,0,1", 2.5) / ev
    if not opp_g:
        base *= fx.strength.get("5,5,1,0", 6.0) / ev
    return base


def ot_chance(fx: "Factors", lam_h: float, lam_a: float, playoffs: bool = False) -> float:
    """Home team's chance of winning once regulation ends tied: overtime and a shootout in
    the regular season; in the playoffs, 5-on-5 until someone scores."""
    if playoffs:
        return lam_h / (lam_h + lam_a)
    return 1 / (1 + math.exp(-(fx.ot_a + fx.ot_b * math.log(lam_h / lam_a))))


class Game:
    """One game's play-out table: for every 5-second step of regulation and every score
    difference, the home team's chance of winning (assuming normal strength from then on).
    Built once per set of scoring rates; any moment of the game is then cheap."""

    def __init__(self, fx: Factors, lam_h: float, lam_a: float, p_ot_home: float):
        self.fx, self.lam_h, self.lam_a, self.p_ot = fx, lam_h, lam_a, p_ot_home
        D = MAX_DIFF
        nxt = [1.0 if d > 0 else 0.0 if d < 0 else p_ot_home for d in range(-D, D + 1)]
        self.V = [None] * (STEPS + 1)
        self.V[STEPS] = nxt
        rh0, ra0 = lam_h / 3600 * STEP, lam_a / 3600 * STEP
        for k in range(STEPS - 1, -1, -1):
            t = k * STEP
            cur = [0.0] * (2 * D + 1)
            for i in range(2 * D + 1):
                d = i - D
                rh = rh0 * _factor(fx, t, d)
                ra = ra0 * _factor(fx, t, -d)
                up = nxt[i + 1] if i < 2 * D else nxt[i]
                dn = nxt[i - 1] if i > 0 else nxt[i]
                cur[i] = rh * up + ra * dn + (1 - rh - ra) * nxt[i]
            self.V[k] = cur
            nxt = cur

    def value(self, t: int, diff: int) -> float:
        if t >= ingame.REG_SECONDS:
            return 1.0 if diff > 0 else 0.0 if diff < 0 else self.p_ot
        k = min(STEPS, int(round(t / STEP)))
        return self.V[k][max(-MAX_DIFF, min(MAX_DIFF, diff)) + MAX_DIFF]

    def win(self, t: int, diff: int, segments=(), home_goalie: bool = True, away_goalie: bool = True,
            rates: tuple[float, float] | None = None) -> float:
        """Home team's chance of winning from time t (regulation) with this score difference.

        segments: penalties being served, [(until, home skaters, away skaters)] in order.
        A goalie pulled for an extra attacker (trailing, third period) stays out until a
        goal or the end of regulation.
        rates: in-game nudged scoring rates (home, away), if different from the pre-game ones."""
        if t >= ingame.REG_SECONDS:
            return self.value(t, diff)
        table = self if rates is None else Game.partial(self.fx, rates[0], rates[1], self.p_ot, t)
        lam_h, lam_a = (self.lam_h, self.lam_a) if rates is None else rates
        pulled_h = not home_goalie and diff < 0 and t >= PULL_FROM
        pulled_a = not away_goalie and diff > 0 and t >= PULL_FROM
        segs = [x for x in segments if x[0] > t]
        if pulled_h or pulled_a:
            segs.append((ingame.REG_SECONDS, 5, 5))
        if not segs:
            return table.value(t, diff)
        fx = self.fx
        alive, total, s = 1.0, 0.0, t
        for until, h_sk, a_sk in segs:
            if until <= s:
                continue
            fh = _strength(fx, h_sk, a_sk, not pulled_h, not pulled_a)
            fa = _strength(fx, a_sk, h_sk, not pulled_a, not pulled_h)
            per_s_h, per_s_a = lam_h / 3600 * fh, lam_a / 3600 * fa
            while s < until and alive > 1e-9:
                step = min(STEP, until - s)
                ph, pa = per_s_h * step, per_s_a * step
                total += alive * (ph * table.value(s + step, diff + 1) + pa * table.value(s + step, diff - 1))
                alive *= 1 - ph - pa
                s += step
        return total + alive * table.value(s, diff)

    @classmethod
    def partial(cls, fx, lam_h, lam_a, p_ot, from_t: int) -> "Game":
        """Like Game(), but only the steps from from_t on are filled in (faster)."""
        g = cls.__new__(cls)
        g.fx, g.lam_h, g.lam_a, g.p_ot = fx, lam_h, lam_a, p_ot
        D = MAX_DIFF
        nxt = [1.0 if d > 0 else 0.0 if d < 0 else p_ot for d in range(-D, D + 1)]
        g.V = [None] * (STEPS + 1)
        g.V[STEPS] = nxt
        rh0, ra0 = lam_h / 3600 * STEP, lam_a / 3600 * STEP
        first = max(0, int(from_t // STEP) - 1)
        for k in range(STEPS - 1, first - 1, -1):
            t = k * STEP
            cur = [0.0] * (2 * D + 1)
            for i in range(2 * D + 1):
                d = i - D
                rh = rh0 * _factor(fx, t, d)
                ra = ra0 * _factor(fx, t, -d)
                up = nxt[i + 1] if i < 2 * D else nxt[i]
                dn = nxt[i - 1] if i > 0 else nxt[i]
                cur[i] = rh * up + ra * dn + (1 - rh - ra) * nxt[i]
            g.V[k] = cur
            nxt = cur
        for k in range(first):
            g.V[k] = g.V[first]
        return g


GH3 = ((-1.224744871391589, 1 / 6), (0.0, 2 / 3), (1.224744871391589, 1 / 6))


class Blend:
    """The play-out averaged over uncertain team strength (see the module notes)."""

    def __init__(self, fx: Factors, lam_h: float, lam_a: float, playoffs: bool = False,
                 sigma: float | None = None):
        sigma = fx.sigma if sigma is None else sigma
        self.lam_h, self.lam_a = lam_h, lam_a
        cases = GH3 if sigma > 0 else ((0.0, 1.0),)
        self.parts = []
        for z, w in cases:
            a, b = lam_h * math.exp(sigma * z), lam_a * math.exp(-sigma * z)
            self.parts.append((w, Game(fx, a, b, ot_chance(fx, a, b, playoffs))))
        self.p_ot = sum(w * g.p_ot for w, g in self.parts)

    def value(self, t: int, diff: int) -> float:
        return sum(w * g.value(t, diff) for w, g in self.parts)

    def win(self, *args, **kw) -> float:
        return sum(w * g.win(*args, **kw) for w, g in self.parts)


SHOTS_PER_MINUTE = 0.5  # shots on goal per team per minute, roughly, league-wide


def nudged_rates(lam_h: float, lam_a: float, t: int, home_shots: int, away_shots: int,
                 prior_minutes: float) -> tuple[float, float]:
    """Pre-game scoring rates nudged by in-game shots on goal. Each team is expected to get
    shots in proportion to its pre-game rate; the rate moves by (shots + prior) /
    (expected + prior), with the prior worth prior_minutes of shots. Off when 0."""
    if prior_minutes <= 0 or t < 60:
        return lam_h, lam_a
    mean = (lam_h + lam_a) / 2
    out = []
    for lam, shots in ((lam_h, home_shots), (lam_a, away_shots)):
        per_min = SHOTS_PER_MINUTE * lam / mean
        expected, prior = per_min * t / 60, per_min * prior_minutes
        out.append(lam * (shots + prior) / (expected + prior))
    return out[0], out[1]


# ----- running it on a real game -----

FACTORS_FILE = "live_factors.json"


def factors_path():
    from . import config
    return config.DATA_DIR / "models" / FACTORS_FILE


def load_factors() -> Factors:
    """The learned factors (saved by `run.py backtest-live`); learned from all saved past
    games if there's no saved copy yet."""
    import json
    path = factors_path()
    if path.exists():
        return Factors.from_json(json.loads(path.read_text()))
    return save_factors()


def save_factors(games: list[dict] | None = None, rates: dict | None = None) -> Factors:
    import json
    from . import config, util
    if games is None:
        games = ingame.history(config.HISTORY_DIR / "nhl" / "pbp", config.DATA_DIR / "models" / "ingame.json.gz")
        games = [g for g in games if g["season"] < config.CURRENT_SEASON]
    if rates is None:
        from . import db
        rates = pregame_history(db.connect())
    fx = estimate(games, rates=rates)
    util.write_atomic(factors_path(), json.dumps(fx.to_json()).encode())
    return fx


def goalies_in_net(pbp: dict) -> dict:
    """{'home': {'starter': id, 'current': id}, 'away': {...}} from the shots each goalie faced."""
    home_id = pbp["homeTeam"]["id"]
    out = {"home": {"starter": None, "current": None}, "away": {"starter": None, "current": None}}
    for ev in pbp.get("plays", []):
        det = ev.get("details") or {}
        gid = det.get("goalieInNetId")
        if not gid or ev["typeDescKey"] not in ("shot-on-goal", "goal", "missed-shot"):
            continue
        side = "away" if det.get("eventOwnerTeamId") == home_id else "home"  # the goalie's side
        out[side]["starter"] = out[side]["starter"] or gid
        out[side]["current"] = gid
    return out


def dressed(pbp: dict) -> dict[str, list]:
    from .sources import nhl
    out = {"home": [], "away": []}
    for x in nhl.dressed_skaters(pbp):
        out[x["side"]].append((x["player_id"], x["name"], "D" if x["position"] == "D" else "F"))
    return out


def pregame_history(conn) -> dict[int, tuple[float, float, float]]:
    """M2's pre-game (home rate, away rate, home win chance) for every finished game,
    walk-forward (each uses only earlier results), as in the backtest."""
    from . import backtest, model
    games = model.load_games(conn)
    m2 = model.M2Model(backtest.load_m2_params(with_pick=False),  # every season: not this season's pick
                       backtest.skater_records(games))
    return {g["game_id"]: (p["m2"]["lam_home"], p["m2"]["lam_away"], p["m2"]["home"])
            for g, p in model.walk(games, [m2]) if g["home_score"] is not None}


def pregame_rates(conn, wanted: list[dict], fx: "Factors | None" = None) -> dict[tuple, dict]:
    """M2's scoring rates for games already under way, with the skaters who dressed and
    the given goalies. wanted: [{game_id, home_goalie, away_goalie, skaters}]. One pass
    over the history serves them all."""
    from . import backtest, model
    if not wanted:
        return {}
    fx = fx or load_factors()
    games = model.load_games(conn)
    m2 = model.M2Model(backtest.load_m2_params(), backtest.skater_records(games))
    by_id = {}
    for w in wanted:
        by_id.setdefault(w["game_id"], []).append(w)
    out = {}
    for g, pred in model.walk(games, [m2]):
        for w in by_id.get(g["game_id"], []):
            g["starters"] = {side: {"id": w[f"{side}_goalie"], "p": 1.0}
                             for side in ("home", "away") if w.get(f"{side}_goalie")}
            g["lineups"] = w["skaters"] if all(w["skaters"].get(s) for s in ("home", "away")) else None
            p = m2.predict(g)
            lh, la = p["lam_home"], p["lam_away"]
            out[(w["game_id"], w.get("home_goalie"), w.get("away_goalie"))] = {
                "lam_home": lh, "lam_away": la, "p_home_pre": p["home"],
                "p_ot_home": ot_chance(fx, lh, la, g["game_type"] == 3)}
    return out


def inputs_for(conn, pbp: dict, now: str, fx: "Factors | None" = None) -> dict:
    """The saved pre-game rates for this game with the goalies in net now (computed and
    saved the first time they're needed)."""
    gid = pbp["id"]
    net = goalies_in_net(pbp)
    h, a = net["home"]["current"], net["away"]["current"]
    if h is None or a is None:
        # no shots yet: the last pre-game prediction (with the reported starters)
        pre = conn.execute("""SELECT p.* FROM predictions p WHERE p.game_id = ? AND p.model = 'm2'
                              ORDER BY p.id DESC LIMIT 1""", (gid,)).fetchone()
        if pre and pre["lam_home"]:
            return {"game_id": gid, "home_goalie": h, "away_goalie": a, "lam_home": pre["lam_home"],
                    "lam_away": pre["lam_away"], "p_home_pre": pre["p_home"],
                    "p_ot_home": ot_chance(fx or load_factors(), pre["lam_home"], pre["lam_away"],
                                           pbp.get("gameType") == 3)}
    row = conn.execute("SELECT * FROM live_inputs WHERE game_id = ? AND home_goalie IS ? AND away_goalie IS ?",
                       (gid, h, a)).fetchone()
    if row:
        return dict(row)
    got = pregame_rates(conn, [{"game_id": gid, "home_goalie": h, "away_goalie": a, "skaters": dressed(pbp)}], fx)
    x = got.get((gid, h, a))
    if x is None:
        raise LookupError(f"game {gid} is not in the schedule")
    conn.execute("INSERT OR REPLACE INTO live_inputs (game_id, home_goalie, away_goalie, lam_home, lam_away, "
                 "p_ot_home, p_home_pre, computed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                 (gid, h, a, x["lam_home"], x["lam_away"], x["p_ot_home"], x["p_home_pre"], now))
    return {"game_id": gid, "home_goalie": h, "away_goalie": a, **x}


def _p(game: "Blend", st: "ingame.State", playoffs: bool, diff: int | None = None) -> float:
    d = st.diff if diff is None else diff
    if st.period > 3 and not playoffs:
        return 1.0 if d > 0 else 0.0 if d < 0 else game.p_ot
    if st.period > 3:
        return 1.0 if d > 0 else 0.0 if d < 0 else game.lam_h / (game.lam_h + game.lam_a)
    return game.win(st.t, d, st.segments(), st.home_goalie, st.away_goalie)


def now_state(pbp: dict, inputs: dict, fx: Factors) -> dict:
    """The live win chance and what goes with it, from the latest feed."""
    playoffs = pbp.get("gameType") == 3
    tr = ingame.Tracker(pbp["homeTeam"]["id"], playoffs=playoffs)
    for ev in pbp.get("plays", []):
        tr.play(ev)
    st = tr.state
    clock = pbp.get("clock") or {}
    per = (pbp.get("periodDescriptor") or {}).get("number") or st.period
    if per <= 3 and clock.get("secondsRemaining") is not None and pbp.get("gameState") in ("LIVE", "CRIT"):
        st.period = per
        tr.advance((per - 1) * ingame.PERIOD + ingame.PERIOD - int(clock["secondsRemaining"]))
    hs, as_ = pbp["homeTeam"].get("score"), pbp["awayTeam"].get("score")
    if hs is not None and as_ is not None and (hs, as_) != (st.home_score, st.away_score):
        st.home_score, st.away_score = hs, as_   # the feed's score wins (e.g. a shootout winner)
    game = Blend(fx, inputs["lam_home"], inputs["lam_away"], playoffs)
    final = pbp.get("gameState") in ("FINAL", "OFF")
    if final:
        p = 1.0 if (hs or 0) > (as_ or 0) else 0.0
        p_hn = p_an = p
    else:
        p = _p(game, st, playoffs)
        p_hn, p_an = _p(game, st, playoffs, st.diff + 1), _p(game, st, playoffs, st.diff - 1)
    pp_side, pp_left = None, 0
    if st.home_skaters > st.away_skaters:
        pp_side, pp_left = "home", st.pp_left("away")
    elif st.away_skaters > st.home_skaters:
        pp_side, pp_left = "away", st.pp_left("home")
    return {"t": st.t, "period": per, "clock": clock.get("timeRemaining"), "game_state": pbp.get("gameState"),
            "in_intermission": bool(clock.get("inIntermission")),
            "home_score": st.home_score, "away_score": st.away_score,
            "home_skaters": st.home_skaters, "away_skaters": st.away_skaters,
            "home_goalie_in": int(st.home_goalie), "away_goalie_in": int(st.away_goalie),
            "pp_side": pp_side, "pp_left": pp_left, "p_home": p,
            "p_home_if_home_next": p_hn, "p_home_if_away_next": p_an, "final": final,
            "p_home_pre": inputs.get("p_home_pre")}


def curve(pbp: dict, inputs: dict, fx: Factors, every: int = 30) -> dict:
    """The win chance through the game, replayed from the play-by-play: a point every
    `every` seconds of game time and just after each goal, penalty and pulled goalie."""
    playoffs = pbp.get("gameType") == 3
    game = Blend(fx, inputs["lam_home"], inputs["lam_away"], playoffs)
    tr = ingame.Tracker(pbp["homeTeam"]["id"], playoffs=playoffs)
    st = tr.state
    points, marks = [(0, _p(game, st, playoffs))], []
    next_t = every
    names = _player_names(pbp)
    for ev in pbp.get("plays", []):
        per = ev["periodDescriptor"]["number"]
        if per >= 5 and not playoffs:
            break
        t = ingame.game_seconds(per, ev["timeInPeriod"], ingame.PERIOD if per <= 3 or playoffs else 300)
        while next_t < t:
            tr.advance(next_t)
            st.period = 1 + min(next_t, ingame.REG_SECONDS - 1) // ingame.PERIOD if next_t < ingame.REG_SECONDS else per
            points.append((next_t, _p(game, st, playoffs)))
            next_t += every
        if ev["typeDescKey"] in ("goal", "penalty") and t <= ingame.REG_SECONDS:
            tr.advance(t)
            st.period = per
            points.append((t, _p(game, st, playoffs)))   # just before: makes the jump vertical
        note = tr.play(ev)
        if note and (note["type"] != "pull" or (note.get("trailing") and t >= PULL_FROM)):
            p = _p(game, st, playoffs)
            points.append((t, p))
            det = ev.get("details") or {}
            who = names.get(det.get("scoringPlayerId") or det.get("committedByPlayerId"))
            marks.append({**note, "p_home": p, "period": per, "time": ev["timeInPeriod"], "who": who,
                          "event_id": ev.get("eventId"),
                          "home_score": st.home_score, "away_score": st.away_score})
    final = pbp.get("gameState") in ("FINAL", "OFF")
    if final:
        hs, as_ = pbp["homeTeam"].get("score", 0), pbp["awayTeam"].get("score", 0)
        end = max(ingame.REG_SECONDS, points[-1][0])
        points.append((end, 1.0 if hs > as_ else 0.0))
    return {"points": points, "marks": marks, "final": final,
            "power_plays": power_plays(tr.served + tr.state.penalties, tr.state.t)}


def chance_at(pbp: dict, inputs: dict, fx: Factors, period: int, clock_left: str) -> dict | None:
    """The live chance at a moment given as period and clock (time left), replayed from the
    play-by-play: {t, home_score, away_score, p_home}. None past the end of the game."""
    playoffs = pbp.get("gameType") == 3
    length = ingame.PERIOD if period <= 3 or playoffs else 300
    try:
        m, sec = (int(x) for x in clock_left.split(":"))
    except (AttributeError, ValueError):
        return None
    t = ingame.game_seconds(period, f"{(length - 60 * m - sec) // 60:02d}:{(length - 60 * m - sec) % 60:02d}", length)
    game = Blend(fx, inputs["lam_home"], inputs["lam_away"], playoffs)
    tr = ingame.Tracker(pbp["homeTeam"]["id"], playoffs=playoffs)
    for ev in pbp.get("plays", []):
        per = ev["periodDescriptor"]["number"]
        if per >= 5 and not playoffs:
            break
        et = ingame.game_seconds(per, ev["timeInPeriod"], ingame.PERIOD if per <= 3 or playoffs else 300)
        if et > t or ev["typeDescKey"] in ("game-end", "period-end") and et >= t:
            break
        tr.play(ev)
    tr.advance(t)
    st = tr.state
    st.period = period
    if st.diff and t >= ingame.REG_SECONDS:
        return None
    return {"t": t, "home_score": st.home_score, "away_score": st.away_score, "p_home": _p(game, st, playoffs)}


def power_plays(penalties, now: int) -> list[tuple[int, int, str, int]]:
    """[(start, end, side on the power play, skaters up: 1 or 2)], merged, up to `now`;
    4-on-4 stretches left out."""
    live_ps = [p for p in penalties if not p.cancelled and p.length > 0]
    edges = sorted({e for p in live_ps for e in (p.start, min(p.end, now))} | {now})
    out = []
    for a, b in zip(edges, edges[1:]):
        if b <= a:
            continue
        h = sum(1 for p in live_ps if p.side == "home" and p.start <= a < p.end)
        w = sum(1 for p in live_ps if p.side == "away" and p.start <= a < p.end)
        side = "away" if h > w else "home" if w > h else None
        if side is None:
            continue
        adv = min(2, abs(h - w))
        if out and out[-1][2] == side and out[-1][3] == adv and out[-1][1] == a:
            out[-1] = (out[-1][0], b, side, adv)
        else:
            out.append((a, b, side, adv))
    return out


def _player_names(pbp: dict) -> dict:
    out = {}
    for r in pbp.get("rosterSpots", []):
        first = (r.get("firstName") or {}).get("default", "")
        last = (r.get("lastName") or {}).get("default", "")
        out[r.get("playerId")] = f"{first} {last}".strip()
    return out
