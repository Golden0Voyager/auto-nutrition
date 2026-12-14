# USDA 命中元数据与生熟状态 · 设计

日期：2026-12-14
状态：待确认
类型：小改动

## 意图与原因

社区反馈（summerscar）：`lookup_food_nutrition` 应返回 `matched_query` 与生熟状态。
鸡胸 165 kcal 是熟重口径，生重约 120 kcal；USDA 条目本身带 `raw` / `cooked` 描述，
但当前代码既没把它解析成字段，也没在录入时告诉用户命中了哪条、是什么状态。
误差大头在生熟口径混算，而不是数据库本身。

## 目标

- `lookup_food_nutrition` 的输出能回答：原始查询是什么、实际检索词是什么（含翻译与 OR fallback）、每条结果的状态。
- `record_nutrition` 走 USDA（Level 2）命中时，返回命中的条目名与生熟状态，并汇总一行提示。
- 保持 `USDALocalResolver.search()` 的返回类型与现有调用方兼容。

## 非目标

- 不自动做生重/熟重换算（系数取决于食材与烹饪方式，自动改数比不改更危险）。
- 不改 USDA 排序算法 `_food_relevance_score`。
- 不改 AI 估算（Level 3）与 MFP 写入行为。

## 方案（已选 A）

### 1. Resolver 元数据

内部统一走一个带元数据的检索实现：

```python
{
  "query": "鸡胸肉",              # 原始输入
  "translated_query": "Chicken Breast",  # 中文词表改写结果，未改写为 None
  "matched_query": "chicken AND breast", # 实际送进 FTS5 的表达式
  "fallback": None,               # AND 零命中改用 OR 时为 "OR"
  "results": [...]
}
```

- 公开 `search(query, page_size)` 仍返回 `list[dict]`（向后兼容，现有 mock 与调用方不动）。
- 新增 `search_with_meta(query, page_size)` 返回上述信封，仅供 `lookup_food_nutrition` 使用。
- 每条结果新增：
  - `fdc_id`
  - `state`: `"raw" | "cooked" | "processed" | "unknown"`
  - `state_terms`: 描述里实际命中的词，如 `["cooked", "roasted"]`

### 2. 生熟状态解析

新增纯函数 `_parse_food_state(description) -> (state, terms)`，按描述中的独立词判定：

- cooked：`cooked, roasted, boiled, steamed, grilled, broiled, baked, fried, braised, stewed, simmered, sautéed/sauteed`
- raw：`raw, uncooked, fresh`
- processed：`canned, frozen, dried, dehydrated, powder, flour, pasteurized, smoked, cured, pickled`
- 优先级：cooked > raw > processed > unknown（如 `frozen, cooked` 判 cooked）。
- terms 保留全部命中词（按出现顺序），用于向用户展示依据。

### 3. `lookup_food_nutrition` 输出

```
USDA 查询结果 (每 100g):
{ "query": ..., "translated_query": ..., "matched_query": ..., "fallback": ..., "results": [...] }
```

### 4. `record_nutrition` 提示

- Level 2 命中时，单条结果附带 `usda_match: {"name": ..., "state": ...}`。
- 汇总一行提示（仅 state 为 raw/cooked 时）：

```
⚠️ USDA 口径提示: 「鸡胸肉」命中 "Chicken, breast, meat only, cooked, roasted"（熟重 cooked）；
生熟混算误差大，请核对。生重请按生重条目重录或自行换算。
```

- 只提示、不自动换算。

## 约束

- Python 强制类型标注；沿用现有 logging 与中文注释风格。
- 不得读取或改动凭据文件。
- 一文件一 commit，双语提交信息（英文在前）。
- 代码改动跨多文件且需测试，实施时在 `.worktrees/` 下进行。

## 测试

- `_parse_food_state`: raw / cooked / processed / unknown 及优先级。
- `search_with_meta`: 英文直查、中文翻译、AND→OR fallback 的 `matched_query` 与 `fallback`。
- `search()` 返回类型不变，结果含 `state`。
- `lookup_food_nutrition`: 信封输出；无结果与异常分支保持原行为。
- `record_nutrition`: Level 2 命中时结果带 `usda_match`，raw/cooked 触发汇总提示，unknown 不触发。

## 留给实施者

- 元数据在 `_search_normalized` / `_search_legacy` 之间的传递方式（返回值或内部上下文）。
- 具体提示文案的措辞与是否需要中英双语。
