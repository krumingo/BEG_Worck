"""
Е1 „График“ (Р170, FLOW-027) — the pure engine: CPM on small examples with a known result,
the Bulgarian working calendar (weekends and official holidays 2026–2027), norms and durations,
the keyword suggestion of the work type and the automatic technological order.

DB-free. ``PYTHONPATH=. pytest tests/test_grafik_01_engine.py -q --noconftest``
"""
from datetime import date

import pytest

from app.services import schedule_calendar as cal
from app.services import schedule_engine as eng


def T(tid, d, *deps, pin=None):
    return {"id": tid, "duration_days": d, "pinned_index": pin,
            "predecessors": [dict({"type": "FS", "lag_days": 0, "overlap_percent": None},
                                  **(x if isinstance(x, dict) else {"predecessor_id": x}))
                             for x in deps]}


# ═══════════════════════════════════════════════════════════════════════ CPM
def test_cpm_classic_network_known_result():
    """A(3) → B(2), A → C(4), B → D(2), C → D: the path A–C–D is critical (9 days), B has
    2 days of float."""
    r = eng.compute_cpm([T("A", 3), T("B", 2, "A"), T("C", 4, "A"), T("D", 2, "B", "C")])
    t = r["tasks"]
    assert (r["start"], r["finish"]) == (0, 8)
    assert {k: (v["es"], v["ef"]) for k, v in t.items()} == {
        "A": (0, 2), "B": (3, 4), "C": (3, 6), "D": (7, 8)}
    assert {k: (v["ls"], v["lf"]) for k, v in t.items()} == {
        "A": (0, 2), "B": (5, 6), "C": (3, 6), "D": (7, 8)}
    assert {k: v["total_float"] for k, v in t.items()} == {"A": 0, "B": 2, "C": 0, "D": 0}
    assert sorted(k for k, v in t.items() if v["critical"]) == ["A", "C", "D"]


def test_cpm_ss_lag_and_percent_overlap_are_the_same_link():
    """SS + 2 days on a 4-day predecessor == 50 % overlap; both tasks critical."""
    ss = eng.compute_cpm([T("A", 4), T("B", 3, {"predecessor_id": "A", "type": "SS",
                                                 "lag_days": 2})])
    pct = eng.compute_cpm([T("A", 4), T("B", 3, {"predecessor_id": "A",
                                                  "overlap_percent": 50})])
    for r in (ss, pct):
        assert (r["tasks"]["B"]["es"], r["tasks"]["B"]["ef"], r["finish"]) == (2, 4, 4)
        assert r["tasks"]["A"]["critical"] and r["tasks"]["B"]["critical"]


def test_cpm_negative_fs_lag_overlaps_by_days():
    r = eng.compute_cpm([T("A", 3), T("B", 2, {"predecessor_id": "A", "lag_days": -1})])
    assert (r["tasks"]["B"]["es"], r["tasks"]["B"]["ef"]) == (2, 3)


def test_cpm_parallel_branch_float_and_pin():
    """A pinned start is "start no earlier than": a free task moves to its pin; a linked task
    never starts before its links allow."""
    r = eng.compute_cpm([T("A", 5), T("X", 1, pin=2), T("B", 1, "A", pin=1)])
    assert r["tasks"]["X"]["es"] == 2 and r["tasks"]["X"]["total_float"] == 3
    assert r["tasks"]["B"]["es"] == 5           # the link (A ends on 4) wins over the pin 1
    assert r["finish"] == 5


def test_cpm_cycle_is_refused():
    with pytest.raises(eng.CycleError) as e:
        eng.compute_cpm([T("A", 1, "C"), T("B", 1, "A"), T("C", 1, "B"), T("D", 1)])
    assert e.value.task_ids == ["A", "B", "C"]


def test_validate_dependencies():
    ok = eng.validate_dependencies("B", [{"predecessor_id": "A", "type": "SS", "lag_days": 2}],
                                   ["A", "B"])
    assert ok == [{"predecessor_id": "A", "type": "SS", "lag_days": 2, "overlap_percent": None}]
    for bad in ([{"predecessor_id": "B"}], [{"predecessor_id": "Z"}],
                [{"predecessor_id": "A", "type": "FF"}], [{"predecessor_id": "A", "lag_days": 1.5}],
                [{"predecessor_id": "A", "overlap_percent": 120}],
                [{"predecessor_id": "A"}, {"predecessor_id": "A"}]):
        with pytest.raises(ValueError):
            eng.validate_dependencies("B", bad, ["A", "B"])


# ═══════════════════════════════════════════════════════════════════════ calendar
def test_orthodox_easter_and_listed_holidays():
    assert cal.orthodox_easter(2026) == date(2026, 4, 12)
    assert cal.orthodox_easter(2027) == date(2027, 5, 2)
    for d in ("2026-01-01", "2026-03-03", "2026-04-10", "2026-04-13", "2026-05-01",
              "2026-05-06", "2026-05-25", "2026-09-07", "2026-09-22", "2026-12-24",
              "2026-12-25", "2026-12-28", "2027-04-30", "2027-05-03", "2027-05-04",
              "2027-05-24", "2027-12-27", "2027-12-28"):
        assert not cal.is_workday(date.fromisoformat(d)), d
    # ordinary working days, and a weekend
    assert cal.is_workday(date(2026, 12, 29)) and cal.is_workday(date(2027, 5, 5))
    assert not cal.is_workday(date(2026, 12, 12)) and not cal.is_workday(date(2026, 12, 13))


def test_weekend_holiday_moves_to_the_next_working_day():
    """чл. 154(2) КТ: 24 May 2026 (Sunday) → Monday 25 May off; 1 May 2027 (Saturday) → the
    first free working day after Easter Monday, Tuesday 4 May."""
    assert "154" in cal.HOLIDAYS[date(2026, 5, 25)]
    assert "154" in cal.HOLIDAYS[date(2027, 5, 4)]
    assert date(2026, 12, 29) not in cal.HOLIDAYS


def test_work_calendar_skips_weekends_and_holidays():
    """A 5-day task from Wed 23.12.2026: 23, 29, 30, 31 Dec, 4 Jan (24–28 Dec and 1 Jan off)."""
    c = cal.WorkCalendar(date(2026, 12, 23))
    days = [c.date_of(i).isoformat() for i in range(5)]
    assert days == ["2026-12-23", "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-04"]
    assert c.index_of(date(2027, 1, 1)) == 4          # a holiday maps to the next working day
    assert c.date_of(-1) == date(2026, 12, 22)
    # a start on a Saturday moves to Monday
    assert cal.WorkCalendar(date(2026, 12, 12)).anchor == date(2026, 12, 14)
    assert cal.covers(date(2027, 6, 1)) and not cal.covers(date(2028, 1, 3))


# ═══════════════════════════════════════════════════════════════════════ norms
def test_norm_from_the_offer_line_wins_over_any_rate():
    n = eng.task_numbers({"qty": 100, "labor_hours_per_unit": 0.5, "labor_unit_cost": 6},
                         12.0, "assigned", 2)
    assert (n["norm_source"], n["planned_hours"], n["duration_days"]) == ("offer", 50.0, 4)
    assert (n["rate_eur_h"], n["norm_basis"]) == (None, "none")      # no rate was used


def test_norm_from_labor_price_and_the_rate_of_the_assigned_or_the_company():
    """Р176: no hours per unit → (labor €/unit) ÷ (rate of the assigned people, else the
    company average)."""
    n = eng.task_numbers({"qty": 40, "labor_unit_cost": 6}, 12.0, "assigned", 1)
    assert (n["norm_source"], n["norm_hours_per_unit"], n["planned_hours"], n["duration_days"],
            n["rate_eur_h"], n["norm_basis"]) == ("worker_rate", 0.5, 20.0, 3, 12.0, "assigned")
    c = eng.task_numbers({"qty": 40, "labor_unit_cost": 6}, 24.0, "company", 1)
    assert (c["norm_source"], c["planned_hours"], c["norm_basis"]) == ("company_rate", 10.0,
                                                                        "company")


def test_task_rate_assigned_mean_else_company_else_none():
    rates = {"u1": 12.0, "u2": 24.0, "u0": 0.0}
    assert eng.task_rate(["u1"], rates, 30.0) == (12.0, "assigned")            # one person
    assert eng.task_rate(["u1", "u2"], rates, 30.0) == (18.0, "assigned")      # mean of two
    assert eng.task_rate(["u1", "u0", "ux"], rates, 30.0) == (12.0, "assigned")  # rate > 0 only
    assert eng.task_rate([], rates, 30.0) == (30.0, "company")                 # nobody assigned
    assert eng.task_rate(["u0", "ux"], rates, 30.0) == (30.0, "company")       # nobody has one
    assert eng.task_rate(["u0"], rates, None) == (None, "none")
    assert eng.task_rate([], {}, None) == (None, "none")


def test_norm_missing_is_not_invented_and_manual_duration_wins():
    n = eng.task_numbers({"qty": 40, "labor_unit_cost": 6}, None, "none", 1)
    assert (n["norm_source"], n["planned_hours"], n["duration_days"],
            n["duration_source"]) == ("missing", None, 1, "minimum")
    z = eng.task_numbers({"qty": 40, "labor_unit_cost": 0}, 20.0, "company", 1)
    assert (z["norm_source"], z["rate_eur_h"]) == ("missing", None)   # no labor price
    m = eng.task_numbers({"qty": 100, "labor_hours_per_unit": 0.5}, None, "none", 2, 7)
    assert (m["duration_days"], m["computed_duration_days"], m["duration_source"]) == (7, 4, "manual")


def test_the_default_catalog_starts_without_rates():
    cat = eng.default_catalog()
    names = [t["name"] for t in cat]
    for n in ("Шпакловка", "Боя", "Мазилка", "Плочки", "Гипсокартон/сухо", "Зидария", "Замазка",
              "Хидроизолация", "Топлоизолация/фасада", "Камък", "ВиК", "Електро",
              "Кофраж/бетон", "Двор/ограда/планировка", "Демонтаж/къртене", "Дограма/врати",
              "Монтажи", "Пожарни преминавания", "Почистване", "Доставка/транспорт",
              "Общи работи", "Управление/офис"):
        assert n in names
    assert len(cat) == 22 and all(t["avg_hourly_rate"] is None for t in cat)
    rank = {t["name"]: t["sequence_rank"] for t in cat}
    assert rank["Зидария"] < rank["Мазилка"] < rank["Шпакловка"] < rank["Боя"]


# ═══════════════════════════════════════════════════════════════════ suggestion + order
def _types():
    return [{"id": "wt-" + t["code"], **t} for t in eng.default_catalog()]


@pytest.mark.parametrize("name,code", [
    ("Боядисване с латекс в два слоя", "paint"),
    ("Гипсова шпакловка по стени", "skim"),
    ("Демонтаж на стари плочки", "demolition"),
    ("Полагане на гранитогрес", "tiles"),
    ("Монтаж на мивка", "plumbing"),
    ("Монтаж на конзоли", "installations"),
    ("Изтегляне на кабел ПВ-А1", "electrical"),
    ("Облицовка с мрамор", "stone"),
    ("Окачен таван от гипсокартон", "drywall"),
    ("Направа на нещо, включително материали", "general"),
])
def test_keyword_suggestion(name, code):
    wt, source = eng.suggest_work_type({"activity_name": name, "activity_type": "Общо"}, _types())
    assert wt == "wt-" + code, name
    assert source == ("fallback" if code == "general" else "keyword")


def test_automatic_order_follows_sequence_rank_with_type_overlap():
    types = {t["id"]: t for t in _types()}
    tasks = [{"id": i, "work_type_id": "wt-" + c} for i, c in
             (("m", "masonry"), ("p", "plaster"), ("s", "skim"), ("b", "paint"),
              ("v", "plumbing"), ("e", "electrical"), ("o", "management"))]
    deps = eng.default_dependencies(tasks, types)
    assert deps["m"] == [] and deps["o"] == []           # first rank; management not chained
    assert sorted(d["predecessor_id"] for d in deps["v"]) == ["m"]
    assert sorted(d["predecessor_id"] for d in deps["p"]) == ["e", "v"]   # ВиК ∥ Електро
    assert [d["predecessor_id"] for d in deps["b"]] == ["s"]
    assert deps["b"][0]["overlap_percent"] == 30           # Боя: 30 % overlap by default
    # zones: a task follows the previous rank of its own zone only
    tasks2 = [{"id": "s1", "work_type_id": "wt-skim", "zone": "Ет. 1"},
              {"id": "s2", "work_type_id": "wt-skim", "zone": "Ет. 2"},
              {"id": "b1", "work_type_id": "wt-paint", "zone": "Ет. 1"}]
    assert [d["predecessor_id"] for d in eng.default_dependencies(tasks2, types)["b1"]] == ["s1"]


def test_baseline_has_no_writer_except_create():
    """Static: the only writer of ``schedule_baselines`` is ``insert_one`` in create_baseline."""
    import inspect
    from app.services import project_schedule as svc
    src = inspect.getsource(svc)
    for op_name in ("update_one", "update_many", "replace_one", "delete_one", "delete_many",
                    "find_one_and_update", "find_one_and_delete", "find_one_and_replace"):
        assert "schedule_baselines.%s" % op_name not in src
    assert src.count("schedule_baselines.insert_one") == 1


# ═══════════════════════════════════════════════ review fixes (оркестратор, 08.12.2026)
def test_percent_overlap_never_lets_a_short_successor_finish_first():
    """ВиК 10 days → Мазилка 1 day with 20 % overlap. As a pure SS link the plaster would
    start on day 8 and end on day 8, BEFORE the plumbing (day 9). The overlap also keeps
    finish-to-finish: the plaster ends on day 9, with the plumbing."""
    r = eng.compute_cpm([T("V", 10), T("M", 1, {"predecessor_id": "V", "overlap_percent": 20})])
    t = r["tasks"]
    assert (t["V"]["es"], t["V"]["ef"]) == (0, 9)
    assert (t["M"]["es"], t["M"]["ef"]) == (9, 9)
    assert r["finish"] == 9 and t["V"]["critical"] and t["M"]["critical"]
    # a long successor is untouched by the guard: SS + ceil(10 × 0.8) = 8
    r2 = eng.compute_cpm([T("V", 10), T("M", 5, {"predecessor_id": "V", "overlap_percent": 20})])
    assert (r2["tasks"]["M"]["es"], r2["tasks"]["M"]["ef"]) == (8, 12)
    # an overlap in days (FS −3) too: a 1-day task after a 5-day one ends on day 4, not 2
    r3 = eng.compute_cpm([T("A", 5), T("B", 1, {"predecessor_id": "A", "lag_days": -3})])
    assert (r3["tasks"]["B"]["es"], r3["tasks"]["B"]["ef"]) == (4, 4)
    # a plain SS link set by hand stays a pure SS
    r4 = eng.compute_cpm([T("A", 5), T("B", 1, {"predecessor_id": "A", "type": "SS",
                                                 "lag_days": 1})])
    assert (r4["tasks"]["B"]["es"], r4["tasks"]["B"]["ef"]) == (1, 1)
    # backward pass: the predecessor's latest finish is bound by the successor's (FF)
    r5 = eng.compute_cpm([T("V", 10), T("M", 1, {"predecessor_id": "V", "overlap_percent": 20}),
                          T("X", 12)])
    assert r5["tasks"]["V"]["lf"] == 11 and r5["tasks"]["V"]["total_float"] == 2


def test_zones_search_back_to_the_closest_rank_with_the_same_zone():
    """Masonry on floor 2, plumbing on floor 1 only, plaster on floor 2: the plaster follows
    the masonry of floor 2 (the plumbing rank has nothing on floor 2) — it is never left
    without a predecessor to start on day 0."""
    types = {t["id"]: t for t in _types()}
    tasks = [{"id": "m2", "work_type_id": "wt-masonry", "zone": "Ет. 2"},
             {"id": "v1", "work_type_id": "wt-plumbing", "zone": "Ет. 1"},
             {"id": "p2", "work_type_id": "wt-plaster", "zone": "Ет. 2"},
             {"id": "p1", "work_type_id": "wt-plaster", "zone": "Ет. 1"}]
    deps = eng.default_dependencies(tasks, types)
    assert [d["predecessor_id"] for d in deps["p2"]] == ["m2"]
    assert [d["predecessor_id"] for d in deps["p1"]] == ["v1"]       # the closest rank wins
    assert deps["v1"] == []           # no floor-1 masonry: the first of its zone
    r = eng.compute_cpm([{"id": t["id"], "duration_days": 3, "pinned_index": None,
                          "predecessors": deps[t["id"]]} for t in tasks])
    assert r["tasks"]["p2"]["es"] > 0


@pytest.mark.parametrize("raw,qty,status", [
    (40, 40.0, "ok"), ("12,5", 12.5, "ok"), ("1 234,5", 1234.5, "ok"), ("1.234,5", 1234.5, "ok"),
    ("1,234.5", 1234.5, "ok"), (0, 0.0, "ok"), (None, None, "missing"), ("", None, "missing"),
    (-3, None, "invalid"), ("-2,5", None, "invalid"), ("abc", None, "invalid"),
    (True, None, "invalid"), (float("nan"), None, "invalid")])
def test_offer_quantity_is_read_or_marked(raw, qty, status):
    assert eng.line_qty({"qty": raw}) == (qty, status)


def test_an_invalid_quantity_gives_no_hours_never_zero_or_negative():
    for raw in (-10, "abc", None):
        n = eng.task_numbers({"qty": raw, "labor_hours_per_unit": 0.5}, None, "none", 2)
        assert (n["planned_hours"], n["duration_days"], n["duration_source"]) == (None, 1, "minimum")
        assert n["qty_status"] in ("invalid", "missing")
    n = eng.task_numbers({"qty": "12,5", "labor_hours_per_unit": "2"}, None, "none", 1)
    assert (n["qty_status"], n["planned_hours"], n["duration_days"]) == ("ok", 25.0, 4)
    n = eng.task_numbers({"qty": "40", "labor_unit_cost": "6,0"}, 12.0, "company", 1)
    assert (n["norm_source"], n["planned_hours"]) == ("company_rate", 20.0)


def test_screen_holidays_reach_past_the_plan_and_dates_are_bounded():
    """A bar stretched past the plan's finish must still skip the holidays after it."""
    days = {h["date"] for h in cal.screen_holidays(date(2026, 12, 1), date(2026, 12, 10))}
    assert {"2026-12-24", "2027-01-01", "2027-03-03", "2027-05-03"} <= days
    assert "2026-01-01" in days                            # and before the start
    assert cal.in_range(date(2026, 12, 14)) and not cal.in_range(date(9999, 12, 31))
    assert not cal.in_range(date(1999, 12, 31)) and not cal.in_range(None)


def test_the_visible_rate_origin_is_not_a_money_key_and_the_rate_is():
    """SEC-02 must catch the new money key and must not hide where the rate came from."""
    from app.permissions.finance_read import is_money_key
    from app.routes.project_schedule import MONEY_KEYS
    assert is_money_key("rate_eur_h") and "rate_eur_h" in MONEY_KEYS
    for k in ("norm_basis", "norm_source", "assignee_ids", "assignees", "crew_size"):
        assert not is_money_key(k), k


# ═══════════════════════════════════════════════════════════ Р177: days ↔ person-days
def test_person_days_become_whole_days_for_the_crew():
    assert eng.days_from_person_days(10, 3) == 4          # ⌈10 ÷ 3⌉
    assert eng.days_from_person_days(10, 2) == 5
    assert eng.days_from_person_days(6, 2) == 3
    assert eng.days_from_person_days(0.5, 1) == 1         # at least one day
    assert eng.days_from_person_days(9, 0) == 9           # no crew → one person


def test_finish_date_counts_working_days_inclusive():
    from datetime import date as d
    from app.services import schedule_calendar as c
    assert c.workdays_between(d(2027, 1, 15), d(2027, 1, 19)) == 3       # Fri, Mon, Tue
    assert c.workdays_between(d(2027, 1, 15), d(2027, 1, 15)) == 1
    assert c.workdays_between(d(2027, 1, 15), d(2027, 1, 14)) == 0
    # 23.12.2026 → 04.01.2027: Бъдни вечер, Коледа and Нова година are not working days
    assert c.workdays_between(d(2026, 12, 23), d(2027, 1, 4)) == 5
