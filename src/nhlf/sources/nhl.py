"""The NHL's own feed (api-web.nhle.com). Free, unofficial and undocumented: it can change
without notice, so every reader here is defensive about missing fields."""
from pathlib import Path

from .. import config


def url(path: str) -> str:
    return f"{config.NHL_API}{path}"


def pbp_url(game_id: int) -> str:
    return url(f"/gamecenter/{game_id}/play-by-play")


def pbp_path(season: int, game_id: int) -> Path:
    """Where a finished game's full play-by-play is kept."""
    return config.HISTORY_DIR / "nhl" / "pbp" / str(season) / f"{game_id}.json.gz"


def _text(v):
    return v.get("default") if isinstance(v, dict) else v


# The NHL leaves gameState alone ("FUT") when a game is postponed, suspended or cancelled
# and says so in gameScheduleState instead; the app keeps one state per game.
OFF_SCHEDULE = ("PPD", "SUSP", "CNCL")


def _game_row(g: dict, game_date: str | None) -> dict:
    away, home = g.get("awayTeam") or {}, g.get("homeTeam") or {}
    state = g.get("gameState")
    if g.get("gameScheduleState") in OFF_SCHEDULE and state not in ("OFF", "FINAL"):
        state = g["gameScheduleState"]
    clock = g.get("clock") or {}
    period = (g.get("periodDescriptor") or {}).get("number") or g.get("period")
    return {
        "game_id": g["id"],
        "season": g.get("season"),
        "game_type": g.get("gameType"),
        "game_date": game_date or g.get("gameDate"),
        "start_utc": g.get("startTimeUTC"),
        "away": away.get("abbrev"),
        "home": home.get("abbrev"),
        "state": state,
        "away_score": away.get("score"),
        "home_score": home.get("score"),
        "period": period,
        "clock": clock.get("timeRemaining"),
        "last_period_type": (g.get("gameOutcome") or {}).get("lastPeriodType"),
    }


def parse_schedule_games(payload: dict) -> list[dict]:
    """/schedule/{date}: a week of games."""
    return [_game_row(g, day.get("date"))
            for day in payload.get("gameWeek") or []
            for g in day.get("games") or []]


def parse_score_games(payload: dict) -> list[dict]:
    """/score/{date}: one day of games, with scores and the clock while live."""
    return [_game_row(g, g.get("gameDate")) for g in payload.get("games") or []]


def parse_odds(payload: dict) -> tuple[dict, list[dict]]:
    """/partner-game/{country}/now: the betting partner's current prices for today's games."""
    partner = payload.get("bettingPartner")
    meta = {
        "odds_date": payload.get("currentOddsDate"),
        "partner": partner.get("name") if isinstance(partner, dict) else partner,
    }
    rows = []
    for g in payload.get("games") or []:
        for side in ("away", "home"):
            team = g.get(f"{side}Team") or {}
            for o in team.get("odds") or []:
                rows.append({
                    "game_id": g["gameId"],
                    "side": side,
                    "team": team.get("abbrev"),
                    "market": o.get("description"),
                    "qualifier": o.get("qualifier") or "",
                    "value": o.get("value"),
                })
    return meta, rows


def parse_standings(payload: dict) -> list[dict]:
    out = []
    for t in payload.get("standings") or []:
        out.append({
            "team": _text(t.get("teamAbbrev")),
            "name": _text(t.get("teamName")),
            "games_played": t.get("gamesPlayed"),
            "wins": t.get("wins"),
            "losses": t.get("losses"),
            "ot_losses": t.get("otLosses"),
            "points": t.get("points"),
            "regulation_wins": t.get("regulationWins"),
            "regulation_plus_ot_wins": t.get("regulationPlusOtWins"),
            "goals_for": t.get("goalFor"),
            "goals_against": t.get("goalAgainst"),
            "division": t.get("divisionName"),
            "conference": t.get("conferenceName"),
            "division_rank": t.get("divisionSequence"),
            "conference_rank": t.get("conferenceSequence"),
            "wildcard_rank": t.get("wildcardSequence"),
            "league_rank": t.get("leagueSequence"),
        })
    return out


def regulation_goals(pbp: dict) -> tuple[int, int]:
    """(home, away) goals in regulation, not counting empty-net goals. Same rules as
    moneypuck.parse_shots, for games MoneyPuck hasn't published yet."""
    home_id = pbp["homeTeam"]["id"]
    home = away = 0
    for p in pbp.get("plays", []):
        if p.get("typeDescKey") != "goal" or p["periodDescriptor"]["number"] > 3:
            continue
        code = str(p.get("situationCode") or "1551").zfill(4)  # away goalie, away sk, home sk, home goalie
        if p["details"].get("eventOwnerTeamId") == home_id:
            home += code[0] != "0"
        else:
            away += code[3] != "0"
    return home, away


def goalie_games(pbp: dict) -> list[dict]:
    """Each goalie who faced a shot: the side he played for, whether he started (in net
    for his team's first shot against) and goals allowed. Regulation only, no empty-net
    goals. No expected goals: those come from MoneyPuck once it publishes the game."""
    home_id = pbp["homeTeam"]["id"]
    names = {r["playerId"]: f'{r["firstName"]["default"]} {r["lastName"]["default"]}'
             for r in pbp.get("rosterSpots", []) if r.get("positionCode") == "G"}
    seen: dict[tuple[str, int], dict] = {}
    order = 0
    for p in pbp.get("plays", []):
        if p.get("typeDescKey") not in ("shot-on-goal", "missed-shot", "goal"):
            continue
        if p["periodDescriptor"]["number"] > 3:
            continue
        det = p.get("details", {})
        gk = det.get("goalieInNetId")
        if not gk:
            continue  # empty net
        side = "away" if det.get("eventOwnerTeamId") == home_id else "home"
        s = seen.setdefault((side, gk), {"first": order, "ga": 0})
        s["ga"] += p["typeDescKey"] == "goal"
        order += 1
    first = {}
    for (side, gk), s in seen.items():
        if side not in first or s["first"] < seen[(side, first[side])]["first"]:
            first[side] = gk
    return [{"side": side, "goalie_id": gk, "goalie": names.get(gk), "started": int(first[side] == gk),
             "xga": None, "ga": s["ga"]} for (side, gk), s in seen.items()]


def dressed_skaters(pbp: dict) -> list[dict]:
    """Skaters on each team's game roster (goalies are in goalie_games)."""
    home_id = pbp["homeTeam"]["id"]
    return [{"side": "home" if r["teamId"] == home_id else "away", "player_id": r["playerId"],
             "name": f'{r["firstName"]["default"]} {r["lastName"]["default"]}',
             "position": r.get("positionCode")}
            for r in pbp.get("rosterSpots", []) if r.get("positionCode") != "G"]
