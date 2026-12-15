"""Daily Faceoff: starting goalies, line combinations and injuries.

We read only the public pages (their robots.txt disallows /api/), at most one request every
2 seconds. Each page carries its data as a JSON block (__NEXT_DATA__), which we parse instead
of scraping the visible HTML.

Daily Faceoff's team codes differ from the NHL's (and between its own pages), so teams are
always matched by their page slug, e.g. 'san-jose-sharks'.
"""
import hashlib
import json
import re
from datetime import date

from .. import config, util

NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)


class LayoutChanged(ValueError):
    """The page no longer looks the way this reader expects."""


def goalies_url(d: date) -> str:
    return f"{config.DFO_SITE}/starting-goalies/{d.isoformat()}"


def lines_url(slug: str) -> str:
    return f"{config.DFO_SITE}/teams/{slug}/line-combinations"


def extract_next_data(html: bytes) -> bytes:
    m = NEXT_DATA.search(html.decode("utf-8", "replace"))
    if not m:
        raise LayoutChanged("page has no __NEXT_DATA__ block")
    return m.group(1).encode("utf-8")


def _page_props(data: dict) -> dict:
    try:
        return data["props"]["pageProps"]
    except (KeyError, TypeError):
        raise LayoutChanged("no props.pageProps") from None


def parse_team_list(data: dict) -> list[dict]:
    """Every lines page lists all 32 teams: slug, name, short code, division."""
    teams = _page_props(data).get("sortedTeams") or []
    return [{"slug": t.get("slug"), "name": t.get("name"), "short": t.get("shortName"),
             "division": t.get("division")} for t in teams]


def parse_goalies(data: dict, slug_to_abbrev: dict[str, str]) -> list[dict]:
    """Two reports per game, one per team."""
    props = _page_props(data)
    if "data" not in props:
        raise LayoutChanged("starting-goalies page has no 'data' list")
    out = []
    for g in props.get("data") or []:
        for side, other in (("home", "away"), ("away", "home")):
            news = (g.get(f"{side}NewsDetails") or "").strip()
            out.append({
                "game_date": g.get("date") or props.get("date"),
                "start_utc": util.norm_utc(g.get("dateGmt")),
                "team": slug_to_abbrev.get(g.get(f"{side}TeamSlug")),
                "opponent": slug_to_abbrev.get(g.get(f"{other}TeamSlug")),
                "dfo_team_slug": g.get(f"{side}TeamSlug"),
                "is_home": int(side == "home"),
                "goalie": g.get(f"{side}GoalieName"),
                "dfo_goalie_id": g.get(f"{side}GoalieId"),
                "status": g.get(f"{side}NewsStrengthName"),
                "news": news or None,
                "news_source": g.get(f"{side}NewsSourceName"),
                "news_at": g.get(f"{side}NewsCreatedAt"),
            })
    return out


def parse_lineup(data: dict) -> tuple[dict, list[dict]]:
    """A team's projected lines, power-play and penalty-kill units, goalies and injured list."""
    c = _page_props(data).get("combinations")
    if not isinstance(c, dict) or "players" not in c:
        raise LayoutChanged("line-combinations page has no 'combinations.players'")
    header = {
        "slug": c.get("teamSlug"),
        "dfo_updated_at": c.get("updatedAt"),
        "source_name": c.get("sourceName"),
        "source_url": c.get("source"),
    }
    players = []
    for p in c.get("players") or []:
        news = p.get("latestNews") or {}
        players.append({
            "category": p.get("categoryIdentifier"),
            "grp": p.get("groupIdentifier"),
            "position": p.get("positionIdentifier"),
            "player": p.get("name"),
            "dfo_player_id": p.get("playerId"),
            "jersey": p.get("jerseyNumber"),
            "injury_status": p.get("injuryStatus"),
            "game_time_decision": int(bool(p.get("gameTimeDecision"))),
            "news": (news.get("details") or "").strip() or None,
            "news_at": news.get("createdAt"),
        })
    players.sort(key=lambda r: (r["category"] or "", r["grp"] or "", r["position"] or "",
                                r["player"] or ""))
    return header, players


def lineup_fingerprint(players: list[dict]) -> str:
    """Changes when the lineup or anyone's injury status changes. Ignores news about healthy
    players (it changes often and says nothing about tonight's lineup)."""
    relevant = []
    for p in players:
        hurt = p["category"] == "oi" or p["injury_status"] or p["game_time_decision"]
        relevant.append([p["category"], p["grp"], p["position"], p["player"], p["dfo_player_id"],
                         p["injury_status"], p["game_time_decision"],
                         p["news"] if hurt else None])
    return hashlib.sha256(json.dumps(relevant, sort_keys=True).encode()).hexdigest()
