"""
RC90 WP-04 — В6 (akord downtime pay) and the one leave / sick dictionary.

В6: an akord worker's classified downtime line (Р151) is paid at his hourly rate (Р158: the
rate of the day) only when the company is at fault; any other party → 0, the line is closed
(not blocked); no hourly rate → blocked; a measured akord quantity is never overridden; a
non-akord worker, an unclassified or a void classification are untouched. The reader calls
the rule (static check of the hook).

Dictionary: the canonical calendar codes, every old spelling maps onto them, GET /leave-types
returns them, and the calendar write accepts an alias and stores the canonical code.

    PYTHONPATH=. pytest tests/test_wp04_03_akord_downtime_leave.py -q --noconftest
"""
import asyncio
from pathlib import Path

import pytest

from app.services import akord_downtime_pay as v6
from app.services import leave_vocabulary as lv

AKORD = {"pay_type": "Akord", "hourly_rate": 12.5}
AKORD_DAILY = {"pay_type": "Akord", "daily_rate": 96, "standard_hours_per_day": 8}
AKORD_NONE = {"pay_type": "Akord"}
DAILY = {"pay_type": "Daily", "daily_rate": 100}


def _apply(akord, downtime, lines, profiles):
    v6.apply(akord, downtime, lines, profiles,
             is_akord=lambda p: (p or {}).get("pay_type") == "Akord",
             with_rates=lambda prof, snap: dict(prof, **(snap or {})),
             day_snapshot=lambda lns: {})
    return akord


def _line(lid="l1", worker="w1", hours=6):
    return {"line_id": lid, "worker_id": worker, "hours": hours, "format": "flat"}


BLOCKED = {"approval_id": None, "amount": 0.0, "blocked": "Акорд: няма одобрено количество"}


def test_01_company_fault_paid_at_hourly_rate():
    out = _apply({"l1": dict(BLOCKED)}, {"l1": {"responsible_party": "company"}}, [_line()], {"w1": AKORD})
    assert out["l1"]["amount"] == 75.0 and out["l1"]["blocked"] is None
    assert out["l1"]["downtime_rule"] == "V6" and out["l1"]["downtime_hourly_rate"] == 12.5


def test_01b_rate_from_daily_rate():
    out = _apply({"l1": dict(BLOCKED)}, {"l1": {"responsible_party": "company"}}, [_line(hours=4)],
                 {"w1": AKORD_DAILY})
    assert out["l1"]["amount"] == 48.0


@pytest.mark.parametrize("party", ["client", "subcontractor", "supplier", "other"])
def test_02_other_party_not_paid_and_not_blocked(party):
    out = _apply({"l1": dict(BLOCKED)}, {"l1": {"responsible_party": party}}, [_line()], {"w1": AKORD})
    assert out["l1"]["amount"] == 0.0 and out["l1"]["blocked"] is None
    assert out["l1"]["responsible_party"] == party


def test_03_company_fault_without_rate_is_blocked():
    out = _apply({"l1": dict(BLOCKED)}, {"l1": {"responsible_party": "company"}}, [_line()], {"w1": AKORD_NONE})
    assert out["l1"]["blocked"] == v6.BLOCK_NO_RATE and out["l1"]["amount"] == 0.0


def test_04_measured_quantity_is_not_overridden():
    measured = {"approval_id": "aq-1", "approved_quantity": 10, "amount": 200.0, "blocked": None}
    out = _apply({"l1": dict(measured)}, {"l1": {"responsible_party": "company"}}, [_line()], {"w1": AKORD})
    assert out["l1"] == measured


@pytest.mark.parametrize("case", ["not_akord", "no_classification", "void"])
def test_05_untouched(case):
    akord = {"l1": dict(BLOCKED)}
    down = {"l1": {"responsible_party": "company"}}
    prof = {"w1": AKORD}
    if case == "not_akord":
        prof = {"w1": DAILY}
    elif case == "no_classification":
        down = {}
    else:
        down = {"l1": {"void": "line_changed"}}
    assert _apply(akord, down, [_line()], prof) == {"l1": dict(BLOCKED)}


def test_06_the_reader_applies_the_rule_before_costing():
    src = Path("app/services/labor_cost_reader.py").read_text(encoding="utf-8")
    hook = src.index("akord_downtime_pay.apply(")
    assert src.index("down = await downtime_terms(") < hook < src.index("_cost(everything, profiles, runs, akord")


# ═══════════════════════════════════════════════════════════════════ dictionary
def test_10_codes_and_labels():
    assert lv.CODES == ["working", "sick_paid", "sick_unpaid", "vacation_paid", "vacation_unpaid",
                        "absent_unauthorized", "day_off", "holiday"]
    for t in lv.TYPES:
        assert t["label_bg"] and t["label_en"] and t["kind"] in ("work", "sick", "vacation", "absence", "rest")


@pytest.mark.parametrize("raw,code", [
    ("SickLeave", "sick_paid"), ("SICK", "sick_paid"), ("sick", "sick_paid"), ("болен", "sick_paid"),
    ("Vacation", "vacation_paid"), ("LEAVE", "vacation_paid"), ("Leave", "vacation_paid"),
    ("отпуска", "vacation_paid"), ("ABSENT_UNEXCUSED", "absent_unauthorized"), ("Present", "working"),
    ("WORKING", "working"), ("sick_unpaid", "sick_unpaid"), (" holiday ", "holiday"),
    ("unknown", None), ("", None), (None, None)])
def test_11_aliases(raw, code):
    assert lv.canonical(raw) == code


def test_12_every_alias_points_to_a_code():
    assert set(lv.ALIASES.values()) <= set(lv.CODES)


def _cal_app(monkeypatch, op):
    from fastapi import FastAPI
    import app.db as appdb
    from app.deps import auth as deps_auth
    from app.master_data.deps import ENV_MODE
    from app.routes import overhead_realtime

    monkeypatch.setenv(ENV_MODE, "off")
    monkeypatch.setenv("PERMISSION_SERVICE_MODE", "off")
    for module in (appdb, deps_auth, overhead_realtime):
        monkeypatch.setattr(module, "db", op)
    app = FastAPI()
    app.include_router(overhead_realtime.router, prefix="/api")
    return app


def _tok(uid, role):
    from app.deps.auth import create_token
    return {"Authorization": "Bearer " + create_token({"user_id": uid, "org_id": "org-cal", "role": role})}


def test_13_endpoint_and_alias_write(monkeypatch):
    import httpx
    from mongomock_motor import AsyncMongoMockClient

    async def go():
        op = AsyncMongoMockClient()["wp04_cal"]
        for uid, role in (("adm", "Admin"), ("tec", "Technician")):
            await op.users.insert_one({"id": uid, "org_id": "org-cal", "role": role, "is_active": True,
                                       "email": uid + "@wp04.example", "first_name": uid, "last_name": "T"})
        app = _cal_app(monkeypatch, op)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://cal") as c:
            r = await c.get("/api/leave-types", headers=_tok("tec", "Technician"))
            assert r.status_code == 200 and r.json()["codes"] == lv.CODES
            assert (await c.get("/api/leave-types")).status_code in (401, 403)
            w = await c.post("/api/worker-calendar", headers=_tok("adm", "Admin"),
                             json={"worker_id": "w1", "date": "2026-12-01", "status": "SickLeave"})
            assert w.status_code == 201, w.text
            assert w.json()["status"] == "sick_paid"
            bad = await c.post("/api/worker-calendar", headers=_tok("adm", "Admin"),
                               json={"worker_id": "w1", "date": "2026-12-02", "status": "party"})
            assert bad.status_code == 400
            stored = await op.worker_calendar.find({}, {"_id": 0, "status": 1}).to_list(10)
            assert [s["status"] for s in stored] == ["sick_paid"]
    asyncio.run(go())
