"""NHL EDGE tracking stats (api-web.nhle.com/v1/edge/...): skating speed and distance, shot
speed and location, zone time. Free and undocumented, like the rest of the NHL's feed.

Every team number is a season total up to the moment it's read, with no dates, so EDGE keeps no
history of its own. The app saves a copy each morning (jobs.snapshot_edge); the difference
between two days is what those days' games added. See EDGE.md for why."""

DETAIL = "team-detail"
ZONES = "team-zone-time-details"
KINDS = (DETAIL, ZONES)

# The NHL has changed units between seasons (shot-attempt differential went from about ±0.15
# to about ±4 per game in 2025-26), so these are stored as the NHL gives them, never mixed
# across seasons without standardising first.
COLUMNS = ("bursts_20", "bursts_22", "speed_max", "distance", "shots_90", "shot_speed_max",
           "shots", "shots_high", "shooting_pct",
           "oz_all", "nz_all", "dz_all", "oz_es", "nz_es", "dz_es",
           "oz_pp", "dz_pp", "oz_pk", "dz_pk", "sat_diff", "sog_diff")


def path(kind: str, team_id: int, season: int) -> str:
    return f"/edge/{kind}/{team_id}/{season}/2"   # 2: regular season


def team_ids(schedule_payload: dict) -> dict[str, int]:
    """NHL code -> the numeric id EDGE wants, from a /schedule/{day} week."""
    out = {}
    for day in schedule_payload.get("gameWeek") or []:
        for g in day.get("games") or []:
            for side in ("homeTeam", "awayTeam"):
                t = g.get(side) or {}
                if t.get("abbrev") and t.get("id"):
                    out[t["abbrev"]] = t["id"]
    return out


def _get(d, *keys):
    for k in keys:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d


def parse(detail: dict, zones: dict) -> dict:
    """One team's numbers from its two EDGE pages. Raises ValueError when the pages don't look
    like EDGE pages (an empty or changed answer), so a bad day is retried, not saved."""
    if "skatingSpeed" not in detail or "zoneTimeDetails" not in zones:
        raise ValueError("not an EDGE team page")
    sog = {r.get("locationCode"): r for r in detail.get("sogSummary") or []}
    zt = {r.get("strengthCode"): r for r in zones.get("zoneTimeDetails") or []}
    out = {
        "bursts_20": _get(detail, "skatingSpeed", "burstsOver20", "value"),
        "bursts_22": _get(detail, "skatingSpeed", "burstsOver22", "value"),
        "speed_max": _get(detail, "skatingSpeed", "speedMax", "imperial"),
        "distance": _get(detail, "distanceSkated", "total", "imperial"),
        "shots_90": _get(detail, "shotSpeed", "shotAttemptsOver90", "value"),
        "shot_speed_max": _get(detail, "shotSpeed", "topShotSpeed", "imperial"),
        "shots": _get(sog, "all", "shots"),
        "shots_high": _get(sog, "high", "shots"),
        "shooting_pct": _get(sog, "all", "shootingPctg"),
        "sat_diff": _get(zones, "shotDifferential", "shotAttemptDifferential"),
        "sog_diff": _get(zones, "shotDifferential", "sogDifferential"),
    }
    for code, strength in (("all", "all"), ("es", "es"), ("pp", "pp"), ("pk", "pk")):
        for zone, key in (("oz", "offensiveZonePctg"), ("nz", "neutralZonePctg"),
                          ("dz", "defensiveZonePctg")):
            col = f"{zone}_{code}"
            if col in COLUMNS:
                out[col] = _get(zt, strength, key)
    return {c: out.get(c) for c in COLUMNS}
