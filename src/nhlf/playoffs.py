"""The real playoff bracket, read from the games table (scope M6).

Playoff games (game type 3) come in with the schedule like any other game. Teams meet at
most once per playoffs, so each pair of teams is one series: its score is the games each
side has won, home ice belongs to the team at home in game 1, and its round is how many
series each team had played before it. The bracket's shape (which series feed which)
follows from the divisions: each conference's two halves are its two divisions, by the
division of the team with home ice in each first-round series.
"""
from collections import defaultdict

ROUND_NAMES = {1: "First round", 2: "Second round", 3: "Conference final", 4: "Stanley Cup Final"}
NEXT = {1: "p_round2", 2: "p_conf_final", 3: "p_final", 4: "p_cup"}   # winning a round-k series


def series(games: list[dict]) -> list[dict]:
    """Every series in these playoff games (one season's), in the order they started.
    games: dicts with home, away, game_date, game_id, home_score, away_score (None if not played)."""
    by_pair: dict[frozenset, list[dict]] = defaultdict(list)
    for g in games:
        by_pair[frozenset((g["home"], g["away"]))].append(g)
    out = []
    for gs in by_pair.values():
        gs.sort(key=lambda g: (g["game_date"], g["game_id"]))
        hi, lo = gs[0]["home"], gs[0]["away"]
        wins = {hi: 0, lo: 0}
        for g in gs:
            if g["home_score"] is not None and g["away_score"] is not None:
                wins[g["home"] if g["home_score"] > g["away_score"] else g["away"]] += 1
        winner = hi if wins[hi] == 4 else lo if wins[lo] == 4 else None
        out.append({"hi": hi, "lo": lo, "wins_hi": wins[hi], "wins_lo": wins[lo], "winner": winner,
                    "start": gs[0]["game_date"], "first_id": gs[0]["game_id"], "games": len(gs)})
    out.sort(key=lambda s: (s["start"], s["first_id"]))
    seen: dict[str, int] = defaultdict(int)   # series each team has started
    for s in out:
        s["round"] = max(seen[s["hi"]], seen[s["lo"]]) + 1
        seen[s["hi"]] += 1
        seen[s["lo"]] += 1
    return out


def first_round(sr: list[dict], divisions: dict[str, tuple[str, str]]) -> dict[str, list[tuple[str, str]]]:
    """Conference -> its four first-round series as (home ice, other), in bracket order:
    the two series of one division's half, then the other's. Only conferences whose four
    first-round series have all started."""
    out = {}
    r1 = [s for s in sr if s["round"] == 1]
    for conf in sorted({c for _, c in divisions.values()}):
        mine = [s for s in r1 if divisions.get(s["hi"], ("", ""))[1] == conf]
        if len(mine) != 4:
            continue
        halves = defaultdict(list)
        for s in mine:
            halves[divisions[s["hi"]][0]].append((s["hi"], s["lo"]))
        if len(halves) != 2 or any(len(v) != 2 for v in halves.values()):
            continue
        out[conf] = [p for d in sorted(halves) for p in halves[d]]
    return out


def from_db(conn, season: int, before: str | None = None) -> list[dict]:
    """The season's playoff series; with `before` (an ET date), only games before it count
    (a replay must not learn who advanced from the schedule of the next round)."""
    rows = [dict(r) for r in conn.execute(
        "SELECT game_id, game_date, home, away, home_score, away_score, state FROM games "
        "WHERE season = ? AND game_type = 3 ORDER BY game_date, game_id", (season,))]
    for r in rows:  # a game still being played has its current score saved: it isn't a win yet
        if r.pop("state") not in ("OFF", "FINAL"):
            r["home_score"] = r["away_score"] = None
    if before:
        rows = [r for r in rows if r["game_date"] < before]
    return series(rows)
