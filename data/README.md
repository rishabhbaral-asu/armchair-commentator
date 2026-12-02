# Data exports

Written by `scripts/newsroom.py` on every run (local or GitHub Actions):

- `daily_stories.json` — story feed: lead + grid stories with wire copy,
  headline, dateline, image, and full `game_data` per game.
- `daily_scores.json` — flat scoreboard of all whitelisted games for the day.

Schema notes:
- `meta.staff` lists wire sources ("Associated Press", "Tempe Torch Wire").
- `game_data.state` is one of `pre`, `in`, `post`.
- `leaders` are season stat leaders as `Player (value STAT)` strings.
