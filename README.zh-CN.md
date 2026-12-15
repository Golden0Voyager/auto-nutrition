# 🍎 Auto Nutrition MCP

<!-- mcp-name: io.github.Golden0Voyager/auto-nutrition -->

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![PyPI version](https://badge.fury.io/py/auto-nutrition-mcp.svg)](https://pypi.org/project/auto-nutrition-mcp/)
[![Glama score](https://glama.ai/mcp/servers/Golden0Voyager/auto-nutrition/badges/score.svg)](https://glama.ai/mcp/servers/Golden0Voyager/auto-nutrition)

*其他语言版本：[English](README.md)、[简体中文](README.zh-CN.md)。*

一套基于 **Model Context Protocol (MCP)** 的智能营养分析与运动中枢。
它把「午饭吃了两百克鸡胸肉和一根香蕉」变成结构化的 MyFitnessPal 记录，
并用本地 USDA FoodData Central 数据库回答微量元素问题。

它是记录助手，不替代你的判断：每个数值都带来源
（本地配置 → USDA → AI 估算 → 明确的 0 kcal 告警），你能看出这条记录为什么是这个数。

## ✨ 为什么选择它？

- **自然语言录入。** 一句话变成一条或多条 MFP 记录，重量、宏量和微量元素都从文本里解析。
- **三级解析 + 可见的兜底链路。** 本地配置锚点 → 本地 USDA 数据库 → AI 估算 → 0 kcal 告警。
  绝不会静默瞎猜。
- **锚点校准补剂。** `supplements_config.yaml` 锁定补剂和常驻食物的数值，模型无法幻觉。
- **跑者的工具箱。** 钠钾平衡、蛋白质追踪、30 天趋势和每日预算总结，面向耐力运动员。
- **会话自愈。** MFP 会话过期时，内置 Cookie 向导让你不用改代码就能恢复。
- **本地优先。** 日志、食物缓存和 USDA 数据库都在你自己的机器上。

## 🔥 功能矩阵

| 功能 | 交互示例 | 价值 |
| :--- | :--- | :--- |
| **精准识食** | 「刚才吃了两个肉包子，一碗粥」 | 自动换算常见地域食物及分量 |
| **运动打卡** | 「跑了 10 公里，配速 5:30」 | 自动计算有氧时长与热量消耗 |
| **趋势洞察** | 「帮我分析下最近一月的营养趋势」 | 抓取 7 天以上数据，监控钠/蛋白偏离度 |
| **点餐补位** | 「蛋白还差 40g，推荐个补位晚餐」 | 检索本地高频食物库，给出最优配比建议 |
| **底层自愈** | 「登录过期了，重置一下」 | 内置 Cookie 导入向导，无需手写代码 |

## 🧰 MCP 工具清单 (23)

| 工具 | 用途 |
| :--- | :--- |
| `record_nutrition` | 录入食物/补剂到指定日期与餐次（支持字符串或结构化对象）。返回逐条 `results`，USDA 命中时带 `usda_match`。 |
| `record_daily_supplements` | 一键记完全天补剂：按餐次拆成早餐/晚餐/加餐写入，同餐同名自动跳过；支持 `skip` / `dry_run` / `segments`。 |
| `record_meal` | 把 MFP 自定义套餐（My Meals）整体写入某一餐；传 `meal_id` 或套餐名（支持模糊匹配）。 |
| `list_my_meals` | 列出 MFP 账号里的自定义套餐（`meal_id` / 食物数 / 总热量）。 |
| `get_daily_summary` | 当日预算总结：热量/蛋白/碳水/脂肪缺口 + 钠/糖/饮水/运动/步数。 |
| `get_diary_entries` | 当日逐条饮食明细（食物+份量、热量、宏量、条目 ID），按餐次分组并给小计。 |
| `get_goals` | 查询当日营养目标（热量/蛋白/碳水/脂肪/钠/糖）及数据来源。 |
| `health_check` | 一键体检：会话、配置、USDA、目标、饮水读取。 |
| `get_nutrition_trends` | 最近 N 天（≤30）趋势，含本地高保真微量元素。 |
| `delete_entry` | 按条目 ID 或食物名精确删除单条记录，并同步本地日志。 |
| `delete_last_entry` | 撤回最近 N 条（`count`）或整餐删除（`all_in_meal`）。 |
| `record_exercise` | 记录有氧/力量训练（按名称或 `exercise_id`），热量缺失时按 MET×体重 估算。 |
| `search_exercise` | 检索 MFP 运动库，返回动作名 + `exercise_id`（区分配速/器械）。 |
| `delete_exercise` | 按 `entry_id` 或名称删除已记录的运动。 |
| `record_measurement` | 记录体重 (kg) 或饮水 (ml)；同日体重自动覆盖旧值。 |
| `delete_measurement` | 删除某日体重，或清空某日饮水（`record_measurement` 的对称操作）。 |
| `update_entry` | 用新食物替换已有条目（删旧 + 重写，餐次默认沿用）。 |
| `delete_meal_group` | 整组撤销 `record_meal` 写入的套餐（按 `group_id` 或套餐名）。 |
| `lookup_food_nutrition` | 查询本地 USDA 库；返回 `matched_query`、中文改写结果，以及每条结果的 `state`（raw/cooked/processed/unknown）。 |
| `get_food_config` | 查看补剂与常驻食物配置。 |
| `import_cookies` | 导入浏览器导出的 Cookie JSON，即时恢复会话。 |
| `get_cookie_guide` | 手动导出 Cookie 的分步教程（绕过验证码）。 |
| `get_current_time` | 当前时间 + 建议餐次（服务端计算，消除推断延迟）。 |

## 🛠️ 快速起步

### 1. 安装

安装成命令是更稳妥的默认方式：启动快，GUI 客户端也能找到它。

```bash
uv tool install auto-nutrition-mcp
which auto-nutrition-mcp     # → ~/.local/bin/auto-nutrition-mcp
```

<details>
<summary>备选：不安装，直接用 <code>uvx</code> 运行</summary>

```bash
uvx --from auto-nutrition-mcp auto-nutrition-mcp
```

适合终端客户端。GUI 客户端通常需要绝对路径，因为它们不继承 shell 的 `PATH`。
</details>

### 2. 配置凭据

服务器使用 MyFitnessPal 会话 Cookie 认证：

1. 从已登录的浏览器导出 Cookie，或先调用 `get_cookie_guide` 查看教程。
2. 把导出的文件放到工作目录的 `cookies.json`（或与 `mfp_adapter.py` 放在一起），
   也可以调用 `import_cookies` 直接传 JSON 字符串。

> 启动时也会加载 `.env`。`.env.example` 里列了 `MFP_USERNAME`、`MFP_PASSWORD`、
> `MFP_COOKIES` 和 `USDA_API_KEY`，但当前代码路径是从 `cookies.json` 认证；
> Cloudflare 拦截脚本登录时，Cookie 导入是可靠方案。

### 3. 自定义补剂

编辑 `supplements_config.yaml`，描述你的补剂包、常驻食物、地域食物、routines 和套餐组合。
这里的数值视为用户已校准，优先于 USDA 查询。每条都务必带上你平时会说的别名。

### 4. 挂载到 AI 助手

#### Claude Desktop

把下面内容加到 `~/Library/Application Support/Claude/claude_desktop_config.json`（macOS）
或 `%APPDATA%\Claude\claude_desktop_config.json`（Windows）：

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

想用 `uvx`？把 `"command"` 换成 `"uvx"`，`"args"` 换成
`["--from", "auto-nutrition-mcp", "auto-nutrition-mcp"]`。

#### Cursor / Windsurf / Gemini CLI

使用相同的 `mcpServers` 结构和上面的 `command` / `args`。

#### Chatbox / opencode / 其他 GUI 客户端

从 Finder 启动的 GUI 客户端不继承 shell 的 `PATH`，请填第 1 步得到的绝对路径。

**Chatbox**（设置 → MCP → 添加自定义）：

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

**opencode**（`opencode.json`）用 `mcp` 键，必须写 `type`，`command` 是数组：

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

### 5. 重启客户端

完全退出并重开应用（macOS 用 Command+Q）。看到 `record_nutrition`、`get_daily_summary`、
`get_current_time` 等 23 个工具即连接成功。

## ⚙️ 配置

| 文件 | 用途 |
| :--- | :--- |
| `cookies.json` | MyFitnessPal 会话 Cookie。已 gitignore，绝不提交。 |
| `supplements_config.yaml` | 补剂/常驻食物锚点、routines 与套餐组合。 |
| `usda_core.db` | 可选的本地 USDA 数据库。已 gitignore，用下面脚本构建。 |
| `nutrition_journal.json` | 本地高保真日志，自动写入。已 gitignore。 |
| `food_cache.json` | MFP 自定义食物缓存，自动写入。已 gitignore。 |

### 构建本地 USDA 数据库（可选）

```bash
uv run python scripts/usda_ingest.py
```

下载 USDA Foundation + SR Legacy 的 CSV 并生成 `usda_core.db`
（约 54MB，需联网，几分钟）。没有它服务也能跑，只是跳过 USDA 查询，
回退到本地配置 / AI 估算。

## 👨‍💻 二次开发与测试

1. 安装 [uv](https://astral.sh/uv)：`curl -LsSf https://astral.sh/uv/install.sh | sh`
2. 安装依赖：`uv sync --extra test`
3. 单元测试（679 个用例，覆盖率 98.55%）：

   ```bash
   uv run pytest --cov=mfp_adapter --cov-report=term-missing
   ```

4. 真实联通性测试（需有效 Cookie / 账号）：

   ```bash
   uv run pytest tests/test_connection.py -s
   ```

5. 代码检查：`uv run ruff check mfp_adapter.py tests/`

## 🩺 常见问题

| 症状 | 原因 | 处理 |
| :--- | :--- | :--- |
| `Session Expired` 或 401/403 | MFP Cookie 过期 | 调 `get_cookie_guide`，再用 `import_cookies` 导入新导出。 |
| 客户端启动不了命令 | GUI 不继承 shell `PATH` | 用 `which auto-nutrition-mcp` 得到的绝对路径。 |
| 中文食物名查不到 / 0 kcal | USDA FTS5 只索引英文 | 改用英文名（`Chicken breast`），或把食物加进 `supplements_config.yaml`。 |
| USDA 查询总是为空 | 缺 `usda_core.db` | 运行 `uv run python scripts/usda_ingest.py`。 |
| 补剂热量不对 | 没有配置锚点 / 缺别名 | 把条目和别名加进 `supplements_config.yaml`；最长别名优先。 |
| 某条按 0 kcal 写入 | 所有来源都没匹配 | 看返回里的告警，再用英文名或配置锚点重录。 |

## 📋 Changelog

版本历史见 GitHub Releases。`main` 上的近期改动：

- `record_nutrition` 返回逐条 `results`，含 `usda_match`（条目名 + 生熟状态）；
  生熟口径可能造成误差时会给出告警。
- `lookup_food_nutrition` 返回 `matched_query`、中文→英文改写结果和 OR fallback 标记，
  每条结果附 `fdc_id` / `state` / `state_terms`。
- 每日补剂栈并入晚餐段；移除 `workout_stack` 与 `include_workout`；鱼油提高到每日 3 粒
  （900mg EPA+DHA）。
- 新增欧包份量锚点。

## 🔗 Glama 评分与在线测试

[![Golden0Voyager/auto-nutrition MCP server](https://glama.ai/mcp/servers/Golden0Voyager/auto-nutrition/badges/score.svg)](https://glama.ai/mcp/servers/Golden0Voyager/auto-nutrition)

在 Glama 列表页可以：

- 浏览本服务器提供的工具与质量评分；
- 通过 MCP Inspector 在线测试工具调用（需要你自己的 MyFitnessPal 会话与本地配置；
  本项目不内置任何凭据）。

## 📄 License

MIT，见 [LICENSE](LICENSE)。

---

*免责声明：本项目纯属个人自用折腾与自动化探索，与 MyFitnessPal 官方无任何关联。
请合理使用 API 频次，避免触发官方风控系统。*
