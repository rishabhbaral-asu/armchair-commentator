#!/usr/bin/env python3
"""
Tempe Torch — automated wire desk.

Pulls whitelisted games from ESPN, fetches AP/ESPN wire recaps for finals,
writes AP-style previews for upcoming games, and renders an ESPN/BR-style
front page to index.html (plus machine-readable JSON to /data).
"""

import html as html_mod
import json
import logging
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

import pytz
import requests

# --- 1. CONFIGURATION & SETUP ---
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

MST = pytz.timezone("US/Arizona")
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
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
}

_weather_cache: Dict[str, str] = {}


def get_whitelist() -> List[str]:
    script_dir = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(script_dir, "whitelist.txt")
    if not os.path.exists(path):
        logging.critical(f"Whitelist not found at {path}")
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            return [line.strip().lower() for line in f if line.strip()]
    except IOError as e:
        logging.error(f"Failed to read whitelist: {e}")
        return []


def clean_text(raw: str) -> str:
    if not raw:
        return ""
    return re.sub(r"\s+", " ", raw).strip()


# --- 2. WIRE STORY ENGINE ---

def fetch_wire_article(eid: str, sport: str, league: str) -> Optional[Dict[str, str]]:
    """
    Fetch the AP/ESPN wire article (recap or preview) from the ESPN summary API.
    Returns {"headline", "body", "image", "caption"} or None.
    """
    url = f"https://site.web.api.espn.com/apis/site/v2/sports/{sport}/{league}/summary"
    try:
        res = requests.get(url, params={"event": eid}, headers=HEADERS, timeout=10)
        res.raise_for_status()
        article = res.json().get("article")
        if not article:
            return None

        headline = clean_text(article.get("headline") or "")
        # `story` is a chunked list of strings containing inline HTML.
        raw = "".join(article.get("story") or [])
        body = re.sub(r"<[^>]+>", " ", raw)
        body = html_mod.unescape(body)
        body = re.sub(r"\[|\]", "", body)
        # Drop the wire's own leading dateline; we style our own.
        body = re.sub(r"^[A-Z .'\-]{2,30}\s*(--|—)\s*—?\s*", "", body).strip()
        body = clean_text(body)
        if len(body) < 120:
            return None

        image, caption = "", ""
        images = article.get("images") or []
        if images:
            image = images[0].get("url", "")
            caption = clean_text(images[0].get("caption", ""))

        return {"headline": headline, "body": body, "image": image, "caption": caption}
    except (requests.exceptions.RequestException, ValueError, KeyError) as e:
        logging.debug(f"Wire article fetch failed for {eid}: {e}")
        return None


def _leader_phrases(leaders: List[Dict[str, Any]], max_n: int = 2) -> List[str]:
    """Turn a team's stat-leaders block into 'Player 22.6 PPG' strings."""
    out = []
    for stat in leaders or []:
        entries = stat.get("leaders") or []
        if not entries:
            continue
        player = entries[0].get("athlete", {}).get("displayName", "")
        value = entries[0].get("displayValue", "")
        abbr = _stat_abbr(stat.get("abbreviation", ""))
        if player and value:
            out.append(f"{player} ({value} {abbr})".strip())
        if len(out) >= max_n:
            break
    return out


_STAT_ABBR = {"PTS": "PPG", "REB": "RPG", "AST": "APG", "G": "goals", "A": "assists", "HR": "HR", "RBI": "RBI", "AVG": "AVG", "IP": "IP", "ERA": "ERA", "SV": "SV"}


def _team_by_abbr(game: Dict[str, Any], abbr: str):
    """Resolve an odds abbreviation like 'OKC' to the matching team dict."""
    if not abbr:
        return None
    target = abbr.rstrip(".").lower()
    for side in ("home", "away"):
        t = game[side]
        if t.get("abbr", "").lower() == target or target in t["name"].lower():
            return t
    return None


def _stat_abbr(abbr: str) -> str:
    return _STAT_ABBR.get(abbr, abbr)


def _odds_facts(game: Dict[str, Any]) -> Dict[str, Any]:
    """Parse scoreboard odds into which side is favored and by how much."""
    details = (game.get("odds_details") or "").strip()
    total = game.get("over_under")
    fav, spread = None, None
    if details:
        m = re.match(r"([A-Za-z\.']+)\s*([+-]\d+(?:\.\d+)?)", details)
        if m:
            fav_abbr, spread = m.group(1), abs(float(m.group(2)))
            fav = fav_abbr
    return {"details": details, "total": total, "favorite": fav, "spread": spread}


def _margin_verb(margin: int) -> str:
    """AP-flavored verbs keyed to how the game was won."""
    if margin <= 3:
        return "held off"
    if margin <= 8:
        return "edged"
    if margin <= 14:
        return "pulled away late to beat"
    if margin <= 24:
        return "pulled away for a comfortable win over"
    return "rolled past"


def build_preview_story(game: Dict[str, Any]) -> str:
    """AP-style game preview written from real data: records, market, stars."""
    city = game["city"].upper()
    home, away = game["home"]["name"], game["away"]["name"]
    h_rec, a_rec = game["home"]["record"], game["away"]["record"]

    tip = datetime.fromisoformat(game["iso_date"].replace("Z", "+00:00")).astimezone(MST)
    tip_str = tip.strftime("%A at %I:%M %p").replace(":00", "").replace(" 0", " ") + " MST"

    sentences = [
        f"{city} — The {home}"
        + (f" ({h_rec})" if h_rec else "")
        + f" host the {away}"
        + (f" ({a_rec})" if a_rec else "")
        + f" at {game['venue']}, with tip set for {tip_str}."
    ]

    odds = _odds_facts(game)
    if odds["details"]:
        fav_team = _team_by_abbr(game, odds["favorite"])
        fav_name = fav_team["short"] or fav_team["name"] if fav_team else odds["favorite"]
        total = f" and the total sits at {odds['total']}" if odds["total"] else ""
        sentences.append(
            f"The market has the {fav_name} laying {odds['spread']:g}{total}."
        )
    else:
        sentences.append("No line has been posted yet for this matchup.")

    h_leaders = _leader_phrases(game["home"]["leaders"], 1)
    a_leaders = _leader_phrases(game["away"]["leaders"], 1)
    h_short, a_short = game["home"]["short"] or home, game["away"]["short"] or away
    star_bits = []
    if h_leaders:
        star_bits.append(f"{h_leaders[0]} leads the {h_short}")
    if a_leaders:
        star_bits.append(f"{a_leaders[0]} paces the {a_short}")
    if star_bits:
        sentences.append("Watch: " + "; ".join(star_bits) + ".")

    extras = []
    if game["broadcast"]:
        extras.append(f"TV coverage on {game['broadcast']}")
    if game["weather"]:
        extras.append(f"forecast at the venue calls for {game['weather']}")
    if extras:
        joined = ". ".join(extras)
        sentences.append(joined[0].upper() + joined[1:] + ".")

    return " ".join(sentences)


def build_synthetic_recap(game: Dict[str, Any]) -> str:
    """Recap written from real facts when no wire article exists. Never filler."""
    city = game["city"].upper()
    home, away = game["home"]["name"], game["away"]["name"]
    h_score, a_score = int(game["home"]["score"]), int(game["away"]["score"])
    winner_side = "home" if h_score > a_score else "away"
    winner, loser = (home, away) if winner_side == "home" else (away, home)
    margin = abs(h_score - a_score)

    verb = _margin_verb(margin)
    game_day = datetime.fromisoformat(game["iso_date"].replace("Z", "+00:00")).astimezone(MST).strftime("%A")
    sentences = [
        f"{city} — The {winner} {verb} the {loser} {max(h_score, a_score)}-"
        f"{min(h_score, a_score)} on {game_day} night."
    ]

    odds = _odds_facts(game)
    fav_team = _team_by_abbr(game, odds["favorite"]) if odds["details"] else None
    if fav_team and odds["spread"]:
        fav_side = "home" if fav_team is game["home"] else "away"
        if fav_side == winner_side:
            if margin > odds["spread"]:
                sentences.append(
                    f"The {winner}, listed as {odds['spread']:g}-point favorites, "
                    "took care of the number."
                )
            else:
                sentences.append(
                    f"The {winner} never covered the {odds['spread']:g}, but did "
                    "enough to get out of the building with the win."
                )
        else:
            sentences.append(
                f"The {winner} entered as {odds['spread']:g}-point underdogs "
                "and left with the outright win."
            )

    winner_leaders = (
        game["home"]["leaders"] if winner == home else game["away"]["leaders"]
    )
    phrases = _leader_phrases(winner_leaders, 2)
    if phrases:
        sentences.append(f"Season leaders: {', '.join(phrases)}.")

    sentences.append(
        f"The {loser} will look to regroup before their next outing, while "
        f"the {winner} carry the momentum forward."
    )
    if game["weather"]:
        sentences.append(f"Conditions at tip: {game['weather']}.")

    return " ".join(sentences)


def fetch_full_narrative(game: Dict[str, Any]) -> Dict[str, str]:
    """
    Three-tier story desk:
      1. Real wire article from ESPN's API (AP-quality copy + photo).
      2. Handcrafted preview/recap built from live data.
      3. Graceful "developing" note only if we somehow have nothing.
    """
    article = fetch_wire_article(game["id"], game["sport_type"], game["league"])
    if article:
        return article

    if game["is_final"]:
        body = build_synthetic_recap(game)
        headline = (
            f"{game['away']['name']} {game['away']['score']}, "
            f"{game['home']['name']} {game['home']['score']} (Final)"
        )
        if int(game["away"]["score"]) == int(game["home"]["score"]):
            headline = f"{away} and {home} finish level"
        return {
            "headline": headline,
            "body": body,
            "image": game["home"]["logo"],
            "caption": "",
        }

    body = build_preview_story(game)
    return {
        "headline": f"Preview: {game['away']['name']} at {game['home']['name']}",
        "body": body,
        "image": game["home"]["logo"],
        "caption": "",
    }


def get_live_weather(city: str) -> str:
    if not city or city == "Unknown City":
        return ""
    if city in _weather_cache:
        return _weather_cache[city]
    if OPENWEATHER_API_KEY == "MISSING_KEY":
        return ""
    url = (
        f"http://api.openweathermap.org/data/2.5/weather?q={city}"
        f"&appid={OPENWEATHER_API_KEY}&units=imperial"
    )
    weather = ""
    try:
        res = requests.get(url, timeout=5)
        res.raise_for_status()
        data = res.json()
        weather = (
            f"{round(data['main']['temp'])}°F, "
            f"{data['weather'][0]['main'].lower()}"
        )
    except (requests.exceptions.RequestException, KeyError, ValueError):
        weather = ""
    _weather_cache[city] = weather
    return weather


# --- 3. DATA FETCHING ---

def _extract_team(team_obj: Dict[str, Any]) -> Dict[str, Any]:
    record = ""
    for r in team_obj.get("records") or []:
        if r.get("type") == "total":
            record = r.get("summary", "")
            break
    t = team_obj.get("team", {})
    return {
        "name": t.get("displayName", ""),
        "short": t.get("shortDisplayName", "") or t.get("abbreviation", ""),
        "abbr": t.get("abbreviation", ""),
        "logo": t.get("logo", ""),
        "color": t.get("color", "1a1a1a"),
        "alt_color": t.get("alternateColor", "333333"),
        "record": record,
        "score": team_obj.get("score", "0"),
        "leaders": team_obj.get("leaders") or [],
    }


def get_data(
    sport: str, league: str, league_label: str, whitelist: List[str], seen_ids: Set[str]
) -> List[Dict[str, Any]]:
    url = f"http://site.api.espn.com/apis/site/v2/sports/{sport}/{league}/scoreboard"
    results = []

    try:
        res = requests.get(url, params={"limit": "100"}, timeout=10)
        res.raise_for_status()
        data = res.json()
    except (requests.exceptions.RequestException, ValueError) as e:
        logging.error(f"Failed to fetch {league} scoreboard: {e}")
        return results

    for event in data.get("events", []):
        eid = event.get("id", "")
        if not event.get("competitions") or eid in seen_ids:
            continue

        try:
            game = _build_game(event, sport, league, league_label, whitelist)
        except Exception as e:  # noqa: BLE001 - one bad event must not kill the run
            logging.warning(f"Skipping malformed event {eid} ({league}): {e}")
            continue
        if game is None:
            continue

        game["weather"] = get_live_weather(game["city"])
        game["story"] = fetch_full_narrative(game)

        seen_ids.add(eid)
        results.append(game)
        has_wire = bool(game["story"].get("body"))
        logging.info(
            f"Processed: {game['away']['name']} @ {game['home']['name']} "
            f"[{game['state']}] - wire copy: {has_wire}"
        )

    return results


def _build_game(
    event: Dict[str, Any], sport: str, league: str, league_label: str, whitelist: List[str]
) -> Optional[Dict[str, Any]]:
    """Shape one scoreboard event into our game dict. None = not for us."""
    eid = event["id"]
    comp = event["competitions"][0]

    team_objs = comp.get("competitors") or []
    if len(team_objs) < 2:
        return None

    teams = [_extract_team(t) for t in team_objs]
    if not any(any(w in t["name"].lower() for w in whitelist) for t in teams):
        return None

    home, away = teams[0], teams[1]

    venue_info = comp.get("venue") or {}
    venue = venue_info.get("fullName") or venue_info.get("name") or ""
    city = (venue_info.get("address") or {}).get("city", "Unknown City")

    broadcast = ""
    for b in comp.get("broadcasts") or []:
        names = []
        for n in b.get("names") or []:
            if isinstance(n, dict):
                names.append(n.get("short", "") or n.get("name", ""))
            elif isinstance(n, str):
                names.append(n)
        if names:
            broadcast = names[0]
            break

    odds_list = comp.get("odds") or []
    odds_details, over_under = "", ""
    if odds_list and isinstance(odds_list[0], dict):
        odds_details = odds_list[0].get("details", "") or ""
        ou = odds_list[0].get("overUnder")
        over_under = str(ou) if ou else ""

    status_type = event["status"]["type"]

    return {
        "id": eid,
        "iso_date": event["date"],
        "league": league,
        "league_label": league_label,
        "sport_type": sport,
        "home": home,
        "away": away,
        "status_text": status_type.get("description", "") or status_type.get("detail", ""),
        "state": status_type.get("state", "pre"),
        "is_final": status_type.get("name") == "STATUS_FINAL",
        "venue": venue or "Venue TBD",
        "city": city,
        "broadcast": broadcast,
        "odds_details": odds_details,
        "over_under": over_under,
    }


# --- 4. RENDERER (ESPN / BR-style front page) ---

CSS = """
@import url('https://fonts.googleapis.com/css2?family=Oswald:wght@500;600;700&family=Inter:wght@400;500;600;700;800&display=swap');
* { box-sizing: border-box; }
html { scroll-behavior: smooth; }
body { background: var(--bg); color: var(--ink); font-family: 'Inter', sans-serif; margin: 0; }
:root {
  --bg: #0d1117; --surface: #151b23; --surface-2: #1c232c; --line: #2a323d;
  --ink: #e8eaed; --muted: #9aa4b2; --red: #e0162b; --red-dark: #b0121f;
  --chip: #232b35;
}

/* ---------- Masthead ---------- */
.masthead { position: sticky; top: 0; z-index: 1000; background: #000; border-bottom: 3px solid var(--red); }
.masthead-inner { max-width: 1200px; margin: auto; display: flex; align-items: stretch; height: 56px; }
.brand { background: var(--red); color: #fff; font-family: 'Oswald'; font-weight: 700; font-size: 1.35em; letter-spacing: 2px; display: flex; align-items: center; padding: 0 22px; text-transform: uppercase; }
.brand span { opacity: .85; font-size: .6em; letter-spacing: 3px; margin-left: 10px; font-weight: 500; }
.mast-clock { margin-left: auto; display: flex; align-items: center; gap: 18px; padding-right: 20px; font-family: 'Oswald'; font-size: .8em; letter-spacing: 2px; color: #ccc; text-transform: uppercase; }
.live-dot { width: 8px; height: 8px; border-radius: 50%; background: var(--red); display: inline-block; margin-right: 8px; animation: blink 1.4s infinite; }
@keyframes blink { 0%,100% { opacity: 1; } 50% { opacity: .25; } }

/* ---------- Score strip ---------- */
.score-strip { background: #10151b; border-bottom: 1px solid var(--line); overflow-x: auto; white-space: nowrap; }
.score-strip::-webkit-scrollbar { height: 0; }
.strip-inner { display: inline-flex; gap: 1px; padding: 10px 16px; }
.strip-game { display: inline-flex; align-items: center; gap: 8px; background: var(--surface); border: 1px solid var(--line); padding: 8px 14px; font-size: .8em; cursor: default; }
.strip-game:hover { border-color: var(--red); }
.strip-game img { height: 20px; width: 20px; object-fit: contain; }
.strip-score { font-family: 'Oswald'; font-weight: 600; font-size: 1.05em; min-width: 18px; text-align: center; }
.strip-score.win { color: #fff; } .strip-score.lose { color: #6b7482; }
.strip-status { color: var(--muted); font-size: .9em; margin-left: 6px; font-weight: 600; text-transform: uppercase; letter-spacing: .5px; }
.strip-status.live { color: var(--red); }

/* ---------- Layout ---------- */
.page { max-width: 1200px; margin: auto; padding: 28px 20px 60px; }

/* ---------- Hero ---------- */
.hero { border-radius: 10px; overflow: hidden; background: var(--surface); border: 1px solid var(--line); margin-bottom: 40px; }
.hero-banner { position: relative; min-height: 300px; display: flex; flex-direction: column; align-items: flex-start; justify-content: flex-end; background: linear-gradient(105deg, var(--hero-a) -20%, #10151b 55%), #10151b; padding: 34px 300px 0 34px; }
.hero-logos { position: absolute; right: 30px; top: 50%; transform: translateY(-58%); display: flex; align-items: center; gap: 18px; opacity: .9; }
.hero-logos img { height: 110px; width: 110px; object-fit: contain; filter: drop-shadow(0 8px 24px rgba(0,0,0,.55)); }
.hero-vs { font-family: 'Oswald'; font-size: 1.1em; color: #fff; opacity: .5; font-weight: 600; }
.hero-tag { position: absolute; top: 22px; left: 34px; background: var(--red); color: #fff; font-family: 'Oswald'; font-weight: 600; font-size: .75em; letter-spacing: 2.5px; padding: 6px 14px; text-transform: uppercase; }
.hero-headline { color: #fff; font-family: 'Oswald'; font-weight: 700; font-size: clamp(1.8em, 3.6vw, 2.9em); line-height: 1.15; max-width: 100%; margin: 0 0 14px; }
.hero-sub { color: #d7dbe0; font-size: 1em; max-width: 100%; margin: 0 0 18px; line-height: 1.5; }
.hero-meta { display: flex; flex-wrap: wrap; gap: 8px; padding-bottom: 26px; }
.hero-byline { border-top: 1px solid var(--line); background: #fff; color: #16181c; padding: 30px 34px 34px; }
.hero-dateline { font-family: 'Oswald'; font-weight: 600; font-size: .8em; letter-spacing: 2px; text-transform: uppercase; color: var(--red-dark); margin-bottom: 14px; }
.hero-body { columns: 1; font-size: 1.02em; line-height: 1.85; color: #2a2e33; max-width: 100%; }
.hero-body p { margin: 0 0 14px; }
.hero-photo { width: 100%; max-height: 380px; object-fit: cover; display: block; border-bottom: 1px solid var(--line); }
.hero-caption { font-size: .8em; color: var(--muted); padding: 10px 34px 0; background: #fff; }

/* ---------- Sections & cards ---------- */
.section-head { display: flex; align-items: center; gap: 14px; margin: 44px 0 18px; }
.section-title { font-family: 'Oswald'; font-weight: 700; font-size: 1.25em; letter-spacing: 2px; text-transform: uppercase; color: #fff; }
.section-rule { flex: 1; height: 3px; background: var(--red); border-radius: 2px; opacity: .85; }
.card-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(340px, 1fr)); gap: 18px; }
.card { background: var(--surface); border: 1px solid var(--line); border-radius: 10px; overflow: hidden; display: flex; flex-direction: column; transition: transform .15s ease, border-color .15s ease; }
.card:hover { transform: translateY(-3px); border-color: #3d4854; }
.card-top { height: 4px; }
.card-scoreboard { display: flex; align-items: stretch; border-bottom: 1px solid var(--line); }
.sb-team { flex: 1; display: flex; align-items: center; gap: 10px; padding: 12px 14px; font-weight: 700; font-size: .95em; }
.sb-team img { height: 30px; width: 30px; object-fit: contain; }
.sb-score { font-family: 'Oswald'; font-weight: 600; font-size: 1.25em; min-width: 34px; text-align: center; }
.sb-score.win { color: #fff; } .sb-score.lose { color: #6b7482; }
.sb-status { background: var(--surface-2); display: flex; align-items: center; padding: 0 12px; font-family: 'Oswald'; font-size: .72em; letter-spacing: 1.2px; text-transform: uppercase; color: var(--muted); text-align: center; }
.sb-status.live { color: var(--red); font-weight: 600; }
.card-body { padding: 16px 18px 14px; flex: 1; }
.card-sport { font-family: 'Oswald'; font-size: .7em; letter-spacing: 2px; color: var(--red); text-transform: uppercase; font-weight: 600; margin-bottom: 8px; }
.card-headline { font-weight: 800; font-size: 1.06em; line-height: 1.35; margin: 0 0 8px; color: #fff; }
.card-snippet { font-size: .88em; line-height: 1.6; color: var(--muted); display: -webkit-box; -webkit-line-clamp: 4; -webkit-box-orient: vertical; overflow: hidden; }
.card-meta { display: flex; flex-wrap: wrap; gap: 6px; padding: 0 18px 16px; }
.chip { background: var(--chip); border: 1px solid var(--line); color: #c8cdd4; font-size: .7em; font-weight: 600; padding: 4px 10px; border-radius: 99px; letter-spacing: .4px; }
.chip.odds { color: #ffd166; border-color: #3d3722; }
.chip.live { color: #ff5c6e; border-color: #4a2229; }

/* ---------- Footer ---------- */
.footer { border-top: 1px solid var(--line); margin-top: 30px; padding: 26px 20px 40px; text-align: center; color: var(--muted); font-size: .82em; line-height: 1.7; }
.footer strong { color: #c8cdd4; font-family: 'Oswald'; letter-spacing: 2px; text-transform: uppercase; }

@media (max-width: 980px) {
  .hero-banner { padding-right: 34px; }
  .hero-logos { display: none; }
}
@media (max-width: 720px) {
  .brand span { display: none; }
  .mast-clock { gap: 8px; font-size: .68em; }
}
@media (max-width: 480px) {
  .sb-status { display: none; }
  .strip-status { max-width: 90px; overflow: hidden; text-overflow: ellipsis; }
}
"""

JS = """
<script>
  function tickClock() {
    var el = document.getElementById('clock');
    if (!el) return;
    var now = new Date();
    var opts = { hour: 'numeric', minute: '2-digit', second: '2-digit',
                 hour12: true, timeZone: 'America/Phoenix' };
    el.textContent = now.toLocaleTimeString('en-US', opts) + ' MST';
  }
  tickClock(); setInterval(tickClock, 1000);
</script>
"""


def _esc(text: str) -> str:
    return html_mod.escape(str(text), quote=True)


def _chip(text: str, cls: str = "") -> str:
    return f'<span class="chip {cls}">{_esc(text)}</span>'


def _meta_chips(game: Dict[str, Any]) -> str:
    chips = []
    if game["odds_details"]:
        ou = f" O/U {game['over_under']}" if game["over_under"] else ""
        chips.append(_chip(f"{game['odds_details']}{ou}", "odds"))
    if game["broadcast"]:
        chips.append(_chip(f"TV: {game['broadcast']}"))
    if game["weather"]:
        chips.append(_chip(game["weather"]))
    return f'<div class="card-meta">{"".join(chips)}</div>'


def _score_class(my: str, other: str) -> str:
    try:
        return "win" if int(my) > int(other) else "lose"
    except (TypeError, ValueError):
        return ""


def _scoreboard_row(game: Dict[str, Any]) -> str:
    """Two-team mini scoreboard used inside cards."""
    h, a = game["home"], game["away"]
    status = _esc(game["status_text"])
    if game["state"] == "in":
        status_cls = "live"
        status = f"LIVE — {status}"
    elif game["state"] == "pre":
        dt = datetime.fromisoformat(game["iso_date"].replace("Z", "+00:00")).astimezone(MST)
        status = dt.strftime("%a %I:%M %p").replace(":00", "").replace(" 0", " ") + " MST"
        status_cls = ""
    else:
        status_cls = ""
    return f"""
        <div class="sb-team"><img src="{_esc(a['logo'])}" alt="">{_esc(a['short'])}<span class="sb-score {_score_class(a['score'], h['score'])}">{_esc(a['score'])}</span></div>
        <div class="sb-team"><img src="{_esc(h['logo'])}" alt="">{_esc(h['short'])}<span class="sb-score {_score_class(h['score'], a['score'])}">{_esc(h['score'])}</span></div>
        <div class="sb-status {status_cls}">{status}</div>"""


def _accent_style(game: Dict[str, Any]) -> str:
    """Top accent bar colored by the home team's brand color."""
    color = game["home"].get("color") or "e0162b"
    if not str(color).startswith("#"):
        color = "#" + str(color)
    return color


def _strip_chips(games: List[Dict[str, Any]]) -> str:
    parts = []
    for g in games:
        h, a = g["home"], g["away"]
        if g["state"] == "pre":
            dt = datetime.fromisoformat(g["iso_date"].replace("Z", "+00:00")).astimezone(MST)
            status = dt.strftime("%a %-I:%M") if hasattr(dt, "strftime") else ""
            status = dt.strftime("%a %I:%M").lstrip("0").replace(" 0", " ")
            status_cls = ""
        elif g["state"] == "in":
            status, status_cls = g["status_text"], "live"
        else:
            status, status_cls = "FINAL", ""
        parts.append(
            f'<div class="strip-game"><img src="{_esc(a["logo"])}" alt="">'
            f'<span class="strip-score {_score_class(a["score"], h["score"])}">{_esc(a["score"])}</span>'
            f'<span style="opacity:.5">@</span>'
            f'<span class="strip-score {_score_class(h["score"], a["score"])}">{_esc(h["score"])}</span>'
            f'<img src="{_esc(h["logo"])}" alt="">'
            f'<span class="strip-status {status_cls}">{_esc(status)}</span></div>'
        )
    return f'<div class="score-strip"><div class="strip-inner">{"".join(parts)}</div></div>'


def _story_paragraphs(body: str, max_paras: int = 0) -> str:
    paras = [p.strip() for p in re.split(r"\.\s+(?=[A-Z\"'])", body) if p.strip()]
    # Regroup into readable chunks of ~2 sentences.
    grouped, buf = [], []
    for p in paras:
        buf.append(p if p.endswith(".") else p + ".")
        if len(buf) >= 2:
            grouped.append(" ".join(buf))
            buf = []
    if buf:
        grouped.append(" ".join(buf))
    if max_paras:
        grouped = grouped[:max_paras]
    return "".join(f"<p>{_esc(p)}</p>" for p in grouped)


def _hero(games: List[Dict[str, Any]]) -> str:
    """Choose the most newsworthy game: live > latest final > next upcoming."""
    live = [g for g in games if g["state"] == "in"]
    finals = [g for g in games if g["state"] == "post"]
    upcoming = sorted(
        [g for g in games if g["state"] == "pre"],
        key=lambda g: g["iso_date"],
    )
    pool = live or finals or upcoming
    if not pool:
        return ""
    game = live[0] if live else (pool[-1] if finals else pool[0])

    h, a = game["home"], game["away"]
    story = game["story"]
    headline = story.get("headline") or f"{a['name']} at {h['name']}"
    body = story.get("body") or ""

    if game["state"] == "in":
        tag = f"LIVE — {game['league_label']}"
    elif game["state"] == "post":
        tag = f"FINAL — {game['league_label']}"
    else:
        tag = f"GAME DAY — {game['league_label']}"

    home_color = str(h.get("color") or "e0162b").lstrip("#")
    alt_color = str(a.get("color") or "1a1a1a").lstrip("#")

    image_html = ""
    if story.get("image") and story["image"].startswith("http") and "teamlogos" not in story["image"]:
        image_html = (
            f'<img class="hero-photo" src="{_esc(story["image"])}" alt="">'
            + (f'<div class="hero-caption">{_esc(story["caption"])}</div>' if story.get("caption") else "")
        )

    return f"""
    <section class="hero">
      <div class="hero-banner" style="--hero-a: #{home_color}; background: linear-gradient(105deg, #{home_color} -30%, #10151b 60%);">
        <div class="hero-tag">{_esc(tag)}</div>
        <div class="hero-logos"><img src="{_esc(a['logo'])}" alt=""><span class="hero-vs">VS</span><img src="{_esc(h['logo'])}" alt=""></div>
        <h1 class="hero-headline">{_esc(headline)}</h1>
        <p class="hero-sub">{_esc(f"{a['name']} ({a['record'] or '—'}) at {h['name']} ({h['record'] or '—'}) — {game['venue']}")}</p>
        <div class="hero-meta">{_meta_chips(game)}</div>
      </div>
      {image_html}
      <div class="hero-byline">
        <div class="hero-dateline">{_esc(game['city'].title())}, {_esc(datetime.fromisoformat(game['iso_date'].replace('Z','+00:00')).astimezone(MST).strftime('%B %-d'))} — {_esc('Tempe Torch Wire')}</div>
        <div class="hero-body">{_story_paragraphs(body)}</div>
      </div>
    </section>"""


def _card(game: Dict[str, Any]) -> str:
    h, a = game["home"], game["away"]
    story = game["story"]
    headline = story.get("headline") or f"{a['name']} at {h['name']}"
    snippet = story.get("body") or ""
    if len(snippet) > 320:
        snippet = snippet[: snippet.rfind(" ", 0, 320)] + " …"
    return f"""
      <article class="card">
        <div class="card-top" style="background: {_accent_style(game)};"></div>
        <div class="card-scoreboard">{_scoreboard_row(game)}</div>
        <div class="card-body">
          <div class="card-sport">{_esc(game['league_label'])}</div>
          <h3 class="card-headline">{_esc(headline)}</h3>
          <div class="card-snippet">{_esc(snippet)}</div>
        </div>
        {_meta_chips(game)}
      </article>"""


def generate_html(games: List[Dict[str, Any]]) -> None:
    now_mst = datetime.now(MST)

    sections: Dict[str, List[Dict[str, Any]]] = {}
    for g in games:
        sections.setdefault(g["league_label"], []).append(g)

    # Order sections: NBA, college, NHL, MLB…
    order = [label for _, _, label in LEAGUES]

    hero_html = _hero(games)
    strip_html = _strip_chips(games)
    empty_slate_title = "TODAY'S SLATE"
    empty_msg = "No whitelisted games on today's slate. Check back soon."

    cards_html = []
    for label in order:
        group = sections.get(label)
        if not group:
            continue
        cards = "\n".join(_card(g) for g in group)
        cards_html.append(
            f'<div class="section-head"><span class="section-title">{_esc(label)}</span>'
            f'<span class="section-rule"></span></div>'
            f'<div class="card-grid">{cards}</div>'
        )

    date_line = now_mst.strftime("%A, %B %d, %Y")
    updated = now_mst.strftime("%I:%M %p MST").lstrip("0")

    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Tempe Torch — Sports Wire</title>
<style>{CSS}</style>
</head>
<body>
  <header class="masthead">
    <div class="masthead-inner">
      <div class="brand">Tempe Torch<span>SPORTS WIRE</span></div>
      <div class="mast-clock">
        <span>{_esc(date_line)}</span>
        <span><span class="live-dot"></span><span id="clock">—</span></span>
      </div>
    </div>
  </header>
  {strip_html}
  <main class="page">
    {hero_html if hero_html else '<div class="section-head"><span class="section-title">' + empty_slate_title + '</span><span class="section-rule"></span></div>'}
    {''.join(cards_html) if cards_html else '<p style="color:#9aa4b2">' + empty_msg + '</p>'}
  </main>
  <footer class="footer">
    <strong>Tempe Torch Sports Wire</strong><br>
    Reporting compiled from the Associated Press and ESPN wire services &middot; Odds via DraftKings &middot; Weather via OpenWeather<br>
    Edition of {_esc(date_line)} &middot; Last updated {_esc(updated)}
  </footer>
  {JS}
</body>
</html>"""

    script_dir = os.path.dirname(os.path.abspath(__file__))
    root_path = os.path.join(script_dir, "..", "index.html")
    try:
        with open(root_path, "w", encoding="utf-8") as f:
            f.write(page)
        logging.info(f"Successfully generated HTML at {root_path}")
    except IOError as e:
        logging.error(f"Failed to write HTML file: {e}")


# --- 5. DATA EXPORTS ---

def _game_public_record(g: Dict[str, Any]) -> Dict[str, Any]:
    h, a = g["home"], g["away"]
    return {
        "game_id": g["id"],
        "sport": g["sport_type"].upper(),
        "league": g["league"],
        "date": g["iso_date"],
        "status": g["status_text"],
        "state": g["state"],
        "venue": g["venue"],
        "location": g["city"],
        "odds": g["odds_details"],
        "home": h["name"],
        "home_record": h["record"],
        "home_score": h["score"],
        "home_logo": h["logo"],
        "away": a["name"],
        "away_record": a["record"],
        "away_score": a["score"],
        "away_logo": a["logo"],
        "leaders": _leader_phrases(h["leaders"]) + _leader_phrases(a["leaders"]),
    }


def export_json(games: List[Dict[str, Any]]) -> None:
    now_mst = datetime.now(MST)
    script_dir = os.path.dirname(os.path.abspath(__file__))
    data_dir = os.path.join(script_dir, "..", "data")

    stories = []
    for g in games:
        h, a = g["home"], g["away"]
        stories.append({
            "id": f"game-{g['id']}",
            "type": "lead" if g["state"] == "in" else "grid",
            "sport": f"{g['sport_type'].upper()} • {g['league'].upper()}",
            "headline": g["story"].get("headline") or f"{a['name']} vs {h['name']}",
            "subhead": g["status_text"],
            "dateline": g["city"],
            "body": g["story"].get("body") or "",
            "image_url": g["story"].get("image") or "",
            "game_data": _game_public_record(g),
            "box_score": None,
        })

    try:
        with open(os.path.join(data_dir, "daily_stories.json"), "w", encoding="utf-8") as f:
            json.dump(
                {
                    "meta": {
                        "weather": {},
                        "quote": {},
                        "staff": ["Associated Press", "Tempe Torch Wire"],
                        "date": now_mst.strftime("%A, %B %d, %Y"),
                        "last_updated": now_mst.strftime("%I:%M %p").lstrip("0"),
                    },
                    "stories": stories,
                },
                f, indent=1, ensure_ascii=False,
            )
        with open(os.path.join(data_dir, "daily_scores.json"), "w", encoding="utf-8") as f:
            json.dump(
                {
                    "updated": now_mst.isoformat(),
                    "games": [_game_public_record(g) for g in games],
                },
                f, indent=1, ensure_ascii=False,
            )
        logging.info("Data exports written to /data")
    except IOError as e:
        logging.error(f"Failed to write data exports: {e}")


# --- 6. MAIN ---

def main() -> None:
    logging.info("Starting Tempe Torch wire desk run…")

    whitelist = get_whitelist()
    if not whitelist:
        logging.warning("Whitelist is empty. No games will be processed.")

    all_games: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for sport, league, label in LEAGUES:
        logging.info(f"Fetching {label}…")
        all_games.extend(get_data(sport, league, label, whitelist, seen))

    all_games.sort(key=lambda x: x["iso_date"])
    generate_html(all_games)
    export_json(all_games)
    logging.info(f"Run complete. {len(all_games)} games on the slate.")


if __name__ == "__main__":
    main()
