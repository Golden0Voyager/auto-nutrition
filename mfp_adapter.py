import difflib
import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
from collections.abc import Callable
from contextlib import ExitStack, contextmanager, suppress
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Any

try:  # pragma: no cover - 仅 Windows 缺失，本项目只跑 macOS / Linux
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

import requests
import yaml
from dotenv import load_dotenv
from loguru import logger
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential


def is_server_error(exception: BaseException) -> bool:
    if isinstance(exception, requests.exceptions.HTTPError):
        resp = getattr(exception, "response", None)
        if resp is not None and getattr(resp, "status_code", 0) >= 500:
            return True
    return False

class NutritionModel(BaseModel):
    protein: float = Field(default=0, ge=0, description="Protein (g) | 蛋白质 (g)")
    carbs: float = Field(default=0, ge=0, description="Carbohydrates (g) | 碳水化合物 (g)")
    fat: float = Field(default=0, ge=0, description="Total Fat (g) | 脂肪 (g)")
    # 微量元素 (Optional)
    sodium: float | None = Field(None, ge=0, description="Sodium (mg) | 钠 (mg)")
    potassium: float | None = Field(None, ge=0, description="Potassium (mg) | 钾 (mg)")
    calcium: float | None = Field(None, ge=0, description="Calcium (%DV) | 钙 (%DV)")
    iron: float | None = Field(None, ge=0, description="Iron (%DV) | 铁 (%DV)")
    vitamin_a: float | None = Field(None, ge=0, description="Vitamin A (%DV) | 维生素 A (%DV)")
    vitamin_c: float | None = Field(None, ge=0, description="Vitamin C (%DV) | 维生素 C (%DV)")
    fiber: float | None = Field(None, ge=0, description="Dietary Fiber (g) | 膳食纤维 (g)")
    sugar: float | None = Field(None, ge=0, description="Sugar (g) | 糖分 (g)")
    vitamin_d: float | None = Field(None, ge=0, description="Vitamin D (%DV) | 维生素 D (%DV)")
    cholesterol: float | None = Field(None, ge=0, description="Cholesterol (mg) | 胆固醇 (mg)")
    saturated_fat: float | None = Field(None, ge=0, description="Saturated Fat (g) | 饱和脂肪 (g)")
    polyunsaturated_fat: float | None = Field(None, ge=0, description="Polyunsaturated Fat (g) | 多不饱和脂肪 (g)")
    monounsaturated_fat: float | None = Field(None, ge=0, description="Monounsaturated Fat (g) | 单不饱和脂肪 (g)")
    trans_fat: float | None = Field(None, ge=0, description="Trans Fat (g) | 反式脂肪 (g)")

class FoodItemModel(BaseModel):
    name: str = Field(..., description="Food name | 食物名称")
    calories: float | None = Field(None, ge=0, description="Calories (kcal), optional — system will auto-lookup if omitted | 热量 (kcal)，可选——不填则自动查库")
    macros: NutritionModel | None = Field(None, description="Macro and micronutrients, optional | 营养素指标，可选")
    meal_type: str | None = Field(None, description="Meal type (breakfast/lunch/dinner/snack) | 餐次类型")
    date: str | None = Field(None, description="Date (YYYY-MM-DD) | 日期")
    serving_ratio: float | None = Field(1.0, description="Serving size multiplier | 食用比例系数")

class ExerciseModel(BaseModel):
    name: str = Field(..., description="Exercise name (e.g., 'Running') | 运动名称（如：跑步）")
    exercise_type: str = Field(..., description="'cardio' or 'strength' | 'cardio'(有氧) 或 'strength'(力量)")
    date: str = Field(..., description="Date (YYYY-MM-DD) | 日期")
    exercise_id: str | None = Field(
        None,
        description="MyFitnessPal exercise id from search_exercise; omit to resolve by name | MFP 运动库 id（可选，省略则按名称检索）",
    )
    calories_burned: float | None = Field(None, description="Estimated calories burned | 预估消耗热量")
    duration_min: float | None = Field(None, description="Duration in minutes | 运动时长（分钟）")
    sets: int | None = Field(None, description="Number of sets | 组数")
    reps: int | None = Field(None, description="Repetitions per set | 每组次数")
    weight_kg: float | None = Field(None, description="Weight per set (kg) | 每组重量（公斤）")

load_dotenv()

# 配置 loguru
logger.remove()
logger.add(
    sys.stderr,
    format="<green>{time:HH:mm:ss}</green> | <level>{level:<7}</level> | {message}",
    level="DEBUG",
)

class SessionExpiredError(Exception):
    """当 MyFitnessPal 会话过期或无效时抛出"""
    pass


# 中文 → 英文食物词表：USDA 的 FTS5 只索引英文描述，中文查询必然零命中。
# 这里做「查询改写」而不是「翻译服务」：能对上就用英文去搜，对不上就明确报错，
# 绝不静默返回 0 kcal。词表按最长优先替换，所以「鸡胸肉」不会被「鸡肉」抢走。
CN_EN_FOOD_LEXICON: dict[str, str] = {
    # 主食 / 谷物
    "燕麦片": "Oats", "燕麦": "Oats", "糙米": "Brown rice", "白米饭": "White rice",
    "米饭": "Rice", "大米": "Rice", "面条": "Noodles", "意大利面": "Pasta",
    "全麦面包": "Whole wheat bread", "面包": "Bread", "吐司": "Toast",
    "贝果": "Bagel", "馒头": "Steamed bun", "饺子": "Dumpling", "包子": "Baozi",
    "土豆": "Potato", "红薯": "Sweet potato", "紫薯": "Purple sweet potato",
    "玉米": "Corn", "藜麦": "Quinoa", "小米": "Millet", "荞麦": "Buckwheat",
    # 蛋白质
    "鸡胸肉": "Chicken breast", "鸡腿": "Chicken thigh", "鸡肉": "Chicken",
    "牛肉": "Beef", "牛排": "Beef steak", "猪肉": "Pork", "羊肉": "Lamb",
    "鸡蛋": "Egg", "蛋清": "Egg white", "蛋黄": "Egg yolk",
    "三文鱼": "Salmon", "金枪鱼": "Tuna", "鳕鱼": "Cod", "虾仁": "Shrimp",
    "虾": "Shrimp", "蟹": "Crab", "豆腐": "Tofu", "豆浆": "Soy milk",
    "牛奶": "Milk", "酸奶": "Yogurt", "奶酪": "Cheese", "黄油": "Butter",
    "乳清蛋白": "Whey protein", "蛋白粉": "Whey protein",
    # 蔬果
    "苹果": "Apple", "香蕉": "Banana", "橙子": "Orange", "橘子": "Tangerine",
    "蓝莓": "Blueberry", "草莓": "Strawberry", "葡萄": "Grape", "西瓜": "Watermelon",
    "牛油果": "Avocado", "西红柿": "Tomato", "番茄": "Tomato",
    "菠菜": "Spinach", "生菜": "Lettuce", "西兰花": "Broccoli", "花椰菜": "Broccoli",
    "胡萝卜": "Carrot", "黄瓜": "Cucumber", "洋葱": "Onion", "蘑菇": "Mushroom",
    "南瓜": "Pumpkin", "茄子": "Eggplant", "青椒": "Green pepper",
    "白菜": "Chinese cabbage", "芹菜": "Celery", "芦笋": "Asparagus",
    # 坚果 / 油脂 / 调味
    "花生": "Peanut", "杏仁": "Almond", "核桃": "Walnut", "腰果": "Cashew",
    "橄榄油": "Olive oil", "蜂蜜": "Honey", "白糖": "Sugar",
    "黑巧克力": "Dark chocolate", "巧克力": "Chocolate",
}

# 按长度倒序，保证「鸡胸肉」先于「鸡肉」被替换
_CN_EN_KEYS_BY_LENGTH: tuple[str, ...] = tuple(sorted(CN_EN_FOOD_LEXICON, key=len, reverse=True))


def _translate_food_query(query: str) -> tuple[str, bool]:
    """把中文食物名改写成英文查询词。

    返回 ``(改写后的字符串, 是否至少命中一个词条)``。未收录的汉字原样留下，
    后续 ``re.findall(r'[a-zA-Z]+')`` 会自然丢弃它们，所以「香煎三文鱼」→
    ``香煎 Salmon`` → 只用 ``Salmon`` 去搜，这正是想要的效果。
    """
    translated = query
    hit = False
    for cn in _CN_EN_KEYS_BY_LENGTH:
        if cn in translated:
            translated = translated.replace(cn, f" {CN_EN_FOOD_LEXICON[cn]} ")
            hit = True
    return translated, hit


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


class USDALocalResolver:
    """Local USDA database query engine with full nutrient support.

    Supports both the new normalized schema (foods/nutrients/food_nutrients)
    and the legacy flat schema for backward compatibility.
    """
    DB_PATH = Path(__file__).resolve().parent / "usda_core.db"

    # USDA nutrient_id -> (our_field_name, original_unit)
    # These field names align with _create_custom_food's field_map
    NUTRIENT_MAP: dict[int, tuple] = {
        1008: ("energy", "kcal"),          # 传统通用值，覆盖广
        2047: ("energy_atwater", "kcal"),   # Atwater General Factors — 新版条目，精度中
        2048: ("energy_atwater_sp", "kcal"),# Atwater Specific Factors — 新版条目，精度最高
        1003: ("protein", "g"),
        1005: ("carbs", "g"),
        1004: ("fat", "g"),
        1093: ("sodium", "mg"),
        1092: ("potassium", "mg"),
        1087: ("calcium", "mg"),
        1089: ("iron", "mg"),
        1079: ("fiber", "g"),
        2000: ("sugar", "g"),
        1258: ("saturated_fat", "g"),
        1253: ("cholesterol", "mg"),
        1106: ("vitamin_a", "mcg"),     # RAE
        1162: ("vitamin_c", "mg"),
        1114: ("vitamin_d", "mcg"),
        1293: ("polyunsaturated_fat", "g"),
        1292: ("monounsaturated_fat", "g"),
        1257: ("trans_fat", "g"),
    }

    # MFP expects %DV for these fields; convert from absolute values
    DV_BASES: dict[str, float] = {
        "calcium": 1300.0,   # mg
        "iron": 18.0,        # mg
        "vitamin_a": 900.0,  # mcg RAE
        "vitamin_c": 90.0,   # mg
        "vitamin_d": 20.0,   # mcg
    }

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
        # Language guard：FTS5 只索引英文描述，中文查询先按词表改写成英文
        if any(ord(c) > 127 for c in query):
            translated, hit = _translate_food_query(query)
            if not hit:
                logger.warning(
                    "[USDA Language Guard] 查询 '{}' 含非英文字符且词表未收录，"
                    "FTS5 无法检索 —— 请改用英文食物名（如 'Oats' / 'Chicken breast'）。",
                    query,
                )
                return meta
            logger.warning(
                "[USDA Language Guard] 中文查询 '{}' 已按词表改写为 '{}'，"
                "结果可能不如直接写英文名精确。",
                query, translated.strip(),
            )
            meta["translated_query"] = translated.strip()
            query = translated

        if not self.DB_PATH.exists():
            logger.warning("Local USDA database not found, skipping Level 2.")
            return meta

        try:
            conn = sqlite3.connect(self.DB_PATH)
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()

            # 清洗查询：只保留英文单词（去掉数字、中文、括号等干扰项），提高 FTS 命中率
            # 使用 AND 组合确保每个关键词都命中（FTS5 默认 OR，多词时 AND 更精准）
            # 同时处理单复数：对每个词额外生成复数/单数形式，组内用 OR 连接
            # 单字母（如 "100g" 里的 g）不是有效食物词，留着会让 AND 查询全灭
            english_words = [w for w in re.findall(r'[a-zA-Z]+', query) if len(w) > 1]
            if not english_words:
                logger.warning("[USDA] 清洗后无有效英文关键词: '{}'", query)
                conn.close()
                return meta
            token_groups = []
            for word in english_words:
                group = {word}
                if not word.endswith('s') and len(word) > 2:
                    group.add(f"{word}s")
                elif word.endswith('s') and len(word) > 3:
                    group.add(word[:-1])
                token_groups.append(group)
            processed_query = ' AND '.join([
                f"({' OR '.join(sorted(group))})" if len(group) > 1 else list(group)[0]
                for group in token_groups
            ])
            meta["matched_query"] = processed_query

            # Auto-detect schema: normalized (new) vs flat (legacy)
            has_normalized = cursor.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='food_nutrients'"
            ).fetchone()

            if has_normalized:
                results = self._search_normalized(cursor, processed_query, page_size, english_words)
            else:
                results = self._search_legacy(cursor, processed_query, page_size, english_words)

            # Fallback: 如果 AND 查询无结果，改用 OR 查询（解决修饰词过多导致零命中）
            if not results and len(token_groups) > 1:
                or_query = ' OR '.join([
                    f"({' OR '.join(sorted(group))})" if len(group) > 1 else list(group)[0]
                    for group in token_groups
                ])
                logger.info("[USDA] AND 查询 '{}' 无结果，fallback 到 OR 查询 '{}'", processed_query, or_query)
                if has_normalized:
                    results = self._search_normalized(cursor, or_query, page_size, english_words)
                else:
                    results = self._search_legacy(cursor, or_query, page_size, english_words)
                meta["matched_query"] = or_query
                meta["fallback"] = "OR"

            conn.close()
            meta["results"] = results
            return meta
        except Exception as e:
            logger.error("USDA search failed: {}", e)
            return meta

    def _food_relevance_score(self, description: str, query_words: list[str]) -> float:
        """自定义食物描述质量评分，优先基础食材，惩罚噪声条目。"""
        desc_lower = description.lower()
        score = 0.0
        for word in query_words:
            word_lower = word.lower()
            # 以查询词作为描述开头的主词（如 "Rice, white" / "Egg, whole" / "Apples, raw"）→ 最高分
            first_term = desc_lower.split(',')[0].split(' ')[0].strip()
            if first_term.startswith(word_lower):
                score += 200
            # 描述中包含独立词
            elif any(p in desc_lower for p in [
                f", {word_lower} ", f", {word_lower},",
                f" {word_lower} ", f" {word_lower},",
            ]):
                score += 100
            elif word_lower in desc_lower:
                score += 20

        # 惩罚非基础食物（零食、饮料、加工食品等）
        noise_words = [
            "crackers", "cakes", "snacks", "candies", "puddings",
            "beverage", "restaurant", "fast foods", "babyfood",
            "breaded", "batter", "coated", "flavored", "seasoned",
            "sauce", "soup", "stew", "mix", "prepared", "entree",
            "frozen", "canned", "dried", "powder", "flour", "bran",
            "noodles", "pasta", "cereal", "crumbs", "chips",
            "nuggets", "seam fat", "external fat", "separable fat",
            "manufacturing", "juice", "sauce", "yogurt",
            "pastrami", "bologna", "sausage", "corned", "cured",
            "chopped", "smoked", "roasted", "sliced",
        ]
        for nw in noise_words:
            if nw in desc_lower:
                score -= 150

        # 奖励基础状态（raw / cooked / fresh / whole / lean / ground）
        bonus_words = ["raw", "cooked", "fresh", "whole", "lean", "ground"]
        for bw in bonus_words:
            if bw in desc_lower:
                score += 50

        # 短描述加分（基础食材通常较短）
        score -= len(description) * 0.1
        return score

    def _search_normalized(self, cursor, query: str, page_size: int, query_words: list[str]) -> list[dict[str, Any]]:
        """Query the normalized schema with full nutrient profiles."""
        # 先按是否有能量数据排序（有能量的优先），再按 bm25 排序。
        # 避免大量无能量数据的 brand/sample 条目占据前排，导致基础食材被 LIMIT 截断。
        cursor.execute(
            """
            SELECT f.fdc_id, f.description,
                   EXISTS (
                       SELECT 1 FROM food_nutrients fn
                       WHERE fn.fdc_id = f.fdc_id
                         AND fn.nutrient_id IN (1008, 2047, 2048)
                         AND fn.amount > 0
                   ) AS has_energy
            FROM foods f
            JOIN foods_fts fts ON f.fdc_id = fts.fdc_id
            WHERE fts.description MATCH ?
              AND f.description NOT LIKE 'Minerals,%'
              AND f.description NOT LIKE 'Proximates,%'
              AND f.description NOT LIKE 'Sugars,%'
              AND f.description NOT LIKE 'Fatty Acids,%'
              AND f.description NOT LIKE 'Vitamins,%'
              AND f.description NOT LIKE 'Cholesterol,%'
            ORDER BY has_energy DESC, bm25(foods_fts)
            LIMIT ?
            """,
            (query, page_size * 100),
        )
        food_rows = cursor.fetchall()

        target_nids = set(self.NUTRIENT_MAP.keys())
        results = []

        for food in food_rows:
            fdc_id = food["fdc_id"]

            cursor.execute(
                "SELECT nutrient_id, amount FROM food_nutrients WHERE fdc_id = ?",
                (fdc_id,),
            )

            calories = 0.0
            macros: dict[str, float] = {}

            for nrow in cursor.fetchall():
                nid = nrow["nutrient_id"]
                if nid not in target_nids:
                    continue
                amount = nrow["amount"]
                field_name, _ = self.NUTRIENT_MAP[nid]

                if field_name in ("energy", "energy_atwater", "energy_atwater_sp"):
                    if field_name == "energy_atwater_sp" or (field_name == "energy_atwater" and calories == 0.0) or (field_name == "energy" and calories == 0.0):
                        calories = round(amount, 1)
                    continue

                if field_name in self.DV_BASES:
                    amount = round(amount / self.DV_BASES[field_name] * 100, 1)
                else:
                    amount = round(amount, 2)
                macros[field_name] = amount

            state, state_terms = _parse_food_state(food["description"])
            results.append({
                "fdc_id": fdc_id,
                "name": food["description"],
                "state": state,
                "state_terms": state_terms,
                "calories_per_100g": calories,
                "macros_per_100g": macros,
            })

        valid_results = [r for r in results if r["calories_per_100g"] > 0]
        valid_results.sort(key=lambda r: self._food_relevance_score(r["name"], query_words), reverse=True)
        return valid_results[:page_size]

    def _search_legacy(self, cursor, query: str, page_size: int, query_words: list[str]) -> list[dict[str, Any]]:
        """Backward-compatible query for the old flat schema."""
        cursor.execute(
            """
            SELECT f.*
            FROM foods f
            JOIN foods_fts fts ON f.fdc_id = fts.fdc_id
            WHERE fts.description MATCH ?
              AND f.description NOT LIKE 'Minerals,%'
              AND f.description NOT LIKE 'Proximates,%'
              AND f.description NOT LIKE 'Sugars,%'
              AND f.description NOT LIKE 'Fatty Acids,%'
              AND f.description NOT LIKE 'Vitamins,%'
              AND f.description NOT LIKE 'Cholesterol,%'
            ORDER BY (f.energy > 0) DESC, bm25(foods_fts)
            LIMIT ?
            """,
            (query, page_size * 100),
        )
        results = []
        for row in cursor.fetchall():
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
        valid_results = [r for r in results if r["calories_per_100g"] > 0]
        valid_results.sort(key=lambda r: self._food_relevance_score(r["name"], query_words), reverse=True)
        return valid_results[:page_size]





_SIZE_SPEC_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(ml|kg|oz|g|l)(?![a-zA-Z])")


def _size_spec(text: str) -> tuple[float, str] | None:
    """提取名称里第一个体积/重量规格，归一化成 (数值, 'ml' | 'g' | 'oz')。

    只认体积/质量单位，不认「片/粒/份/勺」这类计数单位——计数由
    ``serving_ratio`` 负责，混进来会把「2 片」误判成规格冲突。
    """
    match = _SIZE_SPEC_RE.search(text.lower())
    if not match:
        return None
    value = float(match.group(1))
    unit = match.group(2)
    if unit == "l":
        return value * 1000, "ml"
    if unit == "kg":
        return value * 1000, "g"
    return value, unit


def _size_scale(
    item_name: str, conf_name: str, display_qty: str | None = None
) -> tuple[float, bool] | None:
    """按规格折算配置值。

    返回 ``(比例, 是否真的按规格算过)``；``None`` 表示单位不可比（视为不匹配）。

    - 两侧都没有规格 → ``(1.0, False)``，表示「没有规格信息」，沿用 ``serving_ratio``
    - 两侧规格同单位 → ``(item / conf, True)``，例如 250ml 对 300ml 条目得 5/6
    - 单位不同（ml 对 g）→ ``None``，无法换算，宁可交给下游也不乱套

    ``display_qty`` 是 ``_parse_quantity`` 从名字里剥出来的原始份量
    （``250ml 牛奶`` → ``"250ml"``）；名字里没有规格时用它兜底，
    否则「250ml 牛奶」会因为名字只剩「牛奶」而被当成 2.5 份 = 450 kcal。
    """
    item_size = _size_spec(item_name) or _size_spec(display_qty or "")
    conf_size = _size_spec(conf_name)
    if item_size is None or conf_size is None:
        return (1.0, False)
    if item_size[1] != conf_size[1]:
        return None
    return (item_size[0] / conf_size[0], True)


_ENTRY_BRAND_PREFIX = "auto_nutrition - "
_ENTRY_SERVING_SUFFIX_RE = re.compile(r",\s*\d+(?:\.\d+)?\s*servings?\s*(?:\(s\))?\s*$", re.IGNORECASE)


def _normalize_entry_name(name: str) -> str:
    """把 MFP 网页端显示的条目名还原成 journal 里的裸名字。

    ``_create_custom_food`` 把 brand_name 写成 ``Auto_Nutrition``，网页日记
    因此显示成::

        Auto_Nutrition - Whey Protein, 1 serving(s)

    而 journal 存的是 ``Whey Protein``。过去直接 ``==`` 比对，恒失配——删除后
    journal 留脏数据，``get_nutrition_trends`` 虚高。
    """
    text = (name or "").strip()
    if text.lower().startswith(_ENTRY_BRAND_PREFIX):
        text = text[len(_ENTRY_BRAND_PREFIX):].strip()
    return _ENTRY_SERVING_SUFFIX_RE.sub("", text).strip()


def _normalize_meal_name(text: str) -> str:
    """套餐名归一化：折叠空白 + casefold，用于「是不是同一个名字」的比对。"""
    return " ".join(str(text or "").split()).casefold()


@contextmanager
def _file_lock(lock_path: str, timeout: float = 10.0) -> Any:
    """对 ``lock_path`` 加独占 flock，保护「读-改-写」不被并发覆盖。

    为什么必须用**独立的锁文件**而不是锁目标文件：目标文件是
    ``tempfile`` + ``os.replace`` 换出来的，inode 每次都变，锁在旧 inode 上
    等于没锁。锁文件的 inode 从不变化，所以能一直锁住。

    为什么需要它：``os.replace`` 只保证**文件不损坏**，不保证**不丢更新**。
    两个进程同时「读-改-写」时，后写的会把先写的整份覆盖掉——实测 4 进程
    各写 25 条 journal，只剩 25 条（丢 75%）。

    拿不到锁（超过 ``timeout``）时只告警并继续，不阻塞录入：宁可偶发丢一条，
    也不能因为锁文件异常让用户的记录整个写不进去。
    """
    if fcntl is None:  # pragma: no cover - Windows 退化路径
        yield
        return

    directory = os.path.dirname(os.path.abspath(lock_path)) or "."
    try:
        os.makedirs(directory, exist_ok=True)
        # 句柄必须活过 yield（flock 绑在 fd 上），所以不能用 ``with open(...)``
        # 直接包住临界区——交给 ExitStack 手动管理生命周期。
        stack = ExitStack()
        handle = stack.enter_context(open(lock_path, "a+", encoding="utf-8"))  # noqa: SIM115
    except OSError as exc:
        # 锁文件建不出来（目录只读等）时不能把调用方的写入一起挡掉：
        # 无锁最坏是偶发丢一条，直接抛异常则是一条都写不进去。
        logger.warning("无法创建文件锁（{}），本次不加锁继续执行: {}", lock_path, exc)
        yield
        return

    locked = False
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    logger.warning("等待文件锁超时（{}），继续执行，本次可能有并发写风险", lock_path)
                    break
                time.sleep(0.02)
        yield
    finally:
        if locked:
            with suppress(OSError):  # pragma: no cover - 解锁失败不影响数据
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        stack.close()


class MFPAdapter:
    """
    MyFitnessPal 适配器，负责维护会话并执行写入操作。
    """

    BASE_URL = "https://api.myfitnesspal.com/v2"
    TOKEN_URL = "https://www.myfitnesspal.com/user/auth_token?refresh=true"  # nosec B105 - 公开端点 URL，非凭据
    # 自定义套餐（My Meals）只能走网页 session cookie：/v2/meals 对 Bearer token 返回 401 scope 未授权
    MEALS_URL = "https://www.myfitnesspal.com/api/services/users/meals/mine"
    COOKIES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cookies.json")
    JOURNAL_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nutrition_journal.json")
    # 超出保留窗口的旧记录转存到这里，不丢弃（趋势分析需要完整历史）。
    # 实际路径跟随 JOURNAL_FILE 所在目录，便于测试把两个文件一起放进 tmp_path。
    JOURNAL_ARCHIVE_FILE = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "nutrition_journal_archive.json"
    )
    # 自定义食物复用缓存：归一化名称 → {id, version, calories}，避免每次写入都新建一条食物。
    # 键只含名称（不含营养值/份量）：份量靠日记条目的 servings 倍数表达，
    # 见 _food_cache_key 的说明。
    FOOD_CACHE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "food_cache.json")
    FOODS_MINE_URL = "https://www.myfitnesspal.com/api/services/users/foods/mine"

    def __init__(self, username: str | None = None):
        self.BASE_URL = "https://api.myfitnesspal.com/v2"
        self._food_cache: dict[str, Any] | None = None
        # 使用类属性定义的绝对路径，确保日志始终写入项目目录
        self.JOURNAL_FILE = self.__class__.JOURNAL_FILE
        # 保留窗口从 200（约 10 天）提到 2000（约 500 天）；超出的旧记录转存归档，
        # 不再静默丢弃——否则「长期趋势」这条立项目标会在第 50 天自动失效。
        self._JOURNAL_MAX_ENTRIES = 2000
        self.usda = USDALocalResolver()
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/120.0.0.0",
            "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8,zh;q=0.7",
        })

        self.access_token: str | None = None
        self.user_id: str | None = None
        self.token_expires_at: float = 0
        self._config: dict[str, Any] | None = None
        self._config_mtime: float = 0.0
        self._csrf_token: str = ""

        self._load_cookies()
        self._fetch_access_token()

    def _load_config(self) -> dict[str, Any]:
        """按需加载配置，基于文件修改时间自动热更新。"""
        config_path = os.path.join(os.path.dirname(__file__), "supplements_config.yaml")
        if not os.path.exists(config_path):
            self._config = {}
            return self._config

        current_mtime = os.path.getmtime(config_path)
        if self._config is not None and hasattr(self, '_config_mtime') and self._config_mtime == current_mtime:
            return self._config  # 文件未修改，返回缓存

        try:
            with open(config_path, encoding="utf-8") as f:
                self._config = yaml.safe_load(f) or {}
            self._config_mtime = current_mtime
            logger.info("配置文件已热更新 (mtime: {})", current_mtime)
            return self._config
        except Exception as e:
            logger.error("配置文件解析失败: {}", e)
            self._config = {}
            return self._config

    def _load_cookies(self) -> None:
        if not os.path.exists(self.COOKIES_FILE):
            logger.warning(f"未找到 {self.COOKIES_FILE}，请先调用 `get_cookie_guide` 获取教程，再用 `import_cookies` 导入凭据。")
            return
        try:
            with open(self.COOKIES_FILE) as f:
                cookie_data = json.load(f)
            jar = requests.cookies.RequestsCookieJar()
            for cookie in cookie_data:
                jar.set(cookie["name"], cookie["value"], domain=cookie.get("domain", ".myfitnesspal.com"), path=cookie.get("path", "/"))
            self.session.cookies.update(jar)
            logger.info("从 {} 加载了 {} 条 Cookie", self.COOKIES_FILE, len(cookie_data))
        except Exception as exc:
            logger.warning(f"加载 Cookie 文件失败，请重新登录: {exc}")

    def _fetch_access_token(self) -> None:
        if not self.session.cookies:
            logger.warning("未找到有效 Cookie，跳过 Token 获取。")
            return
        try:
            resp = self.session.get(self.TOKEN_URL)
            resp.raise_for_status()
            data = resp.json()
            self.access_token = data["access_token"]
            self.user_id = data.get("user_id") # 获取当前用户 ID
            expires_in = float(data.get("expires_in", 3600))  # MFP 默认 Token 有效期通常为 1 小时
            now = time.time()
            self.token_expires_at = now + expires_in
            # 提前寿命的 10% 刷新，最多提前 5 分钟；不能把整个 3600 秒寿命
            # 都当成提前量，否则一小时 Token 刚签发就会被判定为需要刷新。
            refresh_skew = min(300.0, expires_in * 0.1)
            self._token_refresh_at = now + max(0.0, expires_in - refresh_skew)
            self.session.headers.update({
                "Authorization": f"Bearer {self.access_token}",
                "mfp-client-id": "mfp-main-js",
                "mfp-user-id": str(self.user_id) if self.user_id else "",
                "Content-Type": "application/json",
                "Accept": "application/json",
            })
            logger.info("Bearer Token 刷新成功 | User ID: {} | 有效期: {}s", self.user_id, expires_in)
        except Exception as exc:
            # 如果请求返回 401 且 Cookie 确实失效，主动清理
            if isinstance(exc, requests.exceptions.HTTPError) and exc.response is not None and exc.response.status_code == 401:
                logger.warning("检测到会话已彻底失效 (401)，正在置空 Token...")
                self.access_token = None
            else:
                logger.warning("获取 Token 失败，可能是网络波动或 Cookie 已失效: {}", exc)
                self.access_token = None

    def _ensure_token_valid(self) -> None:
        # 兼容测试和反序列化状态只设置 token_expires_at 的旧调用方。
        refresh_at = getattr(self, "_token_refresh_at", self.token_expires_at - 300)
        if time.time() >= refresh_at:
            self._fetch_access_token()
        if not self.access_token:
            raise SessionExpiredError("MFP 会话已过期或未登录，请调用 `get_cookie_guide` 获取教程，再用 `import_cookies` 导入凭据。")

    def _food_cache_key(self, item: dict[str, Any]) -> str:
        """食物指纹 = 归一化名称。

        一条食物只存「1 份基准值」，不同份量通过日记条目的 ``servings`` 倍数表达，
        所以份量不参与指纹——同名的不同份量必须落到同一条食物上，否则又会按份量
        各建一条（这正是食物库膨胀的根因）。名称折叠空白并 casefold，
        `Black Coffee` 与 `black coffee` 视为同一种食物。
        """
        name = " ".join(str(item.get("description", "")).split()).casefold()
        # usedforsecurity=False：这只是本地缓存指纹，不用于任何安全用途。
        # 不加会被 bandit B324 判为弱哈希（CI 直接红）。
        return hashlib.sha1(name.encode("utf-8"), usedforsecurity=False).hexdigest()

    def _read_food_cache_file(self) -> dict[str, Any]:
        """从磁盘读缓存条目（不碰 ``self._food_cache``）；文件损坏按空处理。"""
        try:
            if not os.path.exists(self.FOOD_CACHE_FILE):
                return {}
            with open(self.FOOD_CACHE_FILE, encoding="utf-8") as f:
                data = json.load(f)
            entries = data.get("entries") or {}
            return entries if isinstance(entries, dict) else {}
        except Exception as exc:
            logger.warning("食物缓存读取失败，按空缓存处理: {}", exc)
            return {}

    def _load_food_cache(self) -> dict[str, Any]:
        """懒加载本地食物缓存；文件损坏时按空缓存处理，绝不影响录入。"""
        cached = getattr(self, "_food_cache", None)
        if cached is not None:
            return cached
        self._food_cache = self._read_food_cache_file()
        return self._food_cache

    def _save_food_cache(self) -> None:
        """写回缓存。失败只告警——缓存是优化项，不能连累录入。

        并发保护：必须「加锁 → 重读磁盘 → 合并 → 写回」。直接拿内存里的
        快照覆盖磁盘会把别的进程刚新建的条目整份抹掉（实测 4 进程并发
        丢 75%）。条目只增不删，所以按 key 合并是安全的。
        """
        try:
            with _file_lock(self.FOOD_CACHE_FILE + ".lock"):
                merged = self._read_food_cache_file()
                merged.update(self._food_cache or {})
                with tempfile.NamedTemporaryFile(
                    "w", delete=False, dir=os.path.dirname(self.FOOD_CACHE_FILE), encoding="utf-8"
                ) as tf:
                    json.dump({"version": 1, "entries": merged}, tf, indent=2, ensure_ascii=False)
                    temp_name = tf.name
                os.replace(temp_name, self.FOOD_CACHE_FILE)
                self._food_cache = merged
        except Exception as exc:
            logger.warning("食物缓存写入失败（不影响本次录入）: {}", exc)

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=4), retry=retry_if_exception(is_server_error))
    def _create_custom_food(self, item: dict[str, Any], force_new: bool = False) -> dict[str, Any]:
        nutritional_contents = {
            "energy": {"unit": "calories", "value": item.get("calories", 0)},
        }

        # 内部映射，将模型字段还原为 MFP 字段
        field_map = {
            "protein": "protein",
            "carbs": "carbohydrates",
            "fat": "fat",
            "sodium": "sodium",
            "potassium": "potassium",
            "iron": "iron",
            "calcium": "calcium",
            "vitamin_a": "vitamin_a",
            "vitamin_c": "vitamin_c",
            "vitamin_d": "vitamin_d",
            "fiber": "fiber",
            "sugar": "sugars",
            "cholesterol": "cholesterol",
            "saturated_fat": "saturated_fat",
            "polyunsaturated_fat": "polyunsaturated_fat",
            "monounsaturated_fat": "monounsaturated_fat",
            "trans_fat": "trans_fat"
        }

        macros_data = item.get("macros", {})
        for model_field, mfp_field in field_map.items():
            if model_field in macros_data and macros_data[model_field] is not None:
                nutritional_contents[mfp_field] = macros_data[model_field]

        food_payload = {
            "item": {
                "type": "food",
                "description": item["name"],
                "brand_name": "Auto_Nutrition",
                "serving_sizes": [{"value": 1.0, "unit": "serving(s)", "nutrition_multiplier": 1.0}],
                "nutritional_contents": nutritional_contents,
            }
        }
        micro_count = len([k for k in nutritional_contents if k != "energy"])
        cache = self._load_food_cache()
        cache_key = self._food_cache_key(food_payload["item"])

        # 命中缓存 → 直接复用已有食物 id，不再 POST 新建（这是食物库膨胀的根因）
        if not force_new:
            hit = cache.get(cache_key)
            if hit and hit.get("id") and hit.get("version") is not None:
                base = float(hit.get("calories") or 0)
                wanted = float(item.get("calories") or 0)
                # 只有「零卡性一致」才能复用：份量靠 servings 倍数表达，
                # 而 0 kcal 无法用倍数表达（0 × n 恒为 0）。两种错配都必须重建：
                #   缓存 0 → 本次 >0：第一次是 Level 4 兜底/误匹配记成 0，
                #     继续复用会让同一名字永远写 0（实测踩到，静默丢数据）。
                #   缓存 >0 → 本次 0：servings 退化为 1 份，会把基准热量写进去。
                if (base > 0) == (wanted > 0):
                    logger.info('食物复用: "{name}" → id={id}（未新建）', name=item["name"], id=hit["id"])
                    return {
                        "id": hit["id"],
                        "version": hit["version"],
                        "cached": True,
                        "base_calories": hit.get("calories"),
                    }
                logger.warning(
                    '缓存基准与本次热量对不上（缓存 {:.0f} / 本次 {:.0f} kcal），重建食物: "{}"',
                    base, wanted, item["name"],
                )

        logger.info("MFP Food Payload ({} micros): {}", micro_count, json.dumps(food_payload, indent=2, ensure_ascii=False))
        response = self.session.post(f"{self.BASE_URL}/foods", json=food_payload)
        response.raise_for_status()
        data = response.json()
        food_info = data["items"][0] if "items" in data else data["item"]

        cache[cache_key] = {
            "id": food_info["id"],
            "version": food_info["version"],
            "name": item["name"],
            "calories": item.get("calories"),
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        self._save_food_cache()
        return {
            "id": food_info["id"],
            "version": food_info["version"],
            "cached": False,
            "base_calories": item.get("calories"),
        }

    def _servings_for(self, item: dict[str, Any], food_ref: dict[str, Any]) -> float:
        """份量倍数 = 本次实际热量 / 该食物「1 份基准」热量。

        同一种食物无论吃多少，都复用同一条食物，只把倍数写进日记条目。
        基准为 0（补剂/零卡）或本次为 0 时退化为 1 份。
        """
        base = float(food_ref.get("base_calories") or 0)
        calories = float(item.get("calories") or 0)
        if base <= 0 or calories <= 0:
            return 1.0
        return max(round(calories / base, 2), 0.01)

    def _food_entry_payload(
        self, date_str: str, meal_name: str, food_ref: dict[str, Any], servings: float = 1.0
    ) -> dict[str, Any]:
        return {
            "type": "food_entry",
            "date": date_str,
            "meal_name": meal_name,
            "food": {"id": food_ref["id"], "version": food_ref["version"]},
            "servings": servings,
            "serving_size": {"value": 1.0, "unit": "serving(s)", "nutrition_multiplier": 1.0},
            "client_id": "mfp-main-js",
        }

    def _write_food_entry(
        self,
        date_str: str,
        meal_name: str,
        item: dict[str, Any],
        verify: Callable[[], bool] | None = None,
    ) -> None:
        """建食物 + 写日记一条。复用缓存食物被 API 拒绝时，重建该食物再试一次。"""
        food_ref = self._create_custom_food(item)
        servings = self._servings_for(item, food_ref)
        try:
            self._post_diary_entry(
                self._food_entry_payload(date_str, meal_name, food_ref, servings), verify=verify
            )
        except requests.exceptions.HTTPError:
            if not food_ref.get("cached"):
                raise
            logger.warning('复用的食物被 API 拒绝，重建后重试: "{}"', item["name"])
            food_ref = self._create_custom_food(item, force_new=True)
            servings = self._servings_for(item, food_ref)
            self._post_diary_entry(
                self._food_entry_payload(date_str, meal_name, food_ref, servings), verify=verify
            )

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=4), retry=retry_if_exception(is_server_error))
    def get_water(self, date_str: str) -> float:
        """
        读取指定日期的饮水总量（毫升）。

        v2 无对应读接口，网页端 /food/water 返回 {"item": {"milliliters": ...}}。
        """
        self._ensure_token_valid()
        resp = self.session.get(
            f"https://www.myfitnesspal.com/food/water?date={date_str}",
            headers={"Accept": "application/json"},
        )
        resp.raise_for_status()
        item = resp.json().get("item") or {}
        return float(item.get("milliliters") or 0.0)

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=4), retry=retry_if_exception(is_server_error))
    def get_diary_data(self, date_str: str) -> dict[str, Any]:
        self._ensure_token_valid()
        endpoint = f"{self.BASE_URL}/diary?entry_date={date_str}"
        response = self.session.get(endpoint)
        response.raise_for_status()
        return response.json()

    def _get_weight_items(self, date_str: str) -> list[dict[str, Any]]:
        """读取某日的体重记录（MFP 每日最多一条）。"""
        response = self.session.get(f"{self.BASE_URL}/measurements", params={"type": "weight"})
        response.raise_for_status()
        items = response.json().get("items") or []
        return [i for i in items if i.get("date") == date_str]

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=4), retry=retry_if_exception(is_server_error))
    def record_weight(self, weight_kg: float, date_str: str) -> dict[str, Any]:
        """写入体重。

        真实载荷：``{"type": "weight", "date", "value", "unit": "kilograms"}``
        （旧实现用 ``type:"measurement"`` + ``measurement_type:"weight"``，
        MFP 返回 200 但 **items 为空、静默不落库**）。
        同日重复 POST 不会更新旧值，所以「改体重」必须先删再写。
        """
        self._ensure_token_valid()
        value = float(weight_kg)

        existing = self._get_weight_items(date_str)
        if any(float(i.get("value") or 0) == value for i in existing):
            return {"status": "ok", "weight_kg": value, "date": date_str, "unchanged": True}
        for item in existing:
            self._delete_measurement(item.get("id"))

        endpoint = f"{self.BASE_URL}/measurements"
        payload: dict[str, Any] = {
            "items": [{"type": "weight", "date": date_str, "value": value, "unit": "kilograms"}]
        }
        response = self.session.post(endpoint, json=payload)
        response.raise_for_status()
        if not (response.json().get("items") or []):
            raise RuntimeError("MFP 未接受体重写入（返回 items 为空），请检查日期是否在未来。")
        return {"status": "ok", "weight_kg": value, "date": date_str}

    def _delete_measurement(self, entry_id: Any) -> bool:
        """删除单条体征记录（``DELETE /v2/measurements/{数字id}`` → 204）。"""
        if entry_id is None:
            return False
        response = self.session.delete(f"{self.BASE_URL}/measurements/{entry_id}")
        if response.status_code == 404:
            return False
        response.raise_for_status()
        return response.status_code in (200, 204)

    def delete_weight(self, date_str: str) -> list[float]:
        """删除某日全部体重记录，返回被删除的数值列表（无记录则空列表）。"""
        self._ensure_token_valid()
        deleted: list[float] = []
        for item in self._get_weight_items(date_str):
            if self._delete_measurement(item.get("id")):
                deleted.append(float(item.get("value") or 0))
        return deleted

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=4), retry=retry_if_exception(is_server_error))
    def record_water(self, ml: int, date_str: str) -> dict[str, Any]:
        """
        录入饮水量。
        """
        self._ensure_token_valid()
        endpoint = f"{self.BASE_URL}/diary/water"
        payload: dict[str, Any] = {
            "date": date_str,
            "value": int(ml),
            "units": "milliliters"
        }
        # 必须确保包含特定的用户和客户端标识头部
        self.session.headers.update({
            "mfp-client-id": "mfp-main-js",
            "mfp-user-id": str(self.user_id)
        })
        response = self.session.post(endpoint, json=payload)
        response.raise_for_status()
        return {"status": "ok", "ml": ml, "date": date_str}

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=4), retry=retry_if_exception(is_server_error))
    def search_exercises(self, query: str, limit: int = 8) -> list[dict[str, Any]]:
        """检索 MFP 运动库，返回 ``[{id, description}]``。

        真实端点：``GET /v2/exercises/search?search=<q>``（2026-10-23 实测 200）。
        详情端点 ``/v2/exercises/{id}`` 未授权（401），拿不到官方 METs，
        因此热量需由调用方给出或本地估算。
        """
        self._ensure_token_valid()
        response = self.session.get(
            f"{self.BASE_URL}/exercises/search",
            params={"search": query},
            headers={"Accept": "application/json"},
        )
        response.raise_for_status()
        exercises = response.json().get("exercises") or []
        return [e for e in exercises if e.get("id")][:limit]

    def get_latest_weight(self) -> float | None:
        """最近一次体重（kg）；无记录或字段异常时返回 None。"""
        self._ensure_token_valid()
        response = self.session.get(f"{self.BASE_URL}/measurements", params={"type": "weight"})
        response.raise_for_status()
        items = response.json().get("items") or []
        if not items:
            return None
        value = items[0].get("value")
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=4), retry=retry_if_exception(is_server_error))
    def record_exercise_entry(
        self,
        date_str: str,
        exercise_id: str,
        *,
        duration_min: float,
        calories: float,
        sets: int | None = None,
        reps: int | None = None,
        weight_kg: float | None = None,
        start_time: str | None = None,
    ) -> dict[str, Any]:
        """写入一条运动记录。

        真实 schema（2026-10-23 实测 201，缺任一项都会 400）：

        - ``exercise: {id}``：v2 运动库 id（来自 :meth:`search_exercises`）
        - ``duration``：**秒**，且需 ≥ 60（30 秒会被判 Quantity invalid）
        - ``energy``：``{value, unit}``，不能用 ``energy_burned``
        - ``start_time``：``YYYY-MM-DDTHH:MM:SS``，缺失会被拒
        - 力量动作额外：``sets`` / ``reps_per_set`` / ``weight_per_set``（MFP 只存磅）
        """
        entry: dict[str, Any] = {
            "type": "exercise_entry",
            "date": date_str,
            "exercise": {"id": str(exercise_id)},
            "client_id": "mfp-main-js",
            "duration": max(60, int(round(float(duration_min) * 60))),
            "energy": {"value": float(calories), "unit": "calories"},
            "start_time": start_time or f"{date_str}T12:00:00",
        }
        if sets and reps:
            entry["sets"] = int(sets)
            entry["reps_per_set"] = int(reps)
            if weight_kg:
                entry["weight_per_set"] = {
                    "value": round(float(weight_kg) * 2.20462, 1),
                    "unit": "pounds",
                }

        def _exercise_count() -> int:
            items = self.get_diary_data(date_str).get("items", [])
            return sum(1 for i in items if i.get("type") == "exercise_entry")

        try:
            before = _exercise_count()
        except Exception as exc:
            logger.warning("读取运动基线失败，写入后将跳过防双写校验: {}", exc)
            before = None

        self._post_diary_entry(
            entry,
            verify=(lambda: before is not None and _exercise_count() > before) if before is not None else None,
        )
        return {**entry, "duration_min": duration_min}

    def delete_exercise_entry(self, entry_id: str) -> bool:
        """删除一条运动记录（``DELETE /v2/diary/{uuid}`` → 204）。"""
        self._ensure_token_valid()
        response = self.session.delete(f"{self.BASE_URL}/diary/{entry_id}")
        if response.status_code == 404:
            return False
        response.raise_for_status()
        return response.status_code in (200, 204)

    def _match_config(
        self, name: str, display_qty: str | None = None
    ) -> tuple[dict[str, Any], tuple[float, bool]] | None:
        """按别名查找配置条目，返回 ``(配置节点, (规格比例, 是否按规格算过))``。

        匹配规则：
        - **中文别名**走子串匹配（「一杯全脂牛奶」也能命中）。
        - **英文别名**必须落在名称开头，否则 ``Yogurt, plain, whole milk``
          会被 ``milk`` 抢走；尾部用 ``(?!\\w)`` 而非 ``\\b``，因为别名以
          括号/加号结尾时 ``\\b`` 在串尾不成立。
        - 规格（ml/g）按比例换算而不是直接拒绝：``Milk (Full Cream, 250ml)``
          命中 300ml 条目后按 5/6 折算，得到 150 kcal。
        """
        conf_data = self._load_config()
        if not conf_data:
            return None

        name_lower = name.lower()
        for section in ("supplements", "regional_foods", "common_foods"):
            section_data = conf_data.get(section, {})
            for key, conf in section_data.items():
                # 别名列表包含：Key 本身, 配置中的 Name, 以及显式定义的 Aliases
                aliases = {key.lower(), conf.get("name", "").lower()} | {a.lower() for a in conf.get("aliases", [])}
                aliases.discard("")  # 移除空字符串

                for alias in aliases:
                    if all(ord(c) < 128 for c in alias):
                        # 下划线与空格等价，统一按 [\s_]+ 匹配
                        alias_pattern = re.escape(alias).replace('_', r'[\s_]+').replace(r'\ ', r'[\s_]+')
                        if not re.match(alias_pattern + r'(?!\w)', name_lower):
                            continue
                    elif alias not in name_lower:
                        continue

                    size = _size_scale(name_lower, conf.get("name", ""), display_qty)
                    if size is None:
                        continue
                    return conf, size
        return None

    def _apply_config_safeguard(self, item: dict[str, Any]) -> dict[str, Any]:
        match = self._match_config(item["name"], item.get("display_qty"))
        if match is None:
            return item

        matched_conf, (size_ratio, spec_applied) = match
        ratio = float(item.get("serving_ratio", 1.0))
        # 如果配置中有正式名称，则使用配置名称，否则保持用户输入
        official_name = matched_conf.get("name", item["name"])
        if spec_applied:
            # 规格已明确（250ml / 15g 这类），用它当分母重算，
            # 不能再套 per-100g 语义的 serving_ratio（否则 250ml 牛奶 = 450 kcal）。
            ratio = size_ratio
            if abs(size_ratio - 1.0) > 1e-9:
                # 规格真的被换算过，保留用户原本的规格名，
                # 避免出现「写着 300ml 却只有 150 kcal」这种自相矛盾的条目。
                official_name = item["name"]

        safe_item = item.copy()
        # 核心优化：如果匹配到配置，则强制执行数值校准，防止大模型幻觉
        safe_item["name"] = f"{official_name}"
        safe_item["calories"] = round(matched_conf.get("calories", 0) * ratio, 1)

        # 合并宏量和微量元素
        combined_nutrients = matched_conf.get("macros", {}).copy()
        if "micros" in matched_conf:
            combined_nutrients.update(matched_conf["micros"])

        safe_item["macros"] = {
            k: round(v * ratio, 1) for k, v in combined_nutrients.items()
        }
        logger.info("应用配置保护: {} -> {} (x{})", item["name"], safe_item["name"], round(ratio, 3))
        safe_item["_config_matched"] = True
        return safe_item

    # 合理性闸门阈值：USDA/AI 给出的单条数值超过这些线，基本可判定为误匹配。
    SANITY_MAX_KCAL = 1200.0
    SANITY_MACRO_TOLERANCE = 0.25
    # USDA 值超过 AI 估算的这个倍数 → 多半是「按 100g 语义命中大份量条目」
    SANITY_USDA_AI_RATIO = 1.5
    # 未注明克重却命中 >350 kcal/份 → 多半把「每 100g」当成了「1 份」
    SANITY_IMPLICIT_100G_KCAL = 350.0

    @staticmethod
    def _macro_energy_gap(calories: float | None, macros: dict[str, Any] | None) -> float | None:
        """宏量反推热量（4P+4C+9F）与标称热量的相对偏差。

        宏量缺失或全为 0 时返回 None（无法判断，交给闸门放行）。
        """
        if not calories or not macros:
            return None
        # ai_macros 可能是 Pydantic 模型而非 dict，无法取值时直接放行
        if not isinstance(macros, dict):
            return None
        try:
            protein = float(macros.get("protein") or 0)
            carbs = float(macros.get("carbs") or 0)
            fat = float(macros.get("fat") or 0)
        except (TypeError, ValueError):
            return None
        if protein <= 0 and carbs <= 0 and fat <= 0:
            return None
        estimated = 4 * protein + 4 * carbs + 9 * fat
        return abs(estimated - float(calories)) / max(float(calories), estimated)

    def _sanity_reject_reason(self, item: dict[str, Any]) -> str | None:
        """单条营养数据是否离谱；返回 None 表示通过。

        两类已知误匹配：USDA 按 100g 语义命中大份量条目（热量爆炸），
        以及热量与三大宏量互相对不上（如 440 kcal 配 44g 脂肪 + 10g 蛋白）。
        """
        calories = float(item.get("calories") or 0)
        if calories > self.SANITY_MAX_KCAL:
            return f"单条 {calories:.0f} kcal 超过 {self.SANITY_MAX_KCAL:.0f} kcal 上限"
        gap = self._macro_energy_gap(calories, item.get("macros"))
        if gap is not None and gap > self.SANITY_MACRO_TOLERANCE:
            return f"宏量反推热量与标称值偏差 {gap:.0%}"
        return None

    def _has_explicit_size(self, item: dict[str, Any]) -> bool:
        """这一条是否带真实规格（g / ml / oz / kg / l）。

        规格可能出现在两处：``name`` 里（dict 输入，AI 常把「100g 鸡胸肉」整个
        当名字传），或 ``display_qty`` 里（字符串输入被 ``_parse_quantity`` 剥出来）。
        两处都要看——只看 ``display_qty`` 会漏掉 dict 路径，而那才是主路径。
        """
        return (
            _size_spec(str(item.get("name") or "")) is not None
            or _size_spec(str(item.get("display_qty") or "")) is not None
        )

    def _implicit_100g_reason(self, item: dict[str, Any]) -> str | None:
        """未给克重、却命中 >350 kcal/份 的条目：多半把「每 100g」当成了「1 份」。

        用户写了 100g/ml 时 USDA 的 per-100g 换算是对的，不做判断。
        """
        if self._has_explicit_size(item):
            return None
        calories = float(item.get("calories") or 0)
        if calories > self.SANITY_IMPLICIT_100G_KCAL:
            return f"未注明克重，按 100g 命中 {calories:.0f} kcal/份，疑似份量错配"
        return None

    def _usda_overestimate_reason(self, usda_calories: float | None, ai_calories: float | None) -> str | None:
        """USDA 值远高于 AI 估算时的说明；不构成高估则返回 None。

        典型场景：用户说「小鸡腿 1 个」，USDA 按 100g 语义命中 440 kcal 的条目，
        而 AI 按「一个」估 115 kcal。倍数判定比绝对阈值更贴近这类错误。

        **给了真实规格时一律不判**：``100g 花生`` 的 USDA 567 kcal 是对的，AI 估
        300 只是低估，此时拿 AI 覆盖 USDA 会直接把正确值改错（实测踩到）。
        规格换算的权威性高于 AI 心算，所以这条闸门对带规格的输入完全让路。
        """
        if not usda_calories or not ai_calories or float(ai_calories) <= 0:
            return None
        ratio = float(usda_calories) / float(ai_calories)
        if ratio > self.SANITY_USDA_AI_RATIO:
            return f"USDA {float(usda_calories):.0f} kcal 是 AI 估算 {float(ai_calories):.0f} kcal 的 {ratio:.1f} 倍"
        return None

    def _parse_quantity(self, text: str) -> tuple[float, str, str]:
        """Parse quantity, unit, and food name from a string.

        Examples:
            '100g Chicken Breast' -> (1.0, '100g', 'Chicken Breast')
            '300ml Whole Milk'    -> (3.0, '300ml', 'Whole Milk')
            '1 Banana'            -> (1.0, '1', 'Banana')
            '300ml牛奶'            -> (3.0, '300ml', '牛奶')
        """
        match = re.match(r'^([\d\.]+)\s*(.*)$', text.strip())
        if match:
            qty_str, rest = match.groups()
            qty_f = float(qty_str)
            unit = ''
            name = rest.strip()

            KNOWN_UNITS = {'g', 'ml', 'oz', 'lb', 'kg', '个', '根', '片', '块', '份', '勺', '杯', 'cup', 'tsp', 'tbsp', 'serving', 'servings'}
            for u in sorted(KNOWN_UNITS, key=len, reverse=True):
                if rest.lower().startswith(u.lower()):
                    remain = rest[len(u):]
                    if remain == '' or remain.startswith(' ') or u.lower() in {'g', 'ml', 'oz', 'lb', 'kg'}:
                        unit = rest[:len(u)]
                        name = remain.strip()
                        break

            unit_lower = unit.lower()

            # 重量/容量单位 → 统一换算为"每100g"的 ratio
            if unit_lower == 'g' or unit_lower == 'ml':
                ratio = qty_f / 100.0
            elif unit_lower == 'oz':
                ratio = (qty_f * 28.35) / 100.0
            elif unit_lower == 'lb':
                ratio = (qty_f * 453.6) / 100.0
            elif unit_lower == 'kg':
                ratio = (qty_f * 1000) / 100.0
            else:
                ratio = qty_f

            return ratio, f"{qty_str}{unit}", name
        return 1.0, "1 serving", text



    def record_nutrition(self, date_str: str, meal_type: str, items: list[Any]) -> dict[str, Any]:
        self._ensure_token_valid()
        meal_map = {"breakfast": "Breakfast", "lunch": "Lunch", "dinner": "Dinner", "snack": "Snacks"}
        meal_name = meal_map.get(meal_type.lower(), "Snacks")

        # 预处理：将所有输入转为 Dict，并提取份量
        # AI 预填的 calories/macros 暂存到 ai_ 前缀字段，清空主字段让管线完整执行
        processed_items: list[dict[str, Any]] = []
        for raw in items:
            if isinstance(raw, str):
                ratio, display_qty, name = self._parse_quantity(raw)
                # 提取 AI 预填的热量值：支持 "(300 kcal, ...)" 和 "300kcal" 格式
                ai_cal = None
                ai_cal_match = re.search(r'\((\d+(?:\.\d+)?)\s*kcal\b', raw, re.IGNORECASE)
                if ai_cal_match:
                    ai_cal = float(ai_cal_match.group(1))
                else:
                    ai_cal_match = re.search(r'\b(\d+(?:\.\d+)?)\s*kcal\b', raw, re.IGNORECASE)
                    if ai_cal_match:
                        ai_cal = float(ai_cal_match.group(1))
                # 从名称中移除 AI 标注的热量信息（如 "(300 kcal, ...)" 或 " 450kcal"），避免干扰后续匹配
                name = re.sub(r'\s*\(\d+(?:\.\d+)?\s*kcal[^)]*\)', '', name, flags=re.IGNORECASE).strip()
                name = re.sub(r'\s+\d+(?:\.\d+)?\s*kcal\b', '', name, flags=re.IGNORECASE).strip()
                processed_items.append({
                    "name": name,
                    "serving_ratio": ratio,
                    "display_qty": display_qty,
                    "ai_calories": ai_cal
                })
            elif isinstance(raw, dict):
                # 处理客户端可能给键名加了引号的情况，如 {'"name"': 'Apple'}
                normalized = {k.strip('"').strip("'"): v for k, v in raw.items()}
                try:
                    validated = FoodItemModel(**normalized)
                    d = validated.model_dump(exclude_unset=True)
                    # 暂存 AI 预填值，让管线优先查配置和 USDA
                    if "calories" in d and d["calories"] is not None:
                        d["ai_calories"] = d.pop("calories")
                    if "macros" in d and d["macros"] is not None:
                        d["ai_macros"] = d.pop("macros")
                    processed_items.append(d)
                except Exception as e:
                    logger.error("AI 提供的字典未能通过 Pydantic 校验: {}", e)
                    raise ValueError(f"提供的食物字典校验失败，请检查必填项(name): {e}") from e
            else: # Pydantic Model
                processed_items.append(raw.model_dump() if hasattr(raw, 'model_dump') else raw)

        # --- 组合/包展开逻辑 ---
        expanded_items: list[dict[str, Any]] = []
        conf_data = self._load_config()
        combos = conf_data.get("meal_combos", {}).copy()
        combos.update(conf_data.get("routines", {}))

        for raw_item in processed_items:
            item_name_lower = raw_item["name"].lower()
            # 取「命中别名最长」的包，而不是先出现的包：泛化别名（如「补剂」）
            # 不能抢走更具体的「晚餐补剂」「睡前补剂」。
            matched_combo: dict[str, Any] | None = None
            matched_len = 0
            for combo_key, combo_conf in combos.items():
                aliases = [combo_key.lower(), combo_conf.get("name", "").lower()] + [a.lower() for a in combo_conf.get("aliases", [])]
                for alias in aliases:
                    if alias and alias in item_name_lower and len(alias) > matched_len:
                        matched_combo, matched_len = combo_conf, len(alias)

            if matched_combo is None:
                expanded_items.append(raw_item)
                continue

            logger.info("检测到组合/包匹配: {} -> 展开为 {} 项", raw_item["name"], len(matched_combo["items"]))
            ratio = float(raw_item.get("serving_ratio", 1.0))
            for c_item in matched_combo["items"]:
                new_item = c_item.copy()
                new_item["calories"] = round(new_item.get("calories", 0) * ratio, 1)
                if "macros" in new_item:
                    new_item["macros"] = {k: round(v * ratio, 1) for k, v in new_item["macros"].items()}
                if "micros" in new_item:
                    new_item.setdefault("macros", {})
                    for mk, mv in new_item["micros"].items():
                        new_item["macros"][mk] = round(mv * ratio, 1)
                # 组合/套餐里的数值是用户手写定稿：打包成 _from_combo 标记，
                # 由 Level 0 直接采用，配置层只在缺值时才兜底。
                new_item["_from_combo"] = {
                    "name": new_item["name"],
                    "calories": new_item["calories"] or None,
                    "macros": dict(new_item["macros"]) if new_item.get("macros") else None,
                    "ratio": ratio,
                }
                expanded_items.append(new_item)

        results = []
        processed_items = []
        written_items: list[dict[str, Any]] = []
        # 组合/套餐声明值与本地配置不一致的记录（只告警，不覆盖）
        config_conflicts: list[dict[str, Any]] = []
        # 未匹配且名称含中文的条目：USDA 只索引英文，需要提示改英文名重录
        non_english_misses: list[str] = []
        # 通过合理性闸门失败、但仍被写入的条目（营养数据自相矛盾）
        suspect_items: list[str] = []
        # USDA 命中条目的生熟口径提示（只提示，不换算）
        usda_state_hints: list[str] = []
        # 同餐次重名提示：历史基线零额外请求；本批内部另用最终解析名去重。
        same_meal_before: set[str] = set()
        same_meal_duplicates: list[str] = []
        batch_names: set[str] = set()
        batch_duplicates: list[str] = []
        # 写入前基线：仅用于 5xx/超时后判断「是否已落库」，避免重试造成双计
        diary_snapshot = self._diary_entries_snapshot(date_str)
        if diary_snapshot:
            same_meal_before = {
                _normalize_entry_name(name).casefold()
                for snap_meal, name in diary_snapshot
                if snap_meal == meal_name
            }

        def _verify_written(item_name: str) -> bool:
            return self._verify_item_written(date_str, meal_name, item_name, diary_snapshot)

        for raw_item in expanded_items:
            # 提取 AI 暂存值
            ai_calories = raw_item.pop("ai_calories", None)
            ai_macros = raw_item.pop("ai_macros", None)
            # 提取组合/套餐声明值（用户手写定稿）
            declared = raw_item.pop("_from_combo", None)
            declared_name = raw_item["name"]
            # USDA 命中信息：只在数值真正被采用时报告
            usda_match: dict[str, Any] | None = None

            # Level 1: 本地配置 (supplements_config.yaml) — 始终执行，优先级最高
            item = self._apply_config_safeguard(raw_item)
            config_matched = item.get("_config_matched", False)

            # Level 0: 组合/套餐声明值 — 用户显式写下的数值优先于系统推算。
            # 套餐是用户精心设置的，不能被配置层的单项值悄悄改写；
            # 两者不一致时记一条告警，让用户自己决定改哪一边。
            if declared and declared["calories"]:
                ratio = float(declared.get("ratio") or 1.0)
                config_calories = float(item.get("calories") or 0) * ratio
                if config_matched and abs(config_calories - float(declared["calories"])) >= 1:
                    config_conflicts.append({
                        "name": declared_name,
                        "declared": float(declared["calories"]),
                        "config": config_calories,
                        "config_name": item.get("name", ""),
                    })
                # 名字取信息量更大的那个：组合里写的名字往往更口语
                # （「煎鸡蛋」优于「Fried Egg」），配置里的正式名往往更完整
                # （「Fish Oil (Swisse 无腥味野生鱼油 1粒 - EPA 180 / DHA 120)」
                # 优于「鱼油」）。无条件保留原名会让后者退化成「鱼油」，
                # MFP 里看不出几粒、什么产品。
                if len(declared_name) > len(item.get("name", "")):
                    item["name"] = declared_name
                item["calories"] = float(declared["calories"])
                # 声明值自带 macros 时整份采用；没带就置空，避免把配置的宏量
                # 按另一个热量口径塞进来（宁可缺，不可错）。
                item["macros"] = dict(declared["macros"]) if declared["macros"] else {}

            # Level 2: USDA 数据库 — 配置未命中时执行
            if not config_matched and (item.get("calories") is None or item.get("calories", 0) == 0):
                name_for_search = item["name"]
                logger.info("Level 2 | 本地未匹配，尝试 USDA 搜索: {}", name_for_search)
                try:
                    usda_results = self.usda.search(name_for_search, page_size=1)
                    if usda_results:
                        top = usda_results[0]
                        ratio = float(item.get("serving_ratio", 1.0))
                        item["calories"] = round(top["calories_per_100g"] * ratio, 1)
                        item["macros"] = {k: round(v * ratio, 1) for k, v in top["macros_per_100g"].items()}
                        usda_match = {"name": top["name"], "state": top.get("state") or "unknown"}
                        logger.info("Level 2 | USDA 匹配成功: {} ({} kcal)", top["name"], item["calories"])
                except Exception as e:
                    logger.warning("Level 2 | USDA 搜索异常: {}", e)

            # Level 2.5: 合理性闸门 — USDA 只按名称取 top-1，不做语义校验，
            # 常把「小鸡腿」匹配成 440 kcal / 44g 脂肪之类的条目。命中可疑值时：
            # 有 AI 估算就退回 AI；没有就照写但标记可疑并在返回里告警（不静默）。
            # 配置命中与套餐声明值不受此限——那是用户自己定的数。
            if not config_matched and not declared and item.get("calories"):
                reason = self._sanity_reject_reason(item)
                if not reason:
                    reason = self._implicit_100g_reason(item)
                # 带真实规格（100g / 250ml …）时不让 AI 估算推翻 USDA——
                # per-100g 换算比 AI 心算可靠，否则「100g 鸡胸肉」会被估低三成。
                if not reason and ai_calories and not self._has_explicit_size(item):
                    reason = self._usda_overestimate_reason(item.get("calories"), ai_calories)
                if reason:
                    if ai_calories:
                        logger.warning(
                            'Level 2.5 | USDA 结果不可信，改用 AI 估算: "{}" — {}',
                            item["name"], reason,
                        )
                        item["calories"] = None
                        item["macros"] = {}
                        usda_match = None
                    else:
                        logger.warning(
                            'Level 2.5 | ⚠️ 营养数据自相矛盾，请核对: "{}" — {}',
                            item["name"], reason,
                        )
                        item["_suspect"] = reason
                        suspect_items.append(f'{item["name"]}（{reason}）')

            # Level 3: AI 预填值 — 配置和 USDA 都未命中时，使用 AI 估算作为 fallback
            if (item.get("calories") is None or item.get("calories", 0) == 0) and ai_calories:
                item["calories"] = ai_calories
                if ai_macros:
                    # ai_macros 可能是 NutritionModel dict，需要提取有效字段
                    if isinstance(ai_macros, dict):
                        item["macros"] = {k: v for k, v in ai_macros.items() if v is not None}
                    else:
                        item["macros"] = ai_macros
                logger.info("Level 3 | 使用 AI 估算数据: {} ({} kcal)", item["name"], ai_calories)

            # Level 3.5: AI 估算同样过闸门，只告警不降级（已无更可信来源）
            if (
                ai_calories
                and not config_matched
                and not item.get("_suspect")
                and not item.get("_unmatched")
                and item.get("calories") == ai_calories
            ):
                reason = self._sanity_reject_reason(item)
                if reason:
                    logger.warning(
                        'Level 3.5 | ⚠️ AI 估算自相矛盾，请核对: "{}" — {}',
                        item["name"], reason,
                    )
                    item["_suspect"] = reason
                    suspect_items.append(f'{item["name"]}（{reason}，AI 估算）')

            # Level 4: 兜底 — 所有数据源均未命中，标记警告
            if item.get("calories") is None or item.get("calories", 0) == 0:
                item["calories"] = 0
                item.setdefault("macros", {})
                if config_matched:
                    # 配置命中且配置值本身就是 0 kcal（胶囊/片剂类补剂很常见），
                    # 这是正常结果，不是「未匹配」——否则每天都会刷一堆假告警，
                    # 把真正的未匹配淹掉。
                    logger.info('Level 4 | "{}" 配置命中且为 0 kcal，按 0 录入', item["name"])
                else:
                    logger.warning('Level 4 | ⚠️ "{}" 未匹配到任何营养数据，将以 0 kcal 录入', item["name"])
                    item["_unmatched"] = True
                    if any(ord(c) > 127 for c in item["name"]):
                        non_english_misses.append(item["name"])
            if "macros" not in item:
                item["macros"] = {}

            # 历史同餐次和本批内部重名都只提示、不拦（两份可能是真实需求）。
            # 必须在配置/别名解析后取名字，「苹果」与「Apple」才能识别为同一项。
            normalized_name = _normalize_entry_name(item["name"]).casefold()
            if same_meal_before and normalized_name in same_meal_before:
                same_meal_duplicates.append(item["name"])
            if normalized_name in batch_names:
                batch_duplicates.append(item["name"])
            else:
                batch_names.add(normalized_name)

            processed_items.append(item)

            try:
                time.sleep(0.5)
                self._write_food_entry(date_str, meal_name, item, verify=partial(_verify_written, item["name"]))
                if diary_snapshot is not None:
                    diary_snapshot.append((meal_name, item["name"]))
                written_items.append(item)
                entry: dict[str, Any] = {
                    "name": item["name"],
                    "calories": item["calories"],
                    "unmatched": item.get("_unmatched", False),
                    "status": "ok",
                }
                if usda_match:
                    entry["usda_match"] = usda_match
                    if usda_match["state"] in ("raw", "cooked"):
                        state_label = "熟重" if usda_match["state"] == "cooked" else "生重"
                        usda_state_hints.append(
                            f'「{item["name"]}」命中 "{usda_match["name"]}"（{state_label} {usda_match["state"]}）'
                        )
                results.append(entry)
                logger.info('成功录入: "{name}" ({cal} kcal)', name=item["name"], cal=item["calories"])
            except requests.exceptions.HTTPError as he:
                err_detail = he.response.text if hasattr(he, 'response') and he.response is not None else str(he)
                logger.error('API 拒绝了 "{name}" 的请求: {error}', name=item["name"], error=err_detail)
                entry = {
                    "name": item["name"],
                    "calories": item["calories"],
                    "unmatched": item.get("_unmatched", False),
                    "status": "error",
                    "error": err_detail,
                }
                if usda_match:
                    entry["usda_match"] = usda_match
                results.append(entry)
            except Exception as e:
                logger.error('录入 "{name}" 失败: {error}', name=item["name"], error=e)
                entry = {
                    "name": item["name"],
                    "calories": item["calories"],
                    "unmatched": item.get("_unmatched", False),
                    "status": "error",
                    "error": str(e),
                }
                if usda_match:
                    entry["usda_match"] = usda_match
                results.append(entry)

        # --- 本地高保真日志记录：只记真正写进 MFP 的条目，失败项不能污染趋势 ---
        self._log_to_local_journal(date_str, meal_name, written_items)

        unmatched = [r["name"] for r in results if r.get("unmatched")]
        result = {"status": "ok", "count": len(results), "results": results}
        warnings: list[str] = []
        if unmatched:
            warnings.append(f'⚠️ 以下食物未匹配到营养数据，以 0 kcal 录入: {", ".join(unmatched)}')
        if non_english_misses:
            warnings.append(
                f'💡 其中含中文名的 {len(non_english_misses)} 条 USDA 检索不到'
                f'（中文词表只覆盖常见食材）：请改用英文名重录，'
                f'如 "Oats" / "Chicken breast" / "Avocado"；'
                f'或把该食物加到 supplements_config.yaml 作为配置锚点。'
            )
        if suspect_items:
            warnings.append(
                f'⚠️ 以下条目的营养数据自相矛盾（热量与宏量对不上，或单条热量异常高），'
                f'已照写但请核对: {"; ".join(suspect_items)}。'
                f'修正办法：用 delete_entry 删掉后按实测值重录，'
                f'或把该食物加到 supplements_config.yaml 作为配置锚点。'
            )
        if usda_state_hints:
            warnings.append(
                "⚠️ USDA 口径提示: " + "；".join(usda_state_hints)
                + "。生熟混算误差大，请核对；生重/熟重请按对应条目重录或自行换算。"
            )
        if same_meal_duplicates:
            label = _DISPLAY_LABEL.get(meal_name, meal_name)
            warnings.append(
                f'ℹ️ {label}今天已有同名条目，本次仍写入：{", ".join(same_meal_duplicates)}。'
                f'若是重复执行，请用 delete_entry 删掉多出来的那条。'
            )
        if batch_duplicates:
            warnings.append(
                f'⚠️ 本次录入中有重复条目，仍全部写入：{", ".join(batch_duplicates)}。'
                f'若不是有意吃多份，请用 delete_entry 删掉多出来的条目。'
            )
        for conflict in config_conflicts:
            warnings.append(
                f'ℹ️ 「{conflict["name"]}」按套餐声明值 {conflict["declared"]:g} kcal 记录，'
                f'本地配置「{conflict["config_name"]}」为 {conflict["config"]:g} kcal。'
                f'已保留套餐值；若配置才是对的，请更新 supplements_config.yaml 或该套餐。'
            )
        if warnings:
            result["warnings"] = warnings
        return result

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=4), retry=retry_if_exception(is_server_error))
    def get_my_meals(self) -> list[dict[str, Any]]:
        """
        读取 MFP 服务端的自定义套餐（My Meals）。

        该接口走网页 session cookie 认证（Bearer token 无对应 scope）。
        返回规范化结构：meal_id / name / food_count / totals / foods。
        """
        response = self.session.get(self.MEALS_URL, headers={"Accept": "application/json"})
        response.raise_for_status()
        raw_meals = response.json()

        meals: list[dict[str, Any]] = []
        for raw in raw_meals:
            foods = raw.get("foods", []) or []
            totals = {
                "calories": round(sum(float(f.get("calories") or 0) for f in foods), 1),
                "protein": round(sum(float(f.get("protein") or 0) for f in foods), 1),
                "carbs": round(sum(float(f.get("carbs") or 0) for f in foods), 1),
                "fat": round(sum(float(f.get("fat") or 0) for f in foods), 1),
            }
            meals.append({
                "meal_id": raw.get("meal_id"),
                "name": raw.get("description", ""),
                "food_count": len(foods),
                "totals": totals,
                "foods": foods,
            })
        return meals

    def _resolve_meal(self, meals: list[dict[str, Any]], meal_ref: int | str) -> dict[str, Any]:
        """
        把 meal_id 或套餐名称解析为唯一套餐。

        匹配顺序：数字 ID → 名称精确（大小写/空白不敏感）→ 唯一子串包含 →
        名称模糊（difflib）。歧义（多个候选）时抛出错误并列出候选，绝不猜测。
        """
        # 1) 数字 ID（int 或纯数字字符串）精确匹配
        target = next((m for m in meals if str(m.get("meal_id")) == str(meal_ref)), None)
        if target is not None:
            return target

        if isinstance(meal_ref, str):
            needle = meal_ref.strip().lower()

            # 2) 名称精确匹配
            exact = [m for m in meals if m["name"].strip().lower() == needle]
            if len(exact) == 1:
                return exact[0]
            if len(exact) > 1:
                return self._ambiguous(meal_ref, exact)

            # 3) 唯一子串包含（如 "Ciabatta" → "Ham & Egg Avo Ciabatta"）
            contained = [m for m in meals if needle and needle in m["name"].strip().lower()]
            if len(contained) == 1:
                return contained[0]
            if len(contained) > 1:
                return self._ambiguous(meal_ref, contained)

            # 4) 名称模糊匹配（容忍拼写差异与部分词重叠）
            scored = [
                (difflib.SequenceMatcher(None, needle, m["name"].strip().lower()).ratio(), m)
                for m in meals
            ]
            best = max((s for s, _ in scored), default=0.0)
            if best >= 0.6:
                candidates = [m for s, m in scored if s >= max(0.6, best - 0.15)]
                if len(candidates) == 1:
                    return candidates[0]
                return self._ambiguous(meal_ref, candidates)

        available = ", ".join(f"{m['name']}(id={m['meal_id']})" for m in meals) or "无"
        raise ValueError(f"未找到套餐「{meal_ref}」。当前可用套餐: {available}")

    @staticmethod
    def _ambiguous(meal_ref: int | str, candidates: list[dict[str, Any]]) -> dict[str, Any]:
        listed = ", ".join(
            f"{m['name']}(id={m['meal_id']}, {m['totals']['calories']:.0f} kcal)" for m in candidates
        )
        raise ValueError(f"「{meal_ref}」匹配到多个套餐: {listed}。请用 meal_id 指定。")

    def _cached_meals(self, ttl: float = 120.0) -> list[dict[str, Any]]:
        """带 TTL 的套餐列表缓存。

        record_nutrition 每次写入都要做一次套餐名探测，不能每次都打网络。
        TTL 取 120s：够挡住同一轮对话里的连续调用，又不至于让新建的套餐
        长时间看不见（record_meal 自己不走缓存，仍然实时拉取）。
        """
        cached = getattr(self, "_meals_cache", None)
        now = time.time()
        if cached and now - cached[0] < ttl:
            return cached[1]
        meals = self.get_my_meals()
        self._meals_cache = (now, meals)
        return meals

    def _saved_meal_ref(self, item: Any, meals: list[dict[str, Any]]) -> dict[str, Any] | None:
        """判断单条输入是不是在引用某个 MFP 套餐；是则返回该套餐。

        只认两种情况，且都要求套餐名方向为「套餐名 ⊂ 输入」：

        1. **精确**：输入（或剥掉数量后的名字）与套餐名完全相同。
           `1份 牛奶蛋白粉` 也算，因为 _parse_quantity 剥出了 `牛奶蛋白粉`。
        2. **包含**：套餐名出现在更长的输入里，如 `牛奶蛋白粉套餐`。

        两条护栏：
        - 带真实规格（ml/g/kg/oz/l）的输入直接放弃——`250ml 牛奶` 是在称重，
          不是在引用名为「牛奶」的套餐，否则刚修好的规格折算又被绕回去。
        - 反向包含（输入 ⊂ 套餐名）不算——`Milk` 不能命中 `Milk Oatmeal`。
        """
        texts: list[str] = []
        if isinstance(item, str):
            if _size_spec(item) is not None:
                return None
            texts.append(item)
            _, _, parsed_name = self._parse_quantity(item)
            if parsed_name and parsed_name != item:
                texts.append(parsed_name)
        elif isinstance(item, dict):
            name = item.get("name")
            if isinstance(name, str) and name:
                texts.append(name)
        else:
            return None

        normalized = [_normalize_meal_name(t) for t in texts]
        normalized = [n for n in normalized if n]
        if not normalized:
            return None

        for needle in normalized:
            exact = [m for m in meals if _normalize_meal_name(m["name"]) == needle]
            if len(exact) == 1:
                return exact[0]

        for needle in normalized:
            contained = [
                m for m in meals
                if (mn := _normalize_meal_name(m["name"])) and mn != needle and mn in needle
            ]
            if not contained:
                continue
            longest = max(len(_normalize_meal_name(m["name"])) for m in contained)
            best = [m for m in contained if len(_normalize_meal_name(m["name"])) == longest]
            if len(best) == 1:
                return best[0]
        return None

    def split_saved_meal_refs(
        self, items: list[Any]
    ) -> tuple[list[dict[str, Any]], list[Any], list[str]]:
        """把输入拆成「引用套餐的」与「普通食物」两部分。

        返回 ``(要按套餐写入的 meal 列表, 走普通管线的 items, 提示信息)``。
        套餐列表读不到时全部按普通食物处理——**探测失败绝不能挡住写入**。
        """
        try:
            meals = self._cached_meals()
        except Exception as exc:
            logger.warning("套餐名探测跳过（读取套餐列表失败）: {}", exc)
            return [], list(items), []

        if not isinstance(meals, list) or not meals:
            return [], list(items), []

        meal_hits: list[dict[str, Any]] = []
        plain: list[Any] = []
        notes: list[str] = []
        for item in items:
            meal = self._saved_meal_ref(item, meals)
            if meal is None:
                plain.append(item)
            elif any(m["meal_id"] == meal["meal_id"] for m in meal_hits):
                notes.append(f"ℹ️ 「{meal['name']}」重复出现，只按套餐写一次。")
            else:
                meal_hits.append(meal)
        return meal_hits, plain, notes

    def record_meal(self, date_str: str, meal_type: str, meal_ref: int | str) -> dict[str, Any]:
        """
        把 MFP 自定义套餐整体写入某一餐。

        v2 日记不接受 meal 类型条目（400 Unrecognized diary entry type），
        因此按套餐自带数值把每项食物展开为独立 food_entry，与网页端
        "整份加入日记" 的落地效果一致。套餐数值优先，不经配置/USDA 管线。

        meal_ref 可传 meal_id（list_my_meals 获取）或套餐名称（精确/模糊匹配）。
        """
        self._ensure_token_valid()
        meals = self.get_my_meals()
        meal = self._resolve_meal(meals, meal_ref)
        return self._write_resolved_meal(date_str, meal_type, meal)

    def _write_resolved_meal(
        self, date_str: str, meal_type: str, meal: dict[str, Any]
    ) -> dict[str, Any]:
        """写入一个已经解析好的套餐（供 record_meal 与套餐名探测共用，免二次拉列表）。"""
        self._ensure_token_valid()
        meal_map = {"breakfast": "Breakfast", "lunch": "Lunch", "dinner": "Dinner", "snack": "Snacks"}
        meal_name = meal_map.get(meal_type.lower(), "Snacks")

        foods = meal.get("foods", [])
        if not foods:
            raise ValueError(f"套餐「{meal['name']}」没有任何食物，无法写入。")

        # 整组撤销用的标记：一次 record_meal = 一个 group
        group_id: str | None = f"{date_str}-{meal.get('meal_id')}-{time.time_ns() // 1_000_000}"

        items: list[dict[str, Any]] = []
        results = []
        # 写入前基线：仅用于 5xx/超时后判断「是否已落库」，避免重试造成双计
        diary_snapshot = self._diary_entries_snapshot(date_str)
        for food in foods:
            item = {
                "name": food.get("description") or "未命名食物",
                "calories": float(food.get("calories") or 0),
                "macros": {
                    k: float(food[k])
                    for k in ("protein", "carbs", "fat", "sodium", "sugar")
                    if food.get(k) is not None
                },
                "source_meal": meal["name"],
            }
            items.append(item)

            try:
                time.sleep(0.5)
                self._write_food_entry(
                    date_str,
                    meal_name,
                    item,
                    verify=partial(
                        self._verify_item_written, date_str, meal_name, item["name"], diary_snapshot
                    ),
                )
                results.append({"name": item["name"], "calories": item["calories"], "status": "ok"})
                logger.info('套餐录入: "{name}" ({cal} kcal)', name=item["name"], cal=item["calories"])
            except requests.exceptions.HTTPError as he:
                err_detail = he.response.text if hasattr(he, 'response') and he.response is not None else str(he)
                logger.error('套餐内 "{name}" 被 API 拒绝: {error}', name=item["name"], error=err_detail)
                results.append({"name": item["name"], "calories": item["calories"], "status": "error", "error": err_detail})
            except Exception as e:
                logger.error('套餐内 "{name}" 录入失败: {error}', name=item["name"], error=e)
                results.append({"name": item["name"], "calories": item["calories"], "status": "error", "error": str(e)})

        # 只记真正写进 MFP 的条目，失败项不能污染趋势/撤销范围
        written_items = [item for item, r in zip(items, results, strict=True) if r["status"] == "ok"]
        if written_items:
            self._log_to_local_journal(date_str, meal_name, written_items, group_id=group_id)
        else:
            group_id = None

        failed = [r["name"] for r in results if r["status"] == "error"]
        result = {
            "status": "ok" if not failed else "partial",
            "meal": meal["name"],
            "meal_id": meal.get("meal_id"),
            "group_id": group_id,
            "count": len(results),
            "totals": meal["totals"],
        }
        if failed:
            result["warnings"] = [f'⚠️ 以下食物写入失败: {", ".join(failed)}']
        return result

    def record_daily_supplements(
        self,
        date_str: str,
        include_workout: bool = False,
        skip: list[str] | None = None,
        dry_run: bool = False,
        force: bool = False,
        segments: list[str] | None = None,
    ) -> str:
        """把当日补剂按餐次一次记完（晨补 / 晚餐 / 睡前 / 可选训练包）。

        ``segments`` 只写指定段（定时任务按作息逐段调用时用）；None 写全部。
        """
        routines = self._load_config().get("routines", {})
        if not routines:
            return "错误: 配置里没有任何 routine，无法记录全天补剂。"

        only, segment_error = _resolve_segments(segments)
        if segment_error:
            return f"错误: {segment_error}"
        # 显式点了训练包就不再要求 include_workout
        if only and "workout_stack" in only:
            include_workout = True

        resolved: dict[str, str] = {}

        def resolve(name: str) -> str:
            if name not in resolved:
                resolved[name] = self._apply_config_safeguard({"name": name}).get("name", name)
            return resolved[name]

        logged: set[tuple[str, str]] = set()
        logged_anywhere: dict[str, str] = {}
        if not force:
            for record in self._read_journal():
                if record.get("date") != date_str:
                    continue
                meal_name = record.get("meal_name", "")
                for item in record.get("items", []):
                    name = item.get("name", "")
                    logged.add((meal_name, name))
                    logged_anywhere.setdefault(name, meal_name)

        plan = plan_daily_supplements(
            routines,
            resolve=resolve,
            include_workout=include_workout,
            skip=skip,
            logged=logged,
            logged_anywhere=logged_anywhere,
            force=force,
            only=only,
        )
        segments_plan = plan["segments"]
        total = sum(len(segment["items"]) for segment in segments_plan)

        # 指定了段就用「晨补」这类段名做标题，全天模式才叫「全天补剂」
        if only:
            scope = "、".join(
                _SEGMENT_LABELS.get(key, key)
                for key, _ in DAILY_SUPPLEMENT_SEGMENTS + EXTRA_SUPPLEMENT_SEGMENTS
                if key in only
            )
        else:
            scope = "全天补剂"

        if dry_run:
            lines = [f"🔍 预览（未写入）{date_str} {scope}：{total} 条"]
            for segment in segments_plan:
                label = _MEAL_LABEL[segment["meal_type"]]
                names = "、".join(item["name"] for item in segment["items"])
                lines.append(f"- {label}：{names}")
        else:
            lines = [f"✅ {scope}已写入 {date_str}：{total} 条"]
            failures = 0
            for segment in segments_plan:
                label = _MEAL_LABEL[segment["meal_type"]]
                names = "、".join(item["name"] for item in segment["items"])
                try:
                    result = self.record_nutrition(date_str, segment["meal_type"], segment["items"])
                    lines.append(f"- {label}：{names}（{result.get('count', len(segment['items']))} 条）")
                    for warning in result.get("warnings", []) or []:
                        lines.append(f"  {warning}")
                except Exception as exc:
                    failures += 1
                    lines.append(f"- {label}：❌ {exc}")
            if failures:
                lines.append(f"⚠️ {failures} 段写入失败；重跑本命令时会跳过已成功的段。")

        if total == 0:
            lines.append("今天没有需要新写入的条目（都已记录或已跳过）。")
        if plan["skipped_by_user"]:
            lines.append(f"跳过（你指定）：{'、'.join(plan['skipped_by_user'])}")
        if plan["skipped_logged"]:
            lines.append(f"跳过（今天已记）：{'、'.join(plan['skipped_logged'])}")
        if plan["skipped_cross_meal"]:
            lines.append(f"跳过（今天已在其他餐次记过）：{'、'.join(plan['skipped_cross_meal'])}")
            lines.append("  这类每日恒量条目重复记会让总量翻倍；确需再记一次请加 force=true。")
        return "\n".join(lines)

    def _read_journal(self) -> list[dict[str, Any]]:
        """读取本地日志；文件缺失或损坏时返回空列表（调用方按「无记录」处理）。"""
        if not os.path.exists(self.JOURNAL_FILE):
            return []
        try:
            with open(self.JOURNAL_FILE, encoding="utf-8") as f:
                data = json.load(f)
        except Exception as exc:
            logger.error("读取本地日志失败: {}", exc)
            return []
        return data if isinstance(data, list) else []

    def _write_journal(self, journal: list[dict[str, Any]]) -> bool:
        """原子写回本地日志（tempfile + os.replace）。"""
        temp_name = ""
        try:
            directory = os.path.dirname(self.JOURNAL_FILE) or "."
            with tempfile.NamedTemporaryFile('w', delete=False, dir=directory, encoding="utf-8") as tf:
                json.dump(journal, tf, indent=2, ensure_ascii=False)
                temp_name = tf.name
            os.replace(temp_name, self.JOURNAL_FILE)
            return True
        except Exception as exc:
            logger.error("写回本地日志失败: {}", exc)
            if temp_name and os.path.exists(temp_name):
                os.remove(temp_name)
            return False

    def _journal_groups(self, date_str: str) -> list[dict[str, Any]]:
        """列出某日 record_meal 写入的套餐组（journal 里带 group_id 的条目）。"""
        groups: list[dict[str, Any]] = []
        for entry in self._read_journal():
            if entry.get("date") != date_str or not entry.get("group_id"):
                continue
            items = entry.get("items") or []
            groups.append({
                "group_id": entry["group_id"],
                "meal_name": entry.get("meal_name"),
                "timestamp": entry.get("timestamp"),
                "meal": (items[0].get("source_meal") if items else None),
                "items": [i.get("name") for i in items if i.get("name")],
            })
        return groups

    def remove_journal_group(self, date_str: str, group_id: str) -> bool:
        """从 journal 移除一个套餐组；找不到时返回 False。"""
        # 与 _remove_from_journal 同理：「读 → 过滤 → 写」不加锁会把并发写入的条目抹掉。
        with _file_lock(self.JOURNAL_FILE + ".lock"):
            journal = self._read_journal()
            kept = [
                e for e in journal
                if not (e.get("date") == date_str and e.get("group_id") == group_id)
            ]
            if len(kept) == len(journal):
                return False
            return self._write_journal(kept)

    def _remove_from_journal(self, date_str: str, meal_name: str, item_name: str) -> int:
        """
        从本地高保真日志中删除一条已从 MFP 移除的食物。

        只删除最后一个匹配项（同日期 + 同餐次 + 同名字），删空的日志条目整体移除。
        返回实际删除的条数，供调用方提示。

        名字比对前会先剥掉网页端加的品牌前缀与份量后缀（见 ``_normalize_entry_name``），
        并忽略大小写——否则 ``Auto_Nutrition - Whey Protein, 1 serving(s)`` 永远
        匹配不上 journal 里的 ``Whey Protein``。
        """
        target = _normalize_entry_name(item_name).casefold()
        if not target:
            return 0
        # 「读 → 删 → 写」必须整体加锁：否则删除期间别的进程刚写入的记录会被
        # 这份旧快照整份覆盖掉（删除反而变成丢数据的放大器）。
        with _file_lock(self.JOURNAL_FILE + ".lock"):
            journal = self._read_journal()

            removed = 0
            for entry in reversed(journal):
                if entry.get("date") != date_str or entry.get("meal_name") != meal_name:
                    continue
                for item in reversed(entry.get("items", [])):
                    if _normalize_entry_name(item.get("name", "")).casefold() == target:
                        entry["items"].remove(item)
                        removed = 1
                        break
                if removed:
                    break

            if not removed:
                return 0

            journal = [e for e in journal if e.get("items")]
            if not self._write_journal(journal):
                logger.error("本地日志同步删除失败，跳过同步: {} / {}", meal_name, item_name)
                return 0
            logger.info("本地日志已同步删除: {} / {}", meal_name, item_name)
            return removed

    def _archive_journal_entries(self, entries: list[dict[str, Any]]) -> bool:
        """把超出保留窗口的旧记录追加到归档文件，返回是否成功。

        归档失败时返回 False，调用方保留原日志（宁可文件大，不可丢数据）。
        归档路径跟随 JOURNAL_FILE 所在目录，测试改 JOURNAL_FILE 时自动隔离。
        条目内容指纹提供幂等性：归档成功但 journal 写失败后，重试不会重复追加。
        """
        if not entries:
            return True
        archive_file = self.JOURNAL_ARCHIVE_FILE
        journal_dir = os.path.dirname(os.path.abspath(self.JOURNAL_FILE)) or "."
        if os.path.dirname(os.path.abspath(archive_file)) != journal_dir:
            archive_file = os.path.join(journal_dir, os.path.basename(archive_file))

        archive: list[dict[str, Any]] = []
        # 归档同样是「读 → 追加 → 写」，并发下会互相覆盖，必须单独加锁。
        # 锁序固定为 journal → archive（只有 _log_to_local_journal 会进到这里），
        # 不存在反向获取，不会死锁。
        with _file_lock(archive_file + ".lock"):
            if os.path.exists(archive_file):
                try:
                    with open(archive_file, encoding="utf-8") as f:
                        loaded = json.load(f)
                    archive = loaded if isinstance(loaded, list) else []
                except Exception as exc:
                    logger.error("读取日志归档失败（本次不归档，保留原日志）: {}", exc)
                    return False

            # 归档成功但 journal 写失败后重试会重复送同一批 entries，
            # 按内容指纹幂等，避免同一批旧记录被反复追加。
            def fingerprint(entry: dict[str, Any]) -> str:
                return json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

            archived = {fingerprint(entry) for entry in archive}
            new_entries = [entry for entry in entries if fingerprint(entry) not in archived]
            if not new_entries:
                logger.info("日志归档: {} 条均已存在，跳过重复写入", len(entries))
                return True

            archive.extend(new_entries)
            temp_name = ""
            try:
                with tempfile.NamedTemporaryFile('w', delete=False, dir=os.path.dirname(archive_file) or ".", encoding="utf-8") as tf:
                    json.dump(archive, tf, indent=2, ensure_ascii=False)
                    temp_name = tf.name
                os.replace(temp_name, archive_file)
                logger.info("日志归档: {} 条转存 {}（累计 {} 条）", len(new_entries), os.path.basename(archive_file), len(archive))
                return True
            except Exception as exc:
                logger.error("写日志归档失败（本次不归档，保留原日志）: {}", exc)
                if temp_name and os.path.exists(temp_name):
                    os.remove(temp_name)
                return False

    def _log_to_local_journal(
        self,
        date_str: str,
        meal_name: str,
        items: list[dict[str, Any]],
        group_id: str | None = None,
    ) -> None:
        """
        在本地保存完整的营养数据副本，包括 MFP 不支持的微量元素。
        采用原子写入（tempfile + os.replace）机制防崩溃。
        写入前自动清理内部字段和 None 值以节省空间。

        group_id 仅 record_meal 使用：一次套餐写入 = 一组，供整组撤销定位。

        并发保护：整个「读 → append → 归档 → 写」包在文件锁里。原子替换只保证
        文件不损坏，不保证不丢更新——两个进程同时读同一份快照、各自 append、
        各自替换，后写的会把先写的整份抹掉。journal 丢了补剂记录还会连带让
        幂等检查误判「今天没记过」，下一次定时任务就重复写入 MFP。
        """
        try:
            with _file_lock(self.JOURNAL_FILE + ".lock"):
                journal = self._read_journal()

                # 清理 items：去掉内部字段和 None 值
                def _clean_item(item: dict[str, Any]) -> dict[str, Any]:
                    cleaned = {}
                    for k, v in item.items():
                        if k.startswith("_"):
                            continue
                        if v is None:
                            continue
                        if isinstance(v, dict):
                            v = {sk: sv for sk, sv in v.items() if sv is not None}
                            if not v:
                                continue
                        cleaned[k] = v
                    return cleaned

                # 日志条目结构
                entry = {
                    "timestamp": datetime.now().isoformat(),
                    "date": date_str,
                    "meal_name": meal_name,
                    "items": [_clean_item(it) for it in items]
                }
                if group_id:
                    entry["group_id"] = group_id
                journal.append(entry)

                # 超出保留窗口的旧记录转存归档，不丢弃（趋势分析需要完整历史）
                if len(journal) > self._JOURNAL_MAX_ENTRIES:
                    overflow = journal[:-self._JOURNAL_MAX_ENTRIES]
                    if self._archive_journal_entries(overflow):
                        journal = journal[-self._JOURNAL_MAX_ENTRIES:]
                    else:
                        logger.warning("归档失败，保留全部 {} 条（本次不截断）", len(journal))

                if not self._write_journal(journal):
                    logger.error("本地日志原子录入失败: 写回失败")
                    return
                logger.info("本地高保真日志已原子录入 ({}, {} items)", len(items), len(json.dumps(entry, ensure_ascii=False)))
        except Exception as e:
            logger.error("本地日志原子录入失败: {}", e)

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=4), retry=retry_if_exception(is_server_error))
    def get_food_entries_from_html(self, date_str: str) -> list:
        """
        从 MFP 网页端 HTML 解析出单条食物记录（含 entry ID 和所属餐次）。
        v2 API 只返回 diary_meal 聚合数据，不含可删除的 food_entry ID。
        """
        self._ensure_token_valid()
        resp = self.session.get(
            f"https://www.myfitnesspal.com/food/diary?date={date_str}",
            headers={"Accept": "text/html"}
        )
        resp.raise_for_status()
        text = resp.text

        events: list[tuple[str, int, Any]] = []
        for m in re.finditer(r'class="meal_header"[^>]*>.*?<td[^>]*>([^<]+)', text, re.DOTALL):
            meal = m.group(1).strip()
            if meal in ("Breakfast", "Lunch", "Dinner", "Snacks"):
                events.append(("meal", m.start(), meal))

        for m in re.finditer(r'data-food-entry-id="(\d+)"[^>]*>([^<]+)', text):
            row_end = text.find("</tr>", m.end())
            row_tail = text[m.end():row_end] if row_end != -1 else ""
            entry_data = {"id": m.group(1), "name": m.group(2).strip()}
            entry_data.update(self._parse_row_nutrition(row_tail))
            events.append(("entry", m.start(), entry_data))

        events.sort(key=lambda x: x[1])

        current_meal = None
        entries = []
        for evt_type, _, data in events:
            if evt_type == "meal":
                current_meal = data
            else:
                entries.append({**data, "meal": current_meal})
        return entries

    @staticmethod
    def _parse_row_nutrition(row_html: str) -> dict[str, float]:
        """
        解析日记行尾部的营养单元格。

        网页日记列顺序固定为 Calories / Carbs / Fat / Protein / Sodium / Sugar，
        缺失的列按 0 处理（如 Quick Added Calories 只有热量）。
        """
        columns = ("calories", "carbs", "fat", "protein", "sodium", "sugar")
        values: list[float] = []
        for cell in re.findall(r"<td[^>]*>(.*?)</td>", row_html, re.DOTALL):
            text = re.sub(r"<[^>]+>", " ", cell)
            match = re.search(r"\d[\d,]*(?:\.\d+)?", text)
            if match:
                values.append(float(match.group(0).replace(",", "")))
        return {column: (values[i] if i < len(values) else 0.0) for i, column in enumerate(columns)}

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=4), retry=retry_if_exception(is_server_error))
    def delete_diary_entry(self, entry_id: str) -> bool:
        """
        删除指定的日记条目。使用网页端 /food/remove/ 端点，需要 CSRF token。
        """
        self._ensure_token_valid()
        # 获取 CSRF token
        if not hasattr(self, '_csrf_token') or not self._csrf_token:
            resp = self.session.get(
                "https://www.myfitnesspal.com/food/diary",
                headers={"Accept": "text/html"}
            )
            match = re.search(r'name="csrf-token"\s+content="([^"]+)"', resp.text)
            self._csrf_token = match.group(1) if match else ""

        endpoint = f"https://www.myfitnesspal.com/food/remove/{entry_id}"
        headers = {
            "X-CSRF-Token": self._csrf_token,
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "text/javascript, application/javascript, */*; q=0.01",
        }
        response = self.session.delete(endpoint, headers=headers)
        if response.status_code in (200, 204):
            logger.info("成功删除日记条目: {}", entry_id)
            return True
        elif response.status_code == 404:
            logger.warning("条目不存在或已被删除: {}", entry_id)
            return False
        else:
            response.raise_for_status()
            return True

    def _goals_from_web_diary(self, date_str: str) -> dict[str, Any]:
        """
        从网页版日记的 "Your Daily Goal" 行解析目标。

        v2 API 已无 nutrition_goals 端点（恒 404），网页日记仍完整渲染该行，
        列顺序固定为 Calories / Carbs / Fat / Protein / Sodium / Sugar。
        """
        response = self.session.get(
            f"https://www.myfitnesspal.com/food/diary?date={date_str}",
            headers={"Accept": "text/html"},
        )
        response.raise_for_status()
        html = response.text
        idx = html.find("Your Daily Goal")
        if idx == -1:
            raise ValueError("网页日记中未找到 'Your Daily Goal' 行")

        cells = re.findall(r"<td[^>]*>(.*?)</td>", html[idx:idx + 2500], re.S)
        values: list[float] = []
        for cell in cells:
            text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", cell)).strip()
            match = re.match(r"^([\d,]+)", text)
            if match:
                values.append(float(match.group(1).replace(",", "")))
        if len(values) < 4:
            raise ValueError(f"目标行解析失败，仅取到 {values}")

        return {
            "energy": {"value": values[0]},
            "carbohydrates": values[1],
            "fat": values[2],
            "protein": values[3],
            **({"sodium": values[4]} if len(values) > 4 else {}),
            **({"sugar": values[5]} if len(values) > 5 else {}),
            "_source": "web",
        }

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=4), retry=retry_if_exception(is_server_error))
    def get_nutrition_goals(self, date_str: str) -> dict[str, Any]:
        self._ensure_token_valid()
        endpoint = f"{self.BASE_URL}/nutrition_goals?date={date_str}"
        try:
            response = self.session.get(endpoint)
            response.raise_for_status()
        except requests.exceptions.HTTPError as exc:
            # v2 已移除该资源，回退到网页日记解析；其他错误继续上抛
            if exc.response is not None and exc.response.status_code == 404:
                logger.info("v2 无 nutrition_goals 端点，回退到网页日记解析目标")
                return self._goals_from_web_diary(date_str)
            raise
        data = response.json()
        goal_item = data.get("items", [{}])[0]
        goal_item["_source"] = "api"
        return goal_item

    def _diary_entries_snapshot(self, date_str: str) -> list[tuple[str, str]] | None:
        """写入前的日记基线（餐次 + 条目名），用于失败时判断是否已经落库。"""
        try:
            entries = self.get_food_entries_from_html(date_str)
        except Exception as exc:
            logger.warning("读取日记基线失败，写入后将跳过防双写校验: {}", exc)
            return None
        return [(e.get("meal") or "", e.get("name") or "") for e in entries]

    def _verify_item_written(
        self,
        date_str: str,
        meal_name: str,
        item_name: str,
        snapshot: list[tuple[str, str]] | None,
    ) -> bool:
        """写入报错后回读：该餐次下名字包含 item_name 的条目数是否增加了。

        record_nutrition / record_meal 共用。snapshot 为 None 表示基线没取到，
        无法判断，返回 False（交给 _post_diary_entry 按「未落库」重试）。
        """
        if snapshot is None:
            return False
        before = sum(1 for meal, name in snapshot if meal == meal_name and item_name in name)
        try:
            current = self.get_food_entries_from_html(date_str)
        except Exception:
            return False
        after = sum(
            1 for e in current
            if (e.get("meal") or "") == meal_name and item_name in (e.get("name") or "")
        )
        return after > before

    def _post_diary_entry(self, diary_entry: dict[str, Any], verify: Callable[[], bool] | None = None) -> bool:
        """写入一条日记记录（food_entry / exercise_entry）。

        MFP 可能在**已经写入后**才返回 5xx 或超时，盲目重试会写两条（热量双计）。
        因此每次失败先调用 verify() 回读确认：已落库按成功处理，未落库才重试。
        verify 返回 False 表示「确认未落库」或「无法判断」，后者仍按原逻辑重试。
        """
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                response = self.session.post(f"{self.BASE_URL}/diary", json={"items": [diary_entry]})
                response.raise_for_status()
                return True
            except Exception as exc:
                last_exc = exc
                retryable = is_server_error(exc) or isinstance(
                    exc, (requests.exceptions.Timeout, requests.exceptions.ConnectionError)
                )
                if not retryable:
                    raise
                if verify is not None:
                    try:
                        if verify():
                            logger.warning("写入返回错误但回读确认已落库，按成功处理以避免重复写入: {}", exc)
                            return True
                    except Exception as verify_exc:
                        logger.warning("回读校验异常，按未落库处理: {}", verify_exc)
                if attempt < 2:
                    time.sleep(2**attempt)
        if last_exc is not None:
            raise last_exc
        return False

mcp = FastMCP("Auto_Nutrition")
adapter = None

def get_adapter():
    global adapter
    if adapter is None:
        adapter = MFPAdapter()
    return adapter

# 关键词 → MET（代谢当量）。v2 运动详情端点未授权，拿不到官方 METs，只能本地估算。
_EXERCISE_METS: tuple[tuple[tuple[str, ...], float], ...] = (
    (("run", "jog", "跑步", "慢跑"), 9.8),
    (("walk", "hike", "走", "徒步"), 3.8),
    (("cycl", "bike", "bicycl", "spin", "骑"), 7.5),
    (("swim", "游泳"), 8.0),
    (("row", "划船"), 7.0),
    (("hiit", "crossfit", "circuit", "tabata"), 8.0),
    (("jump", "rope", "跳绳"), 10.0),
    (("yoga", "pilates", "stretch", "瑜伽"), 2.8),
    (("elliptical", "stair", "climb", "爬"), 7.0),
    (("dance", "zumba", "舞"), 6.0),
    (
        (
            "bench", "press", "squat", "deadlift", "lift", "weight", "strength",
            "curl", "row", "力量", "深蹲", "卧推", "硬拉",
        ),
        5.0,
    ),
)


def _estimate_calories(name: str, duration_min: float, weight_kg: float) -> float:
    """按动作关键词查 MET 估算热量：``kcal = MET × 体重(kg) × 小时``。

    仅在没有官方 METs、用户又没给热量时使用；调用方必须在输出里标注「估算」。
    """
    lowered = (name or "").lower()
    met = 5.0
    for keywords, value in _EXERCISE_METS:
        if any(k in lowered for k in keywords):
            met = value
            break
    return round(met * float(weight_kg) * (float(duration_min) / 60.0), 1)


def _exercise_description(item: dict[str, Any]) -> str:
    """从 v2 运动条目里取动作名，兼容历史字段 exercise_name。"""
    exercise = item.get("exercise") or {}
    return str(exercise.get("description") or item.get("exercise_name") or "未命名运动")


def _date_warnings(date_str: str) -> list[str]:
    """日期合理性提示：格式错误 / 未来预录 / 长期补录。四个写工具共用。"""
    try:
        target = datetime.strptime(date_str, "%Y-%m-%d").date()
        delta = (target - datetime.now().date()).days
    except (TypeError, ValueError):
        return [f"⚠️ 日期「{date_str}」格式无法识别，应为 YYYY-MM-DD。"]
    if not isinstance(delta, int):  # 时钟被替换为 mock 时放弃判断
        return []
    if delta > 0:
        return [f"⚠️ 你正在写入未来日期 {date_str}（+{delta} 天），请确认不是笔误。"]
    if delta < -7:
        return [f"⚠️ 你正在补录 {-delta} 天前的数据（{date_str}），请确认日期无误。"]
    return []


def _meal_time_warnings(date_str: str, meal_type: str) -> list[str]:
    """餐次与系统时间的偏差提示，record_nutrition / record_meal 共用。"""
    now = datetime.now()
    today_str = now.strftime("%Y-%m-%d")
    warnings: list[str] = _date_warnings(date_str)
    # 长期补录、未来日期和格式错误已有更具体的提示，不再重复报日期不同。
    if date_str != today_str and not warnings:
        warnings.append(f"⚠️ 注意：当前日期为 {today_str}，但正在录入 {date_str} 的数据。")

    hour = now.hour
    expected_meals = {
        range(5, 10): "breakfast",
        range(10, 14): "lunch",
        range(14, 17): "snack",
        range(17, 21): "dinner",
    }
    expected = "snack"
    for r, m in expected_meals.items():
        if hour in r:
            expected = m
            break
    if date_str == today_str and meal_type.lower() != expected:
        warnings.append(
            f"💡 提示：当前时间 {now.strftime('%H:%M')} 通常对应 {expected}，但录入了 {meal_type}。"
        )
    return warnings

# 全天补剂 = 这四段，顺序即为写入顺序
DAILY_SUPPLEMENT_SEGMENTS: tuple[tuple[str, str], ...] = (
    ("morning_stack", "breakfast"),
    ("dinner_stack", "dinner"),
    ("night_stack", "snack"),
    ("workout_stack", "snack"),
)
# 额外段：**不进「全天补剂」组合**，只能在 segments 里显式点名才写。
# 放的是「不是每天吃」的补剂——混进全天组合就会在不需要的日子多记一遍。
# 目前只有 D3+K2（隔天 1 粒，日均 2500IU）。
EXTRA_SUPPLEMENT_SEGMENTS: tuple[tuple[str, str], ...] = (
    ("d3_k2_stack", "breakfast"),
)
_MEAL_DISPLAY = {"breakfast": "Breakfast", "lunch": "Lunch", "dinner": "Dinner", "snack": "Snacks"}
_MEAL_LABEL = {"breakfast": "早餐", "lunch": "午餐", "dinner": "晚餐", "snack": "加餐"}
# journal 里存的是 Breakfast/Lunch/...，提示里要显示中文
_DISPLAY_LABEL = {display: _MEAL_LABEL[key] for key, display in _MEAL_DISPLAY.items()}

# 分时段写入用的段名别名：短名 → routine key。定时任务按作息逐段调用时用。
_SEGMENT_ALIASES: dict[str, str] = {
    "morning": "morning_stack",
    "dinner": "dinner_stack",
    "night": "night_stack",
    "workout": "workout_stack",
    "d3": "d3_k2_stack",
    "d3k2": "d3_k2_stack",
}
_SEGMENT_LABELS: dict[str, str] = {
    "morning_stack": "晨补",
    "dinner_stack": "晚餐补剂",
    "night_stack": "睡前补剂",
    "workout_stack": "训练包",
    "d3_k2_stack": "D3+K2",
}


def _resolve_segments(segments: list[str] | None) -> tuple[set[str] | None, str | None]:
    """把调用方传的段名归一化成 routine key 集合。

    返回 ``(keys, 错误信息)``。``keys`` 为 None 表示「不限段，写全部」。
    未知段名**明确报错**而不是静默忽略——定时任务里静默忽略等于「以为写了
    其实没写」，比报错危险得多。
    """
    if not segments:
        return None, None

    known = {key for key, _ in DAILY_SUPPLEMENT_SEGMENTS + EXTRA_SUPPLEMENT_SEGMENTS}
    keys: set[str] = set()
    unknown: list[str] = []
    for raw in segments:
        token = str(raw or "").strip().lower()
        if not token:
            continue
        key = _SEGMENT_ALIASES.get(token, token)
        if key in known:
            keys.add(key)
        else:
            unknown.append(str(raw))

    if unknown:
        options = sorted(_SEGMENT_ALIASES) + sorted(known - set(_SEGMENT_ALIASES.values()))
        return None, f"未知的补剂段: {'、'.join(unknown)}。可选：{', '.join(options)}。"
    return keys or None, None


# 隔天服用的锚点日：该日吃，之后每 2 天吃一次。
# 与历史定时任务（rrule validFrom=2026-10-29）保持连续；改这个值等于平移
# 整个节奏，所以不要为了「今天想吃」去动它，改用 force 单独补录。
EVERY_OTHER_DAY_ANCHOR = "2026-10-29"


def is_every_other_day(date_str: str, anchor: str = EVERY_OTHER_DAY_ANCHOR) -> bool:
    """``date_str`` 是否落在隔天服用的「服用日」上（锚点当天算服用日）。

    用**日期差奇偶**判断，而不是「上次跑到哪」的计数器：定时任务漏跑一天、
    手动补录、时区切换都不会让节奏错位。早于锚点同样成立——Python 的 ``%``
    对负数返回非负余数（``-1 % 2 == 1``），所以锚点前一天是「非服用日」。
    """
    try:
        day = datetime.strptime(date_str, "%Y-%m-%d").date()
        base = datetime.strptime(anchor, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError(f"日期格式应为 YYYY-MM-DD：{date_str!r} / {anchor!r}") from exc
    return (day - base).days % 2 == 0


def split_every_other_day(
    segments: list[str] | None,
    every_other_day: list[str] | None,
    date_str: str,
    anchor: str = EVERY_OTHER_DAY_ANCHOR,
) -> tuple[list[str] | None, list[str], str | None]:
    """从 ``segments`` 里剔除「今天不该吃」的隔天段。

    返回 ``(保留的段, 被剔除的段, 错误信息)``。``segments`` 为 None（写全部）
    时无法安全剔除，直接报错——定时任务里宁可失败，也不能悄悄少写或多写。

    ``segments`` 与 ``every_other_day`` 都走 ``_resolve_segments``，所以
    ``d3`` / ``d3k2`` / ``d3_k2_stack`` 三种写法等价。
    """
    keys, error = _resolve_segments(segments)
    if error:
        return None, [], error
    eod_keys, eod_error = _resolve_segments(every_other_day)
    if eod_error:
        return None, [], eod_error
    if not eod_keys:
        return (sorted(keys) if keys else None), [], None

    try:
        dose_day = is_every_other_day(date_str, anchor)
    except ValueError as exc:
        return None, [], str(exc)
    if dose_day:
        return (sorted(keys) if keys else None), [], None
    if keys is None:
        return None, [], "按隔天剔除必须显式指定段，不能对「写全部」使用隔天规则"

    return sorted(keys - eod_keys), sorted(keys & eod_keys), None


def _single_dose_names(routines: dict[str, Any], resolve: Callable[[str], str]) -> set[str]:
    """在全部 routine 段里只出现一次的条目名（用解析后的最终名比对）。

    鱼油同时出现在晨补和晚餐（1 粒 + 2 粒，故意分两次），这类「多剂量」
    条目不能做跨餐次去重，否则晚餐那份会被误跳过。只有全局唯一出现的
    条目（如肌酸）才把「别处已记」当成重复。
    """
    counts: dict[str, int] = {}
    for routine in routines.values():
        for item in routine.get("items", []):
            final = resolve(item["name"])
            counts[final] = counts.get(final, 0) + 1
    return {name for name, count in counts.items() if count == 1}


def plan_daily_supplements(
    routines: dict[str, Any],
    *,
    resolve: Callable[[str], str],
    include_workout: bool = False,
    skip: list[str] | None = None,
    logged: set[tuple[str, str]] | None = None,
    logged_anywhere: dict[str, str] | None = None,
    force: bool = False,
    only: set[str] | None = None,
) -> dict[str, Any]:
    """把一日的补剂拆成「按餐次写入」的计划（纯函数，不做任何 IO）。

    Args:
        routines: 配置里的 routines 节点。
        resolve: 把口语名解析成最终写入名（用于和 journal 比对）。
        include_workout: 是否追加训练包（含乳清/牛奶，容易和练后正餐重复）。
        skip: 名称片段，命中即跳过（如 ["D3"] 跳过 D3+K2）。
        logged: 当日已写入的 (meal_name, 食物名) 集合；按餐次隔离，
            所以早餐鱼油不会影响晚餐鱼油。
        logged_anywhere: 当日已写入的 食物名 -> 餐次（不分餐次）。只对
            **全局只出现一次** 的条目生效——用来挡住「午餐单独记了肌酸、
            再跑全天补剂又在晚餐记一遍」这类跨餐次重复。多剂量条目
            （鱼油 1+2 粒）永远不受影响。
        force: True 时忽略 logged / logged_anywhere（强制重复写入）。
        only: 只写这些 routine key（如 {"morning_stack"}）。None 表示写全部。
            定时任务按作息分时段调用时用，幂等与跨餐次保护照常生效。
    """
    tokens = [token.strip().lower() for token in (skip or []) if token.strip()]
    already = set() if force else (logged or set())
    elsewhere = {} if force else dict(logged_anywhere or {})
    single_dose = _single_dose_names(routines, resolve)
    segments: list[dict[str, Any]] = []
    skipped_by_user: list[str] = []
    skipped_logged: list[str] = []
    skipped_cross_meal: list[str] = []

    # 全天模式只走标准段；EXTRA 段（如隔天的 D3+K2）必须被 only 显式点名才写。
    ordered: list[tuple[str, str]] = list(DAILY_SUPPLEMENT_SEGMENTS)
    if only:
        ordered += [(key, meal) for key, meal in EXTRA_SUPPLEMENT_SEGMENTS if key in only]

    for routine_key, meal_type in ordered:
        if only is not None and routine_key not in only:
            continue
        if routine_key == "workout_stack" and not include_workout:
            continue
        routine = routines.get(routine_key)
        if not routine:
            continue

        meal_name = _MEAL_DISPLAY[meal_type]
        kept: list[dict[str, Any]] = []
        for item in routine.get("items", []):
            final_name = resolve(item["name"])
            searchable = f"{item['name']} {final_name}".lower()
            if any(token in searchable for token in tokens):
                skipped_by_user.append(item["name"])
                continue
            if (meal_name, final_name) in already:
                skipped_logged.append(item["name"])
                continue
            other_meal = elsewhere.get(final_name)
            if other_meal and other_meal != meal_name and final_name in single_dose:
                label = _DISPLAY_LABEL.get(other_meal, other_meal)
                skipped_cross_meal.append(f"{item['name']}（已记在{label}）")
                continue
            kept.append(item)

        if kept:
            segments.append({"routine": routine_key, "meal_type": meal_type, "items": kept})

    return {
        "segments": segments,
        "skipped_by_user": skipped_by_user,
        "skipped_logged": skipped_logged,
        "skipped_cross_meal": skipped_cross_meal,
    }


@mcp.tool()
def record_nutrition(date: str, meal_type: str, items: list[Any]) -> str:
    """
    Record food, nutrients, or supplements to MyFitnessPal.
    记录食物、营养素或补剂到 MyFitnessPal。

    ## Data Source Priority (automatic, no manual intervention needed)
    The system resolves nutrition data in this order:
      0. Declared values inside a combo/routine (meal_combos / routines) — a combo
         is hand-calibrated by the user, so its own calories/macros are final.
         A mismatch against local config is reported as a warning, never silently
         overwritten.
      1. Local config (supplements_config.yaml) — user-calibrated, highest trust
      2. USDA database (usda_core.db) — standard reference data
      3. AI-provided values (from Dict input) — estimation fallback
      4. Zero with warning — last resort

    ## Input Format

    ### Preferred: String with weight in grams + English food name
    Translate food names to English and normalize weight to grams.
    Examples:
      "100g Fried Egg"       (1 egg ≈ 50g, 2 eggs = 100g)
      "120g Banana"          (1 banana ≈ 120g)
      "500g Mantis Shrimp steamed"
      "200g Cooked Rice"

    ### Fallback: Dict for regional/complex dishes unlikely in USDA
    Only use Dict when the dish is culture-specific (宫保鸡丁, Paella, etc.).
    calories and macros are OPTIONAL — system will still try config/USDA first.
      {"name": "宫保鸡丁 Kung Pao Chicken (200g)", "calories": 360,
       "macros": {"protein": 28, "carbs": 18, "fat": 16}}

    ## Saved meals (套餐) are detected automatically
    MFP 里保存的自定义套餐会被自动识别：如果某条输入就是套餐名（或包含套餐名），
    该条会改走 record_meal 按套餐自带数值写入，而不是当普通食物查配置/USDA。
    带真实规格的输入（如 "250ml 牛奶"）不参与识别——那是在称重，不是引用套餐。

    ## Return payload
    The JSON reply contains per-item `results` with `name`, `calories`,
    `unmatched` and `status`. When the value came from USDA, the entry also
    carries `usda_match: {"name": <USDA entry>, "state": "raw|cooked|processed|unknown"}`.
    raw/cooked matches add a warning: mixing raw and cooked weights skews
    calories by roughly 30%, so check the basis before trusting the number.
    返回的 results 逐条列出写入结果；USDA 命中时附 usda_match 与生熟状态。

    Args:
        date (str): Date in YYYY-MM-DD format. | 日期 (YYYY-MM-DD)。
        meal_type (str): breakfast, lunch, dinner, or snack. | 餐次类型。
        items (List[Union[str, Dict]]): Food items as strings or dicts. | 食物列表。
    """
    try:
        mfp = get_adapter()

        # 🛡️ 服务端时间校验防护层
        time_warnings = _meal_time_warnings(date, meal_type)

        # 套餐名探测：读不到套餐列表就退回「全部当普通食物」，绝不影响写入
        try:
            meal_hits, plain_items, meal_notes = mfp.split_saved_meal_refs(items)
        except Exception as exc:
            logger.warning("套餐名探测失败，按普通食物处理: {}", exc)
            meal_hits, plain_items, meal_notes = [], list(items), []

        lines: list[str] = []
        for meal in meal_hits:
            res = mfp._write_resolved_meal(date, meal_type, meal)
            totals = res.get("totals") or {}
            calories = float(totals.get("calories") or 0)
            lines.append(
                f"✅ 按套餐写入「{meal['name']}」(id={meal['meal_id']})："
                f"{res.get('count', 0)} 项 / {calories:.0f} kcal"
            )
            for warning in res.get("warnings", []) or []:
                lines.append(f"  {warning}")

        if plain_items:
            result = mfp.record_nutrition(date, meal_type, plain_items)
            lines.append(f"成功写入 MyFitnessPal。详情: {json.dumps(result, indent=2, ensure_ascii=False)}")

        if not lines:
            lines.append("没有需要写入的条目。")
        lines.extend(meal_notes)
        if time_warnings:
            lines.append("")
            lines.extend(time_warnings)
        return "\n".join(lines)
    except Exception as exc:
        return f"错误: {exc}"

@mcp.tool()
def record_daily_supplements(
    date: str,
    include_workout: bool = False,
    skip: list[str] | None = None,
    dry_run: bool = False,
    force: bool = False,
    segments: list[str] | None = None,
) -> str:
    """
    Record the whole day's supplements in one call, split by meal.
    一次调用记完全天补剂，自动按餐次拆开写入。

    分段规则（顺序固定）:
      晨补 → breakfast、晚餐补剂 → dinner、睡前补剂 → snack；
      include_workout=True 时追加训练包 → snack。

    幂等: 写入前比对本地 journal，**同一餐次**下已存在的同名条目自动跳过
    （早餐鱼油不会挡住晚餐鱼油）；需要重复记录时传 force=True。

    跨餐次保护: 对**全局只出现一次**的条目（如肌酸），若今天已在别的餐次
    记过（例如午餐单独记了一次），本次会跳过并提示，避免总量翻倍。
    故意分两次服用的多剂量条目（鱼油：晨补 1 粒 + 晚餐 2 粒）不受影响。

    Args:
        date (str): Date in YYYY-MM-DD format. | 日期 (YYYY-MM-DD)。
        include_workout (bool): Also write the workout stack (beetroot + whey +
            milk). Off by default — it overlaps with a real
            post-workout meal. | 是否追加训练包，默认不记。
        skip (list[str] | None): Name fragments to skip, e.g. ["D3"] on a
            D3-off day, ["锌镁"] on a rest day. | 要跳过的名称片段。
        dry_run (bool): Only print what would be written. | 只预览不写入。
        force (bool): Ignore the journal and write again. | 忽略已记录检查。
        segments (list[str] | None): Only write these stacks, e.g. ["morning"].
            Accepts morning / dinner / night / workout (or the full keys
            morning_stack / dinner_stack / night_stack / workout_stack).
            Omit for the whole day. Idempotency and cross-meal protection still
            apply. | 只写指定段，用于按作息分时段记录；留空写全天。
    """
    try:
        mfp = get_adapter()
        return mfp.record_daily_supplements(
            date,
            include_workout=include_workout,
            skip=skip,
            dry_run=dry_run,
            force=force,
            segments=segments,
        )
    except Exception as exc:
        logger.error("全天补剂记录失败: {}", exc)
        return f"错误: {exc}"

@mcp.tool()
def list_my_meals() -> str:
    """
    List custom meals (套餐) saved in the MyFitnessPal account.
    列出 MFP 账号里的自定义套餐（My Meals），含 meal_id、食物数与总热量。

    录入套餐前先调用本工具获取 meal_id；同名套餐必须靠 id 区分。
    """
    try:
        mfp = get_adapter()
        meals = mfp.get_my_meals()
        if not meals:
            return "你的 MyFitnessPal 还没有自定义套餐。可在 myfitnesspal.com/meal/mine 创建，再用 record_meal 录入。"
        lines = [f"共 {len(meals)} 个自定义套餐："]
        for m in meals:
            t = m["totals"]
            lines.append(
                f"- [{m['meal_id']}] {m['name']} | {m['food_count']} 项 | "
                f"{t['calories']:.0f} kcal | P {t['protein']:.1f} / C {t['carbs']:.1f} / F {t['fat']:.1f}"
            )
        return "\n".join(lines)
    except Exception as exc:
        return f"错误: {exc}"

@mcp.tool()
def record_meal(date: str, meal_type: str, meal_ref: int | str) -> str:
    """
    Write a saved MyFitnessPal meal (套餐) into the diary as one meal.
    把 MFP 自定义套餐整体写入某一餐（内部按套餐数值展开为逐条食物）。

    工作流程：先调用 list_my_meals 查看可选套餐，再调用本工具。
    套餐内每项食物使用套餐自带的热量/宏量值，不经过配置/USDA 管线。

    Args:
        date (str): Date in YYYY-MM-DD format. | 日期 (YYYY-MM-DD)。
        meal_type (str): breakfast, lunch, dinner, or snack. | 餐次类型。
        meal_ref (int | str): Meal ID from list_my_meals, or the meal name.
            | 套餐 ID（来自 list_my_meals）或套餐名称；名称支持精确与模糊匹配，
            多个候选时会返回候选列表而不会猜测。
    """
    try:
        mfp = get_adapter()
        time_warnings = _meal_time_warnings(date, meal_type)
        result = mfp.record_meal(date, meal_type, meal_ref)

        totals = result["totals"]
        output = (
            f"成功写入套餐「{result['meal']}」到 {meal_type}"
            f"（{result['count']} 项，{totals['calories']:.0f} kcal）。\n"
            f"详情: {json.dumps(result, indent=2, ensure_ascii=False)}"
        )
        if result.get("group_id"):
            output += f"\n\n如需整组撤销：delete_meal_group(date='{date}', group_id='{result['group_id']}')"
        if time_warnings:
            output += "\n\n" + "\n".join(time_warnings)
        return output
    except Exception as exc:
        return f"错误: {exc}"


@mcp.tool()
def delete_meal_group(date: str, group_id: str | None = None, meal_name: str | None = None) -> str:
    """
    Undo a meal written by record_meal, as one whole batch.
    整组撤销 record_meal 写入的套餐（按 group_id 或套餐名）。

    MFP 没有「套餐条目」——record_meal 是按套餐数值展开成逐条食物写入的。
    本工具靠本地 journal 的 group 标记把这些条目一起删掉；不传参数时
    列出当日可撤销的组。删到一半失败会保留 group 标记，便于重试。

    Args:
        date (str): Date in YYYY-MM-DD format. | 日期 (YYYY-MM-DD)。
        group_id (str, optional): Group id returned by record_meal. | 写入时返回的 group_id。
        meal_name (str, optional): Meal (套餐) name, partial match. | 套餐名（支持部分匹配）。
    """
    try:
        mfp = get_adapter()
        groups = mfp._journal_groups(date)
        if not groups:
            return (
                f"{date} 没有可撤销的套餐组。只有 record_meal 写入的批次才有 group 标记；"
                "逐条录入的食物请用 delete_entry / delete_last_entry。"
            )

        if not group_id and not meal_name:
            lines = [
                "| group_id | 套餐 | 餐次 | 条目数 | 写入时间 |",
                "| --- | --- | --- | --- | --- |",
            ]
            lines += [
                f"| {g['group_id']} | {g.get('meal') or '—'} | {g.get('meal_name') or '—'} "
                f"| {len(g['items'])} | {g.get('timestamp') or '—'} |"
                for g in groups
            ]
            return f"### 🍱 {date} 的套餐组\n\n" + "\n".join(lines)

        if group_id:
            target = next((g for g in groups if g["group_id"] == group_id), None)
            if target is None:
                return f"{date} 没有 group_id=「{group_id}」的套餐组（不带参数调用可查看全部）。"
        else:
            needle = (meal_name or "").strip().lower()
            matches = [g for g in groups if needle and needle in (g.get("meal") or "").lower()]
            if not matches:
                return f"{date} 没有套餐名包含「{meal_name}」的套餐组。"
            if len(matches) > 1:
                listed = "；".join(
                    f"{g.get('meal')} (group_id={g['group_id']}, {g.get('timestamp')})" for g in matches
                )
                return f"「{meal_name}」匹配到多个套餐组：{listed}。请用 group_id 指定。"
            target = matches[0]

        entries = mfp.get_food_entries_from_html(date)
        target_meal = target.get("meal_name")
        deleted: list[str] = []
        missing: list[str] = []
        used: set[str] = set()

        for item_name in target["items"]:
            needle = item_name.strip().lower()
            match = next(
                (
                    e for e in entries
                    if str(e.get("id")) not in used
                    and e.get("meal") == target_meal
                    and needle in (e.get("name") or "").lower()
                ),
                None,
            )
            if match is None:
                missing.append(item_name)
                continue
            if mfp.delete_diary_entry(str(match.get("id"))):
                used.add(str(match.get("id")))
                deleted.append(item_name)
            else:
                missing.append(item_name)

        label = target.get("meal") or target_meal or "套餐"
        if not missing:
            mfp.remove_journal_group(date, target["group_id"])
            return f"已撤销套餐「{label}」：删除 {len(deleted)} 项（{target_meal}, {date}）。"
        partial = f"已删除 {len(deleted)} 项；" if deleted else ""
        return (
            f"撤销未完成：「{label}」{partial}未找到 {len(missing)} 项"
            f"（{', '.join(missing)}）。group 标记已保留，修正后可用同一 group_id 重试。"
        )
    except Exception as exc:
        return f"撤销套餐失败: {exc}"


@mcp.tool()
def get_goals(date: str) -> str:
    """
    Show the nutrition goals MyFitnessPal uses for a date, with their source.
    查询指定日期 MyFitnessPal 使用的营养目标（热量/蛋白/碳水/脂肪/钠/糖）及其来源。

    v2 接口只返回四大项；钠和糖需要回退到网页日记的目标行，缺失时显示 —。

    Args:
        date (str): Date in YYYY-MM-DD format. | 日期 (YYYY-MM-DD)。
    """
    try:
        mfp = get_adapter()
        goals = mfp.get_nutrition_goals(date)

        def value_of(key: str) -> float | None:
            raw = goals.get(key)
            if isinstance(raw, dict):
                raw = raw.get("value")
            if raw is None:
                return None
            try:
                return float(raw)
            except (TypeError, ValueError):
                return None

        def cell(value: float | None, unit: str) -> str:
            return "—" if value is None else f"{round(value)} {unit}" if value.is_integer() else f"{value:.1f} {unit}"

        rows = [
            ("热量", cell(value_of("energy"), "kcal")),
            ("蛋白质", cell(value_of("protein"), "g")),
            ("碳水", cell(value_of("carbohydrates"), "g")),
            ("脂肪", cell(value_of("fat"), "g")),
            ("钠", cell(value_of("sodium"), "mg")),
            ("糖", cell(value_of("sugar"), "g")),
        ]
        source = goals.get("_source", "unknown")
        source_text = "v2 接口" if source == "api" else "网页日记（v2 已移除该端点）" if source == "web" else "未知"

        table = ["| 项目 | 目标 |", "| --- | ---: |"]
        table.extend(f"| {name} | {target} |" for name, target in rows)
        return (
            f"### 🎯 {date} 营养目标 (来源: {source})\n\n"
            + "\n".join(table)
            + f"\n\n> 数据来源：{source_text}"
        )
    except Exception as exc:
        return f"获取目标失败: {exc}"


@mcp.tool()
def get_daily_summary(date: str) -> str:
    """
    Get a daily nutrition budget summary (calories, protein, carbs, fat) for a specific date.
    获取指定日期的每日营养预算总结（卡路里、蛋白质、碳水、脂肪）。

    Args:
        date (str): Date in YYYY-MM-DD format. | 日期 (YYYY-MM-DD)。
    """
    try:
        mfp = get_adapter()
        diary_data = mfp.get_diary_data(date)

        goals_ok = True
        # 尝试获取真实目标，获取失败则使用默认值并在输出中显式标注
        try:
            goals = mfp.get_nutrition_goals(date)
            cal_goal = float(goals.get("energy", {}).get("value", 2800.0))
            protein_goal = float(goals.get("protein", 210.0))
            carbs_goal = float(goals.get("carbohydrates", 280.0))
            fat_goal = float(goals.get("fat", 93.0))
            logger.info("成功获取 {} 的动态营养目标", date)
        except Exception as e:
            goals_ok = False
            goals = {}
            logger.warning("获取动态目标失败，使用新版保底目标 (40/30/30): {}", e)
            cal_goal = 2800.0
            protein_goal = 210.0
            carbs_goal = 280.0
            fat_goal = 93.0

        def nutrient(source: dict[str, Any], key: str) -> float:
            """MFP 营养素字段既可能是数值，也可能是 {"value": ...} 结构。"""
            raw = source.get(key, 0)
            if isinstance(raw, dict):
                raw = raw.get("value", 0)
            return float(raw or 0)

        def goal_value(key: str) -> float | None:
            raw = goals.get(key)
            if isinstance(raw, dict):
                raw = raw.get("value")
            if raw is None:
                return None
            try:
                return float(raw)
            except (TypeError, ValueError):
                return None

        items = diary_data.get("items", [])

        # 口径统一：v2 同时返回 diary_meal（每餐聚合）与 food_entry（可能重复），
        # 优先只统计 diary_meal，避免同一食物被计两次。
        macro_items = [i for i in items if i.get("type") == "diary_meal"]
        if not macro_items:
            macro_items = [i for i in items if i.get("type") == "food_entry"]

        eaten = {"calories": 0.0, "protein": 0.0, "carbs": 0.0, "fat": 0.0, "sodium": 0.0, "sugar": 0.0}
        for item in macro_items:
            nc = item.get("nutritional_contents", {})
            eaten["calories"] += nutrient(nc, "energy")
            eaten["protein"] += nutrient(nc, "protein")
            eaten["carbs"] += nutrient(nc, "carbohydrates")
            eaten["fat"] += nutrient(nc, "fat")
            eaten["sodium"] += nutrient(nc, "sodium")
            eaten["sugar"] += nutrient(nc, "sugar")

        cal_burned = 0.0
        exercise_lines: list[str] = []
        steps = 0
        for item in items:
            itype = item.get("type")
            if itype == "exercise_entry":
                energy = nutrient(item, "energy")
                cal_burned += energy
                exercise = item.get("exercise") or {}
                name = exercise.get("description") or item.get("exercise_name") or "运动"
                duration = item.get("duration")
                minutes = f" {round(duration / 60)}min" if duration else ""
                exercise_lines.append(f"{name}{minutes} · {round(energy)} kcal")
            elif itype == "steps_aggregate":
                steps += int(item.get("steps") or 0)

        cal_remaining = cal_goal - eaten["calories"] + cal_burned

        # 口径校验：v2 聚合值 vs 网页逐条合计，差异过大说明后台未同步，必须明示
        consistency = ""
        try:
            html_entries = mfp.get_food_entries_from_html(date)
            html_calories = sum(float(e.get("calories") or 0) for e in html_entries)
            if html_entries:
                diff = html_calories - eaten["calories"]
                tolerance = max(15.0, eaten["calories"] * 0.02)
                if abs(diff) > tolerance:
                    consistency = (
                        f"\n⚠️ 口径差异：v2 聚合 {round(eaten['calories'])} kcal，"
                        f"网页逐条合计 {round(html_calories)} kcal（差 {round(diff):+}）。"
                        "以网页明细为准，MFP 后台可能尚未同步。"
                    )
        except Exception as exc:
            logger.debug("口径一致性校验失败，已跳过: {}", exc)

        water_ml: float | None = None
        try:
            water_ml = mfp.get_water(date)
        except Exception as exc:
            # 饮水只是附加信息，取不到不影响预算计算
            logger.debug("获取饮水失败，已跳过: {}", exc)

        # 用户体征数据 (原 get_user_metadata 功能)
        user_section = ""
        try:
            weight_resp = mfp.session.get(f"{mfp.BASE_URL}/measurements?type=weight")
            weight_resp.raise_for_status()
            weights = weight_resp.json().get("items", [])
            if weights:
                latest_weight = weights[0].get("value")
                user_section = f"\n👤 当前体重: {latest_weight}kg"
        except Exception as exc:
            # 体重只是附加信息，取不到不影响预算计算
            logger.debug("获取体重失败，已跳过体征展示: {}", exc)

        extra_lines: list[str] = []
        sodium_goal = goal_value("sodium")
        if eaten["sodium"]:
            extra_lines.append(
                f"🧂 钠: {round(eaten['sodium'])}mg 已摄入"
                + (f" / 剩余 {round(max(0, sodium_goal - eaten['sodium']))}mg" if sodium_goal else "")
            )
        sugar_goal = goal_value("sugar")
        if eaten["sugar"]:
            extra_lines.append(
                f"🍬 糖: {round(eaten['sugar'], 1)}g 已摄入"
                + (f" / 剩余 {round(max(0, sugar_goal - eaten['sugar']), 1)}g" if sugar_goal else "")
            )
        if water_ml is not None:
            extra_lines.append(f"💧 饮水: {round(water_ml)} ml")
        if exercise_lines:
            extra_lines.append(f"🏃 运动: {'；'.join(exercise_lines)}")
        if steps:
            extra_lines.append(f"👣 步数: {steps}")

        warning = (
            ""
            if goals_ok
            else "\n⚠️ 未能读取你的真实目标，以下目标为默认值 (2800/210/280/93)，仅供参考。"
        )
        extras = ("\n" + "\n".join(extra_lines)) if extra_lines else ""

        output = (
            f"📅 {date} 营养预算总结:\n"
            f"🔥 卡路里: {round(cal_goal)} (目标) - {round(eaten['calories'])} (已吃) + {round(cal_burned)} (运动) = {round(cal_remaining)} (剩余)\n"
            f"🥩 蛋白质剩余: {round(max(0, protein_goal - eaten['protein']), 1)}g\n"
            f"🍞 碳水剩余: {round(max(0, carbs_goal - eaten['carbs']), 1)}g\n"
            f"🥑 脂肪剩余: {round(max(0, fat_goal - eaten['fat']), 1)}g"
            f"{extras}{consistency}\n\n"
            f"💡 建议: 您今天目前的'可用余额'剩余 {round(cal_remaining)} kcal。"
            f"{user_section}{warning}"
        )
        return output
    except Exception as exc:
        return f"获取总结失败: {exc}"



@mcp.tool()
def get_diary_entries(date: str, meal_type: str | None = None) -> str:
    """
    List individual food entries (with calories and macros) for a date, grouped by meal.
    按餐次列出指定日期的逐条饮食明细（含热量与宏量营养素）。

    数据来自网页版日记：v2 API 只返回每餐聚合值，逐条记录需解析 HTML。

    Args:
        date (str): Date in YYYY-MM-DD format. | 日期 (YYYY-MM-DD)。
        meal_type (str, optional): breakfast, lunch, dinner, or snack. Omit for all meals.
            | 餐次，留空则返回当天所有餐次。
    """
    try:
        mfp = get_adapter()
        meal_map = {"breakfast": "Breakfast", "lunch": "Lunch", "dinner": "Dinner", "snack": "Snacks"}

        target_meal: str | None = None
        if meal_type:
            target_meal = meal_map.get(meal_type.strip().lower())
            if not target_meal:
                return f"未知餐次「{meal_type}」，可选：breakfast / lunch / dinner / snack。"

        entries = mfp.get_food_entries_from_html(date)
        if target_meal:
            entries = [e for e in entries if e.get("meal") == target_meal]

        if not entries:
            if meal_type:
                return f"{date} 的 {meal_type} 没有饮食记录。"
            return f"{date} 没有找到饮食记录。"

        meal_order = ["Breakfast", "Lunch", "Dinner", "Snacks", "未分类"]
        grouped: dict[str, list[dict[str, Any]]] = {}
        for entry in entries:
            grouped.setdefault(entry.get("meal") or "未分类", []).append(entry)

        def calories(entry: dict[str, Any]) -> float:
            return float(entry.get("calories") or 0)

        def macro(entry: dict[str, Any], key: str) -> float:
            return float(entry.get(key) or 0)

        def cal_text(value: float) -> str:
            return str(int(round(value)))

        def macro_text(value: float) -> str:
            return f"{round(value, 1)}"

        sections = [f"### 🍽️ {date} 饮食明细"]
        day_totals = {"calories": 0.0, "protein": 0.0, "carbs": 0.0, "fat": 0.0}

        for meal in meal_order:
            items = grouped.get(meal)
            if not items:
                continue
            totals = {
                "calories": sum(calories(i) for i in items),
                "protein": sum(macro(i, "protein") for i in items),
                "carbs": sum(macro(i, "carbs") for i in items),
                "fat": sum(macro(i, "fat") for i in items),
            }
            for key, value in totals.items():
                day_totals[key] += value

            rows = [
                "| 食物 | 热量 | 蛋白 | 碳水 | 脂肪 | ID |",
                "| --- | ---: | ---: | ---: | ---: | --- |",
            ]
            rows.extend(
                f"| {i.get('name', '未知食物')} | {cal_text(calories(i))} | "
                f"{macro_text(macro(i, 'protein'))} | {macro_text(macro(i, 'carbs'))} | "
                f"{macro_text(macro(i, 'fat'))} | {i.get('id', '—')} |"
                for i in items
            )
            rows.append(
                f"| **小计** | **{cal_text(totals['calories'])}** | **{macro_text(totals['protein'])}** | "
                f"**{macro_text(totals['carbs'])}** | **{macro_text(totals['fat'])}** |  |"
            )
            sections.append(f"**{meal}** ({len(items)} 项)\n" + "\n".join(rows))

        total_label = f"{target_meal} 合计" if target_meal else "全天合计"
        sections.append(
            f"**{total_label}** — {cal_text(day_totals['calories'])} kcal · "
            f"P {macro_text(day_totals['protein'])} / "
            f"C {macro_text(day_totals['carbs'])} / "
            f"F {macro_text(day_totals['fat'])}"
        )
        return "\n\n".join(sections)
    except Exception as exc:
        return f"获取饮食明细失败: {exc}"


@mcp.tool()
def get_cookie_guide() -> str:
    """
    Get the manual cookie export guide for bypass Cloudflare/CAPTCHA issues.
    获取手动导出 Cookie 并修复 MFP 认证的详细教程（用于绕过防火墙或验证码）。
    """
    guide = (
        "### 🛡️ 手动认证恢复指南 (Manual Auth Bypass)\n\n"
        "由于 MyFitnessPal 启用了 Cloudflare 真人验证，自动登录有时会被拦截。您可以按照以下步骤 1 分钟内手动恢复服务：\n\n"
        "1. **安装插件**：在 Chrome 或 Edge 浏览器安装 `Cookie-Editor` (推荐) 或 `EditThisCookie` 扩展。\n"
        "2. **正常登录**：在浏览器中打开并登录 [MyFitnessPal.com](https://www.myfitnesspal.com/account/login)。\n"
        "3. **导出数据**：\n"
        "   - 点击浏览器右上角的插件图标。\n"
        "   - 点击 **Export** (导出)，选择 **JSON** 格式。\n"
        "4. **粘贴导入**：复制剪贴板中的内容，然后调用当前助手的 `import_cookies(json_data='...')` 工具，将内容直接贴入参数中。\n\n"
        "一旦完成，服务将立即满血恢复。您的 Cookie 将保留在本地，不会流向云端。"
    )
    return guide

@mcp.tool()
def import_cookies(json_data: str) -> str:
    """
    Manually import MyFitnessPal cookies from a JSON string (exported from browser extensions).
    手动导入浏览器导出的 MFP Cookie JSON 字符串，以绕过登录阻断。

    Args:
        json_data (str): The exported JSON cookies string. | 浏览器插件导出的 JSON 字符串。
    """
    try:
        data = json.loads(json_data.strip())
        if not isinstance(data, list):
            return "格式错误：请确保您粘贴的是从 Cookie-Editor 导出的 JSON 数组格式内容。"

        # 验证核心令牌是否存在
        has_token = any(c.get('name') in ['__Secure-next-auth.session-token', 'mfp-session'] for c in data)
        if not has_token:
            logger.warning("录入的 Cookie 可能缺少核心 Session 令牌，建议重新登录后导出。")

        # 统一走 MFPAdapter 的路径常量，便于测试隔离（避免写入真实凭据文件）
        cookies_path = MFPAdapter.COOKIES_FILE
        with open(cookies_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

        # 强制重置单例
        global adapter
        adapter = None

        return "🎉 手动录入成功！服务已重载并完全恢复。您可以继续进行营养录入或查询了。"
    except Exception as e:
        logger.error("手动导入 Cookie 失败: {}", e)
        return f"导入失败：解析 JSON 时出错。请确保粘贴的是完整且格式正确的 JSON。错误信息: {e}"

@mcp.tool()
def get_nutrition_trends(days: int = 7) -> str:
    """
    Get nutrition trends for the last N days with high-fidelity micronutrients.
    获取最近 N 天的营养趋势分析，结合 MFP 宏量与本地高保真微量元素。

    Args:
        days (int): Number of days to analyze (default 7, max 30). | 需分析的天数（默认7天，上限30天）。
    """
    try:
        mfp = get_adapter()
        days = max(1, min(int(days), 30))
        from datetime import datetime, timedelta
        end_date = datetime.now()
        trends = []

        # 完整的微量营养素字段集合（排除核心宏量）
        ALL_MICRO_FIELDS = {
            "sodium", "potassium", "calcium", "iron",
            "vitamin_a", "vitamin_c", "vitamin_d",
            "fiber", "sugar", "cholesterol",
            "saturated_fat", "polyunsaturated_fat",
            "monounsaturated_fat", "trans_fat"
        }

        # 高耗时：预加载本地日志将其提至循环外
        all_logs = []
        if os.path.exists(mfp.JOURNAL_FILE):
            try:
                with open(mfp.JOURNAL_FILE, encoding="utf-8") as f:
                    all_logs = json.load(f)
            except Exception as e:
                logger.warning("预加载本地日志失败: {}", e)

        for i in range(days):
            date_str = (end_date - timedelta(days=i)).strftime("%Y-%m-%d")
            data = mfp.get_diary_data(date_str)

            # 1. 基础宏量统计 (来自 MFP 官方数据，确保包含用户手动录入项)
            day_stats: dict[str, Any] = {"date": date_str, "calories": 0.0, "protein": 0.0, "carbs": 0.0, "fat": 0.0}

            # 从 MFP 读取宏量 + 微量营养素
            # diary_meal 提供宏量聚合；food_entry 可能携带完整微量营养素
            mfp_micro_fields = set()
            for item in data.get("items", []):
                itype = item.get("type")
                if itype == "diary_meal":
                    nc = item.get("nutritional_contents", {})
                    day_stats["calories"] += nc.get("energy", {}).get("value", 0)
                    day_stats["protein"] += nc.get("protein", 0)
                    day_stats["carbs"] += nc.get("carbohydrates", 0)
                    day_stats["fat"] += nc.get("fat", 0)
                    for field in ALL_MICRO_FIELDS:
                        if field in nc:
                            val = nc[field]
                            if isinstance(val, dict):
                                val = val.get("value", 0)
                            day_stats[field] = day_stats.get(field, 0.0) + float(val)
                            mfp_micro_fields.add(field)
                elif itype == "food_entry":
                    nc = item.get("nutritional_contents", {})
                    for field in ALL_MICRO_FIELDS:
                        if field in nc:
                            val = nc[field]
                            if isinstance(val, dict):
                                val = val.get("value", 0)
                            day_stats[field] = day_stats.get(field, 0.0) + float(val)
                            mfp_micro_fields.add(field)

            # 2. 高保真微量元素增强 (来自预加载的本地 Journal)
            # 只补充 MFP 中缺失的字段，避免重复叠加
            if all_logs:
                day_logs = [log for log in all_logs if log.get("date") == date_str]
                for log in day_logs:
                    for meal_item in log.get("items", []):
                        micros = meal_item.get("macros", {})
                        for k, v in micros.items():
                            if k in ("protein", "carbs", "fat", "calories"):
                                continue
                            if k not in mfp_micro_fields and v is not None:
                                day_stats[k] = day_stats.get(k, 0.0) + float(v)

            trends.append(day_stats)

        # 3. 视觉优化：转换为 Markdown 表格
        if not trends:
            return "没有找到趋势数据。"

        # 整理表头：获取所有出现的 Key 并排序 (日期在前，宏量其次，微量在后)
        all_keys: set[str] = set()
        for t in trends:
            all_keys.update(t.keys())

        core_cols = ["date", "calories", "protein", "carbs", "fat"]
        micro_cols = sorted([k for k in all_keys if k not in core_cols])
        headers = core_cols + micro_cols

        # 如果列数过多，只展示核心及有值的数据
        table = "| " + " | ".join(headers) + " |\n"
        table += "| " + " | ".join(["---"] * len(headers)) + " |\n"

        for t in reversed(trends): # 按时间正序
            row = []
            for h in headers:
                val = t.get(h, 0.0)
                if isinstance(val, float):
                    val = round(val, 1)
                row.append(str(val))
            table += "| " + " | ".join(row) + " |\n"

        return f"### 📊 过去 {days} 天趋势分析 (高保真数据)\n\n{table}\n\n> 注：宏量元素来自 MFP，微量元素结合了本地高保真日志。"
    except Exception as exc:
        logger.error("趋势分析失败: {}", exc)
        return f"获取趋势失败: {exc}"

@mcp.tool()
def get_food_config() -> str:
    """
    Get the list of common foods and supplements from the local configuration.
    获取本地配置中的常用食物和补剂列表，用于提供点餐建议。

    Args:
        None | 无
    """
    try:
        mfp = get_adapter()
        conf = mfp._load_config()
        # 只返回食物和补剂部分，减少 token
        essential_conf = {
            "common_foods": conf.get("common_foods", {}),
            "regional_foods": conf.get("regional_foods", {}),
            "supplements": conf.get("supplements", {})
        }
        return f"本地食物库配置: {json.dumps(essential_conf, indent=2, ensure_ascii=False)}"
    except Exception as exc:
        return f"获取配置失败: {exc}"

@mcp.tool()
def delete_entry(date: str, entry_id: str | None = None, name: str | None = None, meal_type: str | None = None) -> str:
    """
    Delete one specific diary entry by entry id or food name, and sync the local journal.
    按条目 ID 或食物名精确删除某一条饮食记录，并同步本地高保真日志。

    先用 get_diary_entries 查到 ID（表格最右列）；name 支持精确匹配与唯一子串，
    匹配到多条时返回候选、不删除。本工具只删饮食记录，不处理运动。

    Args:
        date (str): Date in YYYY-MM-DD format. | 日期 (YYYY-MM-DD)。
        entry_id (str, optional): Entry ID from get_diary_entries. | 条目 ID。
        name (str, optional): Food name (exact or unique substring). | 食物名称。
        meal_type (str, optional): Narrow the search to one meal. | 限定餐次。
    """
    try:
        mfp = get_adapter()
        meal_map = {"breakfast": "Breakfast", "lunch": "Lunch", "dinner": "Dinner", "snack": "Snacks"}

        target_meal: str | None = None
        if meal_type:
            target_meal = meal_map.get(meal_type.strip().lower())
            if not target_meal:
                return f"未知餐次「{meal_type}」，可选：breakfast / lunch / dinner / snack。"

        if not entry_id and not name:
            return "请提供 entry_id 或 name（可先用 get_diary_entries 查询）。"

        entries = mfp.get_food_entries_from_html(date)
        if target_meal:
            entries = [e for e in entries if e.get("meal") == target_meal]
        if not entries:
            return f"{date} 没有找到可删除的饮食记录。"

        def candidates_msg(matches: list[dict[str, Any]]) -> str:
            listed = "；".join(f"{e.get('name')} (id={e.get('id')}, {e.get('meal')})" for e in matches)
            return f"「{name}」匹配到多个记录：{listed}。请用 entry_id 指定。"

        target: dict[str, Any] | None = None
        if entry_id:
            target = next((e for e in entries if str(e.get("id")) == str(entry_id)), None)
            if target is None:
                return f"{date} 没有找到 id={entry_id} 的饮食记录。"
        else:
            needle = (name or "").strip().lower()
            exact = [e for e in entries if (e.get("name") or "").strip().lower() == needle]
            if len(exact) == 1:
                target = exact[0]
            elif len(exact) > 1:
                return candidates_msg(exact)
            else:
                contained = [e for e in entries if needle and needle in (e.get("name") or "").lower()]
                if len(contained) == 1:
                    target = contained[0]
                elif len(contained) > 1:
                    return candidates_msg(contained)
                else:
                    return f"{date} 没有名称匹配「{name}」的饮食记录。"

        entry_name = target.get("name") or "未知食物"
        target_id = target.get("id")
        if not target_id:
            return f"「{entry_name}」缺少 entry id，无法删除。"

        if not mfp.delete_diary_entry(str(target_id)):
            return f"删除失败：「{entry_name}」可能已被移除。"

        removed = mfp._remove_from_journal(date, target.get("meal") or "", entry_name)
        sync_note = "本地日志已同步" if removed else "本地日志无匹配项"
        return f"已删除 {target.get('meal')} 的「{entry_name}」（id={target_id}），{sync_note}。"

    except Exception as exc:
        return f"删除失败: {exc}"


@mcp.tool()
def delete_last_entry(date: str, count: int = 1, meal_type: str | None = None, all_in_meal: bool = False) -> str:
    """
    Delete the last N food entries of a date, or every entry of one meal.
    删除指定日期最近的 N 条饮食记录，或整餐删除。

    count 始终表示「精确删除 N 条」（按日记展示顺序从后往前）；
    要清空整个餐次，请传 all_in_meal=True。运动与饮水记录不在此工具范围内。

    Args:
        date (str): Date in YYYY-MM-DD format. | 日期 (YYYY-MM-DD)。
        count (int): Exact number of entries to delete. | 精确删除的条目数。
        meal_type (str, optional): Limit deletion to one meal. | 限定餐次。
        all_in_meal (bool): Delete every entry of the meal (ignores count). | 整餐删除。
    """
    try:
        mfp = get_adapter()
        # v2 API 不返回单条 food_entry，必须从 HTML 页面解析
        food_entries = mfp.get_food_entries_from_html(date)

        # 映射餐次名称
        meal_map = {"breakfast": "Breakfast", "lunch": "Lunch", "dinner": "Dinner", "snack": "Snacks"}
        target_meal_name = meal_map.get(meal_type.lower()) if meal_type else None

        if meal_type and not target_meal_name:
            return f"未知餐次「{meal_type}」，可选：breakfast / lunch / dinner / snack。"

        if target_meal_name:
            food_entries = [e for e in food_entries if e.get("meal") == target_meal_name]
            if not food_entries:
                return f"{date} 的 {meal_type} 没有找到可以删除的饮食记录。"
        elif not food_entries:
            return f"{date} 没有找到可以删除的饮食记录。"

        if all_in_meal:
            to_delete = food_entries
        else:
            if count < 1:
                return "count 必须 ≥ 1；若要整餐删除请传 all_in_meal=True。"
            to_delete = food_entries[-count:]

        deleted_names = []
        for entry in to_delete:
            entry_id = entry.get("id")
            entry_name = entry.get("name", "未知食物")
            if entry_id and mfp.delete_diary_entry(entry_id):
                deleted_names.append(entry_name)
                mfp._remove_from_journal(date, entry.get("meal") or "", entry_name)

        if not deleted_names:
            return "未能成功删除任何条目。"

        meal_msg = f" ({meal_type})" if meal_type else ""
        return f"已成功删除以下{meal_msg}记录: {', '.join(deleted_names)}"
    except Exception as exc:
        return f"删除失败: {exc}"


@mcp.tool()
def update_entry(item: FoodItemModel, date: str, entry_id: str | None = None, name: str | None = None) -> str:
    """
    Replace one diary entry with a new food item (delete + rewrite).
    用一条新食物替换已有日记条目（删旧 + 重写；MFP 不支持原地修改）。

    先用 get_diary_entries 查到 ID；name 支持精确匹配与唯一子串，
    匹配到多条时返回候选、不修改。新条目默认沿用旧条目的餐次，
    也可用 item.meal_type 指定。

    Args:
        item (FoodItemModel): New food item. | 新的食物条目。
        date (str): Date in YYYY-MM-DD format. | 日期 (YYYY-MM-DD)。
        entry_id (str, optional): Entry ID to replace. | 被替换的条目 ID。
        name (str, optional): Food name (exact or unique substring). | 被替换的食物名。
    """
    try:
        mfp = get_adapter()
        meal_reverse = {
            "Breakfast": "breakfast",
            "Lunch": "lunch",
            "Dinner": "dinner",
            "Snacks": "snack",
        }
        if not entry_id and not name:
            return "请提供 entry_id 或 name（可先用 get_diary_entries 查询）。"

        entries = mfp.get_food_entries_from_html(date)
        if not entries:
            return f"{date} 没有找到可修改的饮食记录。"

        target: dict[str, Any] | None = None
        if entry_id:
            target = next((e for e in entries if str(e.get("id")) == str(entry_id)), None)
            if target is None:
                return f"{date} 没有找到 id={entry_id} 的饮食记录。"
        else:
            needle = (name or "").strip().lower()
            exact = [e for e in entries if (e.get("name") or "").strip().lower() == needle]
            if len(exact) == 1:
                target = exact[0]
            elif len(exact) > 1:
                listed = "；".join(f"{e.get('name')} (id={e.get('id')}, {e.get('meal')})" for e in exact)
                return f"「{name}」匹配到多个记录：{listed}。请用 entry_id 指定。"
            else:
                contained = [e for e in entries if needle and needle in (e.get("name") or "").lower()]
                if len(contained) == 1:
                    target = contained[0]
                elif len(contained) > 1:
                    listed = "；".join(f"{e.get('name')} (id={e.get('id')}, {e.get('meal')})" for e in contained)
                    return f"「{name}」匹配到多个记录：{listed}。请用 entry_id 指定。"
                else:
                    return f"{date} 没有名称匹配「{name}」的饮食记录。"

        target_name = target.get("name") or "未知食物"
        target_id = target.get("id")
        if not target_id:
            return f"「{target_name}」缺少 entry id，无法修改。"

        if item.meal_type:
            meal_key = item.meal_type.strip().lower()
            if meal_key not in meal_reverse.values():
                return f"未知餐次「{item.meal_type}」，可选：breakfast / lunch / dinner / snack。"
        else:
            meal_key = meal_reverse.get(target.get("meal") or "", "snack")

        if not mfp.delete_diary_entry(str(target_id)):
            return f"修改失败：无法删除旧条目「{target_name}」（可能已被移除）。"
        mfp._remove_from_journal(date, target.get("meal") or "", target_name)

        try:
            result = mfp.record_nutrition(date, meal_key, [item.model_dump(exclude_none=True)])
        except Exception as exc:
            return (
                f"旧条目已删除（原「{target_name}」），但写入新条目「{item.name}」失败：{exc}。"
                f"请用 record_nutrition 重新录入「{item.name}」。"
            )

        note = ""
        try:
            after = mfp.get_food_entries_from_html(date)
            # 名字会被配置/USDA 重写（甚至加品牌前缀），不能用名称比对；
            # 删 1 写 1 后条目数不变，数量下降说明新条目没落库。
            if len(after) < len(entries):
                note = "（⚠️ 未能确认新条目已落库，请用 get_diary_entries 复查）"
        except Exception as exc:
            logger.warning("更新后回读失败，跳过确认: {}", exc)

        warnings = (result or {}).get("warnings") or []
        if warnings:
            note += " " + "；".join(str(w) for w in warnings)
        return f"已用「{item.name}」替换 {date} {target.get('meal')} 的「{target_name}」{note}。"
    except Exception as exc:
        return f"修改失败: {exc}"

@mcp.tool()
def health_check() -> str:
    """
    Diagnose the server: session/cookies, local config, USDA database, goals and water endpoints.
    一键体检：会话与 Cookie、本地配置、USDA 库、目标解析、饮水读取。

    只做只读检查，不写入任何数据。会话失效时会指向 get_cookie_guide 的修复步骤。

    Args:
        None | 无
    """
    mfp = get_adapter()
    today = datetime.now().strftime("%Y-%m-%d")
    checks: list[tuple[str, str, str]] = []  # (状态, 名称, 说明)

    def run(name: str, func, describe) -> None:
        try:
            result = describe(func())
            status, detail = result if isinstance(result, tuple) else ("✅", result)
            checks.append((status, name, detail))
        except Exception as exc:
            checks.append(("❌", name, str(exc)))

    def token_desc(_: Any) -> str:
        return "Bearer token 有效"

    run("Cookie/会话", mfp._ensure_token_valid, token_desc)

    def config_desc(conf: dict[str, Any]) -> str:
        sections = [k for k in ("supplements", "common_foods", "regional_foods", "routines", "meal_combos") if conf.get(k)]
        return f"{len(sections)} 个配置段: {', '.join(sections) or '无'}"

    run("本地配置", mfp._load_config, config_desc)

    def usda_desc(rows: list[dict[str, Any]]) -> tuple[str, str]:
        if rows:
            return ("✅", f"检索正常（命中 {len(rows)} 条）")
        return ("⚠️", "检索无结果，可能是 FTS 索引或数据库异常")

    run("USDA 库", lambda: mfp.usda.search("oats", page_size=1), usda_desc)

    def goals_desc(goals: dict[str, Any]) -> str:
        source = goals.get("_source", "unknown")
        source_text = {"api": "v2 接口", "web": "网页日记"}.get(source, source)
        energy = goals.get("energy", {})
        calories = energy.get("value") if isinstance(energy, dict) else energy
        extras = [k for k in ("sodium", "sugar") if goals.get(k) is not None]
        return f"{round(float(calories or 0))} kcal，来源 {source_text}" + (f"，含 {', '.join(extras)}" if extras else "，缺 sodium/sugar")

    run("目标解析", lambda: mfp.get_nutrition_goals(today), goals_desc)
    run("饮水读取", lambda: mfp.get_water(today), lambda ml: f"{round(ml)} ml")

    lines = [
        f"{status} {name}：{detail}" if status == "✅" else f"{status} {name}：{detail}"
        for status, name, detail in checks
    ]

    blocking = any(status == "❌" and name == "Cookie/会话" for status, name, _ in checks)
    failed = [name for status, name, _ in checks if status == "❌"]
    degraded = [name for status, name, _ in checks if status == "⚠️"]

    if blocking:
        conclusion = "❌ 会话已失效，所有读写都会失败。请调用 get_cookie_guide 重新导入 Cookie。"
    elif failed or degraded:
        conclusion = f"⚠️ 有降级项：{', '.join(failed + degraded)}。其余功能可用。"
    else:
        conclusion = "✅ 全部正常"

    return f"### 🩺 Auto_Nutrition 体检 ({today})\n\n" + "\n".join(lines) + f"\n\n**结论**：{conclusion}"


@mcp.tool()
def search_exercise(query: str) -> str:
    """
    Search MyFitnessPal's exercise catalog and return exercise_id values.
    检索 MyFitnessPal 运动库，返回可用的 exercise_id。

    MFP 的动作名区分配速/器械（Running 就有 8.4/9.6/10.7 kph 等多个条目），
    名称有歧义时先用本工具查到 id，再把 id 传给 record_exercise。

    Args:
        query (str): English search term (e.g., 'running', 'bench press'). | 英文检索词。
    """
    try:
        mfp = get_adapter()
        matches = mfp.search_exercises(query)
        if not matches:
            return (
                f"没有找到匹配「{query}」的运动动作。"
                "换个英文关键词试试（如 running / cycling / bench press / yoga）。"
            )
        lines = ["| 动作 | exercise_id |", "| --- | --- |"]
        lines += [f"| {m.get('description', '')} | {m.get('id', '')} |" for m in matches]
        return f"### 🔍 运动库匹配「{query}」\n\n" + "\n".join(lines)
    except Exception as exc:
        return f"搜索运动失败: {exc}"


@mcp.tool()
def record_exercise(exercise: ExerciseModel) -> str:
    """
    Record cardiovascular or strength exercises to MyFitnessPal.
    记录有氧运动或力量训练到 MyFitnessPal。

    动作解析：给了 exercise_id 就直接用；否则按名称在 MFP 运动库检索，
    命中多个时取第一个并在输出里说明实际写入的动作名。
    热量没给时按 MET × 体重估算，输出会标注「估算」。
    力量训练需要 sets + reps；weight_kg 按公斤传入，写入时换算成磅。

    Args:
        exercise (ExerciseModel): Exercise data model. | 运动数据模型。
    """
    try:
        mfp = get_adapter()
        is_strength = exercise.exercise_type.lower() == "strength"

        matched_name = exercise.name
        exercise_id = exercise.exercise_id
        if not exercise_id:
            matches = mfp.search_exercises(exercise.name)
            if not matches:
                return (
                    f"没找到名为「{exercise.name}」的运动动作。"
                    "请先调用 search_exercise 查询英文名称，再把返回的 exercise_id 传进来。"
                )
            exact = next(
                (
                    m
                    for m in matches
                    if (m.get("description") or "").strip().lower() == exercise.name.strip().lower()
                ),
                None,
            )
            chosen = exact or matches[0]
            exercise_id = chosen.get("id")
            matched_name = chosen.get("description") or exercise.name

        if is_strength:
            if not exercise.sets or not exercise.reps:
                return "力量训练需要提供 sets（组数）和 reps（每组次数）。"
            # MFP 力量条目以组数/次数为主，duration 仅用于热量估算：
            # 每组按 3 分钟计（含组间休息），给出更接近真实训练量的估算。
            duration_min = exercise.duration_min or max(1.0, exercise.sets * 3.0)
        else:
            if not exercise.duration_min:
                return "有氧运动需要提供 duration_min（时长，分钟）。"
            duration_min = exercise.duration_min

        calories = exercise.calories_burned
        estimate_note = ""
        if not calories:
            weight = 70.0
            try:
                latest = mfp.get_latest_weight()
                if latest:
                    weight = float(latest)
            except Exception as exc:
                logger.debug("读取体重失败，估算热量回退 70kg: {}", exc)
            calories = _estimate_calories(matched_name, duration_min, weight)
            estimate_note = f"，按 {weight:g}kg 估算"

        mfp.record_exercise_entry(
            date_str=exercise.date,
            exercise_id=exercise_id,
            duration_min=duration_min,
            calories=calories,
            sets=exercise.sets if is_strength else None,
            reps=exercise.reps if is_strength else None,
            weight_kg=exercise.weight_kg if is_strength else None,
        )

        type_cn = "力量" if is_strength else "有氧"
        if is_strength:
            detail = f"{exercise.sets} 组 × {exercise.reps} 次"
            if exercise.weight_kg:
                detail += f"，{exercise.weight_kg}kg"
        else:
            detail = f"{duration_min:g} 分钟"
        output = (
            f"成功记录{type_cn}运动：{matched_name}"
            f"（{exercise.date}，{detail}，约 {round(calories)} kcal{estimate_note}）。"
        )
        warnings = _date_warnings(exercise.date)
        return output + ("\n\n" + "\n".join(warnings) if warnings else "")
    except Exception as exc:
        return f"记录运动失败: {exc}"


@mcp.tool()
def delete_exercise(date: str, entry_id: str | None = None, name: str | None = None) -> str:
    """
    Delete a logged exercise entry from MyFitnessPal.
    删除 MyFitnessPal 里已记录的运动（按 entry_id 或名称）。

    Args:
        date (str): Date in YYYY-MM-DD format. | 日期 (YYYY-MM-DD)。
        entry_id (str | None): Exercise entry id from get_diary_entries. | 运动条目 id。
        name (str | None): Exercise name, partial match allowed. | 运动名称（支持部分匹配）。
    """
    try:
        if not entry_id and not name:
            return "请提供 entry_id 或 name 来指定要删除的运动记录。"
        mfp = get_adapter()
        items = [
            i
            for i in mfp.get_diary_data(date).get("items", [])
            if i.get("type") == "exercise_entry"
        ]
        if not items:
            return f"{date} 没有运动记录。"

        if entry_id:
            target = next((i for i in items if i.get("id") == entry_id), None)
            if target is None:
                return f"{date} 没有找到 id 为「{entry_id}」的运动记录。"
        else:
            needle = (name or "").strip().lower()
            matches = [i for i in items if needle in _exercise_description(i).lower()]
            if not matches:
                return f"{date} 没有找到名称包含「{name}」的运动记录。"
            if len(matches) > 1:
                listing = "\n".join(
                    f"- {_exercise_description(i)}（id: {i.get('id')}）" for i in matches
                )
                return f"「{name}」匹配到多个运动记录，请改用 entry_id 指定：\n{listing}"
            target = matches[0]

        if not mfp.delete_exercise_entry(target.get("id")):
            return f"删除失败：{date} 没有找到该运动记录（可能已被删除）。"
        warnings = _date_warnings(date)
        return (
            f"已删除 {date} 的运动记录：{_exercise_description(target)}。"
            + ("\n\n" + "\n".join(warnings) if warnings else "")
        )
    except Exception as exc:
        return f"删除运动失败: {exc}"

@mcp.tool()
def record_measurement(measurement_type: str, value: float, date: str) -> str:
    """
    Record body weight (kg) or water intake (ml).
    记录体重（公斤）或饮水量（毫升）。

    Args:
        measurement_type (str): 'weight' or 'water'. | 'weight'(体重) 或 'water'(饮水)。
        value (float): Weight in kg or water in ml. | 体重(kg)或饮水量(ml)。
        date (str): Date in YYYY-MM-DD format. | 日期 (YYYY-MM-DD)。
    """
    try:
        mfp = get_adapter()
        warnings = _date_warnings(date)
        suffix = ("\n\n" + "\n".join(warnings)) if warnings else ""
        if measurement_type.lower() == "weight":
            result = mfp.record_weight(value, date)
            unchanged = "（数值未变，未重复写入）" if result.get("unchanged") else ""
            return f"体重 {value}kg 记录成功 ({date})。{unchanged}{suffix}"
        elif measurement_type.lower() == "water":
            mfp.record_water(int(value), date)
            return f"成功记录饮水量: {int(value)}ml ({date})。{suffix}"
        else:
            return f"未知类型 '{measurement_type}'，请使用 'weight' 或 'water'。"
    except Exception as exc:
        return f"失败: {exc}"


@mcp.tool()
def delete_measurement(measurement_type: str, date: str) -> str:
    """
    Delete a day's body weight record, or clear a day's water intake.
    删除某日体重记录，或清空某日饮水（record_measurement 的对称操作）。

    体重的「改」也是删了重写：MFP 同日重复 POST 不会更新旧值。

    Args:
        measurement_type (str): 'weight' or 'water'. | 'weight'(体重) 或 'water'(饮水)。
        date (str): Date in YYYY-MM-DD format. | 日期 (YYYY-MM-DD)。
    """
    try:
        mfp = get_adapter()
        kind = measurement_type.strip().lower()
        warnings = _date_warnings(date)
        suffix = ("\n\n" + "\n".join(warnings)) if warnings else ""

        if kind == "weight":
            deleted = mfp.delete_weight(date)
            if not deleted:
                return f"{date} 没有体重记录，无需删除。{suffix}"
            values = "、".join(f"{v:g}kg" for v in deleted)
            return f"已删除 {date} 的体重记录：{values}。{suffix}"
        if kind == "water":
            before = mfp.get_water(date)
            if before <= 0:
                return f"{date} 的饮水本来就是 0，无需清空。{suffix}"
            mfp.record_water(0, date)
            return f"已清空 {date} 的饮水记录（原 {round(before)} ml）。{suffix}"
        return f"未知类型「{measurement_type}」，请使用 weight 或 water。"
    except Exception as exc:
        return f"删除失败: {exc}"

@mcp.tool()
def lookup_food_nutrition(query: str) -> str:
    """
    Look up detailed nutrition data (including micronutrients) from the local USDA FoodData Central
    SQLite database (usda_core.db).
    从本地 USDA 权威食物数据库查询完整营养数据（含微量元素）。

    ## ⚠️ MANDATORY CONSTRAINT: query MUST be in English

    The underlying FTS5 full-text index only understands English tokens.
    Passing Chinese, Japanese, Spanish, French, or any non-English text will
    return ZERO results even if the food exists in the database.

    ## Language Translation Reference (MUST translate before calling)

    | User language input          | Correct English query       |
    |------------------------------|-----------------------------|
    | 苹果 / Manzana / りんご       | Apple                       |
    | 鸡蛋 / Huevo / Ei / Œuf      | Egg                         |
    | 牛肉 / Boeuf / Carne de res  | Beef                        |
    | 鸡胸肉 / Pechuga / 鳥胸肉    | Chicken Breast              |
    | 三文鱼 / Salmón / サーモン    | Salmon                      |
    | 糙米 / Arroz integral        | Brown Rice                  |
    | 全麦面包 / Pain complet      | Whole Wheat Bread           |
    | 菠菜 / Espinaca / Épinard    | Spinach                     |
    | 牛油果 / Aguacate / Avocat   | Avocado                     |
    | 花椰菜 / Brocoli             | Broccoli                    |
    | 燕麦 / Avena / Flocons d'avoine | Oats                     |
    | 香蕉 / Plátano / Banane      | Banana                      |
    | 西红柿 / Tomate / トマト      | Tomato                      |
    | 猪肉 / Cerdo / Porc          | Pork                        |
    | 杏仁 / Almendra / Amande     | Almond                      |
    | 豆腐 / Tofu / 두부           | Tofu                        |

    ## When NOT to call this tool
    Do NOT call this tool for regional dishes that are unlikely to exist in USDA:
    - 宫保鸡丁, 佛跳墙, 打抛猪肉饭 → Use AI estimation with a full Dict instead.
    - Paella, Rendang, Biryani → AI estimation preferred.
    - Any dish with a sauce, braise, or complex spice mix → AI estimation.

    ## Unit Normalization
    Results are per 100g. To get actual nutritional values:
      actual_value = usda_per_100g_value × (actual_grams / 100)
    Common conversions before determining actual_grams:
      1 oz = 28.35g | 1 cup ≈ 240g (liquid) | 1 tbsp ≈ 15g | 1 tsp ≈ 5g

    返回值包含 ``matched_query``（实际 FTS 检索词）与每条结果的 ``state``
    （raw/cooked/processed/unknown）及 ``state_terms``；生熟口径不同时数值差异很大，
    按生重或熟重使用时请先核对。

    Args:
        query (str): Food name in English ONLY (e.g., "chicken breast", "brown rice").
                     NEVER pass Chinese or other non-English characters here.
                     | 食物英文名称（严禁传入中文或其他非英文字符）。
    """
    try:
        mfp = get_adapter()
        meta = mfp.usda.search_with_meta(query, page_size=3)
        if not meta["results"]:
            return f"未找到 '{query}' 的 USDA 数据。请尝试更通用的英文名称。"
        return f"USDA 查询结果 (每 100g): {json.dumps(meta, indent=2, ensure_ascii=False)}"
    except Exception as exc:
        return f"USDA 查询失败: {exc}"

@mcp.tool()
def get_current_time() -> str:
    """
    Get the current system date and time (UTC and Local),
    with a suggested meal_type based on local time.
    获取当前时间，并根据本地时间自动建议对应的 meal_type。
    """
    try:
        now = datetime.now()
        utc_now = datetime.now(timezone.utc)  # noqa: UP017 - datetime.UTC 需 Python 3.11+，本项目兼容 3.10
        tz_name = time.tzname[time.daylight] if hasattr(time, 'tzname') else "Unknown"

        # 服务端计算建议 meal_type，消除 AI 推断延迟
        hour = now.hour
        if 5 <= hour < 10:
            suggested_meal = "breakfast"
        elif 10 <= hour < 14:
            suggested_meal = "lunch"
        elif 14 <= hour < 17:
            suggested_meal = "snack"
        elif 17 <= hour < 21:
            suggested_meal = "dinner"
        else:
            suggested_meal = "snack"  # 夜宵归入 snack

        res = {
            "local": now.strftime("%Y-%m-%d %H:%M:%S"),
            "utc": utc_now.strftime("%Y-%m-%d %H:%M:%S"),
            "timezone": tz_name,
            "date": now.strftime("%Y-%m-%d"),
            "day_of_week": now.strftime("%A"),
            "suggested_meal_type": suggested_meal,
        }
        return json.dumps(res, indent=2, ensure_ascii=False)
    except Exception as e:
        return f"获取时间失败: {e}"


def main():
    """MCP Server Entry Point."""
    mcp.run()

if __name__ == "__main__":
    main()
