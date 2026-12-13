#!/usr/bin/env python3
"""Editorial context for Tempe Torch previews and recaps."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

import pytz
import requests

LOG = logging.getLogger(__name__)
ARIZONA = pytz.timezone("America/Phoenix")

# Avoid requesting the same team's schedule repeatedly during one run.
_SCHEDULE_CACHE: Dict[tuple, List[Dict[str, Any]]] = {}

HEADERS = {
    "User-Agent": "TempeTorch/1.0",
    "Accept": "application/json",
}


def _team_name(team: Dict[str, Any]) -> str:
    return (
        team.get("location")
        or team.get("short")
        or team.get("name")
        or "Team"
    )


def _score(value: Any) -> Optional[int]:
    if isinstance(value, dict):
        value = value.get("displayValue") or value.get("value")

    try:
        return int(float(str(value)))
    except (ValueError, TypeError):
        return None


def _rank(team: Dict[str, Any]) -> Optional[int]:
    try:
        value = int(team.get("rank"))
        return value if value > 0 else None
    except (ValueError, TypeError):
        return None


def _date_label(value: str) -> str:
    try:
        dt = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        ).astimezone(ARIZONA)
        return dt.strftime("%b %-d")
    except (ValueError, TypeError):
        return ""


def _fetch_team_schedule(
    game: Dict[str, Any],
    team: Dict[str, Any],
) -> List[Dict[str, Any]]:

    sport = game.get("sport_type", "")
    league = game.get("league", "")

    team_id = str(
        team.get("id")
        or team.get("abbr")
        or ""
    )

    if not sport or not league or not team_id:
        return []

    cache_key = (sport, league, team_id)

    if cache_key in _SCHEDULE_CACHE:
        return _SCHEDULE_CACHE[cache_key]

    url = (
        "https://site.api.espn.com/apis/site/v2/sports/"
        f"{sport}/{league}/teams/{team_id}/schedule"
    )

    try:
        response = requests.get(
            url,
            headers=HEADERS,
            timeout=10,
        )
        response.raise_for_status()
        payload = response.json()

    except (requests.RequestException, ValueError) as exc:
        LOG.warning(
            "Could not retrieve schedule for %s: %s",
            team_id,
            exc,
        )
        _SCHEDULE_CACHE[cache_key] = []
        return []

    results = []

    for event in payload.get("events", []):
        if not isinstance(event, dict):
            continue

        competitions = event.get("competitions") or []

        if not competitions:
            continue

        competition = competitions[0]
        competitors = competition.get("competitors") or []

        ours = None
        opponent = None

        for competitor in competitors:
            opponent_team = competitor.get("team") or {}

            if (
                str(opponent_team.get("id", "")) == team_id
                or str(opponent_team.get("abbreviation", "")).lower()
                == team_id.lower()
            ):
                ours = competitor
            else:
                opponent = competitor

        if not ours or not opponent:
            continue

        status = (
            competition.get("status")
            or event.get("status")
            or {}
        )

        status_type = status.get("type") or {}
        completed = (
            status_type.get("completed") is True
            or status_type.get("state") == "post"
            or status_type.get("name") == "STATUS_FINAL"
        )

        our_score = _score(ours.get("score"))
        opponent_score = _score(opponent.get("score"))

        result = ""

        if completed and our_score is not None and opponent_score is not None:
            if our_score > opponent_score:
                result = "W"
            elif our_score < opponent_score:
                result = "L"
            else:
                result = "T"

        opponent_team = opponent.get("team") or {}

        opponent_name = (
            opponent_team.get("location")
            or opponent_team.get("displayName")
            or opponent_team.get("name")
            or "opponent"
        )

        event_date = event.get("date", "")

        if not event_date:
            continue

        results.append({
            "id": str(event.get("id", "")),
            "date": event_date,
            "date_label": _date_label(event_date),
            "opponent": opponent_name,
            "home_away": ours.get("homeAway", ""),
            "team_score": our_score,
            "opponent_score": opponent_score,
            "completed": completed,
            "result": result,
        })

    results.sort(key=lambda item: item["date"])

    _SCHEDULE_CACHE[cache_key] = results
    return results


def get_team_context(
    game: Dict[str, Any],
    team: Dict[str, Any],
) -> Dict[str, Any]:
    """Return the team's recent results, streak and next scheduled game."""

    schedule = _fetch_team_schedule(game, team)

    current_id = str(game.get("id", ""))
    target_date = game.get("iso_date", "")

    previous = [
        item for item in schedule
        if item["completed"]
        and item["id"] != current_id
        and item["date"] < target_date
    ]

    future = [
        item for item in schedule
        if not item["completed"]
        and item["id"] != current_id
        and item["date"] > target_date
    ]

    previous.sort(
        key=lambda item: item["date"],
        reverse=True,
    )

    recent = previous[:5]

    streak_type = ""
    streak_count = 0

    if recent:
        streak_type = recent[0]["result"]

        for item in recent:
            if item["result"] != streak_type:
                break
            streak_count += 1

    future.sort(key=lambda item: item["date"])

    return {
        "recent": recent,
        "streak_type": streak_type,
        "streak_count": streak_count,
        "next_game": future[0] if future else None,
        "last_five_wins": sum(
            item["result"] == "W" for item in recent
        ),
        "last_five_losses": sum(
            item["result"] == "L" for item in recent
        ),
    }


def _team_record(team: Dict[str, Any]) -> str:
    return str(team.get("record") or "").strip()


def _ranked_name(team: Dict[str, Any]) -> str:
    rank = _rank(team)

    if rank:
        return f"No. {rank} {_team_name(team)}"

    return _team_name(team)


def _record_headline(team: Dict[str, Any]) -> str:
    record = _team_record(team)
    name = _team_name(team)

    if record:
        return f"{name}, off to a {record} start"

    return name


def _preview_headline(
    home: Dict[str, Any],
    away: Dict[str, Any],
    home_context: Dict[str, Any],
    away_context: Dict[str, Any],
    venue: str,
) -> str:

    home_name = _team_name(home)
    away_name = _team_name(away)

    home_rank = _rank(home)
    away_rank = _rank(away)

    hs = home_context["streak_count"]
    as_ = away_context["streak_count"]

    home_streak = home_context["streak_type"]
    away_streak = away_context["streak_type"]

    # Ranked matchups.
    if home_rank and away_rank:
        return (
            f"No. {home_rank} {home_name} hosts "
            f"No. {away_rank} {away_name}"
        )

    if home_rank:
        return (
            f"{_record_headline(home)} "
            f"hosts {away_name}"
        )

    if away_rank:
        return (
            f"{_record_headline(away)} "
            f"takes on {home_name}"
        )

    # Recent results provide stronger headline angles than raw records.
    if hs >= 3 and home_streak == "W":
        return (
            f"{home_name} brings a {hs}-game winning streak "
            f"into matchup with {away_name}"
        )

    if as_ >= 3 and away_streak == "W":
        return (
            f"{away_name} brings a {as_}-game winning streak "
            f"to {home_name}"
        )

    if hs >= 2 and home_streak == "L":
        return (
            f"{home_name} looks to halt a {hs}-game skid "
            f"against {away_name}"
        )

    if as_ >= 2 and away_streak == "L":
        return (
            f"{away_name} looks to end a {as_}-game losing streak "
            f"at {home_name}"
        )

    # When there is no obvious storyline, use the records honestly.
    if _team_record(home) and _team_record(away):
        return (
            f"{_record_headline(home)}, hosting "
            f"{_team_record(away)} {away_name}"
        )

    if venue and venue != "Venue TBD":
        return f"{home_name} welcomes {away_name} to {venue}"

    return f"{home_name} hosts {away_name}"


def _recent_form_sentence(
    name: str,
    context: Dict[str, Any],
) -> Optional[str]:

    recent = context.get("recent") or []

    if not recent:
        return None

    wins = context["last_five_wins"]
    losses = context["last_five_losses"]
    total = len(recent)

    if wins == total:
        form = f"has won all {total} of its last {total} games"
    elif losses == total:
        form = f"has lost all {total} of its last {total} games"
    else:
        form = f"has won {wins} of its last {total} games"

    latest = recent[0]

    detail = ""

    if (
        latest["team_score"] is not None
        and latest["opponent_score"] is not None
    ):
        result = "beat" if latest["result"] == "W" else (
            "lost to" if latest["result"] == "L" else "tied"
        )

        detail = (
            f" Its most recent result was a "
            f"{latest['team_score']}-{latest['opponent_score']} "
            f"{result} {latest['opponent']}"
        )

        if latest["date_label"]:
            detail += f" on {latest['date_label']}"

        detail += "."

    return f"{name} {form}.{detail}"


def _season_points_leader(
    team: Dict[str, Any],
) -> Optional[str]:

    for stat in team.get("leaders") or []:
        abbreviation = str(
            stat.get("abbreviation", "")
        ).upper()

        if abbreviation not in {"PTS", "POINTS"}:
            continue

        entries = stat.get("leaders") or []

        if not entries:
            continue

        first = entries[0]
        athlete = first.get("athlete") or {}

        name = athlete.get("displayName")
        value = first.get("displayValue")

        if name and value:
            return (
                f"{name} leads {_team_name(team)} "
                f"at {value} points per game."
            )

    return None


def _dateline(game: Dict[str, Any]) -> str:
    city = str(game.get("city") or "").strip()
    state = str(game.get("region") or "").strip()

    abbreviations = {
        "MD": "Md.",
        "AZ": "Ariz.",
        "CA": "Calif.",
        "TX": "Texas",
        "FL": "Fla.",
        "NC": "N.C.",
        "SC": "S.C.",
        "NY": "N.Y.",
        "MI": "Mich.",
        "PA": "Pa.",
        "OH": "Ohio",
        "VA": "Va.",
        "MA": "Mass.",
        "IL": "Ill.",
        "GA": "Ga.",
        "CO": "Colo.",
        "WA": "Wash.",
        "OR": "Ore.",
        "NJ": "N.J.",
    }

    if not city or city == "Unknown City":
        return ""

    if state:
        return (
            f"{city.upper()}, "
            f"{abbreviations.get(state.upper(), state)}"
        )

    return city.upper()


def _scheduled_time(game: Dict[str, Any]) -> str:
    try:
        dt = datetime.fromisoformat(
            game["iso_date"].replace("Z", "+00:00")
        ).astimezone(ARIZONA)

        return dt.strftime(
            "%A at %-I:%M %p Arizona time"
        )

    except (ValueError, KeyError, TypeError):
        return ""


def build_preview_story(
    game: Dict[str, Any],
) -> Dict[str, Any]:
    """Build a fact-based, context-rich preview."""

    home = game["home"]
    away = game["away"]

    home_name = _team_name(home)
    away_name = _team_name(away)

    home_context = get_team_context(game, home)
    away_context = get_team_context(game, away)

    headline = _preview_headline(
        home,
        away,
        home_context,
        away_context,
        game.get("venue", ""),
    )

    sections: List[Dict[str, Any]] = []

    # Opening paragraph.
    intro = []

    dateline = _dateline(game)

    if dateline:
        intro.append(f"{dateline} —")

    matchup = (
        f"{_ranked_name(home)}"
        + (f" ({_team_record(home)})" if _team_record(home) else "")
        + " will host "
        + f"{_ranked_name(away)}"
        + (f" ({_team_record(away)})" if _team_record(away) else "")
    )

    time = _scheduled_time(game)

    if time:
        matchup += f" on {time}"

    if game.get("venue") and game["venue"] != "Venue TBD":
        matchup += f" at {game['venue']}"

    intro.append(matchup + ".")

    sections.append({
        "heading": "The matchup",
        "paragraphs": [" ".join(intro)],
    })

    # Recent form.
    form_paragraphs = []

    home_form = _recent_form_sentence(
        home_name,
        home_context,
    )

    away_form = _recent_form_sentence(
        away_name,
        away_context,
    )

    if home_form:
        form_paragraphs.append(home_form)

    if away_form:
        form_paragraphs.append(away_form)

    if form_paragraphs:
        sections.append({
            "heading": "Recent form",
            "paragraphs": form_paragraphs,
        })

    # Player context from ESPN's season leaders.
    leader_paragraphs = []

    for team in (home, away):
        sentence = _season_points_leader(team)

        if sentence:
            leader_paragraphs.append(sentence)

    if leader_paragraphs:
        sections.append({
            "heading": "Players to watch",
            "paragraphs": leader_paragraphs,
        })

    # Useful game information.
    need_to_know = []

    if time or game.get("venue"):
        detail = "Tipoff is scheduled"

        if time:
            detail += f" for {time}"

        if game.get("venue") and game["venue"] != "Venue TBD":
            detail += f" at {game['venue']}"

        need_to_know.append(detail + ".")

    if game.get("broadcast"):
        need_to_know.append(
            f"The game will be broadcast on {game['broadcast']}."
        )

    if need_to_know:
        sections.append({
            "heading": "Need to know",
            "paragraphs": need_to_know,
        })

    paragraphs = [
        paragraph
        for section in sections
        for paragraph in section["paragraphs"]
    ]

    return {
        "headline": headline,
        "body": "\n\n".join(paragraphs),
        "paragraphs": paragraphs,
        "sections": sections,
        "story_type": "torch_preview",
        "source_name": "Tempe Torch",
        "source_url": "",
        "byline": "Tempe Torch Sports Desk",
        "published_at": "",
        "is_original": True,
    }
