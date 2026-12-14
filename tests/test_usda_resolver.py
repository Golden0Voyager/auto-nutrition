import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest

from mfp_adapter import CN_EN_FOOD_LEXICON, USDALocalResolver, _parse_food_state, _translate_food_query

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def resolver(usda_db):
    """Create a USDALocalResolver pointing at the test database."""
    r = USDALocalResolver.__new__(USDALocalResolver)
    r.DB_PATH = Path(usda_db)
    return r


@pytest.fixture
def legacy_usda_db(tmp_path):
    """Create a temporary USDA SQLite database with legacy flat schema."""
    db_path = tmp_path / "usda_legacy.db"
    conn = sqlite3.connect(str(db_path))
    c = conn.cursor()

    c.execute("""
        CREATE TABLE foods (
            fdc_id INTEGER PRIMARY KEY,
            description TEXT NOT NULL,
            data_type TEXT,
            energy REAL, protein REAL, carbs REAL, fat REAL,
            sodium REAL, potassium REAL, fiber REAL, sugar REAL
        )
    """)
    c.execute("CREATE VIRTUAL TABLE foods_fts USING fts5(description, fdc_id UNINDEXED)")

    foods = [
        (2001, "Apple, raw, with skin", "sr_legacy_food", 52, 0.3, 13.8, 0.2, 1, 107, 2.4, 10.4),
        (2002, "Chicken breast, boneless, skinless", "sr_legacy_food", 120, 22.5, 0, 2.6, 44, 0, 0, 0),
        (2003, "Minerals, Zinc", "survey_fndds_food", 0, 0, 0, 0, 0, 0, 0, 0),
    ]
    for row in foods:
        c.execute(
            "INSERT INTO foods (fdc_id, description, data_type, energy, protein, carbs, fat, sodium, potassium, fiber, sugar) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            row,
        )
        c.execute("INSERT INTO foods_fts (description, fdc_id) VALUES (?, ?)", (row[1], row[0]))

    conn.commit()
    conn.close()
    return str(db_path)


@pytest.fixture
def legacy_resolver(legacy_usda_db):
    r = USDALocalResolver.__new__(USDALocalResolver)
    r.DB_PATH = Path(legacy_usda_db)
    return r


@pytest.fixture
def dv_usda_db(tmp_path):
    """Create a database with foods containing DV nutrients."""
    db_path = tmp_path / "usda_dv.db"
    conn = sqlite3.connect(str(db_path))
    c = conn.cursor()

    c.execute("CREATE TABLE foods (fdc_id INTEGER PRIMARY KEY, description TEXT NOT NULL, data_type TEXT)")
    c.execute("CREATE VIRTUAL TABLE foods_fts USING fts5(description, fdc_id UNINDEXED)")
    c.execute("CREATE TABLE food_nutrients (fdc_id INTEGER, nutrient_id INTEGER, amount REAL)")

    c.execute("INSERT INTO foods VALUES (3001, 'Spinach, raw', 'sr_legacy_food')")
    c.execute("INSERT INTO foods_fts VALUES ('Spinach, raw', 3001)")

    fn_data = [
        (3001, 1008, 23), (3001, 1003, 2.9), (3001, 1005, 3.6), (3001, 1004, 0.4),
        (3001, 1087, 99), (3001, 1089, 2.7), (3001, 1106, 469), (3001, 1162, 28.1),
    ]
    c.executemany("INSERT INTO food_nutrients VALUES (?, ?, ?)", fn_data)

    conn.commit()
    conn.close()
    return str(db_path)


@pytest.fixture
def dv_resolver(dv_usda_db):
    r = USDALocalResolver.__new__(USDALocalResolver)
    r.DB_PATH = Path(dv_usda_db)
    return r


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestSearch:
    def test_search_apple(self, resolver):
        results = resolver.search("Apple", page_size=3)
        assert len(results) > 0
        assert any("Apple" in r["name"] for r in results)
        assert results[0]["calories_per_100g"] > 0
        assert "macros_per_100g" in results[0]

    def test_search_chicken(self, resolver):
        results = resolver.search("Chicken breast", page_size=3)
        assert len(results) > 0
        assert any("Chicken" in r["name"] for r in results)

    def test_search_egg(self, resolver):
        results = resolver.search("Egg", page_size=3)
        assert len(results) > 0

    def test_search_rice(self, resolver):
        results = resolver.search("Rice", page_size=3)
        assert len(results) > 0

    def test_search_banana(self, resolver):
        results = resolver.search("Banana", page_size=3)
        assert len(results) > 0

    def test_search_no_results(self, resolver):
        results = resolver.search("xyznonexistent", page_size=3)
        assert results == []

    def test_search_page_size_limit(self, resolver):
        results = resolver.search("Apple", page_size=1)
        assert len(results) <= 1

    def test_search_non_ascii_query(self, resolver):
        """中文查询应按词表改写成英文，而不是直接零命中。"""
        results = resolver.search("苹果", page_size=3)
        assert results, "「苹果」应被改写成 Apple 后命中测试库"
        assert "Apple" in results[0]["name"]

    def test_search_untranslatable_chinese_returns_empty(self, resolver):
        """词表未收录的中文要明确返回空，不能拿「g」之类的残片去瞎搜。"""
        assert resolver.search("香煎鹅肝配无花果", page_size=3) == []

    def test_search_db_not_exists(self, tmp_path):
        r = USDALocalResolver.__new__(USDALocalResolver)
        r.DB_PATH = tmp_path / "nonexistent.db"
        results = r.search("Apple", page_size=3)
        assert results == []

    def test_search_exception_handling(self, resolver):
        """Search should return empty list on exception."""
        with patch("sqlite3.connect", side_effect=Exception("db error")):
            results = resolver.search("Apple", page_size=3)
            assert results == []

    def test_search_english_word_extraction(self, resolver):
        """Query with numbers and non-alpha chars should be cleaned."""
        results = resolver.search("Apple 100g", page_size=3)
        assert len(results) > 0

    def test_search_empty_english_words(self, resolver):
        """Query with no English words should return empty."""
        results = resolver.search("12345", page_size=3)
        assert results == []

    def test_macros_per_100g_structure(self, resolver):
        results = resolver.search("Apple", page_size=1)
        assert len(results) > 0
        macros = results[0]["macros_per_100g"]
        assert isinstance(macros, dict)
        assert "protein" in macros
        assert "carbs" in macros
        assert "fat" in macros

    def test_search_filters_minerals(self, resolver):
        """Minerals/Proximates/Sugars entries should be filtered out."""
        results = resolver.search("Minerals", page_size=10)
        for r in results:
            assert not r["name"].startswith("Minerals,")

    def test_search_and_fallback_to_or(self, resolver):
        """AND query with zero results should fallback to OR."""
        results = resolver.search("Apple raw skin", page_size=3)
        assert len(results) > 0


class TestFoodRelevanceScore:
    def test_exact_first_term_match(self, resolver):
        score = resolver._food_relevance_score("Apple, raw, with skin", ["Apple"])
        assert score > 0

    def test_penalty_for_noise_words(self, resolver):
        score_noisy = resolver._food_relevance_score("Apple juice, canned", ["Apple"])
        score_clean = resolver._food_relevance_score("Apple, raw", ["Apple"])
        assert score_clean > score_noisy

    def test_bonus_for_raw_cooked(self, resolver):
        score_raw = resolver._food_relevance_score("Chicken, raw", ["Chicken"])
        score_plain = resolver._food_relevance_score("Chicken, frozen", ["Chicken"])
        assert score_raw > score_plain

    def test_short_description_bonus(self, resolver):
        score_short = resolver._food_relevance_score("Egg", ["Egg"])
        score_long = resolver._food_relevance_score("Egg, large, with added vitamin D", ["Egg"])
        assert score_short > score_long

    def test_multiple_query_words(self, resolver):
        score = resolver._food_relevance_score("Chicken breast, boneless", ["Chicken", "breast"])
        assert score > 0

    def test_no_match(self, resolver):
        score = resolver._food_relevance_score("Beef, frozen", ["Apple"])
        assert score <= 0


class TestSearchNormalized:
    def test_normalized_via_search(self, resolver):
        results = resolver.search("Apple", page_size=3)
        assert len(results) > 0
        assert results[0]["calories_per_100g"] == 52.0

    def test_energy_priority(self, resolver):
        """Foods with energy data should appear before those without."""
        results = resolver.search("Apple", page_size=10)
        energy_indices = [i for i, r in enumerate(results) if r["calories_per_100g"] > 0]
        no_energy_indices = [i for i, r in enumerate(results) if r["calories_per_100g"] == 0]
        if energy_indices and no_energy_indices:
            assert max(energy_indices) < min(no_energy_indices)


class TestSearchLegacy:
    def test_legacy_search_apple(self, legacy_resolver):
        results = legacy_resolver.search("Apple", page_size=3)
        assert len(results) > 0
        assert results[0]["calories_per_100g"] == 52

    def test_legacy_search_filters_minerals(self, legacy_resolver):
        results = legacy_resolver.search("Minerals", page_size=10)
        for r in results:
            assert not r["name"].startswith("Minerals,")

    def test_legacy_search_macros_structure(self, legacy_resolver):
        results = legacy_resolver.search("Apple", page_size=1)
        assert len(results) > 0
        macros = results[0]["macros_per_100g"]
        assert "protein" in macros
        assert "carbs" in macros
        assert "fat" in macros
        assert "sodium" in macros
        assert "potassium" in macros
        assert "fiber" in macros
        assert "sugar" in macros

    def test_legacy_or_fallback(self, legacy_usda_db):
        r = USDALocalResolver.__new__(USDALocalResolver)
        r.DB_PATH = Path(legacy_usda_db)
        results = r.search("raw chicken", page_size=3)
        assert isinstance(results, list)


class TestDvConversion:
    def test_calcium_dv_conversion(self, dv_resolver):
        results = dv_resolver.search("Spinach", page_size=1)
        assert len(results) > 0
        calcium = results[0]["macros_per_100g"].get("calcium")
        assert calcium is not None
        assert calcium == pytest.approx(round(99 / 1300.0 * 100, 1))

    def test_iron_dv_conversion(self, dv_resolver):
        results = dv_resolver.search("Spinach", page_size=1)
        iron = results[0]["macros_per_100g"].get("iron")
        assert iron is not None
        assert iron == pytest.approx(round(2.7 / 18.0 * 100, 1))

    def test_vitamin_a_dv_conversion(self, dv_resolver):
        results = dv_resolver.search("Spinach", page_size=1)
        vitamin_a = results[0]["macros_per_100g"].get("vitamin_a")
        assert vitamin_a is not None
        assert vitamin_a == pytest.approx(round(469 / 900.0 * 100, 1))

    def test_vitamin_c_dv_conversion(self, dv_resolver):
        results = dv_resolver.search("Spinach", page_size=1)
        vitamin_c = results[0]["macros_per_100g"].get("vitamin_c")
        assert vitamin_c is not None
        assert vitamin_c == pytest.approx(round(28.1 / 90.0 * 100, 1))

    def test_unknown_nutrient_skipped(self, tmp_path):
        db_path = tmp_path / "usda_unknown_nutrient.db"
        conn = sqlite3.connect(str(db_path))
        c = conn.cursor()
        c.execute("CREATE TABLE foods (fdc_id INTEGER PRIMARY KEY, description TEXT NOT NULL, data_type TEXT)")
        c.execute("CREATE VIRTUAL TABLE foods_fts USING fts5(description, fdc_id UNINDEXED)")
        c.execute("CREATE TABLE food_nutrients (fdc_id INTEGER, nutrient_id INTEGER, amount REAL)")
        c.execute("INSERT INTO foods VALUES (4001, 'Test Food', 'sr_legacy_food')")
        c.execute("INSERT INTO foods_fts VALUES ('Test Food', 4001)")
        c.executemany("INSERT INTO food_nutrients VALUES (?, ?, ?)", [
            (4001, 1008, 100), (4001, 1003, 10), (4001, 9999, 50),
        ])
        conn.commit()
        conn.close()

        r = USDALocalResolver.__new__(USDALocalResolver)
        r.DB_PATH = db_path
        results = r.search("Test Food", page_size=1)
        assert len(results) > 0


class TestChineseFoodLexicon:
    """中文食物名 → 英文查询改写。

    修复前：中文名被语言守卫「警告」后照样往下走，`re.findall` 拿不到英文词，
    直接返回空 → 记 0 kcal。用户只看到「未匹配」，不知道为什么。
    """

    def test_known_food_is_rewritten(self):
        translated, hit = _translate_food_query("鸡胸肉")
        assert hit is True
        assert "Chicken breast" in translated

    def test_longest_match_wins(self):
        """「鸡胸肉」不能被「鸡肉」抢走，否则搜到的是 Chicken 泛词。"""
        translated, _ = _translate_food_query("鸡胸肉")
        assert "Chicken breast" in translated
        assert "Chicken " not in translated.replace("Chicken breast", "")

    def test_mixed_query_keeps_english_part(self):
        """「香煎三文鱼」里没收录的字原样留下，会被后续正则丢掉。"""
        translated, hit = _translate_food_query("香煎三文鱼")
        assert hit is True
        assert "Salmon" in translated

    def test_unknown_chinese_is_not_translated(self):
        translated, hit = _translate_food_query("香煎鹅肝配无花果")
        assert hit is False
        assert translated == "香煎鹅肝配无花果"

    def test_english_query_untouched(self):
        translated, hit = _translate_food_query("Chicken breast roasted")
        assert hit is False
        assert translated == "Chicken breast roasted"

    def test_lexicon_covers_common_staples(self):
        """用户日常最容易用中文写的那批，必须都在词表里。"""
        must_have = ["燕麦", "鸡蛋", "鸡胸肉", "牛肉", "三文鱼", "米饭", "牛奶",
                     "苹果", "香蕉", "牛油果", "豆腐", "酸奶", "西兰花", "菠菜"]
        missing = [cn for cn in must_have if cn not in CN_EN_FOOD_LEXICON]
        assert not missing, f"词表缺少常见食材: {missing}"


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


class TestSearchMeta:
    def test_english_query_meta(self, resolver):
        meta = resolver.search_with_meta("Chicken breast", page_size=3)
        assert meta["query"] == "Chicken breast"
        assert meta["translated_query"] is None
        assert meta["matched_query"] == "(Chicken OR Chickens) AND (breast OR breasts)"
        assert meta["fallback"] is None
        assert meta["results"]

    def test_chinese_query_translation_meta(self, resolver):
        meta = resolver.search_with_meta("鸡胸肉", page_size=3)
        assert meta["translated_query"] == "Chicken breast"
        assert meta["matched_query"] == "(Chicken OR Chickens) AND (breast OR breasts)"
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
