# USDA Match Metadata Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `lookup_food_nutrition` 返回实际检索词与每条 USDA 结果的生熟状态；`record_nutrition` 在 USDA 命中时报告条目名与生熟口径，避免生熟混算。

**Architecture:** 在 `USDALocalResolver` 内抽出带元数据的检索实现：`search_with_meta()` 返回 `{query, translated_query, matched_query, fallback, results}`，`search()` 保持原签名只返回 `results`。每条结果内嵌 `fdc_id`、`state`、`state_terms`。录入链路只在 Level 2 命中且数值未被合理性闸门推翻时记录 `usda_match`，并汇总一行提示；不做任何自动换算。

**Tech Stack:** Python 3.12、SQLite FTS5、pytest、ruff。

**Spec:** `/Users/hainingyu/Code/auto_nutrition/docs/superpowers/specs/2026-12-14-usda-match-metadata-design.md`

## Global Constraints

- Python 包管理与运行只用 `uv`；禁止 `pip`。
- 新代码与公共接口必须有 Type Hints。
- 一文件一 commit，中英双语提交信息（英文块在前，中文在后）。
- 不得读取或改动 `.env`、`cookies.json`、`secrets.json` 等凭据文件。
- 主 checkout 的 `supplements_config.yaml` 有未提交的本地改动，本任务不得触碰。
- 代码改动在 `.worktrees/` 下的隔离 worktree 中进行（该目录已被 `.gitignore` 忽略）。
- 覆盖率门槛：`pyproject.toml` 的 `[tool.coverage.report] fail_under = 85`。

## Review Focus

- USDA 结果缺少 `state` 键（旧 mock、旧缓存、外部调用方）：录入路径必须按 `unknown` 处理，不能 `KeyError`，也不能凭空告警。
- USDA 数值被合理性闸门（Level 2.5）推翻并改用 AI 估算：不得再报告 `usda_match`，也不得出现生熟提示。
- 描述同时含多个状态词（如 `frozen, cooked`）：状态优先级必须判为 `cooked`，但 `state_terms` 保留全部命中词。
- AND 查询零命中走 OR fallback：`matched_query` 必须是真正生效的 OR 表达式，且 `fallback == "OR"`。
- 中文查询未收录进词表：应返回空结果信封（`matched_query` 为 `None`），不能拿汉字残片去检索。
- Legacy 扁平 schema：同样要带 `fdc_id` 与 `state`。

---

### Task 0: 创建隔离 worktree

**Files:** 无（只创建开发环境）

- [ ] **Step 1: 创建 worktree**

Run:

```bash
cd /Users/hainingyu/Code/auto_nutrition
git pull --ff-only origin main
git worktree add .worktrees/feat-usda-match-metadata -b feat/usda-match-metadata main
```

若 `git pull` 因本地未提交改动失败，停止并询问用户，不要 stash 或丢弃改动。

- [ ] **Step 2: 切到 worktree 并确认基线**

Run:

```bash
cd /Users/hainingyu/Code/auto_nutrition/.worktrees/feat-usda-match-metadata
uv run pytest -q
```

Expected: 现有测试全部通过。之后所有任务都在该目录执行。

---

### Task 1: 生熟状态解析纯函数

**Files:**
- Modify: `mfp_adapter.py`（在 `_translate_food_query` 之后、`class USDALocalResolver` 之前插入）
- Test: `tests/test_usda_resolver.py`

**Interfaces:**
- Produces: `_parse_food_state(description: str) -> tuple[str, list[str]]`，返回 `(state, terms)`，`state ∈ {"raw", "cooked", "processed", "unknown"}`，`terms` 为描述中命中的词（按出现顺序）。

- [ ] **Step 1: 写失败测试**

在 `tests/test_usda_resolver.py` 顶部导入里加入 `_parse_food_state`：

```python
from mfp_adapter import CN_EN_FOOD_LEXICON, USDALocalResolver, _parse_food_state, _translate_food_query
```

在文件末尾新增：

```python
class TestParseFoodState:
    @pytest.mark.parametrize(
        ("description", "expected_state", "expected_terms"),
        [
            ("Chicken, broilers or fryers, breast, meat only, cooked, roasted", "cooked", ["cooked", "roasted"]),
            ("Apple, raw, with skin", "raw", ["raw"]),
            ("Egg, whole, raw, fresh", "raw", ["raw", "fresh"]),
            ("Chicken, breast, frozen, cooked", "cooked", ["frozen", "cooked"]),
            ("Spinach, canned", "processed", ["canned"]),
            ("Oil, olive, salad or cooking", "unknown", []),
            ("Strawberries, raw", "raw", ["raw"]),
        ],
    )
    def test_state_and_terms(self, description, expected_state, expected_terms):
        state, terms = _parse_food_state(description)
        assert state == expected_state
        assert terms == expected_terms
```

- [ ] **Step 2: 运行测试确认失败**

Run: `uv run pytest tests/test_usda_resolver.py::TestParseFoodState -v`
Expected: FAIL，`ImportError: cannot import name '_parse_food_state'`。

- [ ] **Step 3: 实现 `_parse_food_state`**

在 `mfp_adapter.py` 的 `_translate_food_query` 之后加入：

```python
# USDA 描述里的生熟/加工状态词。独立词匹配，避免 "raw" 命中 "strawberries"。
_STATE_TERMS: dict[str, tuple[str, ...]] = {
    "cooked": (
        "cooked", "roasted", "boiled", "steamed", "grilled", "broiled", "baked",
        "fried", "braised", "stewed", "simmered", "sauteed", "sautéed",
    ),
    "raw": ("raw", "uncooked", "fresh"),
    "processed": (
        "canned", "frozen", "dried", "dehydrated", "powder", "flour",
        "pasteurized", "smoked", "cured", "pickled",
    ),
}


def _parse_food_state(description: str) -> tuple[str, list[str]]:
    """从 USDA 食物描述中解析生熟状态。

    返回 ``(state, terms)``：state 为 raw/cooked/processed/unknown；
    terms 为描述里实际命中的词（按出现顺序），用于向用户展示判定依据。
    优先级 cooked > raw > processed，避免 ``frozen, cooked`` 被判成 processed。
    """
    desc_lower = description.lower()
    matches: list[tuple[int, str, str]] = []
    for state, terms in _STATE_TERMS.items():
        for term in terms:
            m = re.search(rf"(?<![a-z]){re.escape(term)}(?![a-z])", desc_lower)
            if m:
                matches.append((m.start(), state, term))
    matches.sort()
    hit_terms = [term for _, _, term in matches]
    hit_states = {state for _, state, _ in matches}
    for state in ("cooked", "raw", "processed"):
        if state in hit_states:
            return state, hit_terms
    return "unknown", hit_terms
```

- [ ] **Step 4: 运行测试确认通过**

Run: `uv run pytest tests/test_usda_resolver.py::TestParseFoodState -v`
Expected: PASS（7 个参数化用例）。

- [ ] **Step 5: 提交（一文件一 commit，先实现后测试，保证每个 commit 可运行）**

```bash
git add mfp_adapter.py
git commit -m "feat(usda): add food-state parser for USDA descriptions

新增 _parse_food_state：从 USDA 描述解析生熟/加工状态与命中词。"
git add tests/test_usda_resolver.py
git commit -m "test(usda): cover food-state parsing

补充 _parse_food_state 的参数化测试。"
```

---

### Task 2: Resolver 元数据与结果字段

**Files:**
- Modify: `mfp_adapter.py`（`USDALocalResolver.search` 约 190-271 行、`_search_normalized` 约 319-388 行、`_search_legacy` 约 390-426 行）
- Test: `tests/test_usda_resolver.py`

**Interfaces:**
- Consumes: `_parse_food_state(description) -> tuple[str, list[str]]`（Task 1）。
- Produces:
  - `USDALocalResolver.search_with_meta(query: str, page_size: int = 3) -> dict[str, Any]`，键为 `query: str`、`translated_query: str | None`、`matched_query: str | None`、`fallback: str | None`（`"OR"` 或 `None`）、`results: list[dict[str, Any]]`。
  - `search()` 签名与返回类型不变，仅委托 `search_with_meta()["results"]`。
  - 每条结果新增键：`fdc_id: int`、`state: str`、`state_terms: list[str]`。

- [ ] **Step 1: 写失败测试**

在 `tests/test_usda_resolver.py` 新增：

```python
class TestSearchMeta:
    def test_english_query_meta(self, resolver):
        meta = resolver.search_with_meta("Chicken breast", page_size=3)
        assert meta["query"] == "Chicken breast"
        assert meta["translated_query"] is None
        assert meta["matched_query"] == "(chicken OR chickens) AND (breast OR breasts)"
        assert meta["fallback"] is None
        assert meta["results"]

    def test_chinese_query_translation_meta(self, resolver):
        meta = resolver.search_with_meta("鸡胸肉", page_size=3)
        assert meta["translated_query"] == "Chicken breast"
        assert meta["matched_query"] == "(chicken OR chickens) AND (breast OR breasts)"
        assert any("Chicken" in r["name"] for r in meta["results"])

    def test_or_fallback_recorded(self, resolver):
        meta = resolver.search_with_meta("Apple zzz", page_size=3)
        assert meta["fallback"] == "OR"
        assert " OR " in meta["matched_query"]
        assert meta["results"]

    def test_unknown_chinese_returns_empty_meta(self, resolver):
        meta = resolver.search_with_meta("不存在的中文食物", page_size=3)
        assert meta["translated_query"] is None
        assert meta["matched_query"] is None
        assert meta["results"] == []

    def test_results_carry_state_and_fdc_id(self, resolver):
        results = resolver.search("Apple", page_size=1)
        assert results[0]["fdc_id"] == 1001
        assert results[0]["state"] == "raw"
        assert results[0]["state_terms"] == ["raw"]

    def test_legacy_schema_results_carry_state(self, legacy_resolver):
        results = legacy_resolver.search("Apple", page_size=1)
        assert results[0]["fdc_id"] == 2001
        assert results[0]["state"] == "raw"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `uv run pytest tests/test_usda_resolver.py::TestSearchMeta -v`
Expected: FAIL，`AttributeError: 'USDALocalResolver' object has no attribute 'search_with_meta'`。

- [ ] **Step 3: 重构 `search` 并实现 `search_with_meta`**

把现有 `search()` 的方法体整体改造成 `search_with_meta()`，再把 `search()` 变成一行委托。关键改动点：

```python
def search(self, query: str, page_size: int = 3) -> list[dict[str, Any]]:
    """Full-text search with complete nutrient profiles.

    Returns per-100g data. The caller should multiply by serving_ratio.
    IMPORTANT: query MUST be in English for FTS5 to work. Chinese names are
    rewritten through ``CN_EN_FOOD_LEXICON`` before searching.
    """
    return self.search_with_meta(query, page_size)["results"]

def search_with_meta(self, query: str, page_size: int = 3) -> dict[str, Any]:
    """Full-text search plus the query metadata actually used.

    返回 ``{"query", "translated_query", "matched_query", "fallback", "results"}``：
    - translated_query: 中文词表改写结果，未改写为 None
    - matched_query: 实际送进 FTS5 的表达式
    - fallback: AND 零命中后改用 OR 时为 "OR"
    """
    meta: dict[str, Any] = {
        "query": query,
        "translated_query": None,
        "matched_query": None,
        "fallback": None,
        "results": [],
    }
    # ……原 search() 方法体……
```

方法体中的赋值规则：

- 语言守卫命中时：`meta["translated_query"] = translated.strip()`，然后继续用 `translated` 作为 query。
- 构建出 `processed_query` 后：`meta["matched_query"] = processed_query`。
- 检索结果：`meta["results"] = results`。
- OR fallback 生效时：`meta["matched_query"] = or_query`、`meta["fallback"] = "OR"`、`meta["results"] = results`。
- 所有提前返回改为 `return meta`（DB 不存在、无英文关键词、语言守卫未命中）；打开连接后的提前返回先 `conn.close()` 再 `return meta`。
- 正常结束：`conn.close()` 后 `return meta`。

- [ ] **Step 4: 给结果补 `fdc_id` / `state` / `state_terms`**

`_search_normalized` 中（`fdc_id` 已在循环内）：

```python
state, state_terms = _parse_food_state(food["description"])
results.append({
    "fdc_id": fdc_id,
    "name": food["description"],
    "state": state,
    "state_terms": state_terms,
    "calories_per_100g": calories,
    "macros_per_100g": macros,
})
```

`_search_legacy` 中：

```python
state, state_terms = _parse_food_state(row["description"])
results.append({
    "fdc_id": row["fdc_id"],
    "name": row["description"],
    "state": state,
    "state_terms": state_terms,
    "calories_per_100g": row["energy"],
    "macros_per_100g": {
        "protein": row["protein"],
        "carbs": row["carbs"],
        "fat": row["fat"],
        "sodium": row["sodium"],
        "potassium": row["potassium"],
        "fiber": row["fiber"],
        "sugar": row["sugar"],
    },
})
```

- [ ] **Step 5: 运行 resolver 全部测试**

Run: `uv run pytest tests/test_usda_resolver.py -v`
Expected: PASS（含原有 `TestSearch` 与新增 `TestSearchMeta`）。

- [ ] **Step 6: 提交**

```bash
git add mfp_adapter.py
git commit -m "feat(usda): expose matched query and food state metadata

新增 search_with_meta，返回实际检索词、翻译结果与 fallback；
每条结果内嵌 fdc_id、state、state_terms，search 保持向后兼容。"
git add tests/test_usda_resolver.py
git commit -m "test(usda): cover search metadata and state fields

覆盖英文/中文查询、OR fallback、未收录中文与 legacy schema。"
```

---

### Task 3: `lookup_food_nutrition` 输出信封

**Files:**
- Modify: `mfp_adapter.py`（`lookup_food_nutrition` 约 4002-4059 行）
- Test: `tests/test_mcp_tools.py`（`TestLookupFoodNutrition`）

**Interfaces:**
- Consumes: `USDALocalResolver.search_with_meta()`（Task 2）。
- Produces: `lookup_food_nutrition(query: str) -> str`，成功时为 `USDA 查询结果 (每 100g): ` + `json.dumps(meta, indent=2, ensure_ascii=False)`；无结果与异常分支的文案保持不变。

- [ ] **Step 1: 改写失败测试**

把 `tests/test_mcp_tools.py` 的 `TestLookupFoodNutrition` 三个用例改为 mock `search_with_meta`，并新增断言：

```python
class TestLookupFoodNutrition:
    def test_success(self, mock_get_adapter):
        mock_get_adapter.usda.search_with_meta.return_value = {
            "query": "Apple",
            "translated_query": None,
            "matched_query": "(apple OR apples)",
            "fallback": None,
            "results": [{
                "fdc_id": 1001,
                "name": "Apple, raw",
                "state": "raw",
                "state_terms": ["raw"],
                "calories_per_100g": 52,
                "macros_per_100g": {"protein": 0.3},
            }],
        }

        with patch("mfp_adapter.get_adapter", return_value=mock_get_adapter):
            from mfp_adapter import lookup_food_nutrition
            result = lookup_food_nutrition("Apple")
            assert "USDA 查询结果" in result
            assert "matched_query" in result
            assert '"state": "raw"' in result

    def test_no_results(self, mock_get_adapter):
        mock_get_adapter.usda.search_with_meta.return_value = {
            "query": "xyznonexistent",
            "translated_query": None,
            "matched_query": None,
            "fallback": None,
            "results": [],
        }

        with patch("mfp_adapter.get_adapter", return_value=mock_get_adapter):
            from mfp_adapter import lookup_food_nutrition
            result = lookup_food_nutrition("xyznonexistent")
            assert "未找到" in result

    def test_exception(self, mock_get_adapter):
        mock_get_adapter.usda.search_with_meta.side_effect = Exception("db error")

        with patch("mfp_adapter.get_adapter", return_value=mock_get_adapter):
            from mfp_adapter import lookup_food_nutrition
            result = lookup_food_nutrition("Apple")
            assert "查询失败" in result
```

- [ ] **Step 2: 运行测试确认失败**

Run: `uv run pytest tests/test_mcp_tools.py::TestLookupFoodNutrition -v`
Expected: FAIL（`test_success` 因输出里没有 `matched_query` 失败）。

- [ ] **Step 3: 修改工具实现**

```python
try:
    mfp = get_adapter()
    meta = mfp.usda.search_with_meta(query, page_size=3)
    if not meta["results"]:
        return f"未找到 '{query}' 的 USDA 数据。请尝试更通用的英文名称。"
    return f"USDA 查询结果 (每 100g): {json.dumps(meta, indent=2, ensure_ascii=False)}"
except Exception as exc:
    return f"USDA 查询失败: {exc}"
```

并在 docstring 的 Unit Normalization 段前后补一句：返回值包含 `matched_query`（实际 FTS 检索词）与每条结果的 `state`（raw/cooked/processed/unknown）。

- [ ] **Step 4: 运行测试确认通过**

Run: `uv run pytest tests/test_mcp_tools.py::TestLookupFoodNutrition -v`
Expected: PASS（3 个用例）。

- [ ] **Step 5: 提交**

```bash
git add mfp_adapter.py
git commit -m "feat(lookup): return matched query and state in USDA results

lookup_food_nutrition 改用 search_with_meta，输出检索词与生熟状态。"
git add tests/test_mcp_tools.py
git commit -m "test(lookup): cover USDA metadata envelope

更新 lookup 工具测试并断言 matched_query 与 state。"
```

---

### Task 4: `record_nutrition` 报告 USDA 命中口径

**Files:**
- Modify: `mfp_adapter.py`（`record_nutrition`：累加器约 1368-1381 行、Level 2 约 1436-1444 行、Level 2.5 回退分支约 1458-1465 行、`results.append` 约 1537-1545 行、warnings 约 1552-1587 行）
- Test: `tests/test_adapter_nutrition.py`

**Interfaces:**
- Consumes: `USDALocalResolver.search()` 结果中的 `state`（Task 2）；缺失时按 `unknown` 处理。
- Produces: `record_nutrition()` 返回的 `results[i]` 在 USDA 命中且未被推翻时含 `usda_match: {"name": str, "state": str}`；raw/cooked 命中额外产生一条含「生熟」的 warning。

- [ ] **Step 1: 写失败测试**

在 `tests/test_adapter_nutrition.py` 新增：

```python
class TestUSDAStateReporting:
    def test_usda_match_reported_with_state_hint(self, adapter):
        mock_create_food(adapter)
        mock_post_diary(adapter)
        adapter.usda.search.return_value = [{
            "name": "Chicken, breast, meat only, cooked, roasted",
            "state": "cooked",
            "state_terms": ["cooked", "roasted"],
            "calories_per_100g": 165.0,
            "macros_per_100g": {"protein": 31.0, "fat": 3.6},
        }]

        result = adapter.record_nutrition("2026-01-01", "lunch", [{"name": "鸡胸肉"}])

        assert result["results"][0]["usda_match"] == {
            "name": "Chicken, breast, meat only, cooked, roasted",
            "state": "cooked",
        }
        assert any("生熟" in w for w in result.get("warnings", []))

    def test_missing_state_is_unknown_and_silent(self, adapter):
        mock_create_food(adapter)
        mock_post_diary(adapter)
        adapter.usda.search.return_value = [{
            "name": "Apple",
            "calories_per_100g": 52.0,
            "macros_per_100g": {"protein": 0.3},
        }]

        result = adapter.record_nutrition("2026-01-01", "snack", [{"name": "Custom Unique Food XYZ"}])

        assert result["results"][0]["usda_match"]["state"] == "unknown"
        assert not any("生熟" in w for w in result.get("warnings", []))

    def test_rejected_usda_match_is_not_reported(self, adapter):
        mock_create_food(adapter)
        mock_post_diary(adapter)
        adapter.usda.search.return_value = [{
            "name": "Chicken drumstick, weird entry",
            "state": "cooked",
            "calories_per_100g": 440.0,
            "macros_per_100g": {"protein": 10.0, "carbs": 1.0, "fat": 44.0},
        }]

        result = adapter.record_nutrition(
            "2026-01-01", "dinner",
            [{"name": "小鸡腿 1个", "calories": 110, "macros": {"protein": 10, "carbs": 3, "fat": 6.5}}],
        )

        assert "usda_match" not in result["results"][0]
        assert not any("生熟" in w for w in result.get("warnings", []))
```

- [ ] **Step 2: 运行测试确认失败**

Run: `uv run pytest tests/test_adapter_nutrition.py::TestUSDAStateReporting -v`
Expected: FAIL，`KeyError: 'usda_match'`。

- [ ] **Step 3: 在录入循环中记录命中信息**

在 `record_nutrition` 的累加器区域（`suspect_items` 附近）加入：

```python
# USDA 命中但未附带生熟状态时的口径提示（只提示，不换算）
usda_state_hints: list[str] = []
```

在 `for raw_item in expanded_items:` 循环内、Level 2 之前初始化：

```python
usda_match: dict[str, Any] | None = None
```

Level 2 命中分支改为：

```python
if usda_results:
    top = usda_results[0]
    ratio = float(item.get("serving_ratio", 1.0))
    item["calories"] = round(top["calories_per_100g"] * ratio, 1)
    item["macros"] = {k: round(v * ratio, 1) for k, v in top["macros_per_100g"].items()}
    usda_match = {"name": top["name"], "state": top.get("state", "unknown")}
    logger.info("Level 2 | USDA 匹配成功: {} ({} kcal)", top["name"], item["calories"])
```

Level 2.5 中「改用 AI 估算」的分支里，同时清除命中信息：

```python
item["calories"] = None
item["macros"] = {}
usda_match = None
```

- [ ] **Step 4: 把命中信息带入返回值并汇总提示**

把三处 `results.append({...})` 改为先构造条目：

```python
entry: dict[str, Any] = {
    "name": item["name"],
    "calories": item["calories"],
    "unmatched": item.get("_unmatched", False),
}
if usda_match:
    entry["usda_match"] = usda_match
```

成功分支：

```python
entry["status"] = "ok"
if usda_match and usda_match["state"] in ("raw", "cooked"):
    state_label = "熟重" if usda_match["state"] == "cooked" else "生重"
    usda_state_hints.append(
        f'「{item["name"]}」命中 "{usda_match["name"]}"（{state_label} {usda_match["state"]}）'
    )
results.append(entry)
```

两个错误分支分别补 `entry["status"] = "error"` 与 `entry["error"] = ...` 后 append。

在 warnings 汇总处（`suspect_items` 之后）加入：

```python
if usda_state_hints:
    warnings.append(
        "⚠️ USDA 口径提示: " + "；".join(usda_state_hints)
        + "。生熟混算误差大，请核对；生重/熟重请按对应条目重录或自行换算。"
    )
```

- [ ] **Step 5: 运行测试确认通过**

Run: `uv run pytest tests/test_adapter_nutrition.py::TestUSDAStateReporting tests/test_adapter_nutrition.py::TestSanityGate -v`
Expected: PASS。

- [ ] **Step 6: 提交**

```bash
git add mfp_adapter.py
git commit -m "feat(record): report USDA match state for recorded items

Level 2 命中时返回 usda_match，生熟条目汇总提示；闸门推翻后清除。"
git add tests/test_adapter_nutrition.py
git commit -m "test(record): cover USDA state reporting

覆盖熟重提示、缺失 state 静默、闸门推翻不报告。"
```

---

### Task 5: 全量验证

**Files:** 无（只验证）

- [ ] **Step 1: Lint**

Run: `uv run ruff check mfp_adapter.py tests/`
Expected: `All checks passed!`

- [ ] **Step 2: 全量测试 + 覆盖率**

Run: `uv run pytest --cov=mfp_adapter --cov-report=term-missing`
Expected: 全部通过，`TOTAL` 覆盖率不低于 85%。

- [ ] **Step 3: 检查 worktree 状态**

Run: `git status --short && git log --oneline main..HEAD`
Expected: 工作区干净；每个 commit 只含一个文件。
