# Design: Auto_Nutrition - Module 1 (MFP Adapter)

## 1. 技术栈 (Stack)

- **Python 3.10+**
- **MCP SDK:** `mcp` (Official Python implementation)
- **MFP Integration:** `myfitnesspal` (Client for MyFitnessPal)
- **Environment Management:** `uv`
- **Config:** `PyYAML`

## 2. 核心逻辑 (Core Logic)

### 2.1 MFP 适配器类 (`MFPAdapter`)
- **初始化:** 接收用户名、密码或 Cookie。
- **登录:** 实现 Session 维持，处理登录失败或 Session 过期。
- **录入方法 (`add_entry`):**
  - 根据 `date` 选择目标日期。
  - 根据 `meal_type` (breakfast/lunch/dinner/snack) 选择餐次。
  - 遍历 `items` 列表，使用 `client.record_food_entry()` 进行写入。

### 2.2 MCP Server 暴露 (`record_nutrition` Tool)
- **工具名称:** `record_nutrition`
- **描述:** "将结构化的营养数据（热量、三大宏量元素）记录到 MyFitnessPal 中。"
- **输入 Schema:**
  ```json
  {
    "date": "string (YYYY-MM-DD)",
    "meal_type": "string (breakfast|lunch|dinner|snack)",
    "items": [
      {
        "name": "string",
        "weight_g": "number (optional)",
        "calories": "number",
        "macros": { "protein": "number", "carbs": "number", "fat": "number" }
      }
    ]
  }
  ```

## 3. 错误处理与安全性

- **SessionExpiredError:** 自定义异常，捕获 401/403 或登录失败，引导用户更新凭据。
- **凭证存储:** 优先从环境变量读取 `MFP_USERNAME` 和 `MFP_PASSWORD`。对于 Cookie 录入，使用环境变量或本地文件读取。

## 4. 文件结构 (File Structure)

- `requirements.txt`: 列出依赖。
- `mfp_adapter.py`: 包含 `MFPAdapter` 类和 MCP Server 启动代码。
- `.env.example`: 环境变量模板。
- `supplements_config.yaml`: 本地补剂配置库（Phase 2）。
- `system_prompt.txt`: LLM 系统提示词（Phase 3）。
