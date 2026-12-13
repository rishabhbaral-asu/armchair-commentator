
#!/usr/bin/env python3
"""ESPN-backed editorial engine for Tempe Torch.

The engine has three output paths:
  * source article: preserves the article's prose and attribution;
  * completed game: writes a concise fact-first recap from box-score data;
  * live game: writes a time-stamped score update from current game data.

Upcoming-game previews are enriched by editorial_context.py and routed by
newsroom.py. The conservative preview here is retained as a safe fallback.

ESPN's public endpoints are not a stable documented API. Parsers are defensive
and omit facts when the provider does not supply them.
"""

from __future__ import annotations

import html
import logging
import re
from datetime import datetime
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import pytz
import requests

LOG = logging.getLogger(__name__)
ARIZONA = pytz.timezone("America/Phoenix")
REQUEST_TIMEOUT = 12
USER_AGENT = (
    "TempeTorch/1.0 "
    "(+https://rishabhbaral-asu.github.io/armchair-commentator/)"
)


# ---------------------------------------------------------------------------
# Text and source-article handling
# ---------------------------------------------------------------------------

class _ArticleParser(HTMLParser):
    """Extract readable blocks while preserving source paragraph boundaries."""

    BLOCK_TAGS = {"p", "h2", "h3", "li", "blockquote"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: List[str] = []
        self._parts: List[str] = []
        self._active_blocks: List[str] = []

    def _flush(self) -> None:
        text = clean_text("".join(self._parts))
        if text:
            self.blocks.append(text)
        self._parts = []

    def handle_starttag(
        self,
        tag: str,
        attrs: List[Tuple[str, Optional[str]]],
    ) -> None:
        if tag in self.BLOCK_TAGS:
            if self._parts:
                self._flush()
            self._active_blocks.append(tag)
        elif tag == "br":
            self._parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.BLOCK_TAGS and tag in self._active_blocks:
            self._active_blocks.remove(tag)
            self._flush()

    def handle_data(self, data: str) -> None:
        self._parts.append(data)

    def finish(self) -> List[str]:
        self._flush()
        return self.blocks


def clean_text(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", html.unescape(str(value))).strip()


def _first_text(*values: Any) -> str:
    for value in values:
        if isinstance(value, str) and value.strip():
            return clean_text(value)
    return ""


def _safe_url(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    candidate = value.strip()
    parsed = urlparse(candidate)
    if parsed.scheme in {"https", "http"} and parsed.netloc:
        return candidate
    return ""


def _article_paragraphs(article: Dict[str, Any]) -> List[str]:
    chunks = article.get("story") or []
    if isinstance(chunks, str):
        chunks = [chunks]

    parser = _ArticleParser()
    try:
        parser.feed("".join(str(chunk) for chunk in chunks))
        blocks = parser.finish()
    except Exception:
        LOG.exception("Could not parse ESPN article HTML")
        blocks = []

    if not blocks:
        raw_html = "".join(str(chunk) for chunk in chunks)
        raw = clean_text(re.sub(r"<[^>]*>", " ", raw_html))
        return [raw] if raw else []

    return [
        block for block in blocks
        if block and block.lower() not in {"advertisement", "ad"}
    ]


def _article_source(article: Dict[str, Any]) -> Tuple[str, str]:
    source = article.get("source")
    if isinstance(source, dict):
        source_name = _first_text(source.get("name"), source.get("displayName"))
    elif isinstance(source, str):
        source_name = clean_text(source)
    else:
        source_name = ""

    byline = _first_text(article.get("byline"), article.get("author"))
    authors = article.get("authors")
    if not byline and isinstance(authors, list):
        author_names = []
        for author in authors:
            if isinstance(author, dict):
                name = _first_text(author.get("name"), author.get("displayName"))
            else:
                name = clean_text(author)
            if name:
                author_names.append(name)
        byline = ", ".join(author_names)

    # Never infer AP or another wire service when ESPN omits its metadata.
    return source_name or "ESPN", byline


def _article_url(article: Dict[str, Any]) -> str:
    links = article.get("links") or {}
    if isinstance(links, dict):
        web_link = links.get("web") or {}
        if isinstance(web_link, dict):
            url = _safe_url(web_link.get("href"))
            if url:
                return url
    return _safe_url(article.get("url") or article.get("link"))


def _format_article(article: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    headline = _first_text(article.get("headline"), article.get("title"))
    paragraphs = _article_paragraphs(article)
    body = "\n\n".join(paragraphs)

    if not headline or len(body) < 100:
        return None

    image = ""
    caption = ""
    images = article.get("images") or []
    if isinstance(images, list) and images:
        first = images[0] if isinstance(images[0], dict) else {}
        image = _safe_url(first.get("url"))
        caption = clean_text(first.get("caption"))

    source_name, byline = _article_source(article)
    published = _first_text(
        article.get("published"),
        article.get("publishedAt"),
        article.get("date"),
        article.get("lastModified"),
    )

    return {
        "headline": headline,
        "body": body,
        "paragraphs": paragraphs,
        "sections": [{"heading": "", "paragraphs": paragraphs}],
        "image": image,
        "caption": caption,
        "story_type": "wire_article",
        "source_name": source_name,
        "source_url": _article_url(article),
        "byline": byline,
        "published_at": published,
        "is_original": False,
    }


# ---------------------------------------------------------------------------
# ESPN retrieval
# ---------------------------------------------------------------------------

def fetch_summary(game: Dict[str, Any]) -> Dict[str, Any]:
    """Fetch one ESPN summary payload for an event."""
    sport = clean_text(game.get("sport_type"))
    league = clean_text(game.get("league"))
    event_id = clean_text(game.get("id"))
    if not all((sport, league, event_id)):
        return {}

    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    bases = (
        "https://site.web.api.espn.com/apis/site/v2/sports",
        "https://site.api.espn.com/apis/site/v2/sports",
    )

    for base in bases:
        url = f"{base}/{sport}/{league}/summary"
        try:
            response = requests.get(
                url,
                params={"event": event_id},
                headers=headers,
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            payload = response.json()
            if isinstance(payload, dict) and payload:
                return payload
        except (requests.RequestException, ValueError) as exc:
            LOG.debug("Summary request failed for %s: %s", event_id, exc)

    return {}


# ---------------------------------------------------------------------------
# Box-score normalization
# ---------------------------------------------------------------------------

_STAT_ALIASES = {
    "pts": "points", "point": "points", "points": "points",
    "reb": "rebounds", "trb": "rebounds", "total rebounds": "rebounds",
    "rebounds": "rebounds", "ast": "assists", "assists": "assists",
    "stl": "steals", "steals": "steals", "blk": "blocks", "blocks": "blocks",
    "to": "turnovers", "tov": "turnovers", "turnovers": "turnovers",
    "min": "minutes", "minutes": "minutes", "yds": "yards", "yards": "yards",
    "passing yards": "passing_yards", "rushing yards": "rushing_yards",
    "receiving yards": "receiving_yards", "pass yds": "passing_yards",
    "rush yds": "rushing_yards", "rec yds": "receiving_yards",
    "td": "touchdowns", "tds": "touchdowns", "touchdowns": "touchdowns",
    "cmp": "completions", "completions": "completions", "att": "attempts",
    "int": "interceptions", "interceptions": "interceptions",
    "sack": "sacks", "sacks": "sacks", "rec": "receptions",
    "receptions": "receptions", "g": "goals", "goals": "goals",
    "a": "assists", "sog": "shots", "shots": "shots",
    "hr": "home_runs", "home runs": "home_runs", "rbi": "rbis",
    "h": "hits", "hits": "hits", "er": "earned_runs", "era": "era",
    "ip": "innings_pitched", "innings": "innings_pitched",
    "avg": "average", "so": "strikeouts", "strikeouts": "strikeouts",
    "total yards": "total_yards", "first downs": "first_downs",
    "shots on goal": "shots_on_goal", "plus minus": "plus_minus",
}


def _canonical_stat(label: Any) -> str:
    raw = clean_text(label).replace("_", " ").replace(".", "")
    raw = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", raw)
    key = re.sub(r"\s+", " ", raw.lower()).strip()
    return _STAT_ALIASES.get(key, key.replace(" ", "_"))


def _player_stat_key(label: Any, group_name: Any = "") -> str:
    key = _canonical_stat(label)
    group = clean_text(group_name).lower()
    if key in {"yards", "yds"}:
        if "pass" in group:
            return "passing_yards"
        if "rush" in group:
            return "rushing_yards"
        if "receiv" in group:
            return "receiving_yards"
    return key


def _as_number(value: Any) -> Optional[float]:
    if value is None:
        return None
    text = clean_text(value).replace(",", "")
    match = re.fullmatch(r"(-?\d+(?:\.\d+)?)(?:%|)?", text)
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def _team_identity(team_obj: Any) -> Tuple[str, str]:
    if not isinstance(team_obj, dict):
        return "", ""
    team = team_obj.get("team") if isinstance(team_obj.get("team"), dict) else team_obj
    return (
        _first_text(team.get("displayName"), team.get("name"), team.get("location")),
        _first_text(team.get("id"), team.get("abbreviation")),
    )


def _extract_team_stats(boxscore: Dict[str, Any]) -> List[Dict[str, Any]]:
    output: List[Dict[str, Any]] = []
    for team_obj in boxscore.get("teams") or []:
        if not isinstance(team_obj, dict):
            continue
        team_name, team_id = _team_identity(team_obj)
        stats: Dict[str, Any] = {}
        raw_stats = team_obj.get("statistics") or team_obj.get("stats") or []
        if isinstance(raw_stats, dict):
            raw_stats = [
                {"name": name, "displayValue": value}
                for name, value in raw_stats.items()
            ]
        for stat in raw_stats:
            if not isinstance(stat, dict):
                continue
            label = _first_text(stat.get("name"), stat.get("label"), stat.get("abbreviation"))
            value = _first_text(stat.get("displayValue"), stat.get("value"))
            if label and value:
                stats[_canonical_stat(label)] = value
        output.append({"team": team_name, "team_id": team_id, "stats": stats})
    return output


def _extract_players(boxscore: Dict[str, Any]) -> List[Dict[str, Any]]:
    players: Dict[Tuple[str, str], Dict[str, Any]] = {}

    for team_block in boxscore.get("players") or []:
        if not isinstance(team_block, dict):
            continue
        team_name, _ = _team_identity(team_block)

        for group in team_block.get("statistics") or []:
            if not isinstance(group, dict):
                continue
            labels = group.get("labels") or group.get("names") or group.get("keys") or []
            group_name = _first_text(group.get("name"), group.get("displayName"), group.get("label"))
            if not isinstance(labels, list):
                labels = []

            for entry in group.get("athletes") or []:
                if not isinstance(entry, dict):
                    continue
                athlete = entry.get("athlete") if isinstance(entry.get("athlete"), dict) else {}
                player_name = _first_text(
                    athlete.get("displayName"), athlete.get("fullName"),
                    entry.get("displayName"), entry.get("name"),
                )
                if not player_name:
                    continue
                player_id = _first_text(athlete.get("id"), entry.get("id"), player_name)
                record = players.setdefault(
                    (team_name, player_id),
                    {"name": player_name, "team": team_name, "stats": {}},
                )
                values = entry.get("stats") or entry.get("statistics") or []
                if isinstance(values, dict):
                    for label, value in values.items():
                        record["stats"][_player_stat_key(label, group_name)] = clean_text(value)
                elif isinstance(values, list):
                    for index, value in enumerate(values):
                        if index < len(labels):
                            record["stats"][_player_stat_key(labels[index], group_name)] = clean_text(value)

    # Merge leader-only data when the endpoint exposes leaders separately.
    for team_block in boxscore.get("players") or []:
        if not isinstance(team_block, dict):
            continue
        team_name, _ = _team_identity(team_block)
        for group in team_block.get("leaders") or []:
            if not isinstance(group, dict):
                continue
            label = _canonical_stat(group.get("displayName") or group.get("name"))
            for item in group.get("leaders") or []:
                if not isinstance(item, dict):
                    continue
                athlete = item.get("athlete") or {}
                name = _first_text(athlete.get("displayName"))
                value = _first_text(item.get("displayValue"))
                if not name or not value:
                    continue
                player_id = _first_text(athlete.get("id"), name)
                record = players.setdefault(
                    (team_name, player_id),
                    {"name": name, "team": team_name, "stats": {}},
                )
                record["stats"][label] = value

    return list(players.values())


def _extract_scoring_plays(summary: Dict[str, Any]) -> List[Dict[str, str]]:
    """Extract scoring plays from common ESPN summary shapes."""
    candidates: Any = (
        summary.get("scoringPlays")
        or summary.get("scoring_plays")
        or []
    )
    dedicated_scoring_list = bool(candidates)

    if isinstance(candidates, dict):
        candidates = candidates.get("items") or candidates.get("plays") or []

    if not candidates:
        play_data = summary.get("plays") or summary.get("playByPlay") or {}
        if isinstance(play_data, dict):
            candidates = play_data.get("items") or play_data.get("plays") or []
        elif isinstance(play_data, list):
            candidates = play_data
        dedicated_scoring_list = False

    result: List[Dict[str, str]] = []
    for play in candidates if isinstance(candidates, list) else []:
        if not isinstance(play, dict):
            continue

        scoring = (
            play.get("scoringPlay") is True
            or play.get("scoring") is True
            or play.get("type") == "scoring"
        )
        text = _first_text(
            play.get("text"), play.get("shortText"),
            play.get("description"), play.get("headline"),
        )
        if not dedicated_scoring_list and not scoring:
            continue
        if not text:
            continue

        period = play.get("period") or {}
        period_label = _first_text(
            period.get("displayValue") if isinstance(period, dict) else "",
            play.get("periodDisplayValue"),
        )
        clock = play.get("clock") or {}
        clock_label = _first_text(
            clock.get("displayValue") if isinstance(clock, dict) else "",
            play.get("clockDisplayValue"),
        )
        time_label = " · ".join(part for part in (period_label, clock_label) if part)
        result.append({"text": text, "time": time_label})

    return result[-10:]


def _extract_status(summary: Dict[str, Any]) -> str:
    header = summary.get("header") or {}
    competitions = header.get("competitions") or []
    if competitions:
        status = competitions[0].get("status") or {}
        status_type = status.get("type") or {}
        return _first_text(
            status_type.get("detail"),
            status_type.get("shortDetail"),
            status_type.get("description"),
        )
    return ""


def build_reporting_packet(summary: Dict[str, Any]) -> Dict[str, Any]:
    boxscore = summary.get("boxscore") if isinstance(summary.get("boxscore"), dict) else {}
    players = _extract_players(boxscore)
    teams = _extract_team_stats(boxscore)
    plays = _extract_scoring_plays(summary)
    return {
        "team_stats": teams,
        "players": players,
        "scoring_plays": plays,
        "has_boxscore": bool(teams or players),
        "has_scoring_plays": bool(plays),
        "summary_status": _extract_status(summary),
    }


# ---------------------------------------------------------------------------
# Fact-first recap and live-update writing
# ---------------------------------------------------------------------------

def _score(game: Dict[str, Any], side: str) -> Optional[int]:
    try:
        return int(float(game.get(side, {}).get("score")))
    except (TypeError, ValueError):
        return None


def _team_label(team: Dict[str, Any]) -> str:
    return _first_text(team.get("location"), team.get("short"), team.get("name"), "Team")


def _ranked_team_name(team: Dict[str, Any]) -> str:
    name = _team_label(team)
    try:
        rank = int(team.get("rank"))
    except (TypeError, ValueError):
        rank = 0
    return f"No. {rank} {name}" if rank > 0 else name


def _team_stat_value(
    team_stats: List[Dict[str, Any]],
    team_name: str,
    desired: str,
) -> Optional[float]:
    wanted = _canonical_stat(desired)
    for item in team_stats:
        if clean_text(item.get("team")).lower() == clean_text(team_name).lower():
            for key, value in (item.get("stats") or {}).items():
                if _canonical_stat(key) == wanted:
                    return _as_number(value)
    return None


def _player_value(player: Dict[str, Any], stat: str) -> Optional[float]:
    wanted = _canonical_stat(stat)
    for key, value in (player.get("stats") or {}).items():
        if _canonical_stat(key) == wanted:
            return _as_number(value)
    return None


def _match_team_players(packet: Dict[str, Any], team_name: str) -> List[Dict[str, Any]]:
    wanted = clean_text(team_name).lower()
    return [
        player for player in packet.get("players", [])
        if clean_text(player.get("team")).lower() == wanted
    ]


def _basketball_player_line(player: Dict[str, Any], team_label: str) -> str:
    name = clean_text(player.get("name"))
    points = _player_value(player, "points")
    rebounds = _player_value(player, "rebounds")
    assists = _player_value(player, "assists")
    if points is None:
        return ""

    parts = [f"{int(points)} points"]
    if rebounds is not None:
        parts.append(f"{int(rebounds)} rebounds")
    if assists is not None:
        parts.append(f"{int(assists)} assists")

    if len(parts) == 1:
        return f"{name} led {team_label} with {parts[0]}."
    if len(parts) == 2:
        return f"{name} led {team_label} with {parts[0]} and {parts[1]}."
    return f"{name} led {team_label} with {parts[0]}, {parts[1]} and {parts[2]}."


def _player_performance_sentences(
    packet: Dict[str, Any],
    home_raw: str,
    away_raw: str,
    sport: str,
    labels: Optional[Dict[str, str]] = None,
) -> List[str]:
    labels = labels or {}
    output: List[str] = []

    metric_by_sport = {
        "basketball": "points",
        "hockey": "goals",
        "baseball": "rbis",
        "football": "passing_yards",
    }
    metric = metric_by_sport.get(sport, "points")

    for team_raw in (away_raw, home_raw):
        team_label = labels.get(team_raw, team_raw)
        eligible = _match_team_players(packet, team_raw)
        scored = [
            (player, _player_value(player, metric))
            for player in eligible
        ]
        scored = [(player, value) for player, value in scored if value is not None]
        if not scored:
            continue

        scored.sort(key=lambda item: item[1] or 0, reverse=True)
        leader_value = scored[0][1]
        leaders = [
            player for player, value in scored
            if value == leader_value
        ]

        if sport == "basketball":
            if len(leaders) >= 2:
                names = [clean_text(p.get("name")) for p in leaders[:2]]
                line = (
                    f"{names[0]} and {names[1]} each scored "
                    f"{int(leader_value or 0)} points for {team_label}."
                )
            else:
                line = _basketball_player_line(leaders[0], team_label)
            if line:
                output.append(line)
        else:
            player_name = clean_text(leaders[0].get("name"))
            unit = {
                "hockey": "goals",
                "baseball": "RBIs",
                "football": "passing yards",
            }.get(sport, "points")
            output.append(
                f"{player_name} led {team_label} with "
                f"{int(leader_value or 0)} {unit}."
            )

    return output[:2]


def _team_stats_sentences(
    packet: Dict[str, Any],
    home_raw: str,
    away_raw: str,
    labels: Optional[Dict[str, str]] = None,
) -> List[str]:
    labels = labels or {}
    stats = packet.get("team_stats") or []
    sentences: List[str] = []

    home_rebounds = _team_stat_value(stats, home_raw, "rebounds")
    away_rebounds = _team_stat_value(stats, away_raw, "rebounds")
    if home_rebounds is not None and away_rebounds is not None and home_rebounds != away_rebounds:
        leader, other = (
            (home_raw, away_raw) if home_rebounds > away_rebounds
            else (away_raw, home_raw)
        )
        leader_value = int(max(home_rebounds, away_rebounds))
        other_value = int(min(home_rebounds, away_rebounds))
        sentences.append(
            f"{labels.get(leader, leader)} outrebounded "
            f"{labels.get(other, other)} {leader_value}-{other_value}."
        )

    home_turnovers = _team_stat_value(stats, home_raw, "turnovers")
    away_turnovers = _team_stat_value(stats, away_raw, "turnovers")
    if home_turnovers is not None and away_turnovers is not None and home_turnovers != away_turnovers:
        sentences.append(
            f"{labels.get(home_raw, home_raw)} committed "
            f"{int(home_turnovers)} turnovers, compared with "
            f"{int(away_turnovers)} for {labels.get(away_raw, away_raw)}."
        )

    # Include other sport-specific team comparisons only when both sides
    # provide the same statistic in the box score.
    extra_comparisons = [
        ("total_yards", "finished with", "total yards"),
        ("shots_on_goal", "recorded", "shots on goal"),
        ("hits", "collected", "hits"),
    ]
    for stat_key, verb, unit in extra_comparisons:
        home_value = _team_stat_value(stats, home_raw, stat_key)
        away_value = _team_stat_value(stats, away_raw, stat_key)
        if home_value is None or away_value is None or home_value == away_value:
            continue
        home_label = labels.get(home_raw, home_raw)
        away_label = labels.get(away_raw, away_raw)
        if stat_key == "total_yards":
            sentence = (
                f"{home_label} {verb} {int(home_value)} {unit} to "
                f"{int(away_value)} for {away_label}."
            )
        else:
            sentence = (
                f"{home_label} {verb} {int(home_value)} {unit}, "
                f"compared with {int(away_value)} for {away_label}."
            )
        sentences.append(sentence)
        if len(sentences) >= 3:
            break

    return sentences[:3]


def _day_phrase(game: Dict[str, Any]) -> str:
    raw = game.get("iso_date") or ""
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(ARIZONA)
        return dt.strftime("%A night")
    except (ValueError, TypeError):
        return "the game"


_AP_STATE_CODES = {
    "AL": "Ala.", "AZ": "Ariz.", "AR": "Ark.", "CA": "Calif.",
    "CO": "Colo.", "CT": "Conn.", "DE": "Del.", "FL": "Fla.",
    "GA": "Ga.", "IL": "Ill.", "IN": "Ind.", "KS": "Kan.",
    "KY": "Ky.", "LA": "La.", "MD": "Md.", "MA": "Mass.",
    "MI": "Mich.", "MN": "Minn.", "MS": "Miss.", "MO": "Mo.",
    "MT": "Mont.", "NE": "Neb.", "NV": "Nev.", "NH": "N.H.",
    "NJ": "N.J.", "NM": "N.M.", "NY": "N.Y.", "NC": "N.C.",
    "ND": "N.D.", "OK": "Okla.", "OR": "Ore.", "PA": "Pa.",
    "RI": "R.I.", "SC": "S.C.", "SD": "S.D.", "TN": "Tenn.",
    "TX": "Texas", "UT": "Utah", "VT": "Vt.", "VA": "Va.",
    "WA": "Wash.", "WV": "W.Va.", "WI": "Wis.", "WY": "Wyo.",
    "OH": "Ohio",
}


def _ap_dateline(game: Dict[str, Any]) -> str:
    city = clean_text(game.get("city"))
    region = clean_text(game.get("region"))
    if not city or city.lower() == "unknown city":
        return ""
    if not region:
        return city.upper()
    return f"{city.upper()}, {_AP_STATE_CODES.get(region.upper(), region)}"


def _headline_for_result(game: Dict[str, Any], packet: Dict[str, Any]) -> str:
    home_score = _score(game, "home")
    away_score = _score(game, "away")
    home = _ranked_team_name(game["home"])
    away = _ranked_team_name(game["away"])

    if home_score is None or away_score is None:
        return f"{away} at {home}: game report"
    if home_score == away_score:
        return f"{home} and {away} finish tied {home_score}-{away_score}"

    if home_score > away_score:
        winner, loser = home, away
        winning_score, losing_score = home_score, away_score
        winner_raw = game["home"].get("name", "")
    else:
        winner, loser = away, home
        winning_score, losing_score = away_score, home_score
        winner_raw = game["away"].get("name", "")

    sport = game.get("sport_type", "")
    if sport == "basketball":
        leaders = _match_team_players(packet, winner_raw)
        scored = [(p, _player_value(p, "points")) for p in leaders]
        scored = [(p, value) for p, value in scored if value is not None]
        if scored:
            top_value = max(value for _, value in scored)
            top = [p for p, value in scored if value == top_value]
            if len(top) >= 2:
                first = clean_text(top[0].get("name"))
                second = clean_text(top[1].get("name"))
                return (
                    f"{first} and {second} score {int(top_value)} apiece "
                    f"as {winner} beats {loser} {winning_score}-{losing_score}"
                )
            return (
                f"{winner} beats {loser} {winning_score}-{losing_score} "
                f"behind {clean_text(top[0].get('name'))}'s {int(top_value)} points"
            )

    margin = abs(home_score - away_score)
    if margin >= 25:
        verb = "rolls past"
    elif margin >= 10:
        verb = "pulls away from"
    elif margin <= 3:
        verb = "edges"
    else:
        verb = "beats"
    return f"{winner} {verb} {loser} {winning_score}-{losing_score}"


def _score_section(game: Dict[str, Any]) -> str:
    home = _team_label(game["home"])
    away = _team_label(game["away"])
    home_score = _score(game, "home")
    away_score = _score(game, "away")
    if home_score is None or away_score is None:
        return ""

    home_display = _ranked_team_name(game["home"])
    away_display = _ranked_team_name(game["away"])
    if home_score == away_score:
        sentence = f"{home_display} and {away_display} finished tied {home_score}-{away_score}"
    else:
        winner, loser, winning, losing = (
            (home_display, away_display, home_score, away_score)
            if home_score > away_score else
            (away_display, home_display, away_score, home_score)
        )
        sentence = f"{winner} defeated {loser} {winning}-{losing}"

    sentence += f" on {_day_phrase(game)}."
    dateline = _ap_dateline(game)
    return f"{dateline} — {sentence}" if dateline else sentence


def _up_next_sections(game: Dict[str, Any]) -> List[str]:
    """Use schedule context only when editorial_context.py is available."""
    try:
        from editorial_context import get_team_context
    except ImportError:
        return []

    result: List[str] = []
    for side in ("home", "away"):
        team = game.get(side) or {}
        context = get_team_context(game, team)
        next_game = context.get("next_game") if isinstance(context, dict) else None
        if next_game:
            team_name = _team_label(team)
            opponent = clean_text(next_game.get("opponent"))
            date_label = clean_text(next_game.get("date_label"))
            if opponent and date_label:
                result.append(f"{team_name} next plays {opponent} on {date_label}.")
    return result


def _scoring_play_sentences(packet: Dict[str, Any]) -> List[str]:
    """Expose selected scoring-play facts without inventing a game narrative."""
    plays = packet.get("scoring_plays") or []
    output: List[str] = []
    for item in plays[-3:]:
        if isinstance(item, dict):
            text = clean_text(item.get("text"))
            when = clean_text(item.get("time"))
            if text:
                output.append(text + (f" ({when})" if when else ""))
        elif isinstance(item, str) and item.strip():
            output.append(clean_text(item))
    return output


def _build_sections(items: List[Tuple[str, List[str]]]) -> List[Dict[str, Any]]:
    return [
        {"heading": heading, "paragraphs": paragraphs}
        for heading, paragraphs in items
        if paragraphs
    ]


def build_game_brief(
    game: Dict[str, Any],
    packet: Dict[str, Any],
) -> Dict[str, Any]:
    """Write a conservative recap from the score and verified box-score facts."""
    home_raw = clean_text(game.get("home", {}).get("name"))
    away_raw = clean_text(game.get("away", {}).get("name"))
    home = _team_label(game["home"])
    away = _team_label(game["away"])
    labels = {home_raw: home, away_raw: away}

    lead = _score_section(game)
    if not lead:
        body = f"Final information for {away} and {home} is not available yet."
        return {
            "headline": f"{away} and {home}: game report",
            "body": body,
            "paragraphs": [body],
            "sections": [{"heading": "Game information", "paragraphs": [body]}],
            "story_type": "torch_game_brief",
            "source_name": "Tempe Torch",
            "source_url": "",
            "byline": "Tempe Torch Sports Desk",
            "published_at": "",
            "is_original": True,
            "reporting_packet": packet,
        }

    player_sentences = _player_performance_sentences(
        packet, home_raw, away_raw, clean_text(game.get("sport_type")), labels
    )
    team_sentences = _team_stats_sentences(packet, home_raw, away_raw, labels)
    play_sentences = _scoring_play_sentences(packet)

    records = []
    home_record = clean_text(game.get("home", {}).get("record"))
    away_record = clean_text(game.get("away", {}).get("record"))
    if home_record and away_record:
        records.append(f"{home} is now {home_record}, while {away} is {away_record}.")
    elif home_record:
        records.append(f"{home} is now {home_record}.")
    elif away_record:
        records.append(f"{away} is now {away_record}.")

    sections = _build_sections([
        ("Game recap", [lead]),
        ("Key performances", player_sentences),
        ("Team statistics", team_sentences),
        ("Scoring plays", play_sentences),
        ("Records", records),
        ("Up next", _up_next_sections(game)),
    ])

    paragraphs = [p for section in sections for p in section["paragraphs"]]
    has_details = bool(player_sentences or team_sentences or play_sentences)

    return {
        "headline": _headline_for_result(game, packet),
        "body": "\n\n".join(paragraphs),
        "paragraphs": paragraphs,
        "sections": sections,
        "story_type": "torch_recap" if has_details else "torch_game_brief",
        "source_name": "Tempe Torch",
        "source_url": "",
        "byline": "Tempe Torch Sports Desk",
        "published_at": "",
        "is_original": True,
        "reporting_packet": packet,
    }


def build_live_update(
    game: Dict[str, Any],
    packet: Dict[str, Any],
) -> Dict[str, Any]:
    """Write a short update using current score/status and available leaders."""
    home = _team_label(game["home"])
    away = _team_label(game["away"])
    home_score = _score(game, "home")
    away_score = _score(game, "away")
    status = (
        clean_text(game.get("status_text"))
        or packet.get("summary_status")
        or "In progress"
    )

    if home_score is None or away_score is None:
        lead = f"{away} and {home} are playing. {status}."
        headline = f"{away} at {home}: live update"
    else:
        if home_score == away_score:
            scoreline = f"{home} and {away} are tied {home_score}-{away_score}"
            headline = f"{home}, {away} tied {home_score}-{away_score}"
        elif home_score > away_score:
            scoreline = f"{home} leads {away} {home_score}-{away_score}"
            headline = f"{home} leads {away} {home_score}-{away_score}"
        else:
            scoreline = f"{away} leads {home} {away_score}-{home_score}"
            headline = f"{away} leads {home} {away_score}-{home_score}"
        lead = f"{scoreline} in {status.lower()}."

    players = _player_performance_sentences(
        packet,
        clean_text(game.get("home", {}).get("name")),
        clean_text(game.get("away", {}).get("name")),
        clean_text(game.get("sport_type")),
        {
            clean_text(game.get("home", {}).get("name")): home,
            clean_text(game.get("away", {}).get("name")): away,
        },
    )
    plays = _scoring_play_sentences(packet)[-2:]

    sections = _build_sections([
        ("Live update", [lead]),
        ("Player performances", players),
        ("Recent scoring", plays),
    ])
    paragraphs = [p for section in sections for p in section["paragraphs"]]

    return {
        "headline": headline,
        "body": "\n\n".join(paragraphs),
        "paragraphs": paragraphs,
        "sections": sections,
        "story_type": "torch_live_update",
        "source_name": "Tempe Torch",
        "source_url": "",
        "byline": "Tempe Torch Live Desk",
        "published_at": "",
        "is_original": True,
        "reporting_packet": packet,
    }


def build_preview_brief(game: Dict[str, Any]) -> Dict[str, Any]:
    """Conservative fallback; newsroom.py normally uses editorial_context."""
    home = _ranked_team_name(game["home"])
    away = _ranked_team_name(game["away"])
    home_record = clean_text(game["home"].get("record"))
    away_record = clean_text(game["away"].get("record"))

    if home_record and away_record:
        headline = f"{home} ({home_record}) hosts {away} ({away_record})"
    else:
        headline = f"{home} hosts {away}"

    try:
        dt = datetime.fromisoformat(game["iso_date"].replace("Z", "+00:00")).astimezone(ARIZONA)
        scheduled = dt.strftime("%A at %-I:%M %p Arizona time")
    except (ValueError, TypeError, KeyError):
        scheduled = ""

    matchup = f"{home}"
    if home_record:
        matchup += f" ({home_record})"
    matchup += f" will host {away}"
    if away_record:
        matchup += f" ({away_record})"
    if scheduled:
        matchup += f" on {scheduled}"
    if game.get("venue") and game["venue"] != "Venue TBD":
        matchup += f" at {game['venue']}"
    matchup += "."

    paragraphs = [matchup]
    if game.get("broadcast"):
        paragraphs.append(f"The game will be televised on {game['broadcast']}.")
    sections = [{"heading": "The matchup", "paragraphs": paragraphs}]

    return {
        "headline": headline,
        "body": "\n\n".join(paragraphs),
        "paragraphs": paragraphs,
        "sections": sections,
        "story_type": "torch_preview_brief",
        "source_name": "Tempe Torch",
        "source_url": "",
        "byline": "Tempe Torch Sports Desk",
        "published_at": "",
        "is_original": True,
    }


# ---------------------------------------------------------------------------
# Main story routing
# ---------------------------------------------------------------------------

def fetch_editorial_story(game: Dict[str, Any]) -> Dict[str, Any]:
    """Prefer ESPN copy; otherwise generate a recap, live update or brief."""
    summary = fetch_summary(game)
    article = summary.get("article") if isinstance(summary.get("article"), dict) else None
    packet = build_reporting_packet(summary)

    if article:
        formatted = _format_article(article)
        if formatted:
            formatted["reporting_packet"] = packet
            LOG.info(
                "Using ESPN article for event %s (source: %s)",
                game.get("id"), formatted.get("source_name", "ESPN"),
            )
            return formatted

    state = clean_text(game.get("state"))
    is_final = bool(game.get("is_final")) or state == "post"

    if is_final:
        story = build_game_brief(game, packet)
    elif state == "in":
        story = build_live_update(game, packet)
    else:
        story = build_preview_brief(game)
        story["reporting_packet"] = packet

    LOG.info(
        "No source article for event %s; generated %s "
        "(%d player rows, %d team stat rows, %d scoring plays)",
        game.get("id"),
        story.get("story_type"),
        len(packet.get("players", [])),
        len(packet.get("team_stats", [])),
        len(packet.get("scoring_plays", [])),
    )
    return story


def paragraphs_to_html(body: str, max_paras: int = 0) -> str:
    """Escape article paragraphs while preserving intentional boundaries."""
    paragraphs = [
        paragraph.strip()
        for paragraph in re.split(r"\n\s*\n", body or "")
        if paragraph.strip()
    ]
    if not paragraphs and (body or "").strip():
        paragraphs = [clean_text(body)]
    if max_paras:
        paragraphs = paragraphs[:max_paras]
    return "".join(
        f"<p>{html.escape(paragraph, quote=True)}</p>"
        for paragraph in paragraphs
    )
