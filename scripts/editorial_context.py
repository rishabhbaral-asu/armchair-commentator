
#!/usr/bin/env python3
"""Editorial context and preview writing for Tempe Torch.

Provides:
    get_team_context(game, team)
        Recent results, form, streaks and next scheduled opponent.

    build_preview_story(game)
        A structured, fact-based sports preview.

    build_preview_brief(game)
        Compatibility alias for the richer preview.

The module uses ESPN team schedules and the team information already
collected by newsroom.py. Missing data is omitted rather than invented.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import pytz
import requests


LOG = logging.getLogger(__name__)

ARIZONA = pytz.timezone("America/Phoenix")
REQUEST_TIMEOUT = 10

HEADERS = {
    "User-Agent": "TempeTorch/1.0",
    "Accept": "application/json",
}

# Schedules only need to be retrieved once per team during a run.
_SCHEDULE_CACHE: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = {}


# ---------------------------------------------------------------------------
# Basic normalization
# ---------------------------------------------------------------------------

def clean_text(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def _team_name(team: Dict[str, Any]) -> str:
    """Prefer the school/city name over the mascot-heavy display name."""
    return (
        clean_text(team.get("location"))
        or clean_text(team.get("short"))
        or clean_text(team.get("name"))
        or "Team"
    )


def _team_full_name(team: Dict[str, Any]) -> str:
    return (
        clean_text(team.get("name"))
        or clean_text(team.get("short"))
        or _team_name(team)
    )


def _team_record(team: Dict[str, Any]) -> str:
    return clean_text(team.get("record"))


def _score(value: Any) -> Optional[int]:
    if isinstance(value, dict):
        value = value.get("displayValue") or value.get("value")

    try:
        return int(float(str(value)))
    except (ValueError, TypeError):
        return None


def _rank(team: Dict[str, Any]) -> Optional[int]:
    value = team.get("rank")

    if isinstance(value, dict):
        value = value.get("current") or value.get("rank")

    try:
        rank = int(value)
        return rank if rank > 0 else None
    except (ValueError, TypeError):
        return None


def _ranked_name(team: Dict[str, Any]) -> str:
    name = _team_name(team)
    rank = _rank(team)

    return f"No. {rank} {name}" if rank else name


def _parse_datetime(value: Any) -> Optional[datetime]:
    if not value:
        return None

    try:
        parsed = datetime.fromisoformat(
            str(value).replace("Z", "+00:00")
        )

        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)

        return parsed.astimezone(timezone.utc)

    except (ValueError, TypeError):
        return None


def _date_label(value: str) -> str:
    parsed = _parse_datetime(value)

    if not parsed:
        return ""

    local = parsed.astimezone(ARIZONA)
    return f"{local.strftime('%b')} {local.day}"


def _scheduled_time(game: Dict[str, Any]) -> str:
    parsed = _parse_datetime(game.get("iso_date"))

    if not parsed:
        return ""

    local = parsed.astimezone(ARIZONA)

    clock = (
        local.strftime("%I:%M %p")
        .lstrip("0")
        .replace(":00", "")
    )

    return f"{local.strftime('%A')} at {clock} Arizona time"


def _is_completed(status: Dict[str, Any]) -> bool:
    status_type = status.get("type") or {}

    return (
        status_type.get("completed") is True
        or status_type.get("state") == "post"
        or status_type.get("name") == "STATUS_FINAL"
    )


# ---------------------------------------------------------------------------
# ESPN team schedules
# ---------------------------------------------------------------------------

def _team_api_id(team: Dict[str, Any]) -> str:
    """Use the ESPN numeric team ID when available."""
    return clean_text(
        team.get("id")
        or team.get("abbr")
        or ""
    )


def clear_schedule_cache() -> None:
    """Useful for tests or an explicit refresh inside a long-running process."""
    _SCHEDULE_CACHE.clear()


def _fetch_team_schedule(
    game: Dict[str, Any],
    team: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Retrieve and normalize one team's schedule from ESPN."""

    sport = clean_text(game.get("sport_type"))
    league = clean_text(game.get("league"))
    team_id = _team_api_id(team)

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
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        payload = response.json()

    except (requests.RequestException, ValueError) as exc:
        LOG.warning(
            "Could not retrieve schedule for %s (%s): %s",
            team_id,
            league,
            exc,
        )
        _SCHEDULE_CACHE[cache_key] = []
        return []

    if not isinstance(payload, dict):
        _SCHEDULE_CACHE[cache_key] = []
        return []

    events = payload.get("events") or []
    results: List[Dict[str, Any]] = []

    for event in events:
        if not isinstance(event, dict):
            continue

        competitions = event.get("competitions") or []

        if not competitions:
            continue

        competition = competitions[0]
        competitors = competition.get("competitors") or []

        if len(competitors) < 2:
            continue

        ours = None
        opponent = None

        for competitor in competitors:
            opponent_team = competitor.get("team") or {}

            candidate_id = clean_text(opponent_team.get("id"))
            candidate_abbr = clean_text(
                opponent_team.get("abbreviation")
            )

            if (
                candidate_id == team_id
                or candidate_abbr.lower() == team_id.lower()
            ):
                ours = competitor
            elif opponent is None:
                opponent = competitor

        if not ours or not opponent:
            continue

        event_date = clean_text(
            event.get("date")
            or competition.get("date")
        )

        parsed_date = _parse_datetime(event_date)

        if not parsed_date:
            continue

        status = (
            competition.get("status")
            or event.get("status")
            or {}
        )

        completed = _is_completed(status)

        our_score = _score(ours.get("score"))
        opponent_score = _score(opponent.get("score"))

        result = ""

        if completed:
            if our_score is not None and opponent_score is not None:
                if our_score > opponent_score:
                    result = "W"
                elif our_score < opponent_score:
                    result = "L"
                else:
                    result = "T"

        opponent_team = opponent.get("team") or {}

        opponent_name = (
            clean_text(opponent_team.get("location"))
            or clean_text(opponent_team.get("displayName"))
            or clean_text(opponent_team.get("name"))
            or "opponent"
        )

        results.append({
            "id": clean_text(event.get("id")),
            "date": event_date,
            "date_label": _date_label(event_date),
            "opponent": opponent_name,
            "home_away": clean_text(ours.get("homeAway")),
            "team_score": our_score,
            "opponent_score": opponent_score,
            "completed": completed,
            "result": result,
            "status": clean_text(
                (status.get("type") or {}).get("detail")
                or (status.get("type") or {}).get("shortDetail")
            ),
        })

    results.sort(
        key=lambda item: _parse_datetime(item["date"])
        or datetime.min.replace(tzinfo=timezone.utc)
    )

    _SCHEDULE_CACHE[cache_key] = results

    LOG.debug(
        "Retrieved %d schedule events for %s",
        len(results),
        team_id,
    )

    return results


# ---------------------------------------------------------------------------
# Recent results and team context
# ---------------------------------------------------------------------------

def get_team_context(
    game: Dict[str, Any],
    team: Dict[str, Any],
) -> Dict[str, Any]:
    """Return recent form, streak information and the next scheduled game.

    The current matchup is excluded from both recent results and next-game
    calculations. This works for previews, live games and completed games.
    """

    schedule = _fetch_team_schedule(game, team)

    current_id = clean_text(game.get("id"))
    target_date = _parse_datetime(game.get("iso_date"))

    previous = []
    future = []

    for item in schedule:
        if item["id"] == current_id:
            continue

        event_date = _parse_datetime(item["date"])

        if not event_date:
            continue

        if item["completed"]:
            if target_date and event_date < target_date:
                previous.append(item)
        else:
            if target_date and event_date > target_date:
                future.append(item)

    previous.sort(
        key=lambda item: _parse_datetime(item["date"])
        or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )

    recent = previous[:5]

    wins = sum(item["result"] == "W" for item in recent)
    losses = sum(item["result"] == "L" for item in recent)
    ties = sum(item["result"] == "T" for item in recent)

    streak_type = ""
    streak_count = 0

    if recent and recent[0]["result"] in {"W", "L", "T"}:
        streak_type = recent[0]["result"]

        for item in recent:
            if item["result"] != streak_type:
                break
            streak_count += 1

    future.sort(
        key=lambda item: _parse_datetime(item["date"])
        or datetime.max.replace(tzinfo=timezone.utc)
    )

    head_to_head = []

    for item in previous:
        if (
            clean_text(item["opponent"]).lower()
            == _team_name(
                game["away"]
                if team is game["home"]
                else game["home"]
            ).lower()
        ):
            head_to_head.append(item)

    return {
        "recent": recent,
        "last_five": recent,
        "streak_type": streak_type,
        "streak_count": streak_count,
        "last_five_wins": wins,
        "last_five_losses": losses,
        "last_five_ties": ties,
        "last_five_record": f"{wins}-{losses}" + (
            f"-{ties}" if ties else ""
        ),
        "last_game": recent[0] if recent else None,
        "next_game": future[0] if future else None,
        "head_to_head": head_to_head[:3],
        "schedule_available": bool(schedule),
    }


# ---------------------------------------------------------------------------
# Headline selection
# ---------------------------------------------------------------------------

def _record_headline(team: Dict[str, Any]) -> str:
    """A short record reference, without awkward 'a 8-3 start' wording."""
    record = _team_record(team)

    if record:
        return f"{_team_name(team)} ({record})"

    return _team_name(team)


def _plural_games(count: int) -> str:
    return "game" if count == 1 else "games"


def _recent_record_angle(
    name: str,
    context: Dict[str, Any],
) -> Optional[str]:
    recent = context.get("recent") or []

    if len(recent) < 3:
        return None

    wins = context.get("last_five_wins", 0)
    losses = context.get("last_five_losses", 0)
    total = len(recent)

    if wins >= 4:
        return f"{name} has won {wins} of its last {total}"

    if losses >= 4:
        return f"{name} has lost {losses} of its last {total}"

    return None


def _preview_headline(
    home: Dict[str, Any],
    away: Dict[str, Any],
    home_context: Dict[str, Any],
    away_context: Dict[str, Any],
    venue: str,
) -> str:
    """Select the strongest supported headline angle."""

    home_name = _team_name(home)
    away_name = _team_name(away)

    home_rank = _rank(home)
    away_rank = _rank(away)

    home_streak = home_context.get("streak_type", "")
    away_streak = away_context.get("streak_type", "")

    home_streak_count = int(
        home_context.get("streak_count") or 0
    )
    away_streak_count = int(
        away_context.get("streak_count") or 0
    )

    location = clean_text(venue)

    # A meaningful streak is stronger than a generic matchup headline.
    if home_streak == "W" and home_streak_count >= 3:
        rank_prefix = f"No. {home_rank} " if home_rank else ""
        return (
            f"{rank_prefix}{home_name} brings a "
            f"{home_streak_count}-game winning streak "
            f"into matchup with {away_name}"
        )

    if away_streak == "W" and away_streak_count >= 3:
        rank_prefix = f"No. {away_rank} " if away_rank else ""
        return (
            f"{rank_prefix}{away_name} carries a "
            f"{away_streak_count}-game winning streak "
            f"into game against {home_name}"
        )

    if home_streak == "L" and home_streak_count >= 2:
        rank_prefix = f"No. {home_rank} " if home_rank else ""
        return (
            f"{rank_prefix}{home_name} looks to end "
            f"{home_streak_count}-game skid against {away_name}"
        )

    if away_streak == "L" and away_streak_count >= 2:
        rank_prefix = f"No. {away_rank} " if away_rank else ""
        return (
            f"{rank_prefix}{away_name} looks to snap "
            f"{away_streak_count}-game losing streak at {home_name}"
        )

    # A ranked matchup should make the ranking visible.
    if home_rank and away_rank:
        return (
            f"No. {home_rank} {home_name} hosts "
            f"No. {away_rank} {away_name}"
        )

    if home_rank:
        return (
            f"No. {home_rank} {home_name} welcomes "
            f"{away_name} to {location}"
            if location
            else f"No. {home_rank} {home_name} hosts {away_name}"
        )

    if away_rank:
        return (
            f"No. {away_rank} {away_name} visits {home_name}"
        )

    # Recent form can create a useful angle without an artificial storyline.
    home_form = _recent_record_angle(home_name, home_context)

    if home_form:
        return (
            f"{home_form} heading into matchup with {away_name}"
        )

    away_form = _recent_record_angle(away_name, away_context)

    if away_form:
        return (
            f"{away_form} before visiting {home_name}"
        )

    # Records are useful when no stronger angle is available.
    home_record = _team_record(home)
    away_record = _team_record(away)

    if home_record and away_record:
        return (
            f"{home_name} takes {home_record} record "
            f"into matchup with {away_name} ({away_record})"
        )

    if home_record:
        return (
            f"{home_name} takes {home_record} record "
            f"into game against {away_name}"
        )

    if location:
        return f"{home_name} welcomes {away_name} to {location}"

    return f"{home_name} hosts {away_name}"


# ---------------------------------------------------------------------------
# Recent-form reporting
# ---------------------------------------------------------------------------

def _recent_form_sentence(
    name: str,
    context: Dict[str, Any],
) -> Optional[str]:
    """Write a concise, natural summary of the team's recent results."""

    recent = context.get("recent") or []

    if not recent:
        return None

    wins = int(context.get("last_five_wins") or 0)
    losses = int(context.get("last_five_losses") or 0)
    ties = int(context.get("last_five_ties") or 0)
    total = len(recent)

    streak_type = context.get("streak_type", "")
    streak_count = int(context.get("streak_count") or 0)

    if streak_type == "W" and streak_count >= 2:
        form = f"has won {streak_count} straight"

    elif streak_type == "L" and streak_count >= 2:
        form = f"has lost {streak_count} straight"

    elif wins == total and total >= 2:
        form = f"has won its last {total} games"

    elif losses == total and total >= 2:
        form = f"has lost its last {total} games"

    elif ties:
        form = (
            f"is {wins}-{losses}-{ties} "
            f"over its last {total} games"
        )

    else:
        form = (
            f"has won {wins} of its last {total} games"
        )

    sentence = f"{name} {form}."

    latest = recent[0]

    team_score = latest.get("team_score")
    opponent_score = latest.get("opponent_score")
    opponent = clean_text(latest.get("opponent"))
    date_label = clean_text(latest.get("date_label"))

    if (
        team_score is not None
        and opponent_score is not None
        and opponent
    ):
        result = latest.get("result")

        if result == "W":
            verb = "beat"
        elif result == "L":
            verb = "lost to"
        else:
            verb = "tied"

        detail = (
            f"The team's most recent result was a "
            f"{team_score}-{opponent_score} {verb} {opponent}"
        )

        if date_label:
            detail += f" on {date_label}"

        sentence += " " + detail + "."

    return sentence


# ---------------------------------------------------------------------------
# Player leader reporting
# ---------------------------------------------------------------------------

def _leader_entries(team: Dict[str, Any]) -> List[Dict[str, Any]]:
    entries = []

    for stat in team.get("leaders") or []:
        if not isinstance(stat, dict):
            continue

        leaders = stat.get("leaders") or []

        if not leaders:
            continue

        first = leaders[0]

        if not isinstance(first, dict):
            continue

        athlete = first.get("athlete") or {}

        name = clean_text(
            athlete.get("displayName")
            or athlete.get("fullName")
        )

        value = clean_text(first.get("displayValue"))

        abbreviation = clean_text(
            stat.get("abbreviation")
            or stat.get("name")
            or stat.get("displayName")
        ).upper()

        if name and value:
            entries.append({
                "player": name,
                "value": value,
                "abbreviation": abbreviation,
                "label": clean_text(
                    stat.get("displayName")
                    or stat.get("name")
                ),
            })

    return entries


def _sport_leader_preferences(sport: str) -> List[Tuple[str, str]]:
    """Preferred leader categories, in editorial order."""

    sport = sport.lower()

    preferences = {
        "basketball": [
            ("PTS", "scoring"),
            ("REB", "rebounding"),
            ("AST", "assists"),
        ],
        "football": [
            ("PASSYDS", "passing yards"),
            ("RUSHYDS", "rushing yards"),
            ("RECYDS", "receiving yards"),
        ],
        "hockey": [
            ("PTS", "points"),
            ("G", "goals"),
            ("A", "assists"),
        ],
        "baseball": [
            ("AVG", "batting average"),
            ("HR", "home runs"),
            ("RBI", "runs batted in"),
        ],
    }

    return preferences.get(sport, [])


def _season_leader_sentences(
    team: Dict[str, Any],
    sport: str,
    max_items: int = 1,
) -> List[str]:
    """Use ESPN's supplied display values; do not invent averages."""

    entries = _leader_entries(team)
    preferences = _sport_leader_preferences(sport)
    name = _team_name(team)

    output = []

    for preferred, description in preferences:
        selected = next(
            (
                item for item in entries
                if item["abbreviation"] == preferred
            ),
            None,
        )

        if not selected:
            continue

        player = selected["player"]
        value = selected["value"]

        if sport == "basketball" and preferred == "PTS":
            output.append(
                f"{player} leads {name} in scoring at {value} per game."
            )

        elif sport == "basketball" and preferred == "REB":
            output.append(
                f"{player} leads {name} on the boards at {value} per game."
            )

        elif sport == "basketball" and preferred == "AST":
            output.append(
                f"{player} leads {name} in assists at {value} per game."
            )

        else:
            # Retain ESPN's display value and avoid guessing its unit.
            output.append(
                f"{player} leads {name} in {description} ({value})."
            )

        if len(output) >= max_items:
            break

    return output


# ---------------------------------------------------------------------------
# Datelines and game information
# ---------------------------------------------------------------------------

_AP_STATE_CODES = {
    "AL": "Ala.",
    "AK": "Alaska",
    "AZ": "Ariz.",
    "AR": "Ark.",
    "CA": "Calif.",
    "CO": "Colo.",
    "CT": "Conn.",
    "DE": "Del.",
    "FL": "Fla.",
    "GA": "Ga.",
    "HI": "Hawaii",
    "ID": "Idaho",
    "IL": "Ill.",
    "IN": "Ind.",
    "IA": "Iowa",
    "KS": "Kan.",
    "KY": "Ky.",
    "LA": "La.",
    "ME": "Maine",
    "MD": "Md.",
    "MA": "Mass.",
    "MI": "Mich.",
    "MN": "Minn.",
    "MS": "Miss.",
    "MO": "Mo.",
    "MT": "Mont.",
    "NE": "Neb.",
    "NV": "Nev.",
    "NH": "N.H.",
    "NJ": "N.J.",
    "NM": "N.M.",
    "NY": "N.Y.",
    "NC": "N.C.",
    "ND": "N.D.",
    "OH": "Ohio",
    "OK": "Okla.",
    "OR": "Ore.",
    "PA": "Pa.",
    "RI": "R.I.",
    "SC": "S.C.",
    "SD": "S.D.",
    "TN": "Tenn.",
    "TX": "Texas",
    "UT": "Utah",
    "VT": "Vt.",
    "VA": "Va.",
    "WA": "Wash.",
    "WV": "W.Va.",
    "WI": "Wis.",
    "WY": "Wyo.",
}


def _dateline(game: Dict[str, Any]) -> str:
    city = clean_text(game.get("city"))
    region = clean_text(game.get("region"))

    if not city or city.lower() == "unknown city":
        return ""

    if region:
        state = _AP_STATE_CODES.get(region.upper(), region)
        return f"{city.upper()}, {state}"

    return city.upper()


def _need_to_know(game: Dict[str, Any]) -> List[str]:
    details = []

    scheduled = _scheduled_time(game)

    if scheduled:
        details.append(f"The game is scheduled for {scheduled}.")

    venue = clean_text(game.get("venue"))

    if venue and venue != "Venue TBD":
        details.append(f"Location: {venue}.")

    broadcast = clean_text(game.get("broadcast"))

    if broadcast:
        details.append(f"Broadcast: {broadcast}.")

    return details


# ---------------------------------------------------------------------------
# Preview construction
# ---------------------------------------------------------------------------

def build_preview_story(
    game: Dict[str, Any],
) -> Dict[str, Any]:
    """Build a preview with an editorial headline and verified context."""

    home = game.get("home") or {}
    away = game.get("away") or {}

    home_name = _team_name(home)
    away_name = _team_name(away)

    home_context = get_team_context(game, home)
    away_context = get_team_context(game, away)

    venue = clean_text(game.get("venue"))

    headline = _preview_headline(
        home,
        away,
        home_context,
        away_context,
        venue,
    )

    sections: List[Dict[str, Any]] = []

    # Opening: dateline, records, location and scheduled time.
    dateline = _dateline(game)

    matchup = (
        f"{_ranked_name(home)}"
        + (f" ({_team_record(home)})" if _team_record(home) else "")
        + " is scheduled to host "
        + f"{_ranked_name(away)}"
        + (f" ({_team_record(away)})" if _team_record(away) else "")
    )

    scheduled = _scheduled_time(game)

    if scheduled:
        matchup += f" on {scheduled}"

    if venue and venue != "Venue TBD":
        matchup += f" at {venue}"

    matchup += "."

    opening = f"{dateline} — {matchup}" if dateline else matchup

    sections.append({
        "heading": "The matchup",
        "paragraphs": [opening],
    })

    # Recent form.
    recent_form = []

    home_form = _recent_form_sentence(
        home_name,
        home_context,
    )

    away_form = _recent_form_sentence(
        away_name,
        away_context,
    )

    if home_form:
        recent_form.append(home_form)

    if away_form:
        recent_form.append(away_form)

    if recent_form:
        sections.append({
            "heading": "Recent form",
            "paragraphs": recent_form,
        })

    # Individual statistical leaders.
    sport = clean_text(game.get("sport_type"))

    player_notes = []

    player_notes.extend(
        _season_leader_sentences(home, sport, 1)
    )

    player_notes.extend(
        _season_leader_sentences(away, sport, 1)
    )

    if player_notes:
        sections.append({
            "heading": "Players to watch",
            "paragraphs": player_notes,
        })

    # Previous meetings, only when the schedule provides a matching result.
    previous_meetings = []

    for context in (home_context, away_context):
        for item in context.get("head_to_head", [])[:1]:
            opponent = clean_text(item.get("opponent"))
            date = clean_text(item.get("date_label"))
            team_score = item.get("team_score")
            opponent_score = item.get("opponent_score")

            if (
                opponent
                and date
                and team_score is not None
                and opponent_score is not None
            ):
                previous_meetings.append(
                    f"The teams previously met on {date}; "
                    f"{team_score}-{opponent_score} was the final score."
                )
                break

        if previous_meetings:
            break

    if previous_meetings:
        sections.append({
            "heading": "Previous meeting",
            "paragraphs": previous_meetings,
        })

    # Broadcast and venue details.
    need_to_know = _need_to_know(game)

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

    # Include structured form data for the article reader and future
    # editorial-review stage.
    context_data = {
        "home": {
            "recent": home_context["recent"],
            "streak_type": home_context["streak_type"],
            "streak_count": home_context["streak_count"],
            "last_five_record": home_context["last_five_record"],
        },
        "away": {
            "recent": away_context["recent"],
            "streak_type": away_context["streak_type"],
            "streak_count": away_context["streak_count"],
            "last_five_record": away_context["last_five_record"],
        },
    }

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
        "editorial_context": context_data,
    }


def build_preview_brief(
    game: Dict[str, Any],
) -> Dict[str, Any]:
    """Backward-compatible function name for existing callers."""
    return build_preview_story(game)
