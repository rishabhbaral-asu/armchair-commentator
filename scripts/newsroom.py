#!/usr/bin/env python3
"""Tempe Torch automated sports desk.

Collects whitelisted ESPN games, retrieves available ESPN articles and
box-score reporting data, builds fact-based original previews when no wire
preview is available, and publishes:

    index.html
    data/daily_stories.json
    data/daily_scores.json

The page includes clickable full-story reading, a continuously scrolling
score rail, and browser-side score refresh from daily_scores.json.
"""

from __future__ import annotations

import html as html_mod
import json
import logging
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import pytz
import requests

from editorial_engine import fetch_editorial_story, paragraphs_to_html
from editorial_context import build_preview_story as build_context_preview


# ---------------------------------------------------------------------------
# 1. CONFIGURATION
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

MST = pytz.timezone("America/Phoenix")

# Preserved from the existing newsroom configuration.
OPENWEATHER_API_KEY = "ac08c1c364001a27b81d418f26e28315"

LEAGUES = [
    ("basketball", "mens-college-basketball", "MEN'S COLLEGE HOOPS"),
    ("basketball", "womens-college-basketball", "WOMEN'S COLLEGE HOOPS"),
    ("basketball", "nba", "NBA"),
    ("hockey", "nhl", "NHL"),
    ("baseball", "mlb", "MLB"),
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
}

REQUEST_TIMEOUT = 12
_weather_cache: Dict[str, str] = {}


# ---------------------------------------------------------------------------
# 2. GENERAL UTILITIES
# ---------------------------------------------------------------------------


def get_whitelist() -> List[str]:
    """Read followed-team names from scripts/whitelist.txt."""
    script_dir = Path(__file__).resolve().parent
    path = script_dir / "whitelist.txt"

    if not path.exists():
        logging.critical("Whitelist not found at %s", path)
        return []

    try:
        return [
            line.strip().lower()
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
    except OSError as exc:
        logging.error("Failed to read whitelist: %s", exc)
        return []


def clean_text(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def _esc(value: Any) -> str:
    return html_mod.escape(str(value if value is not None else ""), quote=True)


def _safe_color(value: Any, fallback: str = "#a12a38") -> str:
    """Only allow a six-digit hex value in generated inline CSS."""
    raw = str(value or "").strip().lstrip("#")
    if re.fullmatch(r"[0-9a-fA-F]{6}", raw):
        return f"#{raw}"
    return fallback


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        dir=str(path.parent),
        delete=False,
    ) as handle:
        temp_path = Path(handle.name)
        handle.write(content)
    temp_path.replace(path)


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    content = json.dumps(
        payload,
        indent=2,
        ensure_ascii=False,
    )
    _atomic_write_text(path, content + "\n")


def _parse_event_datetime(value: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(
            value.replace("Z", "+00:00")
        ).astimezone(MST)
    except (TypeError, ValueError):
        return None


def _format_game_time(value: str, pattern: str = "%a %-I:%M %p") -> str:
    dt = _parse_event_datetime(value)
    if not dt:
        return "Time TBD"
    try:
        return dt.strftime(pattern)
    except ValueError:
        # Windows-compatible fallback; GitHub Actions normally uses Linux.
        return dt.strftime(pattern.replace("%-I", "%I")).lstrip("0")


def _score_class(my_score: Any, other_score: Any, state: str = "post") -> str:
    """Return a winner/loser class only for completed games."""
    if state != "post":
        return ""
    try:
        mine = int(float(my_score))
        other = int(float(other_score))
    except (TypeError, ValueError):
        return ""

    if mine > other:
        return "win"
    if mine < other:
        return "lose"
    return "tie"


def _game_story_id(game: Dict[str, Any]) -> str:
    return f"game-{game.get('id', '')}"



# ---------------------------------------------------------------------------
# 3. WEATHER
# ---------------------------------------------------------------------------


def get_live_weather(city: str) -> str:
    """Get current conditions for outdoor MLB games; not a game-time forecast."""
    if not city or city == "Unknown City":
        return ""
    if city in _weather_cache:
        return _weather_cache[city]
    if OPENWEATHER_API_KEY == "MISSING_KEY":
        return ""

    url = (
        "https://api.openweathermap.org/data/2.5/weather"
        f"?q={requests.utils.quote(city)}"
        f"&appid={OPENWEATHER_API_KEY}&units=imperial"
    )

    weather = ""
    try:
        response = requests.get(url, timeout=5)
        response.raise_for_status()
        data = response.json()
        weather = (
            f"{round(data['main']['temp'])}°F, "
            f"{data['weather'][0]['main'].lower()}"
        )
    except (requests.RequestException, KeyError, TypeError, ValueError) as exc:
        logging.debug("Weather lookup failed for %s: %s", city, exc)

    _weather_cache[city] = weather
    return weather


# ---------------------------------------------------------------------------
# 4. TEAM AND GAME DATA
# ---------------------------------------------------------------------------


def _extract_team(team_obj: Dict[str, Any]) -> Dict[str, Any]:
    record = ""
    for record_item in team_obj.get("records") or []:
        if record_item.get("type") == "total":
            record = record_item.get("summary", "")
            break

    team = team_obj.get("team") or {}
    curated_rank = team_obj.get("curatedRank")

    if isinstance(curated_rank, dict):
        rank = curated_rank.get("current")
    else:
        rank = curated_rank or team_obj.get("rank")

    return {
        "id": str(team.get("id") or ""),
        "name": team.get("displayName", ""),
        "location": team.get("location", ""),
        "short": team.get("shortDisplayName") or team.get("abbreviation", ""),
        "abbr": team.get("abbreviation", ""),
        "logo": team.get("logo", ""),
        "color": team.get("color", "1a1a1a"),
        "alt_color": team.get("alternateColor", "333333"),
        "record": record,
        "rank": rank,
        "score": team_obj.get("score", "0"),
        "leaders": team_obj.get("leaders") or [],
    }


def _extract_broadcast(comp: Dict[str, Any]) -> str:
    for broadcast in comp.get("broadcasts") or []:
        for name in broadcast.get("names") or []:
            if isinstance(name, dict):
                value = name.get("short") or name.get("name")
            else:
                value = name
            if value:
                return clean_text(value)
    return ""


def _extract_odds(comp: Dict[str, Any]) -> tuple[str, str]:
    odds_list = comp.get("odds") or []
    if not odds_list or not isinstance(odds_list[0], dict):
        return "", ""

    odds = odds_list[0]
    details = clean_text(odds.get("details"))
    total = odds.get("overUnder")
    return details, str(total) if total is not None else ""


def _build_game(
    event: Dict[str, Any],
    sport: str,
    league: str,
    league_label: str,
    whitelist: List[str],
) -> Optional[Dict[str, Any]]:
    """Convert one ESPN scoreboard event to the internal game structure."""
    event_id = str(event.get("id") or "")
    competitions = event.get("competitions") or []

    if not event_id or not competitions:
        return None

    competition = competitions[0]
    competitor_objects = competition.get("competitors") or []

    home_obj = next(
        (item for item in competitor_objects if item.get("homeAway") == "home"),
        None,
    )
    away_obj = next(
        (item for item in competitor_objects if item.get("homeAway") == "away"),
        None,
    )

    if not home_obj or not away_obj:
        logging.debug("Skipping event %s: ESPN home/away metadata missing", event_id)
        return None

    home = _extract_team(home_obj)
    away = _extract_team(away_obj)

    if not any(
        token in team.get("name", "").lower()
        for token in whitelist
        for team in (home, away)
    ):
        return None

    venue_info = competition.get("venue") or {}
    venue_address = venue_info.get("address") or {}
    venue = venue_info.get("fullName") or venue_info.get("name") or "Venue TBD"
    city = venue_address.get("city") or "Unknown City"
    region = venue_address.get("state") or venue_address.get("stateAbbreviation") or ""

    status = event.get("status") or {}
    status_type = status.get("type") or {}
    state = status_type.get("state") or "pre"
    status_name = status_type.get("name") or ""
    is_final = (
        status_type.get("completed") is True
        or state == "post"
        or status_name == "STATUS_FINAL"
    )
    if is_final:
        state = "post"
    elif state not in {"pre", "in", "post"}:
        state = "pre"

    odds_details, over_under = _extract_odds(competition)

    return {
        "id": event_id,
        "iso_date": event.get("date", ""),
        "league": league,
        "league_label": league_label,
        "sport_type": sport,
        "home": home,
        "away": away,
        "status_text": (
            status_type.get("description")
            or status_type.get("detail")
            or status_type.get("shortDetail")
            or "Scheduled"
        ),
        "state": state,
        "is_final": is_final,
        "venue": venue,
        "city": city,
        "region": region,
        "broadcast": _extract_broadcast(competition),
        "odds_details": odds_details,
        "over_under": over_under,
        "weather": "",
        "story": {},
    }


def fetch_games(
    sport: str,
    league: str,
    league_label: str,
    whitelist: List[str],
    seen_ids: Set[str],
) -> List[Dict[str, Any]]:
    """Fetch one league scoreboard and process whitelisted games."""
    url = (
        "https://site.api.espn.com/apis/site/v2/sports/"
        f"{sport}/{league}/scoreboard"
    )
    results: List[Dict[str, Any]] = []

    try:
        response = requests.get(
            url,
            params={"limit": "100"},
            headers=HEADERS,
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        logging.error("Failed to fetch %s scoreboard: %s", league, exc)
        return results

    for event in payload.get("events") or []:
        event_id = str(event.get("id") or "")
        if not event_id or event_id in seen_ids:
            continue

        try:
            game = _build_game(
                event,
                sport,
                league,
                league_label,
                whitelist,
            )
        except Exception:  # Keep a malformed event from stopping the league.
            logging.exception("Could not process event %s (%s)", event_id, league)
            continue

        if game is None:
            continue

        # Current weather is relevant to outdoor baseball, not indoor basketball
        # or hockey. It is labelled as current conditions, never as a forecast.
        if sport == "baseball":
            game["weather"] = get_live_weather(game["city"])

        try:
            game["story"] = fetch_full_narrative(game)
        except Exception:
            logging.exception("Story generation failed for event %s", event_id)
            game["story"] = _fallback_story(game)

        seen_ids.add(event_id)
        results.append(game)

        logging.info(
            "Processed: %s at %s [%s] — %s",
            game["away"]["name"],
            game["home"]["name"],
            game["state"],
            game["story"].get("story_type", "unknown"),
        )

    return results


# ---------------------------------------------------------------------------
# 5. EDITORIAL STORY ROUTING
# ---------------------------------------------------------------------------


def _fallback_story(game: Dict[str, Any]) -> Dict[str, Any]:
    away = game["away"].get("location") or game["away"].get("name") or "Away"
    home = game["home"].get("location") or game["home"].get("name") or "Home"
    headline = f"{away} at {home}"
    if game.get("state") == "post":
        headline = f"{away} and {home}: final"

    body = (
        f"{away} is scheduled to visit {home}. "
        "A fuller report is not available from the current data feed."
    )
    if game.get("state") == "post":
        body = (
            f"{away} and {home} have completed their game. "
            "A detailed report is not available from the current data feed."
        )

    return {
        "headline": headline,
        "body": body,
        "paragraphs": [body],
        "sections": [{"heading": "Game information", "paragraphs": [body]}],
        "story_type": "torch_game_brief",
        "source_name": "Tempe Torch",
        "source_url": "",
        "byline": "Tempe Torch Sports Desk",
        "published_at": "",
        "is_original": True,
    }


def fetch_full_narrative(game: Dict[str, Any]) -> Dict[str, Any]:
    """Prefer ESPN's available article; enrich no-wire previews with context."""
    story = fetch_editorial_story(game)

    # Preserve wire articles exactly as supplied by the editorial engine.
    if story.get("story_type") == "wire_article":
        return story

    # The contextual preview module needs ESPN team IDs. Those are now retained
    # by _extract_team() above. A failure falls back to the engine's safe brief.
    if game.get("state") == "pre":
        try:
            preview = build_context_preview(game)
            if preview and preview.get("headline") and preview.get("body"):
                preview.setdefault("source_name", "Tempe Torch")
                preview.setdefault("byline", "Tempe Torch Sports Desk")
                preview.setdefault("is_original", True)
                return preview
        except Exception:
            logging.exception(
                "Contextual preview unavailable for event %s",
                game.get("id"),
            )

    return story


# ---------------------------------------------------------------------------
# 6. EDITORIAL HTML HELPERS
# ---------------------------------------------------------------------------


def _paragraphs(body: str) -> List[str]:
    return [
        paragraph.strip()
        for paragraph in re.split(r"\n\s*\n", body or "")
        if paragraph.strip()
    ]


def _story_sections(story: Dict[str, Any]) -> List[Dict[str, Any]]:
    sections = story.get("sections")
    if isinstance(sections, list) and sections:
        cleaned = []
        for section in sections:
            if not isinstance(section, dict):
                continue
            paragraphs = [
                clean_text(item)
                for item in section.get("paragraphs", [])
                if clean_text(item)
            ]
            if paragraphs:
                cleaned.append({
                    "heading": clean_text(section.get("heading")),
                    "paragraphs": paragraphs,
                })
        if cleaned:
            return cleaned

    paragraphs = story.get("paragraphs")
    if not isinstance(paragraphs, list) or not paragraphs:
        paragraphs = _paragraphs(story.get("body", ""))

    return [{
        "heading": "",
        "paragraphs": [clean_text(p) for p in paragraphs if clean_text(p)],
    }] if paragraphs else []


def _first_paragraph(story: Dict[str, Any]) -> str:
    sections = _story_sections(story)
    for section in sections:
        if section.get("paragraphs"):
            return section["paragraphs"][0]
    return clean_text(story.get("body", ""))


def _story_type_label(story: Dict[str, Any]) -> str:
    story_type = story.get("story_type", "")
    if story_type == "wire_article":
        return clean_text(story.get("source_name") or "ESPN")
    if story_type in {"torch_preview", "torch_preview_brief"}:
        return "TEMPE TORCH PREVIEW"
    if story_type == "torch_recap":
        return "TEMPE TORCH RECAP"
    return "TEMPE TORCH GAME BRIEF"


def _meta_chips(game: Dict[str, Any]) -> str:
    chips: List[str] = []
    if game.get("broadcast"):
        chips.append(f'<span class="chip">TV: {_esc(game["broadcast"])}</span>')
    if game.get("odds_details"):
        total = f' · O/U {game["over_under"]}' if game.get("over_under") else ""
        chips.append(
            f'<span class="chip chip-odds">{_esc(game["odds_details"] + total)}</span>'
        )
    if game.get("weather"):
        chips.append(
            f'<span class="chip">Current conditions: {_esc(game["weather"])}</span>'
        )
    return f'<div class="card-meta">{"".join(chips)}</div>' if chips else ""


def _score_class(my_score: Any, other_score: Any, state: str) -> str:
    return _score_class_value(my_score, other_score, state)


def _score_class_value(my_score: Any, other_score: Any, state: str) -> str:
    if state != "post":
        return ""
    try:
        mine = int(float(my_score))
        other = int(float(other_score))
    except (TypeError, ValueError):
        return ""
    if mine > other:
        return "win"
    if mine < other:
        return "lose"
    return "tie"


def _status_text(game: Dict[str, Any]) -> str:
    if game.get("state") == "in":
        return clean_text(game.get("status_text") or "LIVE")
    if game.get("state") == "post":
        return "FINAL"
    return _format_game_time(game.get("iso_date", "")) + " AZ"


def _scoreboard_row(game: Dict[str, Any]) -> str:
    home = game["home"]
    away = game["away"]
    state = game.get("state", "pre")
    game_id = _esc(game.get("id", ""))

    return f"""
      <div class="scoreboard-row" data-game-id="{game_id}">
        <div class="score-team">
          <img src="{_esc(away.get('logo', ''))}" alt="">
          <span class="score-team-name">{_esc(away.get('short') or away.get('name'))}</span>
          <strong class="score-number {_score_class(away.get('score'), home.get('score'), state)}" data-score="away">{_esc(away.get('score', '0'))}</strong>
        </div>
        <div class="score-team">
          <img src="{_esc(home.get('logo', ''))}" alt="">
          <span class="score-team-name">{_esc(home.get('short') or home.get('name'))}</span>
          <strong class="score-number {_score_class(home.get('score'), away.get('score'), state)}" data-score="home">{_esc(home.get('score', '0'))}</strong>
        </div>
        <span class="game-status {'is-live' if state == 'in' else ''}" data-live-status>{_esc(_status_text(game))}</span>
      </div>
    """


def _ticker_item(game: Dict[str, Any], interactive: bool = True) -> str:
    home = game["home"]
    away = game["away"]
    game_id = _esc(game.get("id", ""))
    story_id = _esc(_game_story_id(game))
    state = game.get("state", "pre")
    status = _status_text(game)

    tag = "button" if interactive else "div"
    attrs = (
        f'type="button" data-story-id="{story_id}" '
        f'aria-label="Open {_esc(away.get("short") or away.get("name"))} '
        f'at {_esc(home.get("short") or home.get("name"))} story"'
        if interactive else 'aria-hidden="true"'
    )
    away_class = _score_class(away.get("score"), home.get("score"), state)
    home_class = _score_class(home.get("score"), away.get("score"), state)

    return f"""
      <{tag} class="ticker-game" {attrs} data-game-id="{game_id}">
        <img src="{_esc(away.get('logo', ''))}" alt="">
        <span class="ticker-team">{_esc(away.get('short') or away.get('abbr') or away.get('name'))}</span>
        <strong class="ticker-score {away_class}" data-score="away">{_esc(away.get('score', '0'))}</strong>
        <span class="ticker-at">@</span>
        <strong class="ticker-score {home_class}" data-score="home">{_esc(home.get('score', '0'))}</strong>
        <img src="{_esc(home.get('logo', ''))}" alt="">
        <span class="ticker-team">{_esc(home.get('short') or home.get('abbr') or home.get('name'))}</span>
        <span class="ticker-status {'is-live' if state == 'in' else ''}" data-live-status>{_esc(status)}</span>
      </{tag}>
    """


def _score_ticker(games: List[Dict[str, Any]]) -> str:
    if not games:
        return '<div class="score-ticker-empty">No followed-team games on the current slate.</div>'

    first_set = "".join(_ticker_item(game, True) for game in games)
    second_set = "".join(_ticker_item(game, False) for game in games)
    duration = max(35, min(110, len(games) * 7))

    return f"""
      <section class="score-ticker" aria-label="Scores and schedules">
        <div class="ticker-track" style="--ticker-duration:{duration}s">
          <div class="ticker-group">{first_set}</div>
          <div class="ticker-group" aria-hidden="true">{second_set}</div>
        </div>
      </section>
    """


# ---------------------------------------------------------------------------
# 7. PAGE DESIGN
# ---------------------------------------------------------------------------

CSS = r"""
@import url('https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700;800&family=Roboto+Slab:wght@600;700;800&display=swap');
:root {
  --page: #f3f4f5;
  --paper: #ffffff;
  --navy: #17212b;
  --navy-2: #263442;
  --ink: #171c22;
  --muted: #697581;
  --line: #dfe3e7;
  --red: #a92d3d;
  --red-dark: #842130;
  --soft: #eef1f3;
  --green: #28734d;
}
* { box-sizing: border-box; }
html { scroll-behavior: smooth; }
body { margin: 0; background: var(--page); color: var(--ink); font-family: 'DM Sans', Arial, sans-serif; }
button { font: inherit; }
.masthead { position: sticky; top: 0; z-index: 50; background: var(--navy); color: #fff; border-bottom: 3px solid var(--red); }
.masthead-inner { max-width: 1240px; height: 66px; margin: auto; padding: 0 22px; display: flex; align-items: center; gap: 26px; }
.brand { display: flex; align-items: baseline; gap: 12px; color: #fff; font-family: 'Roboto Slab', Georgia, serif; font-size: 1.5rem; font-weight: 800; letter-spacing: -.5px; white-space: nowrap; }
.brand small { color: #bec8d0; font: 700 .62rem 'DM Sans', sans-serif; letter-spacing: 2px; }
.nav-links { display: flex; align-items: center; gap: 20px; margin-left: 20px; }
.nav-links a { color: #e0e5e9; text-decoration: none; text-transform: uppercase; letter-spacing: 1px; font-size: .72rem; font-weight: 800; }
.nav-links a:hover { color: #fff; text-decoration: underline; text-underline-offset: 5px; }
.mast-clock { display: flex; align-items: center; gap: 12px; margin-left: auto; color: #cbd3da; font-size: .76rem; font-weight: 700; white-space: nowrap; }
.clock-live { color: #ffb7bf; }
.live-dot { width: 7px; height: 7px; display: inline-block; border-radius: 50%; background: #dd4859; margin-right: 7px; }
.score-ticker { background: #0f1720; color: #fff; overflow: hidden; border-bottom: 1px solid #34414d; }
.ticker-track { display: flex; width: max-content; animation: ticker-move var(--ticker-duration) linear infinite; }
.ticker-group { display: flex; flex: 0 0 auto; gap: 2px; padding-right: 2px; }
.ticker-game { height: 48px; min-width: 205px; display: inline-flex; align-items: center; gap: 8px; padding: 0 14px; border: 0; border-right: 1px solid #263441; background: transparent; color: #f3f5f7; text-align: left; cursor: pointer; }
.ticker-game:hover, .ticker-game:focus-visible { background: #263442; outline: none; }
.ticker-game img { width: 21px; height: 21px; object-fit: contain; }
.ticker-team { font-size: .73rem; font-weight: 700; white-space: nowrap; }
.ticker-score { min-width: 17px; font-size: .87rem; text-align: center; font-variant-numeric: tabular-nums; }
.ticker-score.lose { color: #84919d; }
.ticker-score.tie { color: #f5f5f5; }
.ticker-at { color: #73808c; font-size: .72rem; }
.ticker-status { margin-left: auto; color: #b2bdc7; font-size: .62rem; font-weight: 800; letter-spacing: .5px; white-space: nowrap; }
.ticker-status.is-live { color: #ff6e7d; }
@keyframes ticker-move { from { transform: translateX(0); } to { transform: translateX(-50%); } }
.score-ticker:hover .ticker-track, .score-ticker:focus-within .ticker-track { animation-play-state: paused; }
.score-ticker-empty { padding: 13px 22px; color: #bac4cd; font-size: .8rem; text-align: center; }
.page { max-width: 1240px; margin: auto; padding: 28px 22px 64px; }
.edition-line { display: flex; align-items: center; gap: 12px; margin: 0 0 18px; color: var(--muted); font-size: .72rem; font-weight: 800; letter-spacing: 1.3px; text-transform: uppercase; }
.edition-line:after { content: ''; height: 1px; flex: 1; background: var(--line); }
.hero { display: grid; grid-template-columns: minmax(0, 1.45fr) minmax(260px, .8fr); min-height: 330px; margin: 0 0 38px; background: var(--paper); border: 1px solid var(--line); box-shadow: 0 2px 8px rgba(16,30,42,.045); }
.hero-copy { display: flex; flex-direction: column; align-items: flex-start; justify-content: center; padding: 34px 38px; }
.kicker { display: inline-block; margin-bottom: 14px; color: var(--red); font-size: .7rem; font-weight: 800; letter-spacing: 1.6px; text-transform: uppercase; }
.hero-headline { max-width: 760px; margin: 0 0 15px; font: 800 clamp(2rem, 4vw, 3.2rem)/1.08 'Roboto Slab', Georgia, serif; letter-spacing: -.8px; }
.story-link-button { padding: 0; border: 0; background: transparent; color: inherit; font: inherit; text-align: left; cursor: pointer; }
.story-link-button:hover { color: var(--red-dark); }
.hero-deck { max-width: 700px; margin: 0 0 20px; color: #515d68; font-size: 1rem; line-height: 1.65; }
.story-byline { color: #78838d; font-size: .7rem; font-weight: 700; letter-spacing: .6px; text-transform: uppercase; }
.hero-actions { display: flex; gap: 16px; align-items: center; margin-top: 22px; }
.read-story { display: inline-flex; align-items: center; gap: 8px; padding: 10px 15px; border: 0; background: var(--red); color: #fff; font-size: .75rem; font-weight: 800; letter-spacing: .5px; text-transform: uppercase; cursor: pointer; }
.read-story:hover { background: var(--red-dark); }
.hero-image-panel { position: relative; min-height: 280px; overflow: hidden; background: linear-gradient(145deg, #263544, #101820); }
.hero-image-panel img { width: 100%; height: 100%; min-height: 330px; display: block; object-fit: cover; }
.hero-image-placeholder { height: 100%; min-height: 330px; display: flex; align-items: center; justify-content: center; color: #dce3e9; font: 800 1rem 'Roboto Slab', Georgia, serif; letter-spacing: 2px; }
.hero-image-caption { position: absolute; right: 0; bottom: 0; left: 0; padding: 22px 16px 12px; background: linear-gradient(transparent, rgba(0,0,0,.7)); color: #fff; font-size: .68rem; }
.section-head { display: flex; align-items: center; gap: 14px; margin: 36px 0 16px; }
.section-title { color: var(--navy); font: 800 1.2rem 'Roboto Slab', Georgia, serif; letter-spacing: .1px; }
.section-rule { height: 1px; flex: 1; background: #cbd2d8; }
.card-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 340px), 1fr)); gap: 18px; }
.card { display: flex; flex-direction: column; overflow: hidden; background: var(--paper); border: 1px solid var(--line); box-shadow: 0 1px 4px rgba(16,30,42,.035); transition: box-shadow .15s ease, transform .15s ease; }
.card:hover { box-shadow: 0 5px 18px rgba(16,30,42,.09); transform: translateY(-2px); }
.card-top { height: 4px; }
.card-scoreboard { padding: 5px 0; background: var(--navy); color: #fff; }
.scoreboard-row { display: grid; grid-template-columns: 1fr auto; align-items: center; gap: 4px 10px; padding: 8px 13px; }
.score-team { display: grid; grid-template-columns: 24px minmax(0, 1fr) 28px; align-items: center; gap: 8px; min-width: 0; font-size: .77rem; font-weight: 700; }
.score-team img { width: 23px; height: 23px; object-fit: contain; }
.score-team-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.score-number { text-align: right; font: 700 1.05rem 'Roboto Slab', Georgia, serif; font-variant-numeric: tabular-nums; }
.score-number.lose { color: #87939f; }
.score-number.tie { color: #fff; }
.game-status { grid-column: 1 / -1; justify-self: end; color: #b9c4cd; font-size: .61rem; font-weight: 800; letter-spacing: .6px; text-transform: uppercase; }
.game-status.is-live { color: #ff7785; }
.card-body { flex: 1; padding: 17px 19px 18px; }
.card-sport { margin-bottom: 9px; color: var(--red); font-size: .66rem; font-weight: 800; letter-spacing: 1.3px; text-transform: uppercase; }
.card-headline { margin: 0 0 10px; font: 700 1.17rem/1.3 'Roboto Slab', Georgia, serif; }
.card-headline button { color: var(--ink); }
.card-headline button:hover { color: var(--red-dark); }
.card-snippet { color: #64707b; font-size: .86rem; line-height: 1.6; }
.card-actions { margin-top: 13px; }
.card-meta { display: flex; flex-wrap: wrap; gap: 6px; padding: 0 19px 16px; }
.chip { padding: 4px 8px; background: var(--soft); color: #58646f; font-size: .63rem; font-weight: 700; }
.chip-odds { color: #725d34; }
.empty-state { padding: 26px; background: var(--paper); border: 1px solid var(--line); color: var(--muted); }
.footer { margin-top: 48px; padding: 25px 20px 35px; border-top: 1px solid var(--line); color: #78838d; font-size: .75rem; line-height: 1.7; text-align: center; }
.footer strong { color: var(--navy); font: 800 .95rem 'Roboto Slab', Georgia, serif; letter-spacing: .5px; }
.last-updated { display: block; margin-top: 5px; color: #64717d; font-size: .68rem; }
/* Article reader */
.story-dialog { width: min(880px, calc(100% - 24px)); max-width: 880px; max-height: 92vh; padding: 0; border: 0; background: #fff; color: var(--ink); box-shadow: 0 18px 70px rgba(0,0,0,.35); }
.story-dialog::backdrop { background: rgba(9,17,25,.76); }
.reader-shell { position: relative; padding: 48px clamp(22px, 5vw, 70px) 45px; overflow-y: auto; }
.reader-close { position: sticky; top: -30px; float: right; z-index: 3; width: 36px; height: 36px; margin: -28px -44px 0 0; border: 1px solid #d8dde1; border-radius: 50%; background: #fff; color: #26323d; font-size: 1.45rem; cursor: pointer; }
.reader-kicker { margin-bottom: 12px; color: var(--red); font-size: .68rem; font-weight: 800; letter-spacing: 1.5px; text-transform: uppercase; }
.reader-title { margin: 0 0 14px; color: #18212a; font: 800 clamp(1.8rem, 4vw, 2.7rem)/1.12 'Roboto Slab', Georgia, serif; }
.reader-meta { padding-bottom: 18px; border-bottom: 1px solid #e0e4e7; color: #78838d; font-size: .72rem; font-weight: 700; }
.reader-image { display: block; width: 100%; max-height: 420px; margin: 24px 0 8px; object-fit: cover; }
.reader-caption { margin-bottom: 20px; color: #7b858e; font-size: .68rem; }
.reader-body { max-width: 70ch; margin: 25px auto 0; color: #292f35; font: 1.08rem/1.82 Georgia, 'Times New Roman', serif; }
.reader-body p { margin: 0 0 19px; }
.reader-body h2 { margin: 31px 0 12px; color: #263441; font: 800 .88rem 'DM Sans', sans-serif; letter-spacing: 1px; text-transform: uppercase; }
.reader-source { max-width: 70ch; margin: 30px auto 0; padding-top: 18px; border-top: 1px solid #e0e4e7; color: #6d7882; font-size: .75rem; }
.reader-source a { color: var(--red-dark); font-weight: 700; text-decoration: none; }
.reader-source a:hover { text-decoration: underline; }
@media (max-width: 900px) { .hero { grid-template-columns: 1fr; } .hero-image-panel, .hero-image-placeholder { min-height: 210px; } .hero-image-panel img { min-height: 210px; max-height: 290px; } .nav-links { display: none; } }
@media (max-width: 600px) { .masthead-inner { height: 58px; padding: 0 14px; } .brand { font-size: 1.25rem; } .brand small { display: none; } .mast-clock { font-size: .65rem; } .page { padding: 20px 13px 45px; } .hero-copy { padding: 25px 22px; } .hero-headline { font-size: 1.85rem; } .ticker-game { min-width: 185px; padding: 0 10px; } .card-grid { grid-template-columns: 1fr; } .reader-shell { padding: 43px 21px 30px; } .reader-close { margin-right: -10px; } }
@media (prefers-reduced-motion: reduce) { *, *::before, *::after { scroll-behavior: auto !important; animation-duration: .01ms !important; animation-iteration-count: 1 !important; transition-duration: .01ms !important; } }
"""


# ---------------------------------------------------------------------------
# 8. CLIENT-SIDE INTERACTIVITY
# ---------------------------------------------------------------------------

PAGE_JS = r"""
<script>
(() => {
  'use strict';
  const STORIES_URL = './data/daily_stories.json';
  const SCORES_URL = './data/daily_scores.json';
  const REFRESH_MS = 60000;
  let storiesPromise = null;

  const byId = id => document.getElementById(id);
  const text = (node, value) => { if (node) node.textContent = value || ''; };

  function updateClock() {
    const clock = byId('clock');
    if (!clock) return;
    clock.textContent = new Date().toLocaleTimeString('en-US', {
      hour: 'numeric', minute: '2-digit', second: '2-digit',
      hour12: true, timeZone: 'America/Phoenix'
    }) + ' AZ';
  }

  async function getJSON(path) {
    const response = await fetch(path + '?_=' + Date.now(), { cache: 'no-store' });
    if (!response.ok) throw new Error('HTTP ' + response.status);
    return response.json();
  }

  function loadStories() {
    if (!storiesPromise) {
      storiesPromise = getJSON(STORIES_URL).catch(error => {
        storiesPromise = null;
        throw error;
      });
    }
    return storiesPromise;
  }

  function appendParagraph(parent, value) {
    const p = document.createElement('p');
    p.textContent = String(value || '');
    parent.appendChild(p);
  }

  function ensureDialog() {
    let dialog = byId('story-dialog');
    if (dialog) return dialog;

    dialog = document.createElement('dialog');
    dialog.id = 'story-dialog';
    dialog.className = 'story-dialog';
    dialog.innerHTML = `
      <div class="reader-shell">
        <button class="reader-close" type="button" aria-label="Close article">×</button>
        <div class="reader-kicker"></div>
        <h1 class="reader-title"></h1>
        <div class="reader-meta"></div>
        <div class="reader-media"></div>
        <div class="reader-body"></div>
        <div class="reader-source"></div>
      </div>`;
    document.body.appendChild(dialog);

    dialog.querySelector('.reader-close').addEventListener('click', () => dialog.close());
    dialog.addEventListener('click', event => {
      if (event.target === dialog) dialog.close();
    });
    return dialog;
  }

  function validHttpUrl(value) {
    try {
      const url = new URL(value, window.location.href);
      return ['http:', 'https:'].includes(url.protocol) ? url.href : '';
    } catch (_) { return ''; }
  }

  function openArticle(story) {
    const dialog = ensureDialog();
    const root = dialog.querySelector('.reader-shell');
    const kicker = root.querySelector('.reader-kicker');
    const title = root.querySelector('.reader-title');
    const meta = root.querySelector('.reader-meta');
    const media = root.querySelector('.reader-media');
    const body = root.querySelector('.reader-body');
    const source = root.querySelector('.reader-source');

    text(kicker, story.sport || story.source_name || 'SPORTS');
    text(title, story.headline || 'Game report');
    text(meta, [story.byline, story.source_name, story.published_at]
      .filter(Boolean).join(' · '));

    media.replaceChildren();
    body.replaceChildren();
    source.replaceChildren();

    const imageUrl = validHttpUrl(story.image_url || '');
    if (imageUrl) {
      const img = document.createElement('img');
      img.className = 'reader-image';
      img.src = imageUrl;
      img.alt = story.image_caption || '';
      img.loading = 'lazy';
      media.appendChild(img);
      if (story.image_caption) {
        const caption = document.createElement('div');
        caption.className = 'reader-caption';
        caption.textContent = story.image_caption;
        media.appendChild(caption);
      }
    }

    if (Array.isArray(story.sections) && story.sections.length) {
      story.sections.forEach(section => {
        if (section.heading) {
          const heading = document.createElement('h2');
          heading.textContent = section.heading;
          body.appendChild(heading);
        }
        (section.paragraphs || []).forEach(p => appendParagraph(body, p));
      });
    } else {
      String(story.body || '').split(/\n\s*\n/).filter(Boolean)
        .forEach(p => appendParagraph(body, p));
    }

    const sourceUrl = validHttpUrl(story.source_url || '');
    if (sourceUrl) {
      const link = document.createElement('a');
      link.href = sourceUrl;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      link.textContent = 'Read the original report at ' + (story.source_name || 'the source') + ' ↗';
      source.appendChild(link);
    } else if (story.is_original) {
      source.textContent = 'Original Tempe Torch coverage.';
    }

    if (!dialog.open) dialog.showModal();
    history.replaceState(null, '', '#' + encodeURIComponent(story.id || ''));
  }

  async function handleStoryClick(event) {
    const trigger = event.target.closest('[data-story-id]');
    if (!trigger) return;
    event.preventDefault();
    const storyId = trigger.dataset.storyId;
    try {
      const data = await loadStories();
      const story = (data.stories || []).find(item => item.id === storyId);
      if (!story) throw new Error('Story not found: ' + storyId);
      openArticle(story);
    } catch (error) {
      console.error('Unable to open article:', error);
    }
  }

  function updateGameNode(node, game) {
    const away = node.querySelector('[data-score="away"]');
    const home = node.querySelector('[data-score="home"]');
    const state = game.state || 'pre';

    if (away) away.textContent = game.away_score ?? '0';
    if (home) home.textContent = game.home_score ?? '0';

    [away, home].forEach(scoreNode => {
      if (!scoreNode) return;
      scoreNode.classList.remove('win', 'lose', 'tie');
    });
    if (state === 'post') {
      const a = Number(game.away_score);
      const h = Number(game.home_score);
      if (Number.isFinite(a) && Number.isFinite(h)) {
        if (away) away.classList.add(a > h ? 'win' : a < h ? 'lose' : 'tie');
        if (home) home.classList.add(h > a ? 'win' : h < a ? 'lose' : 'tie');
      }
    }

    const status = node.querySelector('[data-live-status]');
    if (status) {
      status.classList.toggle('is-live', state === 'in');
      let label = game.status || 'Scheduled';
      if (state === 'post') label = 'FINAL';
      status.textContent = state === 'pre' && game.display_time ? game.display_time : label;
    }
    node.dataset.gameState = state;
  }

  async function refreshScores() {
    try {
      const data = await getJSON(SCORES_URL);
      const games = data.games || [];
      const byGameId = new Map(games.map(game => [String(game.game_id), game]));
      document.querySelectorAll('[data-game-id]').forEach(node => {
        const game = byGameId.get(String(node.dataset.gameId));
        if (game) updateGameNode(node, game);
      });

      const updated = byId('last-updated');
      if (updated && data.updated) {
        const date = new Date(data.updated);
        if (!Number.isNaN(date.getTime())) {
          updated.textContent = 'Scores last published ' + date.toLocaleTimeString('en-US', {
            hour: 'numeric', minute: '2-digit', timeZone: 'America/Phoenix'
          }) + ' Arizona time';
        }
      }
    } catch (error) {
      console.warn('Score refresh failed:', error);
    }
  }

  document.addEventListener('click', handleStoryClick);
  updateClock();
  setInterval(updateClock, 1000);
  refreshScores();
  setInterval(() => {
    if (!document.hidden) refreshScores();
  }, REFRESH_MS);

  // Support direct article links such as index.html#game-401873110.
  window.addEventListener('load', async () => {
    const storyId = decodeURIComponent(location.hash.slice(1));
    if (!storyId.startsWith('game-')) return;
    try {
      const data = await loadStories();
      const story = (data.stories || []).find(item => item.id === storyId);
      if (story) openArticle(story);
    } catch (error) {
      console.warn('Could not load linked story:', error);
    }
  });
})();
</script>
"""


# ---------------------------------------------------------------------------
# 9. PAGE COMPONENTS
# ---------------------------------------------------------------------------


def _hero(games: List[Dict[str, Any]]) -> str:
    live = [game for game in games if game.get("state") == "in"]
    finals = sorted(
        [game for game in games if game.get("state") == "post"],
        key=lambda game: game.get("iso_date", ""),
    )
    upcoming = sorted(
        [game for game in games if game.get("state") == "pre"],
        key=lambda game: game.get("iso_date", ""),
    )

    if live:
        game = live[0]
        tag = f"LIVE · {game['league_label']}"
    elif finals:
        game = finals[-1]
        tag = f"FINAL · {game['league_label']}"
    elif upcoming:
        game = upcoming[0]
        tag = f"UP NEXT · {game['league_label']}"
    else:
        return ""

    story = game.get("story") or {}
    headline = story.get("headline") or (
        f"{game['away']['name']} at {game['home']['name']}"
    )
    story_id = _esc(_game_story_id(game))
    deck = _first_paragraph(story)
    if len(deck) > 300:
        deck = deck[:deck.rfind(" ", 0, 300)].rstrip() + " …"

    source_label = _story_type_label(story)
    byline = clean_text(story.get("byline"))
    image_url = clean_text(story.get("image"))
    if not image_url.startswith(("https://", "http://")) or "teamlogos" in image_url.lower():
        image_panel = '<div class="hero-image-placeholder">TEMPE TORCH</div>'
    else:
        image_panel = (
            f'<img src="{_esc(image_url)}" alt="{_esc(story.get("caption", ""))}" loading="lazy">'
            + (
                f'<div class="hero-image-caption">{_esc(story.get("caption"))}</div>'
                if story.get("caption") else ""
            )
        )

    date_value = _parse_event_datetime(game.get("iso_date", ""))
    date_label = date_value.strftime("%B %-d") if date_value else ""
    meta = " · ".join(item for item in [source_label, byline, date_label] if item)

    return f"""
      <section class="hero" aria-label="Featured story">
        <div class="hero-copy">
          <div class="kicker">{_esc(tag)}</div>
          <h1 class="hero-headline">
            <button class="story-link-button" type="button" data-story-id="{story_id}">{_esc(headline)}</button>
          </h1>
          <p class="hero-deck">{_esc(deck)}</p>
          <div class="story-byline">{_esc(meta)}</div>
          <div class="hero-actions">
            <button class="read-story" type="button" data-story-id="{story_id}">Read full story <span aria-hidden="true">→</span></button>
          </div>
        </div>
        <div class="hero-image-panel">{image_panel}</div>
      </section>
    """


def _card(game: Dict[str, Any]) -> str:
    home = game["home"]
    away = game["away"]
    story = game.get("story") or {}
    story_id = _esc(_game_story_id(game))
    headline = story.get("headline") or f"{away['name']} at {home['name']}"
    snippet = _first_paragraph(story)
    if len(snippet) > 265:
        snippet = snippet[:snippet.rfind(" ", 0, 265)].rstrip() + " …"

    return f"""
      <article class="card" data-game-id="{_esc(game.get('id', ''))}">
        <div class="card-top" style="background:{_safe_color(home.get('color'))}"></div>
        <div class="card-scoreboard">{_scoreboard_row(game)}</div>
        <div class="card-body">
          <div class="card-sport">{_esc(game.get('league_label', 'SPORTS'))} · {_esc(_story_type_label(story))}</div>
          <h3 class="card-headline"><button class="story-link-button" type="button" data-story-id="{story_id}">{_esc(headline)}</button></h3>
          <div class="card-snippet">{_esc(snippet)}</div>
          <div class="card-actions"><button class="story-cta read-story" type="button" data-story-id="{story_id}">Read full story →</button></div>
        </div>
        {_meta_chips(game)}
      </article>
    """


def generate_html(games: List[Dict[str, Any]]) -> None:
    now = datetime.now(MST)
    script_dir = Path(__file__).resolve().parent
    root_path = script_dir.parent / "index.html"

    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for game in games:
        grouped.setdefault(game["league_label"], []).append(game)

    section_html = []
    for _, _, label in LEAGUES:
        group = grouped.get(label)
        if not group:
            continue
        cards = "\n".join(_card(game) for game in group)
        section_html.append(
            f'<section class="league-section" id="{_esc(re.sub(r"[^a-z0-9]+", "-", label.lower().replace("'", "")).strip("-"))}">'
            f'<div class="section-head"><h2 class="section-title">{_esc(label)}</h2><span class="section-rule"></span></div>'
            f'<div class="card-grid">{cards}</div></section>'
        )

    date_line = now.strftime("%A, %B %-d, %Y")
    updated = now.strftime("%-I:%M %p Arizona time")
    live_count = sum(1 for game in games if game.get("state") == "in")
    ticker = _score_ticker(games)
    hero = _hero(games)

    if not hero:
        hero = (
            '<div class="empty-state"><strong>Today\'s slate</strong><br>'
            'No games involving followed teams are currently available.</div>'
        )

    if not section_html:
        section_html.append(
            '<div class="empty-state">No whitelisted games are available right now. Check back after the next scoreboard update.</div>'
        )

    live_text = (
        f'<span class="clock-live"><span class="live-dot"></span>{live_count} LIVE</span>'
        if live_count else "TEMPE TORCH SPORTS DESK"
    )

    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#17212b">
<meta name="description" content="Tempe Torch sports coverage: scores, previews and game reports for followed teams.">
<meta property="og:title" content="Tempe Torch — Sports Desk">
<meta property="og:description" content="Scores, previews and game reports.">
<title>Tempe Torch — Sports Desk</title>
<style>{CSS}</style>
</head>
<body>
<header class="masthead">
  <div class="masthead-inner">
    <div class="brand">TEMPE TORCH <small>SPORTS DESK</small></div>
    <nav class="nav-links" aria-label="Sports sections">
      <a href="#mens-college-hoops">Men's hoops</a>
      <a href="#womens-college-hoops">Women's hoops</a>
      <a href="#nba">NBA</a>
      <a href="#nhl">NHL</a>
      <a href="#mlb">MLB</a>
    </nav>
    <div class="mast-clock">
      <span>{_esc(date_line)}</span>
      <span>{live_text}</span>
      <span id="clock">—</span>
    </div>
  </div>
</header>
{ticker}
<main class="page">
  <div class="edition-line">Arizona edition · {_esc(date_line)} · Scores and stories</div>
  {hero}
  {''.join(section_html)}
</main>
<footer class="footer">
  <strong>TEMPE TORCH SPORTS DESK</strong><br>
  Scores and schedules via ESPN. Source articles are attributed to their publisher; original briefs are identified as Tempe Torch coverage.
  <span class="last-updated" id="last-updated">Page generated {_esc(updated)}</span>
</footer>
{PAGE_JS}
</body>
</html>"""

    try:
        _atomic_write_text(root_path, page)
        logging.info("Successfully generated HTML at %s", root_path)
    except OSError:
        logging.exception("Failed to write generated HTML")


# ---------------------------------------------------------------------------
# 10. JSON EXPORTS
# ---------------------------------------------------------------------------


def _leader_phrases(leaders: List[Dict[str, Any]], max_n: int = 2) -> List[str]:
    phrases = []
    for stat in leaders or []:
        entries = stat.get("leaders") or []
        if not entries:
            continue
        athlete = entries[0].get("athlete") or {}
        player = clean_text(athlete.get("displayName"))
        value = clean_text(entries[0].get("displayValue"))
        abbreviation = clean_text(stat.get("abbreviation"))
        if player and value:
            phrases.append(f"{player} ({value} {abbreviation})")
        if len(phrases) >= max_n:
            break
    return phrases


def _game_public_record(game: Dict[str, Any]) -> Dict[str, Any]:
    home = game["home"]
    away = game["away"]
    return {
        "game_id": str(game["id"]),
        "sport": game["sport_type"].upper(),
        "league": game["league"],
        "league_label": game["league_label"],
        "date": game["iso_date"],
        "display_time": _format_game_time(game.get("iso_date", "")) + " AZ",
        "status": game["status_text"],
        "state": game["state"],
        "venue": game["venue"],
        "location": game["city"],
        "region": game.get("region", ""),
        "odds": game["odds_details"],
        "broadcast": game.get("broadcast", ""),
        "home": home["name"],
        "home_short": home.get("short", ""),
        "home_record": home["record"],
        "home_score": home["score"],
        "home_logo": home["logo"],
        "away": away["name"],
        "away_short": away.get("short", ""),
        "away_record": away["record"],
        "away_score": away["score"],
        "away_logo": away["logo"],
        "leaders": _leader_phrases(home["leaders"]) + _leader_phrases(away["leaders"]),
    }


def export_json(games: List[Dict[str, Any]]) -> None:
    now = datetime.now(MST)
    script_dir = Path(__file__).resolve().parent
    data_dir = script_dir.parent / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    stories = []
    public_games = []

    for game in games:
        home = game["home"]
        away = game["away"]
        story = game.get("story") or {}
        story_id = _game_story_id(game)
        sections = _story_sections(story)

        stories.append({
            "id": story_id,
            "type": "lead" if game["state"] == "in" else "grid",
            "sport": f"{game['sport_type'].upper()} · {game['league'].upper()}",
            "league_label": game["league_label"],
            "headline": story.get("headline") or f"{away['name']} at {home['name']}",
            "subhead": game["status_text"],
            "dateline": game["city"],
            "body": story.get("body") or "",
            "sections": sections,
            "image_url": story.get("image") or "",
            "image_caption": story.get("caption") or "",
            "story_type": story.get("story_type", ""),
            "source_name": story.get("source_name", ""),
            "source_url": story.get("source_url", ""),
            "byline": story.get("byline", ""),
            "published_at": story.get("published_at", ""),
            "is_original": bool(story.get("is_original", False)),
            "game_data": _game_public_record(game),
            "box_score": story.get("reporting_packet") or None,
        })

        public_games.append(_game_public_record(game))

    stories_payload = {
        "meta": {
            "date": now.strftime("%A, %B %-d, %Y"),
            "last_updated": now.strftime("%-I:%M %p"),
            "timezone": "America/Phoenix",
            "staff": ["Tempe Torch Sports Desk"],
        },
        "stories": stories,
    }

    scores_payload = {
        "updated": now.isoformat(),
        "timezone": "America/Phoenix",
        "games": public_games,
    }

    try:
        _atomic_write_json(data_dir / "daily_stories.json", stories_payload)
        _atomic_write_json(data_dir / "daily_scores.json", scores_payload)
        logging.info("Data exports written to %s", data_dir)
    except OSError:
        logging.exception("Failed to write data exports")


# ---------------------------------------------------------------------------
# 11. MAIN
# ---------------------------------------------------------------------------


def main() -> None:
    logging.info("Starting Tempe Torch sports desk run")

    whitelist = get_whitelist()
    if not whitelist:
        logging.warning("Whitelist is empty; no games will be processed")

    all_games: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()

    for sport, league, label in LEAGUES:
        logging.info("Fetching %s", label)
        all_games.extend(
            fetch_games(
                sport,
                league,
                label,
                whitelist,
                seen_ids,
            )
        )

    all_games.sort(key=lambda game: game.get("iso_date", ""))

    generate_html(all_games)
    export_json(all_games)

    live_count = sum(1 for game in all_games if game.get("state") == "in")
    final_count = sum(1 for game in all_games if game.get("state") == "post")
    upcoming_count = sum(1 for game in all_games if game.get("state") == "pre")

    logging.info(
        "Run complete: %d games (%d live, %d final, %d upcoming)",
        len(all_games),
        live_count,
        final_count,
        upcoming_count,
    )


if __name__ == "__main__":
    main()
