# Plan: Auto_Nutrition

> 基于 MCP 架构的自动化、无感饮食录入系统。

## 1. 核心目标 (Core Goals)

- 实现饮食和运动补剂的自动化、无感录入。
- 对接 Garmin Connect (国际区) 和 Apple Health。
- 使用 MyFitnessPal (MFP) 作为“无头数据库（Headless DB）”。

## 2. 架构设计 (Architecture)

- **Parser (LLM):** 接收自然语言或图片，提取结构化 JSON。
- **Router (Client):** 处理解析后的 JSON，调用 MCP Server。
- **Adapter (MCP Server):** 封装 MFP 写入逻辑，暴露 `record_nutrition` 工具。

## 3. 开发阶段 (Phases)

### 阶段一：核心写入适配器 (已完成)
- 实现 MCP Server 基础框架。
- 封装 `python-myfitnesspal` 或自定义 requests 逻辑。
- 暴露 `record_nutrition` tool。
- 完善错误处理（SessionExpiredError）。
- **[修复]** 强制校验营养数据，杜绝 0 值录入。

### 阶段二：增强功能开发 (Phases 2.0 - 进行中)
- **功能 1: 实时热量“余额”查询 (Dynamic Budget Tracking)**
  - 接口: 调用 `v2/diary` 计算实时消耗/摄入。
  - 目标: 支持“我还能吃多少”的实时问答。
- **功能 2: 个人常用组合管理 (Favorite Meals/Recipes)**
  - 接口: 支持 `v2/meals` 预研或本地快捷键实现。
  - 目标: 支持“吃老样子”一键录入。
- **功能 4: 搜索对齐增强 (Search & Align Enhancement)**
  - 接口: 结合 `v2/foods/search` 校验 LLM 估值。
  - 目标: 图片识别后自动调用官方库进行数值校准。

## 4. 交付清单 (Deliverables)

- [x] `requirements.txt` / `pyproject.toml`
- [x] `mfp_adapter.py` (MCP Server)
- [x] `supplements_config.yaml`
- [x] `system_prompt.txt`
- [ ] `v2/diary` 汇总分析增强
- [ ] 食物搜索与自动对齐逻辑

## 5. 验收标准 (Checklist)

- [x] MCP Server 能成功启动并暴露 `record_nutrition` tool。
- [x] 能够通过工具成功将测试数据写入 MFP 账户。
- [x] 配置库能有效减少大模型对补剂数据的幻觉。
- [x] 系统提示词能稳定生成符合 Schema 的 JSON 输出。
- [ ] **[New]** 查询余额时能根据实时运动量（Garmin同步）计算。
