import sys
import unittest
from pathlib import Path


# Make scripts/editorial_engine.py importable when tests
# are run from the repository root.
SCRIPTS_DIR = Path(__file__).resolve().parents[1]

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


from editorial_engine import (
    _format_article,
    build_game_brief,
    build_reporting_packet,
    paragraphs_to_html,
)


class EditorialEngineTests(unittest.TestCase):

    def test_article_paragraphs_are_preserved(self):
        article = {
            "headline": "A test headline",
            "story": [
                (
                    "<p>First paragraph. It has two sentences "
                    "and enough text to pass the minimum length "
                    "requirement.</p>"
                    "<p>Second paragraph with "
                    "<a href='https://example.com'>a link</a> "
                    "and a little more context for the example "
                    "article.</p>"
                )
            ],
            "source": "Associated Press",
        }

        story = _format_article(article)

        self.assertIsNotNone(story)
        self.assertEqual(len(story["paragraphs"]), 2)
        self.assertEqual(
            story["source_name"],
            "Associated Press",
        )
        self.assertIn("\n\n", story["body"])

    def test_boxscore_player_and_team_stats_are_normalized(self):
        summary = {
            "boxscore": {
                "teams": [
                    {
                        "team": {
                            "displayName": "Michigan"
                        },
                        "statistics": [
                            {
                                "name": "rebounds",
                                "displayValue": "53",
                            },
                            {
                                "name": "turnovers",
                                "displayValue": "10",
                            },
                        ],
                    },
                    {
                        "team": {
                            "displayName": "Maryland"
                        },
                        "statistics": [
                            {
                                "name": "rebounds",
                                "displayValue": "30",
                            },
                            {
                                "name": "turnovers",
                                "displayValue": "18",
                            },
                        ],
                    },
                ],
                "players": [
                    {
                        "team": {
                            "displayName": "Michigan"
                        },
                        "statistics": [
                            {
                                "labels": ["MIN", "PTS", "REB"],
                                "athletes": [
                                    {
                                        "athlete": {
                                            "displayName": "Olivia Olson"
                                        },
                                        "stats": ["28", "19", "13"],
                                    }
                                ],
                            }
                        ],
                    },
                    {
                        "team": {
                            "displayName": "Maryland"
                        },
                        "statistics": [
                            {
                                "labels": ["MIN", "PTS", "REB"],
                                "athletes": [
                                    {
                                        "athlete": {
                                            "displayName": "Rainey Welson"
                                        },
                                        "stats": ["26", "10", "2"],
                                    }
                                ],
                            }
                        ],
                    },
                ],
            }
        }

        packet = build_reporting_packet(summary)

        self.assertEqual(len(packet["team_stats"]), 2)
        self.assertEqual(
            packet["players"][0]["stats"]["points"],
            "19",
        )

    def test_game_brief_mentions_only_available_game_facts(self):
        game = {
            "home": {
                "name": "Maryland",
                "score": "51",
                "record": "8-3",
            },
            "away": {
                "name": "Michigan",
                "score": "93",
                "record": "11-0",
            },
            "sport_type": "basketball",
            "iso_date": "2026-12-12T00:00:00Z",
        }

        packet = {
            "team_stats": [
                {
                    "team": "Michigan",
                    "stats": {
                        "rebounds": "53",
                        "turnovers": "10",
                    },
                },
                {
                    "team": "Maryland",
                    "stats": {
                        "rebounds": "30",
                        "turnovers": "18",
                    },
                },
            ],
            "players": [
                {
                    "name": "Olivia Olson",
                    "team": "Michigan",
                    "stats": {
                        "points": "19",
                        "rebounds": "13",
                    },
                },
                {
                    "name": "Rainey Welson",
                    "team": "Maryland",
                    "stats": {
                        "points": "10",
                    },
                },
            ],
        }

        story = build_game_brief(game, packet)

        self.assertIn(
            "Michigan defeated Maryland 93-51",
            story["body"],
        )
        self.assertIn(
            "Olivia Olson led Michigan with 19 points",
            story["body"],
        )
        self.assertIn(
            "outrebounded Maryland 53-30",
            story["body"],
        )
        self.assertNotIn(
            "carry the momentum",
            story["body"],
        )
        self.assertEqual(
            story["story_type"],
            "torch_recap",
        )

    def test_camel_case_team_stats_and_grouped_football_yards(self):
        summary = {
            "boxscore": {
                "teams": [
                    {
                        "team": {
                            "displayName": "Team A"
                        },
                        "statistics": [
                            {
                                "name": "totalYards",
                                "displayValue": "410",
                            }
                        ],
                    }
                ],
                "players": [
                    {
                        "team": {
                            "displayName": "Team A"
                        },
                        "statistics": [
                            {
                                "name": "Passing",
                                "labels": ["CMP", "YDS", "TD"],
                                "athletes": [
                                    {
                                        "athlete": {
                                            "displayName": "Quarterback A"
                                        },
                                        "stats": ["20", "275", "2"],
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        }

        packet = build_reporting_packet(summary)

        self.assertEqual(
            packet["team_stats"][0]["stats"]["total_yards"],
            "410",
        )
        self.assertEqual(
            packet["players"][0]["stats"]["passing_yards"],
            "275",
        )

    def test_paragraph_renderer_does_not_split_sentences(self):
        rendered = paragraphs_to_html(
            "Dr. Smith scored 20. He also had 8 rebounds.\n\n"
            "Team A won."
        )

        self.assertEqual(rendered.count("<p>"), 2)
        self.assertIn(
            "Dr. Smith scored 20. He also had 8 rebounds.",
            rendered,
        )

    def test_tied_top_scorers_are_both_reported(self):
        game = {
            "home": {
                "name": "Maryland",
                "score": "51",
                "record": "8-3",
            },
            "away": {
                "name": "Michigan",
                "score": "93",
                "record": "11-0",
            },
            "sport_type": "basketball",
            "iso_date": "2026-12-12T02:00:00Z",
            "city": "College Park",
            "region": "MD",
        }

        packet = {
            "team_stats": [],
            "players": [
                {
                    "name": "Olivia Olson",
                    "team": "Michigan",
                    "stats": {
                        "points": "19",
                        "rebounds": "13",
                    },
                },
                {
                    "name": "Te'Yala Delfosse",
                    "team": "Michigan",
                    "stats": {
                        "points": "19",
                        "rebounds": "10",
                    },
                },
                {
                    "name": "Rainey Welson",
                    "team": "Maryland",
                    "stats": {
                        "points": "10",
                    },
                },
            ],
        }

        story = build_game_brief(game, packet)

        self.assertIn(
            "Olivia Olson and Te'Yala Delfosse "
            "each scored 19 points",
            story["body"],
        )
        self.assertIn(
            "COLLEGE PARK, Md. —",
            story["body"],
        )
        self.assertIn(
            "Olivia Olson and Te'Yala Delfosse score 19 apiece",
            story["headline"],
        )

    def test_ranked_teams_appear_in_recap_lead(self):
        game = {
            "home": {
                "name": "Maryland Terrapins",
                "location": "Maryland",
                "short": "Terrapins",
                "rank": 16,
                "score": "51",
                "record": "8-3",
            },
            "away": {
                "name": "Michigan Wolverines",
                "location": "Michigan",
                "short": "Wolverines",
                "rank": 2,
                "score": "93",
                "record": "11-0",
            },
            "sport_type": "basketball",
            "iso_date": "2026-12-12T02:00:00Z",
            "city": "College Park",
            "region": "MD",
        }

        story = build_game_brief(
            game,
            {
                "team_stats": [],
                "players": [],
            },
        )

        self.assertIn(
            "No. 2 Michigan defeated No. 16 Maryland 93-51",
            story["body"],
        )

    def test_tied_game_has_no_winner_language(self):
        game = {
            "home": {
                "name": "Team Home",
                "score": "2",
                "record": "5-4",
            },
            "away": {
                "name": "Team Away",
                "score": "2",
                "record": "4-5",
            },
            "sport_type": "hockey",
            "iso_date": "2026-12-12T00:00:00Z",
        }

        story = build_game_brief(
            game,
            {
                "team_stats": [],
                "players": [],
            },
        )

        self.assertIn(
            "finished tied 2-2",
            story["body"],
        )
        self.assertEqual(
            story["story_type"],
            "torch_game_brief",
        )

    def test_no_boxscore_produces_brief_not_fabricated_recap(self):
        game = {
            "home": {
                "name": "Home",
                "score": "70",
                "record": "10-2",
            },
            "away": {
                "name": "Away",
                "score": "65",
                "record": "8-4",
            },
            "sport_type": "basketball",
            "iso_date": "2026-12-12T00:00:00Z",
        }

        story = build_game_brief(
            game,
            {
                "team_stats": [],
                "players": [],
            },
        )

        self.assertEqual(
            story["story_type"],
            "torch_game_brief",
        )
        self.assertEqual(
            len(story["paragraphs"]),
            2,
        )


if __name__ == "__main__":
    unittest.main()
