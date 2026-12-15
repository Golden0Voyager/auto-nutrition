# Changelog

Notable changes to this project. Versions follow Semantic Versioning; the
authoritative release history is also on GitHub Releases and PyPI.

## 1.3.1 - 2026-12-15

### Added

- `lookup_food_nutrition` now returns `matched_query`, the Chinese→English
  translation, an OR-fallback marker, and per-result `fdc_id`, `state`
  (raw/cooked/processed/unknown) and `state_terms`.
- `record_nutrition` returns per-item `results` and reports `usda_match`
  (USDA entry name + raw/cooked state), with a warning when raw and cooked
  weights may be mixed. No automatic conversion is applied.
- Euro bread portion anchor in `supplements_config.yaml`.
- English README plus a Simplified Chinese mirror (`README.zh-CN.md`).

### Changed

- Daily supplement stacks merged into dinner; `workout_stack` and
  `include_workout` removed.
- Fish oil raised to 3 caps/day (900 mg EPA+DHA).
- Release pipeline: tag-driven `release.yml` publishes PyPI first, then the
  MCP Registry, then a GitHub Release.

## 1.3.0 - 2026-12-13

- First version published to PyPI as `auto-nutrition-mcp`.
