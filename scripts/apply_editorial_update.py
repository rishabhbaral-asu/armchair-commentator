#!/usr/bin/env python3
"""Apply the Tempe Torch editorial-engine integration.

Run from the repository root:
    python scripts/apply_editorial_update.py

A backup is created before newsroom.py is modified.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "scripts" / "newsroom.py"
BACKUP = TARGET.with_name(
    "newsroom.py.pre_editorial_backup"
)


def replace_once(
    text: str,
    pattern: str,
    replacement: str,
    description: str,
    flags: int = 0,
) -> str:

    updated, count = re.subn(
        pattern,
        replacement,
        text,
        count=1,
        flags=flags,
    )

    if count != 1:
        raise RuntimeError(
            f"Could not safely apply: {description} "
            f"(matches={count})"
        )

    print(f"Applied: {description}")
    return updated


def main() -> None:

    if not TARGET.exists():
        raise SystemExit(
            f"Expected file not found: {TARGET}"
        )

    source = TARGET.read_text(encoding="utf-8")
    updated = source

    # Import the new editorial engine.
    if "from editorial_engine import" not in updated:
        updated = replace_once(
            updated,
            r"(^import requests\s*$)",
            r"\1\n\nfrom editorial_engine import "
            r"fetch_editorial_story, paragraphs_to_html",
            "import the editorial engine",
            re.MULTILINE,
        )

    # Replace the old synthetic narrative selector.
    updated = replace_once(
        updated,
        (
            r"def fetch_full_narrative"
            r"\(game: Dict\[str, Any\]\) -> Dict\[str, str\]:"
            r".*?"
            r"(?=\ndef get_live_weather\()"
        ),
        (
            "def fetch_full_narrative("
            "game: Dict[str, Any]) -> Dict[str, Any]:\n"
            '    """Retrieve a source article or produce a fact-checked brief."""\n'
            "    return fetch_editorial_story(game)\n\n"
        ),
        "replace synthetic narrative selection",
        re.DOTALL,
    )

    # Preserve article paragraph boundaries.
    updated = replace_once(
        updated,
        (
            r"def _story_paragraphs"
            r"\(body: str, max_paras: int = 0\) -> str:"
            r".*?"
            r"(?=\ndef _hero\()"
        ),
        (
            "def _story_paragraphs("
            "body: str, max_paras: int = 0) -> str:\n"
            "    return paragraphs_to_html(body, max_paras)\n\n"
        ),
        "preserve source paragraph boundaries",
        re.DOTALL,
    )

    # ESPN provides homeAway metadata. Do not depend on list ordering.
    updated = replace_once(
        updated,
        r"^\s*home, away = teams\[0\], teams\[1\]\s*$",
        (
            '    home_obj = next(\n'
            '        (t for t in team_objs if t.get("homeAway") == "home"),\n'
            "        None,\n"
            "    )\n"
            '    away_obj = next(\n'
            '        (t for t in team_objs if t.get("homeAway") == "away"),\n'
            "        None,\n"
            "    )\n"
            "    if not home_obj or not away_obj:\n"
            "        return None\n"
            "    home, away = _extract_team(home_obj), _extract_team(away_obj)"
        ),
        "resolve home and away using ESPN metadata",
        re.MULTILINE,
    )

    # Retain the team's short location for natural article copy.
    if '"location": t.get("location", "")' not in updated:
        updated = replace_once(
            updated,
            (
                r'(?m)^([ \t]*)"name": '
                r't\.get\("displayName", ""\),[ \t]*$'
            ),
            (
                r'\1"name": t.get("displayName", ""),'
                r'\n\1"location": t.get("location", ""),'
            ),
            "retain ESPN team location",
        )

    # Retain team rankings when ESPN supplies them.
    if '"rank": team_obj.get("curatedRank"' not in updated:
        updated = replace_once(
            updated,
            r'(?m)^([ \t]*)"record": record,[ \t]*$',
            (
                r'\1"record": record,'
                r'\n\1"rank": (team_obj.get("curatedRank") or {}).get("current") '
                r'if isinstance(team_obj.get("curatedRank"), dict) '
                r'else (team_obj.get("curatedRank") or team_obj.get("rank")),'
            ),
            "retain team ranking",
        )

    # Use the actual article byline/source in the hero.
    updated = updated.replace(
        "_esc('Tempe Torch Wire')",
        (
            "_esc("
            "game['story'].get('byline') "
            "or game['story'].get('source_name') "
            "or 'Tempe Torch Sports Desk'"
            ")"
        ),
    )

    # Export source and editorial metadata.
    needle = (
        '            "image_url": '
        'g["story"].get("image") or "",\n'
    )

    if (
        needle in updated
        and '"story_type": g["story"].get("story_type")'
        not in updated
    ):
        updated = updated.replace(
            needle,
            needle
            + '            "story_type": g["story"].get("story_type", ""),\n'
            + '            "source_name": g["story"].get("source_name", ""),\n'
            + '            "source_url": g["story"].get("source_url", ""),\n'
            + '            "byline": g["story"].get("byline", ""),\n'
            + '            "published_at": g["story"].get("published_at", ""),\n'
            + '            "is_original": g["story"].get("is_original", False),\n'
        )

        print("Applied: export story provenance")

    elif (
        '"story_type": g["story"].get("story_type")'
        not in updated
    ):
        raise RuntimeError(
            "Could not safely add story provenance "
            "to daily_stories.json export"
        )

    # Export normalized reporting data for the article reader.
    updated = updated.replace(
        '"box_score": None,',
        '"box_score": g["story"].get("reporting_packet") or None,',
    )

    # Do not attribute all coverage to AP.
    updated = updated.replace(
        (
            "Reporting compiled from the Associated Press "
            "and ESPN wire services &middot; Odds via DraftKings "
            "&middot; Weather via OpenWeather"
        ),
        (
            "Scores and schedules via ESPN. Article sources "
            "and original Tempe Torch briefs are identified "
            "with each story."
        ),
    )

    # Use HTTPS for the OpenWeather request without changing its key.
    updated = updated.replace(
        'f"http://api.openweathermap.org/data/2.5/weather?q={city}"',
        'f"https://api.openweathermap.org/data/2.5/weather?q={city}"',
    )

    # Retain venue state for AP-style datelines.
    region_needle = '        "city": city,\n'

    if (
        region_needle in updated
        and '"region": (venue_info.get("address") or {}).get("state", "")'
        not in updated
    ):
        updated = updated.replace(
            region_needle,
            region_needle
            + '        "region": '
            '(venue_info.get("address") or {}).get("state", ""),\n',
        )

        print("Applied: retain venue state")

    if updated == source:
        print(
            "No changes were necessary; newsroom.py "
            "already appears updated."
        )
        return

    # Keep the original file before making changes.
    if not BACKUP.exists():
        shutil.copy2(TARGET, BACKUP)
        print(f"Backup created: {BACKUP}")

    TARGET.write_text(updated, encoding="utf-8")

    print(f"Updated: {TARGET}")
    print(
        "Next: run python -m py_compile "
        "scripts/newsroom.py scripts/editorial_engine.py"
    )


if __name__ == "__main__":
    main()
