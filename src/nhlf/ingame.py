"""A game as it unfolds, from the NHL play-by-play: score, clock, strength, penalties.

Used three ways: to learn how goals come in-game (live.py, from ~15,000 past games), to
replay a finished game, and to read a live game's feed every ~20 seconds.

Time is counted in seconds from the start of the game: period 1 is 0-1200, period 2
1200-2400, period 3 2400-3600, overtime from 3600.

Strength comes from the penalty calls, not just the feed's situation code, because the
code on a penalty event still shows the strength before the call, and because we need
to know when each penalty ends (power-play time left). Rules followed:
- A minor (2 min) ends early if the other team scores on the power play; a double minor
  (4 min) is two minors back to back; a major (5 min) never ends early.
- At most two players per team serve at once; a third penalty starts when one ends.
- Coincidental penalties (one each, same time, same length) at full strength play 4 on
  4; when more than one each, they cancel out with no effect on the ice.
"""
from dataclasses import dataclass, field

REG_SECONDS = 3600
PERIOD = 1200
STRENGTH_PENALTIES = {"MIN": 120, "BEN": 120, "MAJ": 300, "MAT": 300}


def game_seconds(period: int, time_in_period: str, period_seconds: int = PERIOD) -> int:
    m, s = time_in_period.split(":")
    return (period - 1) * period_seconds + int(m) * 60 + int(s) if period <= 3 else \
        REG_SECONDS + (period - 4) * period_seconds + int(m) * 60 + int(s)


def decode_situation(code: str | None) -> dict | None:
    """'1541' -> away goalie in, 5 away skaters, 4 home skaters, home goalie in."""
    if not code or len(str(code)) != 4 or not str(code).isdigit():
        return None
    c = str(code)
    return {"away_goalie": c[0] == "1", "away": int(c[1]), "home": int(c[2]), "home_goalie": c[3] == "1"}


@dataclass
class Penalty:
    side: str          # who is serving it
    start: int         # when it starts counting (may be later than the call if two are already in the box)
    length: int        # seconds
    minor_parts: int   # how many 2-minute parts that end on a goal against (2 for a double minor)
    called: int        # when it was called
    player: int | None = None
    cancelled: bool = False   # coincidental: served without an effect on the ice

    @property
    def end(self) -> int:
        return self.start + self.length


@dataclass
class State:
    t: int                       # seconds since puck drop
    period: int
    home_score: int = 0
    away_score: int = 0
    home_skaters: int = 5
    away_skaters: int = 5
    home_goalie: bool = True     # in net
    away_goalie: bool = True
    penalties: list = field(default_factory=list)   # active Penalty objects, both sides
    home_shots: int = 0          # shots on goal (incl. goals)
    away_shots: int = 0
    home_attempts: int = 0       # shot attempts: on goal, missed, blocked
    away_attempts: int = 0
    finished: bool = False

    @property
    def diff(self) -> int:
        return self.home_score - self.away_score

    def pp_left(self, side: str) -> int:
        """Seconds until the side that is short-handed gets its next skater back (0 if not short)."""
        mine = sorted(p.end for p in self.penalties if p.side == side and p.start <= self.t and not p.cancelled)
        return max(0, mine[0] - self.t) if mine else 0

    def segments(self) -> list[tuple[int, int, int]]:
        """Future strength while current penalties run: [(until, home skaters, away skaters)],
        assuming no more penalties and no goals."""
        out, t = [], self.t
        live = [p for p in self.penalties if not p.cancelled]
        ends = {p.end for p in live if p.end > self.t}
        starts = {p.start for p in live if p.start > self.t}
        for edge in sorted(set(ends) | set(starts)):
            h, a = self._skaters_at(t)
            if h != 5 or a != 5:
                out.append((edge, h, a))
            t = edge
        return out

    def _skaters_at(self, t: int) -> tuple[int, int]:
        base = 3 if self.period > 3 and REG_OT_3V3 else 5
        n = {"home": 0, "away": 0}
        for p in self.penalties:
            if p.start <= t < p.end and not p.cancelled:
                n[p.side] += 1
        return max(3, base - min(2, n["home"])), max(3, base - min(2, n["away"]))


REG_OT_3V3 = True


class Tracker:
    """Feed it the play-by-play events in order; it keeps the State current."""

    def __init__(self, home_id: int, playoffs: bool = False):
        self.home_id = home_id
        self.playoffs = playoffs
        self.state = State(t=0, period=1)
        self.served: list[Penalty] = []     # finished penalties, for the record

    def side(self, team_id) -> str:
        return "home" if team_id == self.home_id else "away"

    def advance(self, t: int) -> None:
        s = self.state
        s.t = max(s.t, t)
        for p in list(s.penalties):
            if p.end <= s.t:
                s.penalties.remove(p)
                self.served.append(p)
        self._refresh_strength()

    def _refresh_strength(self) -> None:
        s = self.state
        h, a = s._skaters_at(s.t)
        s.home_skaters, s.away_skaters = h, a

    def _queue_start(self, side: str, t: int) -> int:
        """A third penalty waits until one of the two being served ends."""
        serving = sorted(p.end for p in self.state.penalties if p.side == side and not p.cancelled and p.end > t)
        return t if len(serving) < 2 else serving[len(serving) - 2]

    def play(self, ev: dict) -> dict | None:
        """Apply one event. Returns a short description for goals, penalties and goalie pulls."""
        kind = ev["typeDescKey"]
        per = ev["periodDescriptor"]["number"]
        if per >= 5 and not self.playoffs:
            return None  # shootout
        t = game_seconds(per, ev["timeInPeriod"], PERIOD if per <= 3 or self.playoffs else 300)
        s = self.state
        s.period = per
        self.advance(t)
        det = ev.get("details") or {}
        side = self.side(det.get("eventOwnerTeamId"))
        sit = decode_situation(ev.get("situationCode"))
        note = None
        if sit:
            pulled_before = (s.home_goalie, s.away_goalie)
            s.home_goalie, s.away_goalie = sit["home_goalie"], sit["away_goalie"]
            for sd, was, now in (("home", pulled_before[0], s.home_goalie), ("away", pulled_before[1], s.away_goalie)):
                if was and not now and kind not in ("penalty", "delayed-penalty"):
                    lead = s.diff if sd == "home" else -s.diff
                    note = {"type": "pull", "side": sd, "t": t, "trailing": lead < 0}
        if kind in ("shot-on-goal", "goal"):
            setattr(s, f"{side}_shots", getattr(s, f"{side}_shots") + 1)
        if kind in ("shot-on-goal", "goal", "missed-shot", "blocked-shot"):
            # a blocked shot's owner is the blocking team
            shooter = side if kind != "blocked-shot" else ("away" if side == "home" else "home")
            setattr(s, f"{shooter}_attempts", getattr(s, f"{shooter}_attempts") + 1)
        if kind == "goal":
            s.home_score = det.get("homeScore", s.home_score + (side == "home"))
            s.away_score = det.get("awayScore", s.away_score + (side == "away"))
            other = "away" if side == "home" else "home"
            mine, theirs = s._skaters_at(t) if side == "home" else s._skaters_at(t)[::-1]
            if theirs < mine:  # power-play goal: the earliest-ending minor part of the other side ends
                minors = sorted((p for p in s.penalties
                                 if p.side == other and p.minor_parts and p.start <= t and not p.cancelled),
                                key=lambda p: p.end)
                if minors:
                    p = minors[0]
                    if p.minor_parts == 2 and p.end - t > 120:
                        p.length = t - p.start + 120   # first half of a double minor ends now
                        p.minor_parts = 1
                    else:
                        s.penalties.remove(p)
                        p.length = t - p.start
                        self.served.append(p)
            self._refresh_strength()
            note = {"type": "goal", "side": side, "t": t, "home": s.home_score, "away": s.away_score,
                    "strength": f"{mine}v{theirs}", "empty_net": not (s.away_goalie if side == "home" else s.home_goalie)}
        elif kind == "penalty":
            code = det.get("typeCode")
            length = STRENGTH_PENALTIES.get(code)
            if code == "MIN" and det.get("duration") == 4:
                length = 240
            if length:
                parts = 0 if code in ("MAJ", "MAT") else (2 if length == 240 else 1)
                p = Penalty(side=side, start=self._queue_start(side, t), length=length, minor_parts=parts, called=t,
                            player=det.get("committedByPlayerId"))
                s.penalties.append(p)
                self._coincidental(t)
                self._refresh_strength()
                note = {"type": "penalty", "side": side, "t": t, "minutes": length // 60,
                        "desc": det.get("descKey"), "player": det.get("committedByPlayerId")}
        elif kind in ("period-end",):
            self.advance(t)
        elif kind == "game-end":
            s.finished = True
        return note

    def _coincidental(self, t: int) -> None:
        """Penalties called at the same moment: pair them off across the two teams by length."""
        s = self.state
        now = [p for p in s.penalties if p.called == t]
        for length in {p.length for p in now}:
            home = [p for p in now if p.side == "home" and p.length == length]
            away = [p for p in now if p.side == "away" and p.length == length]
            pairs = min(len(home), len(away))
            if not pairs:
                continue
            others = [p for p in s.penalties if p.called != t]
            full_strength = not others
            if pairs == 1 and full_strength and length == 120 and len(home) == len(away) == 1:
                continue  # 4 on 4
            for p in home[:pairs] + away[:pairs]:
                p.cancelled = True


def replay(pbp: dict):
    """Yield (event, note, state) for every event of a game, in order."""
    tr = Tracker(pbp["homeTeam"]["id"], playoffs=pbp.get("gameType") == 3)
    for ev in pbp.get("plays", []):
        note = tr.play(ev)
        yield ev, note, tr.state


def extract(pbp: dict) -> dict | None:
    """What the live model learns from and is tested on, for one finished game.

    - segments: [t0, t1, diff, home skaters, away skaters, home goalie in, away goalie in],
      split whenever any of these changes (regulation only)
    - goals: [t, side (1 home, 0 away), the same state just before the goal]
    - snapshots: the state at the start of every minute of regulation:
      [t, diff, home goalie in, away goalie in, future strength segments, home shots,
      away shots, home attempts, away attempts]
    - result: home won (overtime and shootouts included), regulation diff
    """
    if not pbp.get("plays"):
        return None
    tr = Tracker(pbp["homeTeam"]["id"], playoffs=pbp.get("gameType") == 3)
    s = tr.state
    segs, goals, snaps = [], [], []
    last = 0
    next_snap = 0

    def key():
        return [s.diff, s.home_skaters, s.away_skaters, int(s.home_goalie), int(s.away_goalie)]

    def add(t0, t1):
        if t1 <= t0:
            return
        k = key()
        if segs and segs[-1][1] == t0 and segs[-1][2:] == k:
            segs[-1][1] = t1
        else:
            segs.append([t0, t1] + k)

    def snap_until(t):
        nonlocal next_snap
        while next_snap < min(t, REG_SECONDS):
            snaps.append([next_snap, s.diff, int(s.home_goalie), int(s.away_goalie),
                          [list(x) for x in State.segments(_at(s, next_snap))],
                          s.home_shots, s.away_shots, s.home_attempts, s.away_attempts])
            next_snap += 60

    for ev in pbp["plays"]:
        per = ev["periodDescriptor"]["number"]
        if per > 3:
            break
        t = min(game_seconds(per, ev["timeInPeriod"]), REG_SECONDS)
        # penalty ends between events: split there
        for e in sorted({p.end for p in s.penalties if last < p.end < t}):
            snap_until(e)
            add(last, e)
            tr.advance(e)
            last = e
        snap_until(t)
        add(last, t)
        last = t
        before = [t] + key()
        sit = decode_situation(ev.get("situationCode")) if ev["typeDescKey"] == "goal" else None
        if sit:  # the goal's own situation code says which nets were empty when it went in
            before[4], before[5] = int(sit["home_goalie"]), int(sit["away_goalie"])
        note = tr.play(ev)
        if note and note["type"] == "goal":
            goals.append([t, 1 if note["side"] == "home" else 0] + before[1:])
    snap_until(REG_SECONDS)
    add(last, REG_SECONDS)
    hs, as_ = pbp["homeTeam"].get("score"), pbp["awayTeam"].get("score")
    if hs is None or as_ is None or hs == as_:
        return None
    reg_diff = sum(1 if g[1] else -1 for g in goals)
    return {"game_id": pbp["id"], "season": pbp.get("season"), "game_type": pbp.get("gameType"),
            "home_won": int(hs > as_), "reg_diff": reg_diff, "segments": segs, "goals": goals, "snapshots": snaps}


def _at(s: State, t: int) -> State:
    """The same state viewed at an earlier moment t (for snapshots between events)."""
    v = State(t=t, period=s.period, penalties=s.penalties)
    return v


EXTRACT_VERSION = 2


def history(pbp_root, cache_path) -> list[dict]:
    """extract() for every saved game feed, cached (re-read only new files)."""
    import gzip
    import json
    from pathlib import Path
    cache = {}
    cache_path = Path(cache_path)
    if cache_path.exists():
        data = json.loads(gzip.decompress(cache_path.read_bytes()))
        if data.get("version") == EXTRACT_VERSION:
            cache = data["games"]
    changed = False
    for f in sorted(Path(pbp_root).rglob("*.json.gz")):
        key = f.name.split(".")[0]
        if key in cache:
            continue
        try:
            cache[key] = extract(json.loads(gzip.decompress(f.read_bytes())))
        except (ValueError, KeyError, TypeError):
            cache[key] = None
        changed = True
    if changed:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_suffix(".tmp")
        tmp.write_bytes(gzip.compress(json.dumps({"version": EXTRACT_VERSION, "games": cache}).encode(), 5))
        tmp.replace(cache_path)
    return [g for g in cache.values() if g]
