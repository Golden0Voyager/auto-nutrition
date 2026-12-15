# 🍎 Auto Nutrition MCP

<!-- mcp-name: io.github.Golden0Voyager/auto-nutrition -->

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![PyPI version](https://badge.fury.io/py/auto-nutrition-mcp.svg)](https://pypi.org/project/auto-nutrition-mcp/)
[![Glama score](https://glama.ai/mcp/servers/Golden0Voyager/auto-nutrition/badges/score.svg)](https://glama.ai/mcp/servers/Golden0Voyager/auto-nutrition)

*Read this in other languages: [English](README.md), [简体中文](README.zh-CN.md).*

An AI-powered nutrition and performance hub built on the **Model Context Protocol (MCP)**.
It turns "I had 200g of chicken breast and a banana" into structured MyFitnessPal entries,
and answers micronutrient questions against a local USDA FoodData Central database.

It is a recording assistant, not a replacement for your judgement: every number comes with
its source (local config → USDA → AI estimate → explicit zero warning), so you can see why
an entry is what it is.

## ✨ Why Auto Nutrition?

- **Natural-language recording.** One sentence becomes one or more MFP entries, with
  weights, macros and micronutrients parsed from the text.
- **Three-level resolution with a visible fallback chain.** Local config anchors →
  local USDA database → AI estimate → zero with a warning. Nothing is silently guessed.
- **Anchored supplements.** `supplements_config.yaml` pins your supplement and common-food
  values, so the model cannot hallucinate them.
- **A runner's toolkit.** Sodium/potassium balance, protein tracking, 30-day trends and a
  daily budget summary aimed at endurance athletes.
- **Self-healing sessions.** When the MFP session expires, the built-in cookie wizard gets
  you back online without editing code.
- **Local-first data.** Your journal, food cache and USDA database stay on your machine.

## 🔥 Feature Matrix

| Feature | Example | Value |
| :--- | :--- | :--- |
| **Food recognition** | "two steamed buns and a bowl of congee" | Converts regional foods and portions automatically |
| **Exercise logging** | "ran 10 km at 5:30 pace" | Derives cardio duration and calories |
| **Trend insight** | "analyze my last month of nutrition" | Pulls 7+ days of data, tracks sodium/protein deviation |
| **Meal planning** | "40g protein short, suggest a dinner" | Searches your frequent-food library for the best fit |
| **Self-healing** | "my login expired, reset it" | Built-in cookie import wizard, no code editing |

## 🧰 MCP Tools (23)

| Tool | Purpose |
| :--- | :--- |
| `record_nutrition` | Record foods/supplements to a date and meal (string or structured object). Returns per-item `results` with `usda_match` when USDA supplied the values. |
| `record_daily_supplements` | Write the whole day's supplement stacks per meal segment; skips duplicates already logged for the same meal; supports `skip` / `dry_run` / `segments`. |
| `record_meal` | Write a saved MyFitnessPal meal (My Meals) as one group; accepts `meal_id` or a fuzzy meal name. |
| `list_my_meals` | List saved MFP meals (`meal_id` / food count / total calories). |
| `get_daily_summary` | Daily budget summary: remaining calories/protein/carbs/fat plus sodium, sugar, water, exercise and steps. |
| `get_diary_entries` | Per-entry diary for a day (food + serving, calories, macros, entry IDs), grouped by meal with subtotals. |
| `get_goals` | Current nutrition goals (calories/protein/carbs/fat/sodium/sugar) and where they came from. |
| `health_check` | One-shot diagnostic: session, config, USDA database, goals, water endpoint. |
| `get_nutrition_trends` | Trends for the last N days (≤30), including high-fidelity local micronutrients. |
| `delete_entry` | Delete one entry by ID or exact food name; keeps the local journal in sync. |
| `delete_last_entry` | Undo the most recent N entries (`count`) or a whole meal (`all_in_meal`). |
| `record_exercise` | Log cardio/strength training by name or `exercise_id`; estimates calories from MET × weight when missing. |
| `search_exercise` | Search the MFP exercise library; returns name + `exercise_id` (distinguishes pace/equipment variants). |
| `delete_exercise` | Delete a logged exercise by `entry_id` or name. |
| `record_measurement` | Record weight (kg) or water (ml); same-day weight overwrites the old value. |
| `delete_measurement` | Delete a day's weight or clear a day's water (the symmetric counterpart). |
| `update_entry` | Replace an existing entry with a new food (delete + rewrite; meal type is kept). |
| `delete_meal_group` | Undo a group written by `record_meal`, by `group_id` or meal name. |
| `lookup_food_nutrition` | Query the local USDA database; returns `matched_query`, translation and per-result `state` (raw/cooked/processed/unknown). |
| `get_food_config` | Show supplement and common-food configuration. |
| `import_cookies` | Import browser-exported cookie JSON to restore the session immediately. |
| `get_cookie_guide` | Step-by-step guide for exporting cookies manually (works around CAPTCHA). |
| `get_current_time` | Current time + suggested meal type, computed server-side. |

## 🛠️ Quickstart

### 1. Install

Installing the command is the safer default: it starts instantly and GUI clients can find it.

```bash
uv tool install auto-nutrition-mcp
which auto-nutrition-mcp     # → ~/.local/bin/auto-nutrition-mcp
```

<details>
<summary>Alternative: run via <code>uvx</code> without installing</summary>

```bash
uvx --from auto-nutrition-mcp auto-nutrition-mcp
```

Fine for terminal clients. GUI clients usually need the absolute path instead, because
they do not inherit your shell `PATH`.
</details>

### 2. Configure credentials

The server authenticates with MyFitnessPal session cookies:

1. Export cookies from your logged-in browser, or call `get_cookie_guide` for a walkthrough.
2. Put the exported file at `cookies.json` in the working directory (or next to
   `mfp_adapter.py`), or call `import_cookies` with the JSON string.

> A `.env` file is also loaded at startup. `.env.example` lists `MFP_USERNAME`,
> `MFP_PASSWORD`, `MFP_COOKIES` and `USDA_API_KEY`, but the current code path authenticates
> from `cookies.json`; cookie import is the reliable option when Cloudflare blocks
> scripted login.

### 3. Customize your supplements

Edit `supplements_config.yaml` to describe your supplement packs, common foods, regional
foods, routines and meal combos. Values there are treated as user-calibrated and win over
USDA lookups. Always give each entry aliases for the names you actually say.

### 4. Configure your AI assistant

#### Claude Desktop

Add this to `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS) or
`%APPDATA%\Claude\claude_desktop_config.json` (Windows):

```json
{
  "mcpServers": {
    "auto-nutrition": {
      "command": "/Users/you/.local/bin/auto-nutrition-mcp",
      "args": []
    }
  }
}
```

Prefer `uvx`? Use `"command": "uvx"` with
`"args": ["--from", "auto-nutrition-mcp", "auto-nutrition-mcp"]`.

#### Cursor / Windsurf / Gemini CLI

Use the same `mcpServers` entry and the same `command` / `args` as above.

#### Chatbox / opencode / Other GUI Clients

GUI clients launched from Finder do not inherit your shell `PATH`; point them at the
absolute path from step 1.

**Chatbox** (Settings → MCP → Add custom):

```json
{
  "mcpServers": {
    "auto-nutrition": {
      "command": "/Users/you/.local/bin/auto-nutrition-mcp",
      "args": []
    }
  }
}
```

**opencode** (`opencode.json`) uses the `mcp` key, requires `type`, and takes `command` as
an array:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "auto-nutrition": {
      "type": "local",
      "command": ["/Users/you/.local/bin/auto-nutrition-mcp"],
      "enabled": true,
      "timeout": 30000
    }
  }
}
```

### 5. Restart your client

Fully quit and reopen the app (Command+Q on macOS). You should see the 23 tools, including
`record_nutrition`, `get_daily_summary` and `get_current_time`.

## ⚙️ Configuration

| File | Purpose |
| :--- | :--- |
| `cookies.json` | MyFitnessPal session cookies. Gitignored; never commit it. |
| `supplements_config.yaml` | Supplement/common-food anchors, routines and meal combos. |
| `usda_core.db` | Optional local USDA database. Gitignored; build it with the script below. |
| `nutrition_journal.json` | Local high-fidelity journal, written automatically. Gitignored. |
| `food_cache.json` | MFP custom-food cache, written automatically. Gitignored. |

### Build the local USDA database (optional)

```bash
uv run python scripts/usda_ingest.py
```

Downloads the USDA Foundation + SR Legacy CSVs and builds `usda_core.db`
(~54 MB, needs network, takes a few minutes). Without it the server still runs; USDA
lookups are simply skipped and values fall back to local config / AI estimates.

## 👨‍💻 Development & Testing

1. Install [uv](https://astral.sh/uv): `curl -LsSf https://astral.sh/uv/install.sh | sh`
2. Install dependencies: `uv sync --extra test`
3. Unit tests (679 cases, 98.55% coverage):

   ```bash
   uv run pytest --cov=mfp_adapter --cov-report=term-missing
   ```

4. Live connectivity test (needs valid cookies / account):

   ```bash
   uv run pytest tests/test_connection.py -s
   ```

5. Lint: `uv run ruff check mfp_adapter.py tests/`

## 🩺 Troubleshooting

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| `Session Expired` or 401/403 | MFP cookies expired | Call `get_cookie_guide`, then `import_cookies` with a fresh export. |
| Client cannot spawn the command | GUI app does not inherit shell `PATH` | Use the absolute path from `which auto-nutrition-mcp`. |
| Chinese food name returns nothing / 0 kcal | USDA FTS5 only indexes English | Query in English (`Chicken breast`), or add the food to `supplements_config.yaml`. |
| USDA lookup is always empty | `usda_core.db` missing | Run `uv run python scripts/usda_ingest.py`. |
| Supplement calories are wrong | No config anchor / missing alias | Add the item and its aliases to `supplements_config.yaml`; longest alias wins. |
| An entry was written at 0 kcal | Nothing matched | Check the warning in the reply, then re-record with an English name or a config anchor. |

## 📋 Changelog

Version history lives in GitHub Releases. Recent changes on `main`:

- `record_nutrition` returns per-item `results` with `usda_match` (entry name + raw/cooked
  state) and warns when a raw/cooked match may skew calories.
- `lookup_food_nutrition` returns `matched_query`, the Chinese→English translation and an
  OR-fallback marker, plus `fdc_id` / `state` / `state_terms` on every result.
- Daily supplement stacks merged into dinner; `workout_stack` and `include_workout`
  removed; fish oil raised to 3 caps/day (900 mg EPA+DHA).
- Added a euro bread portion anchor.

## 🔗 Glama Score & Online Testing

[![Golden0Voyager/auto-nutrition MCP server](https://glama.ai/mcp/servers/Golden0Voyager/auto-nutrition/badges/score.svg)](https://glama.ai/mcp/servers/Golden0Voyager/auto-nutrition)

On the Glama listing you can:

- browse the server's tools and quality score;
- test tool calls online with MCP Inspector (bring your own MyFitnessPal session and
  local configuration; this project ships no credentials).

## 📄 License

MIT. See [LICENSE](LICENSE).

---

*Disclaimer: this is a personal automation project, not affiliated with MyFitnessPal.
Use the API politely and avoid triggering rate limits or anti-bot protections.*
