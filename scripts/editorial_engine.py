#!/usr/bin/env python3
"""Fact-first ESPN game reporting for Tempe Torch.

This module deliberately does not invent a full newspaper recap from a score.
It prefers an available ESPN article, preserving its paragraph structure and
attribution. When no article exists, it builds a clearly labelled, concise
Tempe Torch game brief from verified scoreboard and box-score data.

ESPN's public endpoints are undocumented and can change. Every parser below
therefore treats fields as optional and degrades to a short score brief.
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
USER_AGENT = "TempeTorch/1.0 (+https://rishabhbaral-asu.github.io/armchair-commentator/)"


class _StoryHTMLParser(HTMLParser):
    """Extract paragraph-like blocks from ESPN's chunked inline story HTML."""

    BLOCK_TAGS = {"p", "h2", "h3", "li", "blockquote"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: List[str] = []
        self._parts: List[str] = []
        self._block_depth = 0

    def _flush(self) -> None:
        text = clean_text("".join(self._parts))
        if text:
            self.blocks.append(text)
        self._parts = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        if tag in self.BLOCK_TAGS:
            if self._parts:
                self._flush()
            self._block_depth += 1
        elif tag == "br":
            self._parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.BLOCK_TAGS and self._block_depth:
            self._block_depth -= 1
            self._flush()

    def handle_data(self, data: str) -> None:
        self._parts.append(data)

    def finish(self) -> List[str]:
        self._flush()
        if not self.blocks:
            return []
        return self.blocks


def clean_text(value: Any) -> str:
    if value is None:
        return ""
    text = html.unescape(str(value))
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _first_text(*values: Any) -> str:
    for value in values:
        if isinstance(value, str) and value.strip():
            return clean_text(value)
    return ""


def _safe_url(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    value = value.strip()
    parsed = urlparse(value)
    return value if parsed.scheme in {"http", "https"} and parsed.netloc else ""


def _article_paragraphs(article: Dict[str, Any]) -> List[str]:
    chunks = article.get("story") or []
    if isinstance(chunks, str):
        chunks = [chunks]

    parser = _StoryHTMLParser()

    try:
        parser.feed("".join(str(chunk) for chunk in chunks))
        blocks = parser.finish()
    except Exception:
        blocks = []

    if not blocks:
        raw = clean_text(
            re.sub(
                r"<[^>]*>",
                " ",
                "".join(str(x) for x in chunks),
            )
        )
        return [raw] if raw else []

    return [
        p for p in blocks
        if p and p.lower() not in {"advertisement", "ad"}
    ]


def _article_source(article: Dict[str, Any]) -> Tuple[str, str]:
    """Return a source label and byline without guessing AP attribution."""

    source = article.get("source")

    if isinstance(source, dict):
        source_name = _first_text(
            source.get("name"),
            source.get("displayName"),
        )
    else:
        source_name = (
            clean_text(source)
            if isinstance(source, str)
            else ""
        )

    byline = _first_text(
        article.get("byline"),
        article.get("author"),
    )

    authors = article.get("authors")

    if not byline and isinstance(authors, list):
        names = []

        for author in authors:
            if isinstance(author, dict):
                name = _first_text(
                    author.get("name"),
                    author.get("displayName"),
                )
            else:
                name = clean_text(author)

            if name:
                names.append(name)

        byline = ", ".join(names)

    return source_name or "ESPN", byline


def _article_url(article: Dict[str, Any]) -> str:
    links = article.get("links") or {}

    if isinstance(links, dict):
        web_link = links.get("web") or {}

        if isinstance(web_link, dict):
            url = _safe_url(web_link.get("href"))

            if url:
                return url

    return _safe_url(
        article.get("url") or article.get("link")
    )


def _format_article(article: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    headline = _first_text(
        article.get("headline"),
        article.get("title"),
    )

    paragraphs = _article_paragraphs(article)
    body = "\n\n".join(paragraphs)

    if not headline or len(body) < 100:
        return None

    images = article.get("images") or []
    image = ""
    caption = ""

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
        "image": image,
        "caption": caption,
        "story_type": "wire_article",
        "source_name": source_name,
        "source_url": _article_url(article),
        "byline": byline,
        "published_at": published,
        "is_original": False,
    }


def fetch_summary(game: Dict[str, Any]) -> Dict[str, Any]:
    """Fetch ESPN's summary once; it can contain story, box score and plays."""

    sport = game.get("sport_type", "")
    league = game.get("league", "")
    event_id = game.get("id", "")

    if not all((sport, league, event_id)):
        return {}

    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    }

    base_urls = (
        "https://site.web.api.espn.com/apis/site/v2/sports",
        "https://site.api.espn.com/apis/site/v2/sports",
    )

    for base in base_urls:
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
            LOG.debug(
                "ESPN summary unavailable for %s via %s: %s",
                event_id,
                base,
                exc,
            )

    return {}


# ---------- Box-score normalization ----------

_STAT_ALIASES = {
    "pts": "points",
    "point": "points",
    "points": "points",
    "reb": "rebounds",
    "trb": "rebounds",
    "total rebounds": "rebounds",
    "rebounds": "rebounds",
    "ast": "assists",
    "assists": "assists",
    "stl": "steals",
    "steals": "steals",
    "blk": "blocks",
    "blocks": "blocks",
    "to": "turnovers",
    "tov": "turnovers",
    "turnovers": "turnovers",
    "min": "minutes",
    "minutes": "minutes",
    "yds": "yards",
    "yards": "yards",
    "passing yards": "passing_yards",
    "rushing yards": "rushing_yards",
    "receiving yards": "receiving_yards",
    "pass yds": "passing_yards",
    "rush yds": "rushing_yards",
    "rec yds": "receiving_yards",
    "td": "touchdowns",
    "tds": "touchdowns",
    "touchdowns": "touchdowns",
    "cmp": "completions",
    "completions": "completions",
    "att": "attempts",
    "int": "interceptions",
    "interceptions": "interceptions",
    "sacks": "sacks",
    "sack": "sacks",
    "rec": "receptions",
    "receptions": "receptions",
    "g": "goals",
    "goals": "goals",
    "a": "assists",
    "sog": "shots",
    "shots": "shots",
    "hr": "home_runs",
    "home runs": "home_runs",
    "rbi": "rbis",
    "h": "hits",
    "hits": "hits",
    "er": "earned_runs",
    "era": "era",
    "ip": "innings_pitched",
    "innings": "innings_pitched",
    "avg": "average",
    "so": "strikeouts",
    "strikeouts": "strikeouts",
}


def _canonical_stat(label: Any) -> str:
    raw = clean_text(label).replace("_", " ").replace(".", "")
    raw = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", raw)
    key = re.sub(r"\s+", " ", raw.lower()).strip()
    return _STAT_ALIASES.get(key, key.replace(" ", "_"))


def _player_stat_key(label: Any, group_name: Any = "") -> str:
    """Disambiguate generic YDS labels using ESPN's passing/rushing group."""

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

    match = re.fullmatch(
        r"(-?\d+(?:\.\d+)?)(?:%|)?",
        text,
    )

    if not match:
        return None

    try:
        return float(match.group(1))
    except ValueError:
        return None


def _team_identity(team_obj: Any) -> Tuple[str, str]:
    if not isinstance(team_obj, dict):
        return "", ""

    team = (
        team_obj.get("team")
        if isinstance(team_obj.get("team"), dict)
        else team_obj
    )

    return (
        _first_text(
            team.get("displayName"),
            team.get("name"),
        ),
        _first_text(
            team.get("id"),
            team.get("abbreviation"),
        ),
    )


def _extract_team_stats(boxscore: Dict[str, Any]) -> List[Dict[str, Any]]:
    output: List[Dict[str, Any]] = []

    for team_obj in boxscore.get("teams") or []:
        if not isinstance(team_obj, dict):
            continue

        team_name, team_id = _team_identity(team_obj)
        stats: Dict[str, Any] = {}

        for stat in team_obj.get("statistics") or []:
            if not isinstance(stat, dict):
                continue

            label = _first_text(
                stat.get("name"),
                stat.get("label"),
                stat.get("abbreviation"),
            )

            value = _first_text(
                stat.get("displayValue"),
                stat.get("value"),
            )

            if label and value:
                stats[_canonical_stat(label)] = value

        output.append({
            "team": team_name,
            "team_id": team_id,
            "stats": stats,
        })

    return output


def _extract_players(boxscore: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Read ESPN's grouped player stats without assuming every league schema."""

    players: Dict[Tuple[str, str], Dict[str, Any]] = {}

    for team_block in boxscore.get("players") or []:
        if not isinstance(team_block, dict):
            continue

        team_name, _ = _team_identity(team_block)

        for group in team_block.get("statistics") or []:
            if not isinstance(group, dict):
                continue

            labels = (
                group.get("labels")
                or group.get("names")
                or group.get("keys")
                or group.get("headers")
                or []
            )

            group_name = _first_text(
                group.get("name"),
                group.get("displayName"),
                group.get("label"),
            )

            athletes = group.get("athletes") or []

            if not isinstance(labels, list):
                labels = []

            for entry in athletes:
                if not isinstance(entry, dict):
                    continue

                athlete = (
                    entry.get("athlete")
                    if isinstance(entry.get("athlete"), dict)
                    else {}
                )

                player_name = _first_text(
                    athlete.get("displayName"),
                    athlete.get("fullName"),
                    entry.get("displayName"),
                    entry.get("name"),
                )

                if not player_name:
                    continue

                player_id = _first_text(
                    athlete.get("id"),
                    entry.get("id"),
                    player_name,
                )

                key = (team_name, player_id)

                record = players.setdefault(
                    key,
                    {
                        "name": player_name,
                        "team": team_name,
                        "stats": {},
                    },
                )

                values = (
                    entry.get("stats")
                    or entry.get("statistics")
                    or []
                )

                if isinstance(values, dict):
                    for label, value in values.items():
                        record["stats"][
                            _player_stat_key(label, group_name)
                        ] = clean_text(value)

                elif isinstance(values, list):
                    for index, value in enumerate(values):
                        if index >= len(labels):
                            continue

                        record["stats"][
                            _player_stat_key(labels[index], group_name)
                        ] = clean_text(value)

    # Some ESPN feeds expose a compact leaders object instead of grouped rows.
    for team_block in boxscore.get("players") or []:
        if not isinstance(team_block, dict):
            continue

        team_name, _ = _team_identity(team_block)

        for leader_group in team_block.get("leaders") or []:
            if not isinstance(leader_group, dict):
                continue

            label = _canonical_stat(
                leader_group.get("displayName")
                or leader_group.get("name")
            )

            for entry in leader_group.get("leaders") or []:
                athlete = (
                    entry.get("athlete")
                    if isinstance(entry, dict)
                    else {}
                )

                if not isinstance(athlete, dict):
                    continue

                name = _first_text(athlete.get("displayName"))
                value = _first_text(entry.get("displayValue"))

                if name and value:
                    key = (
                        team_name,
                        _first_text(athlete.get("id"), name),
                    )

                    record = players.setdefault(
                        key,
                        {
                            "name": name,
                            "team": team_name,
                            "stats": {},
                        },
                    )

                    record["stats"][label] = value

    return list(players.values())


def _extract_scoring_plays(summary: Dict[str, Any]) -> List[str]:
    values = (
        summary.get("scoringPlays")
        or summary.get("scoring_plays")
        or []
    )

    if isinstance(values, dict):
        values = (
            values.get("items")
            or values.get("plays")
            or []
        )

    result = []

    for play in values:
        if not isinstance(play, dict):
            continue

        text = _first_text(
            play.get("text"),
            play.get("shortText"),
            play.get("description"),
            play.get("headline"),
        )

        if text:
            result.append(text)

    return result[:8]


def build_reporting_packet(summary: Dict[str, Any]) -> Dict[str, Any]:
    boxscore = (
        summary.get("boxscore")
        if isinstance(summary.get("boxscore"), dict)
        else {}
    )

    team_stats = _extract_team_stats(boxscore)
    players = _extract_players(boxscore)

    return {
        "team_stats": team_stats,
        "players": players,
        "scoring_plays": _extract_scoring_plays(summary),
        "has_boxscore": bool(team_stats or players),
    }


# ---------- Fact-first recap writing ----------

def _score(game: Dict[str, Any], side: str) -> Optional[int]:
    try:
        return int(float(game.get(side, {}).get("score")))
    except (TypeError, ValueError):
        return None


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


def _team_stats_sentences(
    packet: Dict[str, Any],
    home: str,
    away: str,
    labels: Optional[Dict[str, str]] = None,
) -> List[str]:

    stats = packet.get("team_stats") or []
    labels = labels or {}
    sentences: List[str] = []

    home_reb = _team_stat_value(stats, home, "rebounds")
    away_reb = _team_stat_value(stats, away, "rebounds")

    if (
        home_reb is not None
        and away_reb is not None
        and home_reb != away_reb
    ):
        leader, other = (
            (home, away)
            if home_reb > away_reb
            else (away, home)
        )

        lead_value = int(max(home_reb, away_reb))
        other_value = int(min(home_reb, away_reb))

        sentences.append(
            f"{labels.get(leader, leader)} outrebounded "
            f"{labels.get(other, other)} "
            f"{lead_value}-{other_value}."
        )

    home_to = _team_stat_value(stats, home, "turnovers")
    away_to = _team_stat_value(stats, away, "turnovers")

    if (
        home_to is not None
        and away_to is not None
        and home_to != away_to
    ):
        sentences.append(
            f"{labels.get(home, home)} committed "
            f"{int(home_to)} turnovers, compared with "
            f"{int(away_to)} for {labels.get(away, away)}."
        )

    home_yards = _team_stat_value(stats, home, "total yards")
    away_yards = _team_stat_value(stats, away, "total yards")

    if (
        home_yards is not None
        and away_yards is not None
        and home_yards != away_yards
    ):
        sentences.append(
            f"{labels.get(home, home)} finished with "
            f"{int(home_yards)} total yards to "
            f"{int(away_yards)} for {labels.get(away, away)}."
        )

    return sentences[:2]


def _player_value(
    player: Dict[str, Any],
    stat: str,
) -> Optional[float]:

    stats = player.get("stats") or {}

    for key, value in stats.items():
        if _canonical_stat(key) == _canonical_stat(stat):
            return _as_number(value)

    return None


def _team_label(team: Dict[str, Any]) -> str:
    """Prefer ESPN's location to the full mascot-heavy display name."""

    return _first_text(
        team.get("location"),
        team.get("name"),
    )


def _player_performance_sentences(
    packet: Dict[str, Any],
    home: str,
    away: str,
    sport: str,
    labels: Optional[Dict[str, str]] = None,
) -> List[str]:

    players = packet.get("players") or []
    labels = labels or {}

    if not players:
        return []

    if sport == "basketball":
        metric, unit = "points", "points"
    elif sport == "football":
        metric, unit = "passing_yards", "passing yards"
    elif sport == "hockey":
        metric, unit = "goals", "goals"
    elif sport == "baseball":
        metric, unit = "rbis", "RBIs"
    else:
        metric, unit = "points", "points"

    team_leaders: List[
        Tuple[str, List[Dict[str, Any]], float]
    ] = []

    for team in (home, away):
        eligible = [
            p for p in players
            if clean_text(p.get("team")).lower() == team.lower()
        ]

        scored = [
            (p, _player_value(p, metric))
            for p in eligible
        ]

        scored = [
            (p, value)
            for p, value in scored
            if value is not None
        ]

        if scored:
            best_value = max(value for _, value in scored)

            best_players = [
                p for p, value in scored
                if value == best_value
            ]

            team_leaders.append(
                (team, best_players, best_value)
            )

    if not team_leaders:
        return []

    team_leaders.sort(
        key=lambda item: item[2],
        reverse=True,
    )

    def player_names(rows: List[Dict[str, Any]]) -> str:
        names = [
            clean_text(p.get("name"))
            for p in rows[:2]
            if clean_text(p.get("name"))
        ]

        if len(names) > 1:
            return f"{names[0]} and {names[1]}"

        return names[0] if names else ""

    if sport == "basketball":
        phrases = []

        for team, leaders, value in team_leaders:
            names = player_names(leaders)

            if not names:
                continue

            if len(leaders) > 1:
                phrases.append(
                    f"{names} each scored {int(value)} points "
                    f"for {labels.get(team, team)}"
                )
            else:
                phrases.append(
                    f"{names} led {labels.get(team, team)} "
                    f"with {int(value)} points"
                )

        sentence = (
            ", while ".join(phrases) + "."
            if len(phrases) == 2
            else (phrases[0] + "." if phrases else "")
        )

        if not sentence:
            return []

        rebound_notes = []

        for team, leaders, _ in team_leaders:
            for player in leaders[:2]:
                rebounds = _player_value(player, "rebounds")
                name = clean_text(player.get("name"))

                if rebounds is not None and name:
                    rebound_notes.append(
                        f"{name} had {int(rebounds)} rebounds"
                    )

        if rebound_notes:
            sentence += " " + "; ".join(rebound_notes) + "."

        return [sentence]

    phrases = []

    for team, leaders, value in team_leaders:
        names = player_names(leaders)

        if names:
            phrases.append(
                f"{names} led {labels.get(team, team)} "
                f"with {int(value)} {unit}"
            )

    if len(phrases) == 2:
        return [
            phrases[0] + ", while " + phrases[1] + "."
        ]

    return [phrases[0] + "."] if phrases else []


def _day_phrase(game: Dict[str, Any]) -> str:
    value = game.get("iso_date") or ""

    try:
        dt = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        ).astimezone(ARIZONA)

        return dt.strftime("%A night")

    except (ValueError, TypeError):
        return "the game"


def _ranked_team_name(team: Dict[str, Any]) -> str:
    name = _team_label(team)
    raw_rank = team.get("rank")

    try:
        rank = (
            int(raw_rank)
            if raw_rank not in (None, "", 0, "0")
            else None
        )
    except (TypeError, ValueError):
        rank = None

    if not rank:
        return name

    return f"No. {rank} {name}"


def _headline_for_result(
    game: Dict[str, Any],
    packet: Dict[str, Any],
) -> str:

    home_score = _score(game, "home")
    away_score = _score(game, "away")

    home = _ranked_team_name(game["home"])
    away = _ranked_team_name(game["away"])

    if home_score is None or away_score is None:
        return f"{away} at {home}: game report"

    if home_score == away_score:
        return (
            f"{home} and {away} finish tied "
            f"{home_score}-{away_score}"
        )

    if home_score > away_score:
        winner, loser = home, away
        winning_score, losing_score = home_score, away_score
        winning_team_raw = clean_text(game["home"].get("name"))
    else:
        winner, loser = away, home
        winning_score, losing_score = away_score, home_score
        winning_team_raw = clean_text(game["away"].get("name"))

    sport = game.get("sport_type", "")

    metric = (
        "points" if sport == "basketball"
        else "goals" if sport == "hockey"
        else "RBIs" if sport == "baseball"
        else "passing_yards"
    )

    player_candidates = [
        p for p in packet.get("players", [])
        if clean_text(p.get("team")).lower()
        == winning_team_raw.lower()
    ]

    leaders = [
        (p, _player_value(p, metric))
        for p in player_candidates
    ]

    leaders = [
        (p, value)
        for p, value in leaders
        if value is not None
    ]

    if sport == "basketball" and leaders:
        top_value = max(value for _, value in leaders)

        top_players = [
            player
            for player, value in leaders
            if value == top_value
        ]

        if len(top_players) >= 2:
            first = clean_text(top_players[0].get("name"))
            second = clean_text(top_players[1].get("name"))

            return (
                f"{first} and {second} score {int(top_value)} "
                f"apiece as {winner} beats {loser} "
                f"{winning_score}-{losing_score}"
            )

        player = top_players[0]

        return (
            f"{winner} beats {loser} {winning_score}-{losing_score} "
            f"behind {clean_text(player.get('name'))}'s "
            f"{int(top_value)} points"
        )

    return (
        f"{winner} defeats {loser} "
        f"{winning_score}-{losing_score}"
    )


_AP_STATE_NAMES = {
    "alabama": "Ala.",
    "arizona": "Ariz.",
    "arkansas": "Ark.",
    "california": "Calif.",
    "colorado": "Colo.",
    "connecticut": "Conn.",
    "delaware": "Del.",
    "florida": "Fla.",
    "georgia": "Ga.",
    "illinois": "Ill.",
    "indiana": "Ind.",
    "kansas": "Kan.",
    "kentucky": "Ky.",
    "louisiana": "La.",
    "maryland": "Md.",
    "massachusetts": "Mass.",
    "michigan": "Mich.",
    "minnesota": "Minn.",
    "mississippi": "Miss.",
    "missouri": "Mo.",
    "montana": "Mont.",
    "nebraska": "Neb.",
    "nevada": "Nev.",
    "new hampshire": "N.H.",
    "new jersey": "N.J.",
    "new mexico": "N.M.",
    "new york": "N.Y.",
    "north carolina": "N.C.",
    "north dakota": "N.D.",
    "oklahoma": "Okla.",
    "oregon": "Ore.",
    "pennsylvania": "Pa.",
    "rhode island": "R.I.",
    "south carolina": "S.C.",
    "south dakota": "S.D.",
    "tennessee": "Tenn.",
    "vermont": "Vt.",
    "virginia": "Va.",
    "washington": "Wash.",
    "west virginia": "W.Va.",
    "wisconsin": "Wis.",
    "wyoming": "Wyo.",
}

_AP_STATE_CODES = {
    "AL": "Ala.",
    "AZ": "Ariz.",
    "AR": "Ark.",
    "CA": "Calif.",
    "CO": "Colo.",
    "CT": "Conn.",
    "DE": "Del.",
    "FL": "Fla.",
    "GA": "Ga.",
    "IL": "Ill.",
    "IN": "Ind.",
    "KS": "Kan.",
    "KY": "Ky.",
    "LA": "La.",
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
    "OK": "Okla.",
    "OR": "Ore.",
    "PA": "Pa.",
    "RI": "R.I.",
    "SC": "S.C.",
    "SD": "S.D.",
    "TN": "Tenn.",
    "VT": "Vt.",
    "VA": "Va.",
    "WA": "Wash.",
    "WV": "W.Va.",
    "WI": "Wis.",
    "WY": "Wyo.",
}


def _ap_dateline(game: Dict[str, Any]) -> str:
    city = clean_text(game.get("city"))
    region = clean_text(game.get("region"))

    if not city or city.lower() == "unknown city":
        return ""

    if not region:
        return city.upper()

    state = (
        _AP_STATE_NAMES.get(region.lower())
        or _AP_STATE_CODES.get(region.upper())
    )

    return (
        f"{city.upper()}, {state}"
        if state
        else f"{city.upper()}, {region.upper()}"
    )


def build_game_brief(
    game: Dict[str, Any],
    packet: Dict[str, Any],
) -> Dict[str, Any]:
    """Write only what the available game data can support."""

    home_raw = game["home"]["name"]
    away_raw = game["away"]["name"]

    home = _team_label(game["home"])
    away = _team_label(game["away"])

    labels = {
        home_raw: home,
        away_raw: away,
    }

    home_display = _ranked_team_name(game["home"])
    away_display = _ranked_team_name(game["away"])

    home_score = _score(game, "home")
    away_score = _score(game, "away")

    if home_score is None or away_score is None:
        body = (
            f"The game information for {away} at {home} "
            "is not yet complete. Check back for the final "
            "score and box score."
        )

        return {
            "headline": f"{away} at {home}: game information",
            "body": body,
            "paragraphs": [body],
            "story_type": "torch_game_brief",
            "source_name": "Tempe Torch",
            "source_url": "",
            "byline": "Tempe Torch Sports Desk",
            "published_at": "",
            "is_original": True,
        }

    if home_score == away_score:
        result = (
            f"{home} and {away} finished tied "
            f"{home_score}-{away_score} on {_day_phrase(game)}."
        )
    else:
        winner, loser, winning_score, losing_score = (
            (home_display, away_display, home_score, away_score)
            if home_score > away_score
            else (away_display, home_display, away_score, home_score)
        )

        result = (
            f"{winner} defeated {loser} "
            f"{winning_score}-{losing_score} "
            f"on {_day_phrase(game)}."
        )

    dateline = _ap_dateline(game)

    if dateline:
        result = f"{dateline} — {result}"

    player_sentences = _player_performance_sentences(
        packet,
        home_raw,
        away_raw,
        clean_text(game.get("sport_type")),
        labels,
    )

    team_sentences = _team_stats_sentences(
        packet,
        home_raw,
        away_raw,
        labels,
    )

    paragraphs = [
        result,
        *player_sentences,
        *team_sentences,
    ]

    home_record = clean_text(game["home"].get("record"))
    away_record = clean_text(game["away"].get("record"))

    if home_record and away_record:
        paragraphs.append(
            f"{home} is now {home_record}, "
            f"while {away} is {away_record}."
        )
    elif home_record:
        paragraphs.append(f"{home} is now {home_record}.")
    elif away_record:
        paragraphs.append(f"{away} is now {away_record}.")

    # A brief without enough supporting data should not be presented
    # as a fully reported AP-style recap.
    paragraphs = paragraphs[:4]

    story_type = (
        "torch_recap"
        if (player_sentences or team_sentences)
        else "torch_game_brief"
    )

    return {
        "headline": _headline_for_result(game, packet),
        "body": "\n\n".join(paragraphs),
        "paragraphs": paragraphs,
        "story_type": story_type,
        "source_name": "Tempe Torch",
        "source_url": "",
        "byline": "Tempe Torch Sports Desk",
        "published_at": "",
        "is_original": True,
    }


def build_preview_brief(game: Dict[str, Any]) -> Dict[str, Any]:
    """Conservative preview when no reported preview article is available."""

    home = _team_label(game["home"])
    away = _team_label(game["away"])

    date_phrase = ""

    try:
        dt = datetime.fromisoformat(
            game["iso_date"].replace("Z", "+00:00")
        ).astimezone(ARIZONA)

        date_phrase = dt.strftime(
            "%A at %-I:%M %p Arizona time"
        )

    except (ValueError, TypeError, KeyError):
        pass

    first = f"{away} is scheduled to visit {home}"

    if date_phrase:
        first += f" on {date_phrase}"

    if game.get("venue") and game.get("venue") != "Venue TBD":
        first += f" at {game['venue']}"

    first += "."

    record_parts = []

    if game["away"].get("record"):
        record_parts.append(
            f"{away} enters with a {game['away']['record']} record"
        )

    if game["home"].get("record"):
        record_parts.append(
            f"{home} is {game['home']['record']}"
        )

    paragraphs = [first]

    if record_parts:
        paragraphs.append("; ".join(record_parts) + ".")

    return {
        "headline": f"{away} visits {home}",
        "body": "\n\n".join(paragraphs),
        "paragraphs": paragraphs,
        "story_type": "torch_preview_brief",
        "source_name": "Tempe Torch",
        "source_url": "",
        "byline": "Tempe Torch Sports Desk",
        "published_at": "",
        "is_original": True,
    }


def fetch_editorial_story(game: Dict[str, Any]) -> Dict[str, Any]:
    """Wire-first article retrieval, then a strictly fact-based Torch fallback."""

    summary = fetch_summary(game)

    article = (
        summary.get("article")
        if isinstance(summary.get("article"), dict)
        else None
    )

    packet = build_reporting_packet(summary)

    if article:
        formatted = _format_article(article)

        if formatted:
            formatted["reporting_packet"] = packet

            LOG.info(
                "Using ESPN article for event %s (source: %s)",
                game.get("id"),
                formatted["source_name"],
            )

            return formatted

    if game.get("is_final") or game.get("state") == "post":
        story = build_game_brief(game, packet)
        story["reporting_packet"] = packet

        LOG.info(
            "No ESPN article for %s; publishing %s with "
            "%d player rows and %d team stat lines",
            game.get("id"),
            story["story_type"],
            len(packet["players"]),
            len(packet["team_stats"]),
        )

        return story

    return build_preview_brief(game)


def paragraphs_to_html(
    body: str,
    max_paras: int = 0,
) -> str:
    """Render existing paragraph boundaries; never split on punctuation."""

    import html as html_module

    paragraphs = [
        p.strip()
        for p in re.split(r"\n\s*\n", body or "")
        if p.strip()
    ]

    if not paragraphs and (body or "").strip():
        paragraphs = [clean_text(body)]

    if max_paras:
        paragraphs = paragraphs[:max_paras]

    return "".join(
        f"<p>{html_module.escape(p, quote=True)}</p>"
        for p in paragraphs
    )
