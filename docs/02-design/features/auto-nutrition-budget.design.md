# Design: Auto_Nutrition Budget Tracking (Feature 1)

> 实时热量“余额”查询：通过对接 MFP `v2/diary` 接口，动态计算当日剩余摄入额度。

## 1. 功能目标 (Objectives)

- 用户查询：“我今天还能吃多少？”
- 系统反馈：`(每日基础目标) - (已摄入食物) + (Garmin/运动消耗) = 净剩余卡路里`。
- 宏量元素提醒：同时返回蛋白质、碳水、脂肪的剩余额度。

## 2. 接口设计 (Interface)

### 2.1 增强型 `get_daily_summary`
- **Tool Name:** `get_daily_summary` (保持向下兼容，但返回更丰富的信息)
- **Output Schema:**
  ```json
  {
    "summary": {
      "calories": { "goal": 2760, "eaten": 2122, "burned": 2209, "remaining": 2847 },
      "protein": { "goal": 138, "eaten": 110, "remaining": 28 },
      "carbs": { "goal": 345, "eaten": 250, "remaining": 95 },
      "fat": { "goal": 92, "eaten": 60, "remaining": 32 }
    },
    "status": "ok"
  }
  ```

## 3. 技术实现 (Implementation)

### 3.1 API 调用逻辑 (v2/diary)
- `MFPAdapter` 现有的 `get_diary_data` 已返回 `summary` 字段，需解析：
  - `nutritional_goals`: 获取当日设定的目标值。
  - `nutritional_totals`: 获取已录入的摄入总和。
  - `exercises`: 遍历 `diary_exercise` 类型，累加 `energy_expended`。

### 3.2 逻辑伪代码
```python
def get_daily_summary(self, date_str):
    data = self.get_diary_data(date_str)
    goals = data.get("goals", {})
    totals = data.get("totals", {})
    # 提取运动消耗 (Garmin/Strava 同步项)
    burned = sum(ex.get("energy_expended", 0) for ex in data.get("exercises", []))
    
    # 计算剩余
    remaining = goals.get("energy", 0) - totals.get("energy", 0) + burned
    return { ... }
```

## 4. 交付清单 (Tasks)

- [ ] 更新 `mfp_adapter.py` 中的 `get_diary_data` 解析逻辑。
- [ ] 升级 `get_daily_summary` tool 的返回格式。
- [ ] 编写测试脚本验证 Garmin 同步数据的正确提取。

## 5. 价值交付 (Value Delivered)

| 问题 | 解决方案 | 功能 UX 效果 | 核心价值 |
| :--- | :--- | :--- | :--- |
| 不清楚能否加餐 | 实时计算剩余额度 | 用户问：“还能喝奶茶吗？”，系统答：“可以，剩余额度 2800+” | 决策支持 |
| 宏量元素比例失衡 | 返回三大营养素剩余量 | 提醒用户“今天蛋白质还差 30g” | 精准营养管理 |
