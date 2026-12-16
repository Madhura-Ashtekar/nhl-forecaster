"""The pre-game models: M2 (team model + starting goalies), the M1 team model it has to
beat, and Elo as a baseline.

Both walk through the games in date order. On each date they predict every game from
ratings built only on earlier dates, then learn from that date's results. The backtest
and tonight's predictions use this same loop, so they can't drift apart.

Team model, in short:
- Each team has an attack rating and a defence rating (log scale; 0 = league average).
- Expected regulation goals for the home team =
  exp(league level + home ice + home attack + away defence ± back-to-back)
  (a higher defence rating means the team allows more).
- After each game, ratings move toward what happened. "What happened" mixes expected
  goals (xG) and actual goals, because xG says more about how good a team is.
- Two scoring rates -> chances of each regulation score (Poisson) -> P(regulation win),
  P(overtime), and then P(win) once overtime and shootouts are split.

M2 adds the starting goalie and tonight's lineup (see M2Model).
"""
import math
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta

MAX_GOALS = 15
# A team that moved: its ratings carry over (Utah took Arizona's roster in 2024).
CARRIES_OVER_FROM = {"UTA": "ARI"}


def poisson(lam: float, n: int = MAX_GOALS) -> list[float]:
    p = math.exp(-lam)
    out = [p]
    for k in range(1, n + 1):
        p *= lam / k
        out.append(p)
    return out


def outcome(lam_home: float, lam_away: float, tie_boost: float, ot_skill: float,
            ot_home: float, playoffs: bool = False) -> dict[str, float]:
    """Turn two regulation scoring rates into win chances.

    Real hockey has more regulation ties than two independent scoring rates suggest
    (trailing teams push, leading teams sit back), so the tie chance is scaled by
    tie_boost. Who wins once it's tied after regulation: a logistic curve in the log ratio
    of the two rates (ot_home + ot_skill * x), fitted on past overtimes (backtest.fit_ot).
    In the playoffs there is no shootout: 5-on-5 until someone scores, so the home team
    wins overtime with its share of the scoring, lam_home / (lam_home + lam_away)."""
    ph, pa = poisson(lam_home), poisson(lam_away)
    tie = home = away = 0.0
    a_below = h_below = 0.0  # P(the other side has scored fewer than i)
    for i in range(len(ph)):
        home += ph[i] * a_below
        away += pa[i] * h_below
        tie += ph[i] * pa[i]
        a_below += pa[i]
        h_below += ph[i]
    p_ot = min(tie * tie_boost, 0.6)
    scale = (1 - p_ot) / (home + away)
    home_reg, away_reg = home * scale, away * scale
    if playoffs:
        home_ot = lam_home / (lam_home + lam_away)
    else:
        home_ot = 1 / (1 + math.exp(-(ot_home + ot_skill * math.log(lam_home / lam_away))))
    return {"home": home_reg + p_ot * home_ot, "home_reg": home_reg, "away_reg": away_reg,
            "ot": p_ot, "home_ot": home_ot, "log_ratio": math.log(lam_home / lam_away)}


def fit_overtime(rows: list[tuple[float, int]]) -> tuple[float, float]:
    """Logistic fit of 'home won' on x = log(home rate / away rate), for games that went to
    overtime. Returns (intercept, slope): the home edge and the strength weight that
    outcome() calls ot_home and ot_skill."""
    a = b = 0.0
    for _ in range(50):
        ga = gb = haa = hab = hbb = 0.0
        for x, y in rows:
            p = 1 / (1 + math.exp(-(a + b * x)))
            r, w = y - p, p * (1 - p)
            ga, gb, haa, hab, hbb = ga + r, gb + r * x, haa + w, hab + w * x, hbb + w * x * x
        det = haa * hbb - hab * hab
        if det <= 0:
            break
        da, db = (hbb * ga - hab * gb) / det, (haa * gb - hab * ga) / det
        a, b = a + da, b + db
        if abs(da) + abs(db) < 1e-9:
            break
    return a, b


@dataclass
class TeamParams:
    xg_weight: float = 0.6   # learn from xg_weight * xG + (1 - xg_weight) * goals
    k: float = 0.010         # how far one game moves a rating, per goal of surprise
    k_early: float = 1.0     # extra learning in a team's first games of a season
    early_games: float = 15  # ...fading over about this many games
    carry: float = 0.7       # share of a rating kept over the summer
    home: float = 0.04       # home ice, on the log scale of goals
    b2b: float = 0.04        # 2nd night of a back-to-back: scores less, allows more
    k_level: float = 0.0005  # the league's scoring level drifts slowly
    tie_boost: float = 1.3
    ot_skill: float = 0.5
    ot_home: float = 0.0
    # luck fade: the ratings learn mostly from goals, which carry finishing and goaltending
    # talent but also recent bounces. When predicting, take back luck_c of each team's goals
    # minus expected goals (for, and against) per game over its last luck_games games.
    # 0 = off. Measured (ROLLING.md): helps in every season since 2021-22 and in 2018-20,
    # hurts a little in 2016-18 and 2020-21; picked for 2026-27 by re-tuning on earlier seasons.
    luck_games: int = 0
    luck_c: float = 0.0
    # opening ratings from the market (preseason.py): at the start of a season with Kalshi
    # preseason prices, move each team's net rating (attack minus defence) open_w of the way
    # to the strength those prices imply. The market knows the summer's trades, signings and
    # injuries; the carried-over ratings don't. 0 = off. opening: season (as a string) ->
    # team -> net strength (log scale, centred), filled from data/models/opening.json by
    # backtest.load_m2_params.
    open_w: float = 0.0
    opening: dict = field(default_factory=dict)


LUCK_SCALE = 3.0  # goals per game per team, roughly: turns goals of luck into a log-rate change


class TeamModel:
    name = "team_v1"

    def __init__(self, params: TeamParams | None = None):
        self.p = params or TeamParams()
        self.att: dict[str, float] = {}
        self.dfn: dict[str, float] = {}
        self.gp: dict[str, int] = {}
        self.level = math.log(2.8)
        self.season: int | None = None
        self.luck: dict[str, deque] = {}  # team -> recent (goals - xG for, goals - xG against)

    def _team(self, t: str) -> None:
        if t not in self.att:
            src = CARRIES_OVER_FROM.get(t)
            self.att[t] = self.att.get(src, 0.0) if src else 0.0
            self.dfn[t] = self.dfn.get(src, 0.0) if src else 0.0
            self.gp[t] = 0

    def new_season(self, season: int) -> None:
        """Pull every rating part of the way back to average over the summer."""
        self.season = season
        for d in (self.att, self.dfn):
            mean = sum(d.values()) / len(d) if d else 0.0
            for t in d:
                d[t] = (d[t] - mean) * self.p.carry
        self.gp = {t: 0 for t in self.gp}
        target = self.p.opening.get(str(season)) if self.p.open_w else None
        for t, s in (target or {}).items():
            self._team(t)
            d = self.p.open_w * (s - (self.att[t] - self.dfn[t]))
            self.att[t] += d / 2
            self.dfn[t] -= d / 2

    def rates(self, g: dict) -> tuple[float, float]:
        p = self.p
        for t in (g["home"], g["away"]):
            self._team(t)
        rest = p.b2b * (g["away_b2b"] - g["home_b2b"])  # > 0 helps home
        luck_h, luck_a = self.luck_shift(g)
        lam_h = math.exp(self.level + p.home + self.att[g["home"]] + self.dfn[g["away"]] + rest + luck_h)
        lam_a = math.exp(self.level + self.att[g["away"]] + self.dfn[g["home"]] - rest + luck_a)
        return lam_h, lam_a

    def recent_luck(self, team: str) -> tuple[float, float]:
        """Goals minus expected goals per game, for and against, over the last luck_games."""
        d = self.luck.get(team)
        if not d:
            return 0.0, 0.0
        return sum(x[0] for x in d) / len(d), sum(x[1] for x in d) / len(d)

    def luck_shift(self, g: dict, leave_out: str | None = None) -> tuple[float, float]:
        """Change to each side's log scoring rate from fading recent luck.
        leave_out: "home" or "away" to ignore that team's luck (for luck_effects)."""
        if not self.p.luck_games or not self.p.luck_c:
            return 0.0, 0.0
        (hf, ha), (af, aa) = ((0.0, 0.0) if leave_out == side else self.recent_luck(g[side])
                              for side in ("home", "away"))
        c = self.p.luck_c / LUCK_SCALE
        return -c * (hf + aa), -c * (af + ha)

    def luck_effects(self, g: dict) -> dict[str, float]:
        """What fading each team's own recent luck does to that team's win chance."""
        lam_h, lam_a = TeamModel.rates(self, g)
        full_h, full_a = self.luck_shift(g)
        p = self.p
        now = outcome(lam_h, lam_a, p.tie_boost, p.ot_skill, p.ot_home)["home"]
        out = {}
        for side in ("home", "away"):
            sh, sa = self.luck_shift(g, leave_out=side)
            without = outcome(lam_h * math.exp(sh - full_h), lam_a * math.exp(sa - full_a),
                              p.tie_boost, p.ot_skill, p.ot_home)["home"]
            out[side] = (now - without) if side == "home" else (without - now)
        return out

    def predict(self, g: dict) -> dict:
        lam_h, lam_a = self.rates(g)
        out = outcome(lam_h, lam_a, self.p.tie_boost, self.p.ot_skill, self.p.ot_home, g.get("game_type") == 3)
        out.update(lam_home=lam_h, lam_away=lam_a)
        return out

    def _k(self, t: str) -> float:
        return self.p.k * (1 + self.p.k_early * math.exp(-self.gp[t] / self.p.early_games))

    def update(self, g: dict) -> None:
        if g["home_g"] is None:
            return
        w = self.p.xg_weight if g["home_xg"] is not None else 0.0
        y_h = w * (g["home_xg"] or 0) + (1 - w) * g["home_g"]
        y_a = w * (g["away_xg"] or 0) + (1 - w) * g["away_g"]
        lam_h, lam_a = self.rates(g)
        luck_h, luck_a = self.luck_shift(g)  # the ratings learn from the rates before the luck fade
        lam_h, lam_a = lam_h * math.exp(-luck_h), lam_a * math.exp(-luck_a)
        r_h, r_a = y_h - lam_h, y_a - lam_a
        h, a = g["home"], g["away"]
        k_h, k_a = self._k(h), self._k(a)
        self.att[h] += k_h * r_h
        self.dfn[h] += k_h * r_a
        self.att[a] += k_a * r_a
        self.dfn[a] += k_a * r_h
        self.level += self.p.k_level * (r_h + r_a)
        self.gp[h] += 1
        self.gp[a] += 1
        if self.p.luck_games and g["home_xg"] is not None:
            gh, ga = g["home_g"] - g["home_xg"], g["away_g"] - g["away_xg"]
            self.luck.setdefault(h, deque(maxlen=self.p.luck_games)).append((gh, ga))
            self.luck.setdefault(a, deque(maxlen=self.p.luck_games)).append((ga, gh))

    def ratings(self) -> dict[str, dict]:
        """Each team's expected goals for and against per game vs. an average opponent,
        on neutral ice."""
        return {t: {"gf": math.exp(self.level + self.att[t]), "ga": math.exp(self.level + self.dfn[t]),
                    "games": self.gp[t]} for t in self.att}

    def describe(self) -> dict:
        return {"model": self.name, **asdict(self.p)}


# How likely the reported goalie is to start, by Daily Faceoff's wording. Assumed for now;
# measured once a few weeks of reports and actual starters are logged.
REPORT_CONFIDENCE = {"confirmed": 0.98, "likely": 0.90, "projected": 0.80}
NEW_GOALIE = -1  # id for a goalie with no NHL history (a call-up)


@dataclass
class M2Params(TeamParams):
    g_weight: float = 0.5    # how much a goalie's save record moves goals against
    g_prior: float = 400.0   # each goalie starts from this many expected goals of g_new-level history
    g_memory: float = 400.0  # older games fade: weight falls by e every this many expected goals faced
    g_new: float = -0.02     # a goalie we've never seen (saves vs. expected, as a share)
    g_usage: float = 0.95    # who usually starts: each start counts, fading by this per team game
    # lineup (skaters). A skater's value, in net goals per game vs. an average player at
    # his position: l_alpha x (his 5-on-5 minutes per game - position average)
    #   + l_beta x (on-ice minus off-ice net expected goals per 60, shrunk) x his minutes / 60
    l_alpha: float = 0.0
    l_beta: float = 0.0
    l_shrink: float = 1000.0  # minutes of average history mixed into the on/off rate
    l_new: float = -0.02      # a skater with no NHL record in the last two seasons
    # the usual lineup tonight's skaters are measured against: every game a skater dressed
    # counts, fading by this per team game. A long memory works best (tuned 0.998: a game
    # counts half after about 350 team games), so a regular out for weeks still counts as
    # missing. Who counts as a regular for display is RECENT_USAGE below.
    l_usage: float = 0.9
    # special teams, added to a skater's value: l_pp x (on-ice minus off-ice expected goals
    # for per 60 on the power play, shrunk) x his power-play minutes per game / 60, and the
    # same for expected goals against on the penalty kill (fewer is better)
    l_pp: float = 0.0
    l_pk: float = 0.0
    l_st_shrink: float = 200.0  # minutes of average history mixed into the special-teams rates


LINEUP_SCALE = 0.5 / 2.9  # net goals per game -> log scoring rate, split between both teams
FULL_LINEUP = 18
# Who counts as a regular (the Missing list, the trust flags, matching names in projected
# lineups): each game dressed counts, fading by this per team game, so roughly the last 20
# games. Separate from l_usage, whose long memory would keep long-gone players "missing".
RECENT_USAGE = 0.95


class M2Model(TeamModel):
    """The team model plus the starting goalie and tonight's skaters.

    Each goalie has a rating: goals saved above expected, as a share of the expected goals
    he faced, pulled toward g_new (heavily, since save records are noisy). The team ratings
    already include the team's usual goaltending, so a game's goals against move by how
    much better or worse tonight's starter is than the team's usual starters:
        expected goals against x exp(-g_weight x (starter rating - usual rating)).
    When the starter isn't certain (projected, not confirmed), the prediction averages the
    possible starters, weighted by how likely each one is.

    Lineups work the same way: each skater has a value (from the two seasons before this
    one, see players.py); the team's goals for and against move by how much tonight's 18
    skaters are worth compared with the team's usual lineup."""
    name = "m2"

    def __init__(self, params: M2Params | None = None, records: dict | None = None):
        super().__init__(params or M2Params())
        self.records = records or {}       # season -> player id -> record (players.records)
        self.values: dict[int, float] = {}  # this season's skater values
        # True: a game with no lineup known is played by the usual lineup, not the recent
        # regulars (preseason.py, whose recent regulars are last spring's, injuries and all)
        self.unknown_lineup_is_usual = False
        self.dressed: dict[str, dict[int, float]] = {}  # team -> skater -> faded games dressed (l_usage)
        self.recent: dict[str, dict[int, float]] = {}   # the same, fading by RECENT_USAGE
        self.player_names: dict[int, str] = {}
        self.player_team: dict[int, str] = {}
        self.player_pos: dict[int, str] = {}
        self.saved: dict[int, float] = {}    # goalie -> faded (expected - actual) goals
        self.faced: dict[int, float] = {}    # goalie -> faded expected goals faced
        self.games_in_net: dict[int, int] = {}
        self.names: dict[int, str] = {}
        self.usage: dict[str, dict[int, float]] = {}  # team -> goalie -> faded starts
        self.goalie_team: dict[int, str] = {}

    def new_season(self, season: int) -> None:
        super().new_season(season)
        recs = self.records.get(season, {})
        self.values = {pid: self.skater_value(r) for pid, r in recs.items()}
        for pid, r in recs.items():
            self.player_names.setdefault(pid, r["name"])

    # ----- skaters -----

    def skater_value(self, r: dict | None) -> float:
        p = self.p
        if not r or r["gp"] < 1 or r["toi"] <= 0:
            return p.l_new
        minutes = r["toi"] / r["gp"] / 60
        rel = 0.0
        if r["bench"] > 0:
            rel = ((r["on_f"] - r["on_a"]) / r["toi"] - (r["off_f"] - r["off_a"]) / r["bench"]) * 3600
        shrink = (r["toi"] / 60) / (r["toi"] / 60 + p.l_shrink)
        v = p.l_alpha * (minutes - r["pos_toi"]) + p.l_beta * rel * shrink * minutes / 60
        for weight, toi, bench, on, off, sign in (
                (p.l_pp, "pp_toi", "pp_bench", "pp_on", "pp_off", 1),
                (p.l_pk, "pk_toi", "pk_bench", "pk_on", "pk_off", -1)):
            if weight and r.get(toi, 0) > 0 and r.get(bench, 0) > 0:
                rel_st = (r[on] / r[toi] - r[off] / r[bench]) * 3600 * sign
                st_shrink = (r[toi] / 60) / (r[toi] / 60 + p.l_st_shrink)
                v += weight * rel_st * st_shrink * (r[toi] / r["gp"] / 60) / 60
        return v

    def value(self, pid: int | None) -> float:
        return self.values.get(pid, self.p.l_new) if pid is not None else self.p.l_new

    def usual_lineup(self, team: str) -> dict[int, float]:
        """Each skater's share of the team's recent games (1 = dressed for all of them),
        with the short memory (RECENT_USAGE): who counts as a regular."""
        d = self.recent.get(team) or {}
        return {pid: w * (1 - RECENT_USAGE) for pid, w in d.items()}

    def _strength(self, dressed: dict | None, fade: float) -> float | None:
        share = {pid: w * (1 - fade) for pid, w in (dressed or {}).items()}
        tot = sum(share.values())
        if tot < 1:
            return None
        return sum(w * self.value(pid) for pid, w in share.items()) * FULL_LINEUP / tot

    def usual_strength(self, team: str) -> float | None:
        """What the team's usual 18 skaters are worth, with the model's long memory (l_usage)."""
        return self._strength(self.dressed.get(team), self.p.l_usage)

    def recent_strength(self, team: str) -> float | None:
        """The same for its recent regulars (RECENT_USAGE): the lineup the app calls usual."""
        return self._strength(self.recent.get(team), RECENT_USAGE)

    def lineup_delta(self, team: str, skaters: list | None) -> float:
        """Net goals per game: tonight's skaters minus the team's usual lineup (long memory).
        With no lineup known, the team's recent regulars stand in for tonight's skaters."""
        if not self.values:
            return 0.0
        usual = self.usual_strength(team)
        if usual is None:
            return 0.0
        if not skaters:
            if self.unknown_lineup_is_usual:
                return 0.0
            recent = self.recent_strength(team)
            return recent - usual if recent is not None else 0.0
        tonight = sum(self.value(pid) for pid in skaters) * FULL_LINEUP / len(skaters)
        return tonight - usual

    def tonight_skaters(self, g: dict, side: str) -> list | None:
        """Player ids: who dressed (finished games) or the projected lineup (upcoming;
        a name we can't match counts as a skater with no NHL record)."""
        lu = (g.get("lineups") or {}).get(side)
        if not lu:
            return None
        return [pid if pid is not None else self.find_skater(name, g[side], pos) for pid, name, pos in lu]

    def find_skater(self, name: str | None, team: str, pos: str | None = None) -> int | None:
        """NHL id for a skater named in a projected lineup. Daily Faceoff's spelling can
        differ ("Zack" / "Zachary", "Josh" / "Joshua"): exact name first (this team's player,
        then his position, if there are several), then a unique last name among the
        skaters who have dressed for this team lately. None: no match (a call-up)."""
        if not name:
            return None
        if getattr(self, "_skater_index", (None,))[0] != len(self.player_names):
            idx: dict[str, list[int]] = {}
            for pid, n in self.player_names.items():
                idx.setdefault(util_norm(n), []).append(pid)
            self._skater_index = (len(self.player_names), idx)

        def narrow(ids):
            for keep in (lambda i: self.player_team.get(i) == team, lambda i: self.player_pos.get(i) == pos):
                if len(ids) > 1 and any(keep(i) for i in ids):
                    ids = [i for i in ids if keep(i)]
            return ids

        hits = narrow(self._skater_index[1].get(util_norm(name), []))
        if len(hits) == 1 or (hits and self.player_team.get(hits[0]) == team):
            return hits[0]
        last = util_norm(name.split()[-1])
        mine = narrow([pid for pid in self.recent.get(team, {})
                       if util_norm((self.player_names.get(pid) or " ").split()[-1]) == last])
        return mine[0] if len(mine) == 1 else (hits[0] if hits else None)

    def lineup_shift(self, g: dict) -> float:
        """Log change in the home team's goals (the away team's change is the opposite)."""
        if not self.values:
            return 0.0
        dh = self.lineup_delta(g["home"], self.tonight_skaters(g, "home"))
        da = self.lineup_delta(g["away"], self.tonight_skaters(g, "away"))
        return LINEUP_SCALE * (dh - da)

    def usual_lineup_shift(self, g: dict) -> float:
        """lineup_shift with each team's recent regulars in place of tonight's skaters."""
        return LINEUP_SCALE * (self.lineup_delta(g["home"], None) - self.lineup_delta(g["away"], None))

    def lineup_effects(self, g: dict) -> dict[str, float]:
        """What each team's lineup tonight is worth vs. its usual lineup, in win chance for
        that team (the other team's lineup held at its usual). "Usual" here is the recent
        regulars: the model's long-memory lineup is a baseline that the team ratings
        offset, and only the gap from the recent regulars is about tonight."""
        p = self.p
        o = lambda lh, la: outcome(lh, la, p.tie_boost, p.ot_skill, p.ot_home)["home"]
        lam_h, lam_a = self.rates(g, lineups="usual")
        base = o(lam_h, lam_a)
        out = {}
        for side, sign in (("home", 1), ("away", -1)):
            skaters = self.tonight_skaters(g, side)
            d = self.lineup_delta(g[side], skaters) - self.lineup_delta(g[side], None) if skaters else 0.0
            k = math.exp(LINEUP_SCALE * d * sign)
            out[side] = (o(lam_h * k, lam_a / k) - base) * sign
        return out

    def missing(self, g: dict, side: str, min_share: float = 0.5) -> list[dict]:
        """Usual skaters not in tonight's lineup, most valuable first. now_with: the team a
        traded skater has dressed for since (he still counts against the usual lineup: the
        team's ratings were earned with him, and dropping him tested worse, 15 Dec 2026)."""
        skaters = self.tonight_skaters(g, side)
        if not skaters:
            return []
        tonight = set(skaters)
        out = []
        for pid, share in self.usual_lineup(g[side]).items():
            if share >= min_share and pid not in tonight:
                moved = self.player_team.get(pid, g[side])
                out.append({"id": pid, "name": self.player_names.get(pid), "share": round(share, 2),
                            "value": self.value(pid), "now_with": moved if moved != g[side] else None})
        return sorted(out, key=lambda x: -x["value"])

    # ----- goalies -----

    def g_rating(self, gid: int | None) -> float:
        p = self.p
        if gid is None or gid not in self.faced:
            return p.g_new
        return (self.saved[gid] + p.g_new * p.g_prior) / (self.faced[gid] + p.g_prior)

    def usual(self, team: str, current_only: bool = False) -> list[tuple[int, float]]:
        """The team's recent starters and their share of starts (ignoring anyone under 5%).
        current_only: leave out goalies who have since played for another team (traded or
        claimed), for the question "who might start tonight". The comparison point for goalie
        quality (usual_rating) keeps them: the team ratings were learned against it, and
        dropping them tested slightly worse (15 Dec 2026)."""
        u = self.usage.get(team) or {}
        if current_only:
            u = {gid: w for gid, w in u.items() if self.goalie_team.get(gid, team) == team}
        tot = sum(u.values())
        if not tot:
            return []
        out = [(gid, w / tot) for gid, w in u.items() if w / tot >= 0.05]
        s = sum(w for _, w in out)
        return [(gid, w / s) for gid, w in sorted(out, key=lambda x: -x[1])]

    def usual_rating(self, team: str) -> float:
        u = self.usual(team)
        return sum(w * self.g_rating(gid) for gid, w in u) if u else self.p.g_new

    def scenarios(self, g: dict, side: str) -> list[tuple[int | None, float]]:
        """Possible starters for one side and how likely each is."""
        team = g[side]
        actual = [x["id"] for x in (g.get("goalies") or {}).get(side, []) if x["started"]]
        if actual:
            return [(actual[0], 1.0)]
        rep = (g.get("starters") or {}).get(side)
        others = self.usual(team, current_only=True)
        if not rep:
            return others or [(None, 1.0)]
        gid = rep.get("id")
        if gid is None:
            gid = self.find_goalie(rep.get("name"), team)
        if gid is None:
            gid = NEW_GOALIE
        conf = rep.get("p", 1.0)
        rest = [(o, w) for o, w in others if o != gid]
        if conf >= 1.0 or not rest:
            return [(gid, 1.0)]
        tot = sum(w for _, w in rest)
        return [(gid, conf)] + [(o, (1 - conf) * w / tot) for o, w in rest]

    def goalie_shift(self, team: str, gid: int | None) -> float:
        """Log change in goals against with this goalie in net vs. the team's usual."""
        if gid is None:
            return 0.0
        return -self.p.g_weight * (self.g_rating(gid) - self.usual_rating(team))

    def rates(self, g: dict, home_gid=..., away_gid=..., lineups: bool | str = True) -> tuple[float, float]:
        """lineups: True = tonight's skaters, "usual" = each team's recent regulars,
        False = no lineup term (the team ratings alone)."""
        lam_h, lam_a = super().rates(g)
        if home_gid is ...:
            home_gid = _expected_gid(self.scenarios(g, "home"))
        if away_gid is ...:
            away_gid = _expected_gid(self.scenarios(g, "away"))
        # the home goalie changes the away team's goals, and vice versa
        lam_h *= math.exp(self.goalie_shift(g["away"], away_gid))
        lam_a *= math.exp(self.goalie_shift(g["home"], home_gid))
        if lineups:
            shift = self.lineup_shift(g) if lineups is True else self.usual_lineup_shift(g)
            lam_h, lam_a = lam_h * math.exp(shift), lam_a * math.exp(-shift)
        return lam_h, lam_a

    def predict(self, g: dict) -> dict:
        sh, sa = self.scenarios(g, "home"), self.scenarios(g, "away")
        playoffs = g.get("game_type") == 3
        mix = {k: 0.0 for k in ("home", "home_reg", "away_reg", "ot", "home_ot", "lam_home", "lam_away",
                                "log_ratio")}
        cases = []
        for hg, hw in sh:
            for ag, aw in sa:
                lam_h, lam_a = self.rates(g, hg, ag)
                o = outcome(lam_h, lam_a, self.p.tie_boost, self.p.ot_skill, self.p.ot_home, playoffs)
                o.update(lam_home=lam_h, lam_away=lam_a)
                w = hw * aw
                for k in mix:
                    mix[k] += w * o[k]
                cases.append({"home_goalie": hg, "away_goalie": ag, "weight": w, "p_home": o["home"]})
        # what tonight's goalies are worth: the win chance vs. both teams' usual goaltending
        lam_h, lam_a = TeamModel.rates(self, g)
        shift = self.lineup_shift(g)
        o = lambda lh, la: outcome(lh, la, self.p.tie_boost, self.p.ot_skill, self.p.ot_home, playoffs)["home"]
        mix.update(cases=cases, p_home_usual_goalies=o(lam_h * math.exp(shift), lam_a * math.exp(-shift)),
                   p_home_usual_lineups=sum(c["weight"] * o(*self.rates(g, c["home_goalie"], c["away_goalie"], "usual"))
                                            for c in cases))
        return mix

    def find_goalie(self, name: str | None, team: str) -> int | None:
        """NHL id for a goalie named in a report (Daily Faceoff's spelling can differ a
        little): exact name first, preferring this team's goalies, then last name among
        this team's recent goalies. None: never seen in the NHL (a call-up)."""
        if not name:
            return None
        want = util_norm(name)
        hits = [gid for gid, n in self.names.items() if util_norm(n) == want]
        if hits:
            mine = [gid for gid in hits if self.goalie_team.get(gid) == team]
            return (mine or hits)[0]
        last = util_norm(name.split()[-1])
        mine = [gid for gid in self.usage.get(team, {}) if util_norm((self.names.get(gid) or " ").split()[-1]) == last]
        return mine[0] if len(mine) == 1 else None

    def goalie_effects(self, g: dict) -> dict[str, float]:
        """What each team's likely goalie is worth, in win chance for that team, compared
        with the team's usual goaltending (the other side's goalie and both lineups held at
        their usual, so this is the goalie alone; lineup_effects has the skaters)."""
        p = self.p
        lam_h, lam_a = self.rates(g, None, None, lineups="usual")
        base = outcome(lam_h, lam_a, p.tie_boost, p.ot_skill, p.ot_home)["home"]
        out = {}
        for side in ("home", "away"):
            win = 0.0
            for gid, w in self.scenarios(g, side):
                lh, la = (self.rates(g, gid, None, lineups="usual") if side == "home"
                          else self.rates(g, None, gid, lineups="usual"))
                win += w * outcome(lh, la, p.tie_boost, p.ot_skill, p.ot_home)["home"]
            out[side] = (win - base) if side == "home" else (base - win)
        return out

    def goalie_info(self, gid: int | None, team: str) -> dict:
        if gid is None:
            return {"id": None}
        return {"id": gid, "name": self.names.get(gid), "rating": self.g_rating(gid),
                "usual": self.usual_rating(team), "games": self.games_in_net.get(gid, 0),
                "faced": self.faced.get(gid, 0.0)}

    def update(self, g: dict) -> None:
        super().update(g)  # team ratings learn net of tonight's goalies and lineups (rates() includes them)
        if g["home_score"] is not None and g.get("lineups"):
            for side in ("home", "away"):
                team = g[side]
                for memory, fade in ((self.dressed, self.p.l_usage), (self.recent, RECENT_USAGE)):
                    d = memory.setdefault(team, {})
                    for k in list(d):
                        d[k] *= fade
                        if d[k] < 0.01:
                            del d[k]
                    for pid, _, _ in g["lineups"][side]:
                        d[pid] = d.get(pid, 0.0) + 1.0
                for pid, name, pos in g["lineups"][side]:
                    self.player_team[pid] = team
                    self.player_pos[pid] = pos
                    if name:
                        self.player_names[pid] = name
        gl = g.get("goalies")
        if not gl or g["home_score"] is None:
            return
        p = self.p
        for side in ("home", "away"):
            team = g[side]
            u = self.usage.setdefault(team, {})
            for k in list(u):
                u[k] *= p.g_usage
            for x in gl[side]:
                gid = x["id"]
                if x["name"]:
                    self.names[gid] = x["name"]
                self.goalie_team[gid] = team
                if x["started"]:
                    u[gid] = u.get(gid, 0.0) + 1.0
                    self.games_in_net[gid] = self.games_in_net.get(gid, 0) + 1
                if x["xga"] is None:  # MoneyPuck hasn't published this game yet
                    continue
                fade = math.exp(-x["xga"] / p.g_memory)
                self.saved[gid] = self.saved.get(gid, 0.0) * fade + (x["xga"] - x["ga"])
                self.faced[gid] = self.faced.get(gid, 0.0) * fade + x["xga"]


def util_norm(name: str) -> str:
    from .util import norm_name
    return norm_name(name)


def _expected_gid(cases):
    """For learning: the most likely starter (finished games have exactly one)."""
    return max(cases, key=lambda c: c[1])[0] if cases else None


@dataclass
class EloParams:
    k: float = 6.0
    home: float = 50.0   # Elo points
    carry: float = 0.7


class Elo:
    """Results-only baseline: wins and losses (with margin), nothing else."""
    name = "elo"

    def __init__(self, params: EloParams | None = None):
        self.p = params or EloParams()
        self.r: dict[str, float] = {}
        self.season: int | None = None

    def _team(self, t: str) -> float:
        if t not in self.r:
            src = CARRIES_OVER_FROM.get(t)
            self.r[t] = self.r.get(src, 1500.0) if src else 1500.0
        return self.r[t]

    def new_season(self, season: int) -> None:
        self.season = season
        for t in self.r:
            self.r[t] = 1500 + (self.r[t] - 1500) * self.p.carry

    def predict(self, g: dict) -> dict:
        diff = self._team(g["home"]) + self.p.home - self._team(g["away"])
        return {"home": 1 / (1 + 10 ** (-diff / 400))}

    def update(self, g: dict) -> None:
        if g["home_score"] is None or g["home_score"] == g["away_score"]:
            return
        p_home = self.predict(g)["home"]
        home_won = g["home_score"] > g["away_score"]
        margin = abs(g["home_score"] - g["away_score"])
        diff = self.r[g["home"]] + self.p.home - self.r[g["away"]]
        winner_diff = diff if home_won else -diff
        mult = (0.6686 * math.log(margin) + 0.8048) * 2.05 / (winner_diff * 0.001 + 2.05)
        delta = self.p.k * mult * ((1.0 if home_won else 0.0) - p_home)
        self.r[g["home"]] += delta
        self.r[g["away"]] -= delta


def load_games(conn, first_season: int = 20152016) -> list[dict]:
    """Regular-season and playoff games in date order, with model inputs and results.
    home_b2b / away_b2b: the team also played the day before (from the schedule, so it
    is known in advance)."""
    rows = conn.execute(
        """SELECT g.game_id, g.season, g.game_type, g.game_date, g.start_utc, g.home, g.away,
                  g.state, g.home_score, g.away_score, g.last_period_type,
                  s.home_xg, s.away_xg, s.home_g, s.away_g
           FROM games g LEFT JOIN game_stats s USING (game_id)
           WHERE g.game_type IN (2, 3) AND g.season >= ? AND g.game_date IS NOT NULL
           ORDER BY g.game_date, g.start_utc, g.game_id""", (first_season,)).fetchall()
    goalies: dict[int, dict[str, list]] = {}
    for r in conn.execute(
            """SELECT x.game_id, x.side, x.goalie_id, x.goalie, x.started, x.xga, x.ga
               FROM goalie_games x JOIN games g USING (game_id) WHERE g.season >= ?""", (first_season,)):
        goalies.setdefault(r["game_id"], {"home": [], "away": []})[r["side"]].append(
            {"id": r["goalie_id"], "name": r["goalie"], "started": r["started"], "xga": r["xga"], "ga": r["ga"]})
    lineups: dict[int, dict[str, list]] = {}
    for r in conn.execute(
            """SELECT x.game_id, x.side, x.player_id, x.name, x.position FROM game_skaters x
               JOIN games g USING (game_id) WHERE g.season >= ?""", (first_season,)):
        lineups.setdefault(r["game_id"], {"home": [], "away": []})[r["side"]].append(
            (r["player_id"], r["name"], "D" if r["position"] == "D" else "F"))
    games, last_played = [], {}
    for r in rows:
        g = dict(r)
        g["goalies"] = goalies.get(g["game_id"])  # who played in goal (finished games only)
        g["lineups"] = lineups.get(g["game_id"])  # skaters: who dressed, or the projected lineup
        g["starters"] = None  # filled in for upcoming games from goalie reports (predict.py)
        done = g["state"] in ("OFF", "FINAL") and g["home_score"] is not None
        if not done:
            for k in ("home_score", "away_score", "last_period_type"):
                g[k] = None
            g["goalies"] = g["lineups"] = None
        prev_day = _day_before(g["game_date"])
        g["home_b2b"] = int(last_played.get(g["home"]) == prev_day)
        g["away_b2b"] = int(last_played.get(g["away"]) == prev_day)
        if g["state"] not in ("PPD", "CNCL"):  # a postponed game doesn't tire anyone
            last_played[g["home"]] = last_played[g["away"]] = g["game_date"]
        games.append(g)
    return games


def _day_before(d: str) -> str:
    return (date.fromisoformat(d) - timedelta(days=1)).isoformat()


def walk(games: list[dict], models: list):
    """Yield (game, {model name: prediction}) for every game, in date order. Each
    prediction uses only results from earlier dates; games without a result yet (upcoming
    ones) are predicted but teach the models nothing."""
    i = 0
    while i < len(games):
        day = games[i]["game_date"]
        j = i
        while j < len(games) and games[j]["game_date"] == day:
            j += 1
        batch = games[i:j]
        for m in models:
            if m.season != batch[0]["season"]:
                m.new_season(batch[0]["season"])
        for g in batch:
            yield g, {m.name: m.predict(g) for m in models}
        for g in batch:
            for m in models:
                m.update(g)
        i = j
