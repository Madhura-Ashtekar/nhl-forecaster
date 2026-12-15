"""Trust score (scope section 3f): how solid a pre-game win chance is, and why.

The win chance already averages over what we don't know (for example, both possible
starting goalies). Trust says how much it could still move before puck drop, and what
could move it. It never changes the win chance.

It covers starting goalies, projected lineups (game-time decisions, a key player who
has only just gone out) and the bookmakers.

Levels (scope 3f; starting points, to be checked once enough games are logged):
- High: the likely range is within ±3 points and nothing is flagged
- Medium: range within ±7 points and at most one flag
- Low: anything else

A team with few games this season is a note, not a flag: on 840 past early-season games
the % moved no more by puck drop and was no worse calibrated (TRUST_BACKTEST.md); the
model already allows for having little to go on.
"""
import json

GAP_FLAG = 0.08      # model and bookmakers this far apart gets flagged
FEW_STARTS = 10      # a starting goalie with fewer NHL starts than this
FEW_GAMES = 10       # a team with fewer games than this so far this season
MIN_CASE = 0.05      # scenarios less likely than this don't count toward the range
KEY_PLAYER = 0.01    # an absence costing at least this much win chance...
RECENT = 0.8         # ...of a skater who dressed for at least this share of recent games


def assess(pred: dict | None, market: dict | None, home: str, away: str) -> dict | None:
    """pred: a saved predictions row (M2, with its inputs). market: web.market() or None."""
    if not pred or not pred.get("inputs"):
        return None
    inputs = json.loads(pred["inputs"])
    if "goalies" not in inputs:
        return None
    p = pred["p_home"]
    teams = {"home": home, "away": away}
    flags, notes, what_if = [], [], []

    # starting goalies
    unconfirmed = [teams[s] for s in ("away", "home") if inputs["goalies"][s].get("status") != "confirmed"]
    if unconfirmed:
        flags.append(f"Starting goalie not confirmed: {', '.join(unconfirmed)}")
    for side in ("away", "home"):
        gl = inputs["goalies"][side]
        if gl.get("status") and gl.get("starts", 0) < FEW_STARTS:
            n = gl.get("starts", 0)
            flags.append(f"{gl['name']} ({teams[side]}) has only {n} NHL start{'' if n == 1 else 's'}")
        alt = _alternative(inputs, side)
        if alt and gl.get("status") != "confirmed":
            what_if.append({"team": teams[side], "goalie": alt["name"], "p_home": alt["p_home"]})

    # lineups
    lineups = inputs.get("lineups") or {}
    no_lineup = [teams[s] for s in ("away", "home") if lineups and not lineups.get(s, {}).get("projected")]
    if no_lineup:
        flags.append(f"No projected lineup for {', '.join(no_lineup)}")
    gtd = [f"{n} ({teams[s]})" for s in ("away", "home") for n in lineups.get(s, {}).get("gtd", [])]
    if gtd:
        flags.append(f"Game-time decision: {', '.join(gtd)}")
    fresh = [f"{x['name']} ({teams[s]})" for s in ("away", "home") for x in lineups.get(s, {}).get("missing", [])
             if x["share"] >= RECENT and x["pts"] >= KEY_PLAYER and not x.get("now_with")]
    if fresh:
        flags.append(f"Only just out of the lineup: {', '.join(fresh)}")

    # the rest
    for side in ("away", "home"):
        if inputs[side].get("games", FEW_GAMES) < FEW_GAMES:
            notes.append(f"{teams[side]} has played only {inputs[side]['games']} games this season "
                         "(the % already allows for it)")
    if market and abs(p - market["p_home"]) >= GAP_FLAG:
        flags.append(f"Model and bookmakers differ by {round(100 * abs(p - market['p_home']))} points")

    cases = [c["p_home"] for c in inputs.get("scenarios", []) if c["weight"] >= MIN_CASE]
    lo, hi = min(cases + [p]), max(cases + [p])
    return {"level": level(max(p - lo, hi - p), len(flags)), "low": lo, "high": hi, "flags": flags,
            "notes": notes, "what_if": what_if}


def level(half: float, n_flags: int) -> str:
    """half: how far the likely range reaches from the % (0.03 = 3 points)."""
    if half <= 0.03 and not n_flags:
        return "High"
    if half <= 0.07 and n_flags <= 1:
        return "Medium"
    return "Low"


def _alternative(inputs: dict, side: str) -> dict | None:
    """The most likely other starter for one side, and the home win chance if he starts
    (the other side's likely starter held fixed)."""
    gl = inputs["goalies"][side]
    cases = gl.get("cases") or []
    if len(cases) < 2:
        return None
    top, alt = cases[0], max(cases[1:], key=lambda c: c["p"])
    other = inputs["goalies"]["away" if side == "home" else "home"].get("cases") or [{"id": None}]
    key_me, key_other = f"{side}_goalie", f"{'away' if side == 'home' else 'home'}_goalie"
    for c in inputs.get("scenarios", []):
        if c[key_me] == alt["id"] and c[key_other] == other[0]["id"]:
            return {"name": alt.get("name") or "another goalie", "p_home": c["p_home"], "p": alt["p"]}
    return None
