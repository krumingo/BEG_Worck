"""
Р171 (FLOW-048 §5) — „Умения“: the pure parts, no database.

* the suggestion formula: min(100, round(hours / 400 × 100)), × 2/3 when the last report of the
  type is older than 12 months, half-up rounding, the 100 cap before the decay;
* the 24-type default catalog of Р171, in order, and its keyword classification (first match
  wins, case-insensitive; unmatched → „Друго“, never a skill);
* the aggregation of report lines into hours / last date / suggested % per type;
* the level / keyword validation;
* there is no delete: no DELETE route and no delete call in the service.

    PYTHONPATH=. pytest tests/test_skill_01_formula.py -q --noconftest -p no:cacheprovider
"""
from datetime import date
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.services import worker_skills as ws

TODAY = date(2026, 12, 7)


def types():
    return ws.virtual_catalog()


def kind(text):
    t = ws.classify(text, ws.compile_types(types()))
    return None if t is None else t["name"]


# ═══════════════════════════════════════════════════════════════════ formula
def test_constants_are_the_r171_ones_in_one_place():
    assert (ws.SKILL_FULL_HOURS, ws.SKILL_LOOKBACK_MONTHS, ws.SKILL_STALE_AFTER_MONTHS,
            ws.SKILL_STALE_FACTOR) == (400, 24, 12, (2, 3))
    assert ws.formula()["decision"] == "Р171"


@pytest.mark.parametrize("hours,expected", [
    (0, 0), (2, 1), (1.9, 0), (10, 3),          # 2.5 → 3 (half-up, not banker's)
    (100, 25), (200, 50), (398, 100), (400, 100), (450, 100), (5000, 100),
])
def test_percent_is_hours_over_400_capped_at_100(hours, expected):
    pct, stale = ws.suggested_percent(hours, "2026-12-01", TODAY)
    assert (pct, stale) == (expected, False)


def test_older_than_12_months_is_two_thirds_rounded():
    # 120 h → 30 % → × 2/3 = 20
    assert ws.suggested_percent(120, "2025-11-30", TODAY) == (20, True)
    # the cap first, then the decay: 1000 h → 100 → 67 (66.67 half-up)
    assert ws.suggested_percent(1000, "2024-12-20", TODAY) == (67, True)
    # 10 h → 3 → 2
    assert ws.suggested_percent(10, "2025-01-01", TODAY) == (2, True)


def test_exactly_12_months_is_not_stale_one_day_more_is():
    assert ws.suggested_percent(120, "2025-12-07", TODAY) == (30, False)
    assert ws.suggested_percent(120, "2025-12-06", TODAY) == (20, True)


def test_months_back_clamps_the_day():
    assert ws.months_back(date(2026, 3, 31), 1) == date(2026, 2, 28)
    assert ws.months_back(date(2026, 12, 7), 24) == date(2024, 12, 7)
    assert ws.months_back(date(2026, 1, 15), 12) == date(2025, 1, 15)
    assert ws.months_back(date(2028, 3, 31), 1) == date(2028, 2, 29)


# ═══════════════════════════════════════════════════════════════════ catalog
def test_the_default_catalog_is_the_24_r171_types_in_order():
    names = [t["name"] for t in ws.default_catalog()]
    assert names == [
        "Под наем (хора)", "Управление/офис", "Доставка/транспорт", "Склад",
        "Демонтаж/къртене", "Пожарни преминавания", "Хидроизолация", "Топлоизолация/фасада",
        "Камък", "Шпакловка", "Боя", "Мазилка", "Плочки", "Гипсокартон/сухо", "Зидария",
        "Замазка", "Двор/ограда/планировка", "Кофраж/бетон", "ВиК", "Електро",
        "Дограма/врати", "Монтажи", "Почистване", "Общи работи"]
    sorts = [t["sort"] for t in ws.default_catalog()]
    assert sorts == sorted(sorts) and len(set(sorts)) == 24
    assert len({t["code"] for t in ws.default_catalog()}) == 24
    assert all(t["id"].startswith("default:") for t in ws.virtual_catalog())
    assert "Друго" not in names


@pytest.mark.parametrize("text,expected", [
    ("Работник под наем – помощ", "Под наем (хора)"),       # first type wins over „помощ“
    ("Оферта и сметки в офиса", "Управление/офис"),
    ("Доставка на материали", "Доставка/транспорт"),
    ("Демонтаж на стара стена", "Демонтаж/къртене"),        # not „Монтажи“
    ("Монтаж на мивка", "ВиК"),                             # ВиК comes before Монтажи
    ("Монтаж на мебели", "Монтажи"),
    ("ГИПСОКАРТОН обшивка", "Гипсокартон/сухо"),            # case-insensitive
    ("ГК таван", "Гипсокартон/сухо"),                       # \bгк\b as a whole word
    ("шпакловка Q2", "Шпакловка"),
    ("Q3 стени", "Шпакловка"),
    ("Боядисване с латекс", "Боя"),
    ("Пкочки в банята", "Плочки"),                          # the typo of the reports
    ("Почиатване на обекта", "Почистване"),
    ("ВиК изводи", "ВиК"),
    ("ел. табло", "Електро"),
    ("Обръщане на прозорци", "Дограма/врати"),
    ("XPS цокъл", "Топлоизолация/фасада"),
    ("Общи работи", "Общи работи"),
])
def test_classification_first_match_wins(text, expected):
    assert kind(text) == expected


@pytest.mark.parametrize("text", ["", "   ", None, "разни неща", "чакане"])
def test_unmatched_text_is_other_never_a_type(text):
    assert kind(text) is None


def test_gk_is_a_whole_word_only():
    assert kind("гк") == "Гипсокартон/сухо"
    assert kind("агкх") is None


def test_an_inactive_type_does_not_classify():
    cat = types()
    for t in cat:
        if t["code"] == "paint":
            t["active"] = False
    assert ws.classify("Боядисване", ws.compile_types(cat)) is None


def test_aggregate_hours_last_date_percent_and_other():
    lines = [
        {"smr_type": "Боядисване", "hours": 8, "date": "2026-11-01"},
        {"smr_type": "Боя таван", "hours": 4, "date": "2026-11-20"},
        {"smr_type": "Плочки", "hours": 120, "date": "2025-10-01"},
        {"smr_type": "разни", "hours": 5, "date": "2026-10-01"},
        {"smr_type": "Боя", "hours": 0, "date": "2026-12-01"},      # zero hours are skipped
    ]
    out = ws.aggregate(lines, types(), TODAY)
    by = {i["name"]: i for i in out["items"]}
    assert set(by) == {"Боя", "Плочки"}
    assert (by["Боя"]["hours"], by["Боя"]["last_date"], by["Боя"]["lines"],
            by["Боя"]["suggested_percent"], by["Боя"]["stale"]) == (12.0, "2026-11-20", 2, 3, False)
    assert (by["Плочки"]["suggested_percent"], by["Плочки"]["stale"]) == (20, True)
    assert out["other"] == {"label": "Друго", "hours": 5.0, "lines": 1, "last_date": "2026-10-01"}
    assert [i["name"] for i in out["items"]] == ["Плочки", "Боя"]   # most hours first


# ═══════════════════════════════════════════════════════════════════ validation
@pytest.mark.parametrize("value", [-1, 101, 50.5, "50", True, None, [50]])
def test_level_must_be_a_whole_number_0_to_100(value):
    with pytest.raises(HTTPException) as e:
        ws.check_level(value)
    assert e.value.status_code == 400 and e.value.detail["error_code"] == "INVALID_LEVEL"


@pytest.mark.parametrize("value,expected", [(0, 0), (100, 100), (55, 55), (40.0, 40)])
def test_valid_levels(value, expected):
    assert ws.check_level(value) == expected


@pytest.mark.parametrize("value", [["("], [""], "боя", [1], ["x" * 201]])
def test_keywords_must_be_valid_regexes(value):
    with pytest.raises(HTTPException) as e:
        ws.check_keywords(value)
    assert e.value.detail["error_code"] == "INVALID_KEYWORDS"


# ═══════════════════════════════════════════════════════════════════ no hard delete
def test_there_is_no_delete_route_and_no_delete_call():
    from app.routes import worker_skills as routes
    methods = {m for r in routes.router.routes for m in getattr(r, "methods", ())}
    assert "DELETE" not in methods
    src = Path(ws.__file__).read_text(encoding="utf-8") + \
        Path(routes.__file__).read_text(encoding="utf-8")
    for call in ("delete_one", "delete_many", "find_one_and_delete", "drop("):
        assert call not in src
