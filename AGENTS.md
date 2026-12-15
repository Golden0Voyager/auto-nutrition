# AGENTS.md

## 发布（tag 驱动）

- 发版流程以 `/Users/hainingyu/Code/docs/infra/github-actions/release-pipeline-standard.md` 为准（2026-12-15 更新，含实战记录、恢复决策树、发布前后自检清单）。动手前先读它的 §7 和 §8。
- 正式入口是 `.github/workflows/release.yml`（`on: push: tags: ["v*"]`）：build → smoke → PyPI(OIDC, `environment: pypi`) → Registry → Release → verify。
- `publish-mcp.yml` 只保留 `workflow_dispatch` 作手动兜底；**不要**给它加 tag 触发，否则会和 `release.yml` 赛跑（Registry 可能跑在 PyPI 前面）。
- 打 tag 前确认四处版本一致：`pyproject.toml`、`server.json`（含 `packages[].version`）、`uv.lock` 的项目版本、`CHANGELOG.md`。
- `server.json` 的 `description` 上限 100 字符（Registry schema），并保持 `$schema` 校验通过。
- 打 tag 不可逆：PyPI 上传后只能 yank + 发补丁版本。

## 标识

- PyPI 发行名：`auto-nutrition-mcp`
- MCP Registry 名：`io.github.Golden0Voyager/auto-nutrition`
- 仓库名：`auto-nutrition`
