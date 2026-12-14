# Design: Auto_Nutrition Favorite Meals (Feature 2)

> 个人常用组合管理：支持“吃老样子”一键录入多项食物组合。

## 1. 功能目标 (Objectives)

- 用户指令：“记录平时的早餐”、“吃老样子”。
- 系统逻辑：识别关键词 -> 匹配组合模板 -> 一次性调用 `record_nutrition` 录入多项食物。
- 灵活性：支持在组合基础上进行微调（如：“吃平时的早餐，但今天多加个蛋”）。

## 2. 存储方案 (Storage Options)

### 方案 A：本地配置 (推荐)
在 `supplements_config.yaml` 中扩展 `meal_combos` 字段。
- **优点**：响应极快，数据完全受控，支持别名（Alias）。
- **缺点**：与 MFP App 端的 "Meals" 不直接同步。

### 方案 B：MFP API 同步
调用 `v2/meals` 接口获取云端组合。
- **优点**：双端对齐。
- **缺点**：API 复杂度高，且不支持复杂的自然语言别名匹配。

**当前选择：方案 A（本地配置优先）**，因为它更符合 LLM 极简解析的逻辑。

## 3. 数据结构设计 (Schema)

在 `supplements_config.yaml` 中新增：
```yaml
meal_combos:
  daily_breakfast:
    name: "平时的早餐"
    aliases: ["常用早餐", "老样子早餐"]
    items:
      - { name: "大号鸡蛋", calories: 78, macros: { p: 6, c: 0.6, f: 5 } }
      - { name: "黑咖啡", calories: 5, macros: { p: 0, c: 0, f: 0 } }
      - { name: "燕麦片 (50g)", calories: 150, macros: { p: 5, c: 27, f: 3 } }
```

## 4. 逻辑实现 (Logic)

1.  **解析逻辑**：`system_prompt.txt` 引导 LLM 优先检查 `meal_combos`。
2.  **代码适配**：修改 `mfp_adapter.py` 的 `_apply_config_safeguard`，支持展开（Unpack）组合项。

## 5. 交付清单 (Tasks)

- [ ] 在 `supplements_config.yaml` 中定义用户的首批常用组合。
- [ ] 增强 `mfp_adapter.py` 以支持一次性处理 items 数组。
- [ ] 更新 `system_prompt.txt` 的解析规则。
