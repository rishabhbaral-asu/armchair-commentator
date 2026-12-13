
#!/usr/bin/env python3
"""ESPN-backed editorial engine for Tempe Torch.

Source articles retain their wording and attribution while the formatter
restores readable paragraphs, recognizes editorial section headings, fixes
malformed datelines, and removes syndicated navigation/footer boilerplate.

Original recaps and live updates remain fact-first and use only available data.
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
# Article parsing and formatting
# ---------------------------------------------------------------------------

class _ArticleParser(HTMLParser):
    """Extract article text while preserving HTML block and line boundaries."""

    BLOCK_TAGS = {
        "p", "h1", "h2", "h3", "h4", "li",
        "blockquote", "figcaption",
    }

    SKIP_TAGS = {"script", "style", "noscript"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: List[str] = []
        self._parts: List[str] = []
        self._block_tags: List[str] = []
        self._skip_depth = 0
        self.saw_block_markup = False

    def _flush(self) -> None:
        value = _normalize_text_preserving_lines(
            "".join(self._parts)
        )
        if value:
            self.blocks.append(value)
        self._parts = []

    def handle_starttag(
        self,
        tag: str,
        attrs: List[Tuple[str, Optional[str]]],
    ) -> None:
        tag = tag.lower()

        if tag in self.SKIP_TAGS:
            self._skip_depth += 1
            return

        if self._skip_depth:
            return

        if tag in self.BLOCK_TAGS:
            self.saw_block_markup = True
            if self._parts:
                self._flush()
            self._block_tags.append(tag)

        elif tag == "br":
            self.saw_block_markup = True
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()

        if tag in self.SKIP_TAGS and self._skip_depth:
            self._skip_depth -= 1
            return

        if self._skip_depth:
            return

        if tag in self.BLOCK_TAGS:
            if tag in self._block_tags:
                self._block_tags.remove(tag)
            self._flush()

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self._parts.append(data)

    def finish(self) -> List[str]:
        self._flush()
        return self.blocks


def _normalize_text_preserving_lines(value: Any) -> str:
    """Normalize spaces without destroying paragraph/newline boundaries."""
    if value is None:
        return ""

    text = html.unescape(str(value))
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    lines = []

    for line in text.split("\n"):
        line = re.sub(r"[\t\f\v ]+", " ", line).strip()

        if line:
            lines.append(line)
        elif lines and lines[-1] != "":
            lines.append("")

    return "\n".join(lines).strip()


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

    return (
        candidate
        if parsed.scheme in {"https", "http"} and parsed.netloc
        else ""
    )


_WIRE_FOOTER_PATTERNS = [
    r"\bsign up for\s+(?:the\s+)?top\s*25\s+poll\s+alerts\b",
    r"\bvisit the top\s*25 here\b",
    r"\bsee\s+(?:the\s+)?AP[’']?s full .*? coverage here\b",
    r"\bget the latest .*? updates\b",
]


def _remove_wire_boilerplate(text: str) -> str:
    """Remove ad labels and syndicated navigation appended after the story."""

    text = re.sub(
        r"(?im)^\s*advertisement\s*$",
        "",
        text,
    )

    text = re.sub(
        r"(?i)\bADVERTISEMENT\b\s*",
        "",
        text,
    )

    cut_positions = []

    for pattern in _WIRE_FOOTER_PATTERNS:
        match = re.search(
            pattern,
            text,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if match:
            cut_positions.append(match.start())

    if cut_positions:
        text = text[:min(cut_positions)]

    text = re.sub(r"(?:\s*[-—_]{3,}\s*)+$", "", text)

    return text.strip()


def _normalize_dateline(paragraph: str) -> str:
    """Collapse ESPN/AP's occasional duplicated dateline separator."""

    value = paragraph.strip()

    value = re.sub(
        r"\s*--\s*—\s*",
        " — ",
        value,
        count=1,
    )

    value = re.sub(
        r"\s*—{2,}\s*",
        " — ",
        value,
        count=1,
    )

    value = re.sub(
        r"\s+--\s+",
        " — ",
        value,
        count=1,
    )

    return value


_SECTION_HEADINGS = (
    "Up next",
    "Need to know",
    "Matchup to watch",
    "Stats and stuff",
    "How it happened",
    "By the numbers",
    "What it means",
)


def _split_inline_sections(text: str) -> List[Tuple[str, str]]:
    """Split flattened wire text when a known heading is inline."""

    matches = []

    for heading in _SECTION_HEADINGS:
        pattern = (
            rf"(?i)(?<![A-Za-z]){re.escape(heading)}(?=\s|$)"
        )

        for match in re.finditer(pattern, text):
            prefix = text[:match.start()].rstrip()

            if not prefix or prefix.endswith(
                (".", "!", "?", ":", "\n")
            ):
                matches.append(
                    (match.start(), match.end(), heading)
                )
                break

    matches.sort(key=lambda item: item[0])

    if not matches:
        return [("", text)]

    output = []
    cursor = 0

    for index, (start, end, heading) in enumerate(matches):
        if start > cursor:
            before = text[cursor:start].strip()
            if before:
                output.append(("", before))

        next_start = (
            matches[index + 1][0]
            if index + 1 < len(matches)
            else len(text)
        )

        content = text[end:next_start].strip(" \t\r\n:—-")
        output.append((heading, content))
        cursor = next_start

    if cursor < len(text):
        tail = text[cursor:].strip()
        if tail:
            output.append(("", tail))

    return output


def _sentence_groups(
    text: str,
    max_sentences: int = 2,
) -> List[str]:
    """Break an unmarked wire paragraph into readable two-sentence blocks.

    This is only used when the source supplied no paragraph or line structure.
    Common sports abbreviations are protected so No. 16 and St. Mary's are
    not treated as sentence boundaries.
    """

    value = clean_text(text)

    if not value:
        return []

    protected = {
        "No.": "__NO_ABBR__",
        "St.": "__ST_ABBR__",
        "Dr.": "__DR_ABBR__",
        "Mr.": "__MR_ABBR__",
        "Mrs.": "__MRS_ABBR__",
        "Ms.": "__MS_ABBR__",
        "U.S.": "__US_ABBR__",
        "U.K.": "__UK_ABBR__",
        "a.m.": "__AM_ABBR__",
        "p.m.": "__PM_ABBR__",
    }

    for original, token in protected.items():
        value = value.replace(original, token)

    sentences = [
        part.strip()
        for part in re.split(
            r"(?<=[.!?])\s+(?=[A-Z0-9“‘\"])",
            value,
        )
        if part.strip()
    ]

    if not sentences:
        sentences = [value]

    for index, sentence in enumerate(sentences):
        restored = sentence

        for original, token in protected.items():
            restored = restored.replace(token, original)

        sentences[index] = restored

    return [
        " ".join(sentences[i:i + max_sentences])
        for i in range(0, len(sentences), max_sentences)
    ]


def _paragraphize_plain_text(text: str) -> List[str]:
    """Preserve blank-line boundaries; otherwise group sentences naturally."""

    value = _normalize_text_preserving_lines(text)

    if not value:
        return []

    explicit = [
        re.sub(r"\s+", " ", part).strip()
        for part in re.split(r"\n\s*\n", value)
        if part.strip()
    ]

    if len(explicit) > 1:
        paragraphs = []

        for part in explicit:
            if len(part) > 900:
                paragraphs.extend(
                    _sentence_groups(part, max_sentences=3)
                )
            else:
                paragraphs.append(part)

        return paragraphs

    lines = [
        line.strip()
        for line in value.splitlines()
        if line.strip()
    ]

    if len(lines) > 1 and all(len(line) >= 45 for line in lines):
        return lines

    return _sentence_groups(value, max_sentences=2)


def _article_paragraphs(article: Dict[str, Any]) -> List[str]:
    """Extract source paragraphs, including plain-text/chunked ESPN stories.

    Some ESPN responses contain block HTML (easy to separate); others contain
    one flattened text string or a list of text fragments. We preserve explicit
    markup boundaries first, retain the order of mixed chunks, then infer
    modest two-sentence paragraph breaks only when the source supplied none.
    """

    chunks = article.get("story") or []

    if isinstance(chunks, str):
        chunks = [chunks]

    if not isinstance(chunks, list):
        chunks = [str(chunks)]

    ordered: List[Tuple[str, str]] = []

    for chunk in chunks:
        parser = _ArticleParser()

        try:
            parser.feed(str(chunk))
            parsed_blocks = parser.finish()

        except Exception:
            LOG.exception("Could not parse an ESPN article chunk")
            parsed_blocks = []

        if parser.saw_block_markup and parsed_blocks:
            ordered.extend(
                ("block", block)
                for block in parsed_blocks
            )

        elif parsed_blocks:
            ordered.append(
                ("plain", "\n".join(parsed_blocks))
            )

        else:
            raw = re.sub(r"<[^>]*>", " ", str(chunk))
            raw = _normalize_text_preserving_lines(raw)

            if raw:
                ordered.append(("plain", raw))

    paragraphs: List[str] = []
    pending_plain: List[str] = []

    def flush_plain() -> None:
        if not pending_plain:
            return

        if len(pending_plain) > 1 and all(
            len(fragment) >= 80
            and re.search(r"[.!?][’'\"]?$", fragment)
            for fragment in pending_plain
        ):
            combined_paragraphs = pending_plain[:]

        else:
            combined_paragraphs = _paragraphize_plain_text(
                " ".join(pending_plain)
            )

        paragraphs.extend(combined_paragraphs)
        pending_plain.clear()

    for kind, value in ordered:
        if kind == "block":
            flush_plain()
            paragraphs.append(value)
        else:
            pending_plain.append(value)

    flush_plain()

    cleaned: List[str] = []

    for paragraph in paragraphs:
        value = _remove_wire_boilerplate(paragraph)

        if value and value.lower() not in {"advertisement", "ad"}:
            cleaned.append(value)

    result: List[str] = []

    for paragraph in cleaned:
        normalized = _normalize_dateline(paragraph)
        inline = _split_inline_sections(normalized)

        if len(inline) > 1 or any(
            heading for heading, _ in inline
        ):
            for heading, content in inline:
                if heading:
                    result.append(heading)

                result.extend(
                    _paragraphize_plain_text(content)
                )

        else:
            result.append(normalized)

    return [item for item in result if item]


def _build_article_sections(
    paragraphs: List[str],
) -> List[Dict[str, Any]]:
    """Convert recognized wire section labels into reader headings."""

    sections: List[Dict[str, Any]] = []
    current_heading = ""
    current_paragraphs: List[str] = []

    def flush() -> None:
        nonlocal current_paragraphs

        if current_paragraphs:
            sections.append({
                "heading": current_heading,
                "paragraphs": current_paragraphs,
            })

        current_paragraphs = []

    for paragraph in paragraphs:
        cleaned = paragraph.strip().rstrip(":")

        heading = next(
            (
                item
                for item in _SECTION_HEADINGS
                if cleaned.casefold() == item.casefold()
            ),
            None,
        )

        if heading:
            flush()
            current_heading = heading
        else:
            current_paragraphs.append(paragraph)

    flush()

    return sections or [{
        "heading": "",
        "paragraphs": paragraphs,
    }]


def _article_source(
    article: Dict[str, Any],
) -> Tuple[str, str]:

    source = article.get("source")

    if isinstance(source, dict):
        source_name = _first_text(
            source.get("name"),
            source.get("displayName"),
        )
    elif isinstance(source, str):
        source_name = clean_text(source)
    else:
        source_name = ""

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


def _format_article(
    article: Dict[str, Any],
) -> Optional[Dict[str, Any]]:

    headline = _first_text(
        article.get("headline"),
        article.get("title"),
    )

    paragraphs = _article_paragraphs(article)

    if not headline or sum(len(item) for item in paragraphs) < 100:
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

    sections = _build_article_sections(paragraphs)

    body_paragraphs = [
        paragraph
        for section in sections
        for paragraph in section["paragraphs"]
    ]

    return {
        "headline": headline,
        "body": "\n\n".join(body_paragraphs),
        "paragraphs": body_paragraphs,
        "sections": sections,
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
# ESPN retrieval and box-score normalization
# ---------------------------------------------------------------------------

def fetch_summary(game: Dict[str, Any]) -> Dict[str, Any]:

    sport = clean_text(game.get("sport_type"))
    league = clean_text(game.get("league"))
    event_id = clean_text(game.get("id"))

    if not all((sport, league, event_id)):
        return {}

    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    }

    bases = (
        "https://site.web.api.espn.com/apis/site/v2/sports",
        "https://site.api.espn.com/apis/site/v2/sports",
    )

    for base in bases:
        try:
            response = requests.get(
                f"{base}/{sport}/{league}/summary",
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
                "Summary request failed for %s: %s",
                event_id,
                exc,
            )

    return {}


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
    "sack": "sacks",
    "sacks": "sacks",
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
    "total yards": "total_yards",
    "first downs": "first_downs",
    "shots on goal": "shots_on_goal",
    "plus minus": "plus_minus",
}


def _canonical_stat(label: Any) -> str:
    raw = clean_text(label).replace("_", " ").replace(".", "")
    raw = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", raw)
    key = re.sub(r"\s+", " ", raw.lower()).strip()

    return _STAT_ALIASES.get(
        key,
        key.replace(" ", "_"),
    )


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
            team.get("location"),
        ),
        _first_text(
            team.get("id"),
            team.get("abbreviation"),
        ),
    )


def _extract_team_stats(
    boxscore: Dict[str, Any],
) -> List[Dict[str, Any]]:

    output = []

    for team_obj in boxscore.get("teams") or []:
        if not isinstance(team_obj, dict):
            continue

        team_name, team_id = _team_identity(team_obj)
        stats: Dict[str, Any] = {}

        raw_stats = (
            team_obj.get("statistics")
            or team_obj.get("stats")
            or []
        )

        if isinstance(raw_stats, dict):
            raw_stats = [
                {"name": name, "displayValue": value}
                for name, value in raw_stats.items()
            ]

        for stat in raw_stats:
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


def _extract_players(
    boxscore: Dict[str, Any],
) -> List[Dict[str, Any]]:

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
                or []
            )

            group_name = _first_text(
                group.get("name"),
                group.get("displayName"),
                group.get("label"),
            )

            if not isinstance(labels, list):
                labels = []

            for entry in group.get("athletes") or []:
                if not isinstance(entry, dict):
                    continue

                athlete = (
                    entry.get("athlete")
                    if isinstance(entry.get("athlete"), dict)
                    else {}
                )

                name = _first_text(
                    athlete.get("displayName"),
                    athlete.get("fullName"),
                    entry.get("displayName"),
                    entry.get("name"),
                )

                if not name:
                    continue

                player_id = _first_text(
                    athlete.get("id"),
                    entry.get("id"),
                    name,
                )

                record = players.setdefault(
                    (team_name, player_id),
                    {
                        "name": name,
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
                        if index < len(labels):
                            record["stats"][
                                _player_stat_key(labels[index], group_name)
                            ] = clean_text(value)

    # Some ESPN summaries expose leaders separately from player stat rows.
    for team_block in boxscore.get("players") or []:
        if not isinstance(team_block, dict):
            continue

        team_name, _ = _team_identity(team_block)

        for group in team_block.get("leaders") or []:
            if not isinstance(group, dict):
                continue

            label = _canonical_stat(
                group.get("displayName") or group.get("name")
            )

            for item in group.get("leaders") or []:
                if not isinstance(item, dict):
                    continue

                athlete = item.get("athlete") or {}
                name = _first_text(athlete.get("displayName"))
                value = _first_text(item.get("displayValue"))

                if not name or not value:
                    continue

                player_id = _first_text(
                    athlete.get("id"),
                    name,
                )

                record = players.setdefault(
                    (team_name, player_id),
                    {
                        "name": name,
                        "team": team_name,
                        "stats": {},
                    },
                )

                record["stats"][label] = value

    return list(players.values())


def _extract_scoring_plays(
    summary: Dict[str, Any],
) -> List[Dict[str, str]]:

    candidates: Any = (
        summary.get("scoringPlays")
        or summary.get("scoring_plays")
        or []
    )

    dedicated_list = bool(candidates)

    if isinstance(candidates, dict):
        candidates = (
            candidates.get("items")
            or candidates.get("plays")
            or []
        )

    if not candidates:
        play_data = (
            summary.get("plays")
            or summary.get("playByPlay")
            or {}
        )

        if isinstance(play_data, dict):
            candidates = (
                play_data.get("items")
                or play_data.get("plays")
                or []
            )
        elif isinstance(play_data, list):
            candidates = play_data

        dedicated_list = False

    results = []

    for play in candidates if isinstance(candidates, list) else []:
        if not isinstance(play, dict):
            continue

        scoring = (
            play.get("scoringPlay") is True
            or play.get("scoring") is True
            or play.get("type") == "scoring"
        )

        if not dedicated_list and not scoring:
            continue

        text = _first_text(
            play.get("text"),
            play.get("shortText"),
            play.get("description"),
            play.get("headline"),
        )

        if not text:
            continue

        period = play.get("period") or {}
        clock = play.get("clock") or {}

        period_text = _first_text(
            period.get("displayValue")
            if isinstance(period, dict) else "",
            play.get("periodDisplayValue"),
        )

        clock_text = _first_text(
            clock.get("displayValue")
            if isinstance(clock, dict) else "",
            play.get("clockDisplayValue"),
        )

        results.append({
            "text": text,
            "time": " · ".join(
                x for x in (period_text, clock_text) if x
            ),
        })

    return results[-10:]


def _extract_status(summary: Dict[str, Any]) -> str:

    header = summary.get("header") or {}
    competitions = header.get("competitions") or []

    if competitions:
        status = competitions[0].get("status") or {}
        kind = status.get("type") or {}

        return _first_text(
            kind.get("detail"),
            kind.get("shortDetail"),
            kind.get("description"),
        )

    return ""


def build_reporting_packet(
    summary: Dict[str, Any],
) -> Dict[str, Any]:

    boxscore = (
        summary.get("boxscore")
        if isinstance(summary.get("boxscore"), dict)
        else {}
    )

    teams = _extract_team_stats(boxscore)
    players = _extract_players(boxscore)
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
# Fact-first recap and live writing
# ---------------------------------------------------------------------------

def _score(
    game: Dict[str, Any],
    side: str,
) -> Optional[int]:

    try:
        return int(float(game.get(side, {}).get("score")))
    except (TypeError, ValueError):
        return None


def _team_label(team: Dict[str, Any]) -> str:
    return _first_text(
        team.get("location"),
        team.get("short"),
        team.get("name"),
        "Team",
    )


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


def _player_value(
    player: Dict[str, Any],
    stat: str,
) -> Optional[float]:

    wanted = _canonical_stat(stat)

    for key, value in (player.get("stats") or {}).items():
        if _canonical_stat(key) == wanted:
            return _as_number(value)

    return None


def _match_team_players(
    packet: Dict[str, Any],
    team_name: str,
) -> List[Dict[str, Any]]:

    wanted = clean_text(team_name).lower()

    return [
        player
        for player in packet.get("players", [])
        if clean_text(player.get("team")).lower() == wanted
    ]


def _basketball_player_line(
    player: Dict[str, Any],
    team_label: str,
) -> str:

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

    return (
        f"{name} led {team_label} with "
        f"{parts[0]}, {parts[1]} and {parts[2]}."
    )


def _player_performance_sentences(
    packet: Dict[str, Any],
    home_raw: str,
    away_raw: str,
    sport: str,
    labels: Optional[Dict[str, str]] = None,
) -> List[str]:

    labels = labels or {}

    metric = {
        "basketball": "points",
        "hockey": "goals",
        "baseball": "rbis",
        "football": "passing_yards",
    }.get(sport, "points")

    output = []

    for team_raw in (away_raw, home_raw):
        eligible = _match_team_players(packet, team_raw)

        scored = [
            (player, _player_value(player, metric))
            for player in eligible
        ]

        scored = [
            (player, value)
            for player, value in scored
            if value is not None
        ]

        if not scored:
            continue

        scored.sort(
            key=lambda item: item[1] or 0,
            reverse=True,
        )

        top_value = scored[0][1]

        leaders = [
            player
            for player, value in scored
            if value == top_value
        ]

        team_label = labels.get(team_raw, team_raw)

        if sport == "basketball":
            if len(leaders) >= 2:
                output.append(
                    f"{clean_text(leaders[0].get('name'))} and "
                    f"{clean_text(leaders[1].get('name'))} "
                    f"each scored {int(top_value or 0)} points "
                    f"for {team_label}."
                )
            else:
                line = _basketball_player_line(
                    leaders[0],
                    team_label,
                )
                if line:
                    output.append(line)

        else:
            unit = {
                "hockey": "goals",
                "baseball": "RBIs",
                "football": "passing yards",
            }.get(sport, "points")

            output.append(
                f"{clean_text(leaders[0].get('name'))} led "
                f"{team_label} with {int(top_value or 0)} {unit}."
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
    output = []

    home_reb = _team_stat_value(stats, home_raw, "rebounds")
    away_reb = _team_stat_value(stats, away_raw, "rebounds")

    if (
        home_reb is not None
        and away_reb is not None
        and home_reb != away_reb
    ):
        leader, other = (
            (home_raw, away_raw)
            if home_reb > away_reb
            else (away_raw, home_raw)
        )

        output.append(
            f"{labels.get(leader, leader)} outrebounded "
            f"{labels.get(other, other)} "
            f"{int(max(home_reb, away_reb))}-"
            f"{int(min(home_reb, away_reb))}."
        )

    home_to = _team_stat_value(stats, home_raw, "turnovers")
    away_to = _team_stat_value(stats, away_raw, "turnovers")

    if (
        home_to is not None
        and away_to is not None
        and home_to != away_to
    ):
        output.append(
            f"{labels.get(home_raw, home_raw)} committed "
            f"{int(home_to)} turnovers, compared with "
            f"{int(away_to)} for {labels.get(away_raw, away_raw)}."
        )

    return output[:3]


def _day_phrase(game: Dict[str, Any]) -> str:
    try:
        dt = datetime.fromisoformat(
            game.get("iso_date", "").replace("Z", "+00:00")
        ).astimezone(ARIZONA)

        return dt.strftime("%A night")

    except (ValueError, TypeError):
        return "the game"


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
    "TX": "Texas",
    "UT": "Utah",
    "VT": "Vt.",
    "VA": "Va.",
    "WA": "Wash.",
    "WV": "W.Va.",
    "WI": "Wis.",
    "WY": "Wyo.",
    "OH": "Ohio",
}


def _ap_dateline(game: Dict[str, Any]) -> str:
    city = clean_text(game.get("city"))
    region = clean_text(game.get("region"))

    if not city or city.lower() == "unknown city":
        return ""

    return (
        f"{city.upper()}, {_AP_STATE_CODES.get(region.upper(), region)}"
        if region
        else city.upper()
    )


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
        return f"{home} and {away} finish tied {home_score}-{away_score}"

    if home_score > away_score:
        winner, loser = home, away
        winning, losing = home_score, away_score
        winner_raw = game["home"].get("name", "")
    else:
        winner, loser = away, home
        winning, losing = away_score, home_score
        winner_raw = game["away"].get("name", "")

    if game.get("sport_type") == "basketball":
        scored = [
            (player, _player_value(player, "points"))
            for player in _match_team_players(packet, winner_raw)
        ]

        scored = [
            (player, value)
            for player, value in scored
            if value is not None
        ]

        if scored:
            top_value = max(value for _, value in scored)

            leaders = [
                player
                for player, value in scored
                if value == top_value
            ]

            if len(leaders) >= 2:
                return (
                    f"{clean_text(leaders[0].get('name'))} and "
                    f"{clean_text(leaders[1].get('name'))} "
                    f"score {int(top_value)} apiece as "
                    f"{winner} beats {loser} {winning}-{losing}"
                )

            return (
                f"{winner} beats {loser} {winning}-{losing} "
                f"behind {clean_text(leaders[0].get('name'))}'s "
                f"{int(top_value)} points"
            )

    margin = abs(home_score - away_score)

    verb = (
        "rolls past" if margin >= 25
        else "pulls away from" if margin >= 10
        else "edges" if margin <= 3
        else "beats"
    )

    return f"{winner} {verb} {loser} {winning}-{losing}"


def _score_section(game: Dict[str, Any]) -> str:
    home_score = _score(game, "home")
    away_score = _score(game, "away")

    if home_score is None or away_score is None:
        return ""

    home_display = _ranked_team_name(game["home"])
    away_display = _ranked_team_name(game["away"])

    if home_score == away_score:
        sentence = (
            f"{home_display} and {away_display} "
            f"finished tied {home_score}-{away_score}"
        )
    else:
        winner, loser, winning, losing = (
            (home_display, away_display, home_score, away_score)
            if home_score > away_score
            else (away_display, home_display, away_score, home_score)
        )
        sentence = f"{winner} defeated {loser} {winning}-{losing}"

    sentence += f" on {_day_phrase(game)}."

    dateline = _ap_dateline(game)

    return f"{dateline} — {sentence}" if dateline else sentence


def _up_next_sections(game: Dict[str, Any]) -> List[str]:
    try:
        from editorial_context import get_team_context
    except ImportError:
        return []

    result = []

    for side in ("home", "away"):
        team = game.get(side) or {}
        context = get_team_context(game, team)
        nxt = context.get("next_game") if isinstance(context, dict) else None

        if nxt:
            opponent = clean_text(nxt.get("opponent"))
            date_label = clean_text(nxt.get("date_label"))

            if opponent and date_label:
                result.append(
                    f"{_team_label(team)} next plays "
                    f"{opponent} on {date_label}."
                )

    return result


def _scoring_play_sentences(
    packet: Dict[str, Any],
) -> List[str]:

    output = []

    for item in (packet.get("scoring_plays") or [])[-3:]:
        if isinstance(item, dict):
            text = clean_text(item.get("text"))
            when = clean_text(item.get("time"))

            if text:
                output.append(
                    text + (f" ({when})" if when else "")
                )

        elif isinstance(item, str) and item.strip():
            output.append(clean_text(item))

    return output


def _build_sections(
    items: List[Tuple[str, List[str]]],
) -> List[Dict[str, Any]]:

    return [
        {
            "heading": heading,
            "paragraphs": paragraphs,
        }
        for heading, paragraphs in items
        if paragraphs
    ]


def build_game_brief(
    game: Dict[str, Any],
    packet: Dict[str, Any],
) -> Dict[str, Any]:

    home_raw = clean_text(game.get("home", {}).get("name"))
    away_raw = clean_text(game.get("away", {}).get("name"))

    home = _team_label(game["home"])
    away = _team_label(game["away"])

    labels = {
        home_raw: home,
        away_raw: away,
    }

    lead = _score_section(game)

    if not lead:
        body = (
            f"Final information for {away} and {home} "
            "is not available yet."
        )

        return {
            "headline": f"{away} and {home}: game report",
            "body": body,
            "paragraphs": [body],
            "sections": [{
                "heading": "Game information",
                "paragraphs": [body],
            }],
            "story_type": "torch_game_brief",
            "source_name": "Tempe Torch",
            "source_url": "",
            "byline": "Tempe Torch Sports Desk",
            "published_at": "",
            "is_original": True,
            "reporting_packet": packet,
        }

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

    play_sentences = _scoring_play_sentences(packet)

    records = []

    home_record = clean_text(
        game.get("home", {}).get("record")
    )
    away_record = clean_text(
        game.get("away", {}).get("record")
    )

    if home_record and away_record:
        records.append(
            f"{home} is now {home_record}, "
            f"while {away} is {away_record}."
        )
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

    paragraphs = [
        paragraph
        for section in sections
        for paragraph in section["paragraphs"]
    ]

    has_details = bool(
        player_sentences
        or team_sentences
        or play_sentences
    )

    return {
        "headline": _headline_for_result(game, packet),
        "body": "\n\n".join(paragraphs),
        "paragraphs": paragraphs,
        "sections": sections,
        "story_type": (
            "torch_recap"
            if has_details
            else "torch_game_brief"
        ),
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

    elif home_score == away_score:
        lead = (
            f"{home} and {away} are tied "
            f"{home_score}-{away_score} in {status.lower()}."
        )
        headline = (
            f"{home} and {away} tied "
            f"{home_score}-{away_score}"
        )

    elif home_score > away_score:
        lead = (
            f"{home} leads {away} {home_score}-{away_score} "
            f"in {status.lower()}."
        )
        headline = (
            f"{home} leads {away} {home_score}-{away_score}"
        )

    else:
        lead = (
            f"{away} leads {home} {away_score}-{home_score} "
            f"in {status.lower()}."
        )
        headline = (
            f"{away} leads {home} {away_score}-{home_score}"
        )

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
        "story_type": "torch_live_update",
        "source_name": "Tempe Torch",
        "source_url": "",
        "byline": "Tempe Torch Live Desk",
        "published_at": "",
        "is_original": True,
        "reporting_packet": packet,
    }


def build_preview_brief(
    game: Dict[str, Any],
) -> Dict[str, Any]:

    try:
        from editorial_context import build_preview_story
        return build_preview_story(game)

    except (ImportError, AttributeError, KeyError, TypeError):
        home = _ranked_team_name(game["home"])
        away = _ranked_team_name(game["away"])

        home_record = clean_text(
            game["home"].get("record")
        )
        away_record = clean_text(
            game["away"].get("record")
        )

        if home_record and away_record:
            headline = (
                f"{home} ({home_record}) hosts "
                f"{away} ({away_record})"
            )
        else:
            headline = f"{home} hosts {away}"

        try:
            dt = datetime.fromisoformat(
                game["iso_date"].replace("Z", "+00:00")
            ).astimezone(ARIZONA)

            scheduled = dt.strftime(
                "%A at %-I:%M %p Arizona time"
            )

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
            paragraphs.append(
                f"The game will be televised on {game['broadcast']}."
            )

        sections = [{
            "heading": "The matchup",
            "paragraphs": paragraphs,
        }]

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

def fetch_editorial_story(
    game: Dict[str, Any],
) -> Dict[str, Any]:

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
                formatted.get("source_name", "ESPN"),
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


def paragraphs_to_html(
    body: str,
    max_paras: int = 0,
) -> str:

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
