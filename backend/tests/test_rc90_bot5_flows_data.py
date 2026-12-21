"""
BOT-5 «Данни и права» — FLOW-015, 026, 032, 033, 036, 040 (the data side of the rights).

WP-15 (FLOW-032 сливане, FLOW-033 Център за качество, FLOW-036 хронология, FLOW-040 одит) and
WP-16 (FLOW-026 аларми) are NOT on rc90/int yet: every scenario for a thing those packages must
build is an ``xfail(strict=True, reason="BOT5-NN липсва …")`` — when the package lands, the
scenario turns XPASS, fails the strict mark and tells whoever merges to re-run BOT-5.

    PYTHONPATH=. pytest tests/test_rc90_bot5_flows_data.py -q --noconftest
"""
from __future__ import annotations

import re

import pytest

pytest.importorskip("mongomock_motor")

from tests.rc90_bot5_common import (                               # noqa: E402
    FIELD, ORG, ROLES8, UID, build_world, money_leaks,
)
from tests.rc90_bot5_frontend import SRC                            # noqa: E402


@pytest.fixture(scope="module")
def world():
    mp = pytest.MonkeyPatch()
    w = build_world(mp)
    yield w
    mp.undo()


def app_paths():
    import server
    return {r.path for r in server.app.routes if hasattr(r, "path")}


def app_js():
    return (SRC / "App.js").read_text(encoding="utf-8")


def all_frontend_text():
    return "\n".join(p.read_text(encoding="utf-8", errors="ignore")
                     for p in SRC.rglob("*.js") if "__tests__" not in p.parts)


# ═══════════════════════════════════════════════ FLOW-032 Master Data — «Права»
@pytest.mark.parametrize("role", ["Worker",
                                  pytest.param("Technician", marks=pytest.mark.xfail(strict=True, reason="BOT5-11")),
                                  pytest.param("Driver", marks=pytest.mark.xfail(strict=True, reason="BOT5-11"))])
def test_032_the_field_roles_may_propose_a_new_record(world, role):
    """FLOW-032 Права: «теренен потребител: предлага нов запис/алиас»."""
    r = world.post(role, "/api/master-data/pending", json={
        "entity_type": "item", "raw_value": "Лепило измислено", "source_channel": "manual"})
    assert r.status_code != 403, (role, r.text[:200])


@pytest.mark.parametrize("role", ["Worker", "Technician", "Driver", "Viewer", "Warehousekeeper",
                                  "Accountant", "SiteManager"])
def test_032b_only_owner_and_admin_decide_a_pending_record_and_merge(world, role):
    for method, path, body in (
        ("post", "/api/master-data/pending/p1/approve", {"confirmation": True}),
        ("post", "/api/master-data/pending/p1/reject", {"reason": "тест"}),
        ("post", "/api/master-data/merge/preview", {"entity_type": "item", "source_id": "a", "target_id": "b"}),
    ):
        r = getattr(world, method)(role, path, json=body)
        assert r.status_code == 403, (role, path, r.status_code, r.text[:160])


@pytest.mark.parametrize("role", ["Worker", "Technician", "Driver", "Viewer", "Warehousekeeper"])
def test_032c_the_field_does_not_read_the_review_queue(world, role):
    assert world.get(role, "/api/master-data/pending").status_code == 403


@pytest.mark.parametrize("role", ["Owner", "Admin", "SiteManager", "Accountant"])
def test_032d_the_office_reads_the_review_queue(world, role):
    assert world.get(role, "/api/master-data/pending").status_code == 200


def test_032e_the_merge_screen_of_the_counterparties_exists():
    """WP-15: «Дубликати» in «Контрагенти» — preview, reason, merge, history of both records."""
    page = (SRC / "pages" / "CounterpartiesPage.js").read_text(encoding="utf-8")
    dialog = (SRC / "components" / "CounterpartyMergeDialog.js").read_text(encoding="utf-8")
    assert "CounterpartyMergeDialog" in page
    assert "/counterparties/merge-preview" in dialog and "/counterparties/merge" in dialog
    assert "merge-history" in page + dialog


@pytest.mark.xfail(strict=True, reason="BOT5-12 (md_*): чака Approval W0-07 — сървърът отказва всяко сливане")
def test_032f_the_merge_screen_of_the_canonical_records_exists():
    """The canonical ``md_*`` merge cannot execute before the Approval runtime
    (``app/master_data/merge.py``); a screen for it now would only show a refusal."""
    pages = (SRC / "pages" / "MasterDataReviewPage.js").read_text(encoding="utf-8")
    assert re.search(r"merge/preview|master-data/merge", all_frontend_text()), "no screen calls /master-data/merge"
    assert re.search(r"Дубликати|Duplicates", pages)


# ═══════════════════════════════════════════════ FLOW-033 Център за качество на данните
def test_033_the_data_quality_screen_and_route_exist():
    assert 'path="/data-quality"' in app_js(), "no /data-quality route"
    assert (SRC / "pages" / "DataQualityPage.js").exists()


def test_033b_the_data_quality_api_exists():
    assert any("data-quality" in p or "/dq" in p for p in app_paths()), "no read route for dq_issues"


# ═══════════════════════════════════════════════ FLOW-036 Хронология на обекта
def test_036_the_project_timeline_exists():
    """The tab is called «История» (WP-15); its label is in i18n/parts/wp-15."""
    assert (SRC / "components" / "ProjectTimeline.js").exists(), "no ProjectTimeline component"
    page = (SRC / "pages" / "ProjectDetailPage.js").read_text(encoding="utf-8")
    assert "<ProjectTimeline" in page and 'data-testid="tab-history"' in page, "no «История» tab"


def test_036b_a_field_role_does_not_read_the_project_timeline(world):
    """Whatever the timeline route is called, a field role gets no company money history."""
    cands = [p for p in app_paths() if "timeline" in p or "chronolog" in p]
    assert cands, "no timeline route"
    for role in ("Worker", "Driver", "Viewer", "Warehousekeeper"):
        assert world.get(role, "/api/projects/prj-a/timeline").status_code == 403, role
    assert world.get("Owner", "/api/projects/prj-a/timeline").status_code == 200


# ═══════════════════════════════════════════════ FLOW-040 Одит
def test_040_the_audit_events_read_route_exists():
    assert "/api/audit/events" in app_paths(), "no GET /audit/events"


def test_040b_audit_logs_are_not_read_by_the_field_or_the_office(world):
    for role in ("Worker", "Technician", "Driver", "Viewer", "Warehousekeeper", "Accountant", "SiteManager"):
        r = world.get(role, "/api/audit-logs")
        assert r.status_code == 403, (role, r.status_code)


def test_040c_a_change_of_rights_is_audited_and_the_chain_hash_is_there(monkeypatch):
    w = build_world(monkeypatch, mode="shadow")
    assert w.put("Owner", f"/api/users/{UID['Viewer']}", json={"role": "Worker"}).status_code == 200
    ev = w.run(w.op.audit_events.find({"action": "user.role_status_changed"}, {"_id": 0}).to_list(5))
    assert ev, "no audit event"
    assert any("hash" in k for k in ev[0]), list(ev[0])


# ═══════════════════════════════════════════════ FLOW-026 Аларми
@pytest.mark.parametrize("role", ["Worker", "Technician", "Driver", "Viewer", "Warehousekeeper"])
@pytest.mark.parametrize("path", ["/api/alarms", "/api/alarms/count", "/api/alarms/dashboard"])
def test_026_a_cash_alarm_reaches_the_field_without_its_amount(monkeypatch, role, path):
    """FLOW-026 + Р182: the alarm may be seen, but a loss/cash alarm shows no amount to a role
    that does not see money."""
    w = build_world(monkeypatch)
    w.run(w.op.alarm_events.insert_one({
        "id": "al1", "org_id": ORG, "status": "active", "severity": "critical", "type": "cash",
        "title": "Загуба 987.65 EUR на обект A-01", "message": "Загуба 987.65 EUR",
        "triggered_at": "2026-12-10T08:00:00+00:00", "metric_value": 987.65, "site_id": "prj-a"}))
    r = w.get(role, path)
    assert r.status_code in (200, 403), r.status_code
    assert "987.65" not in r.text and "987,65" not in r.text


def test_026a_the_rules_are_closed_to_the_field(world):
    for role in ("Worker", "Technician", "Driver", "Viewer", "Warehousekeeper"):
        assert world.post(role, "/api/alarm-rules", json={"name": "x", "condition": {}, "severity": "info"}
                          ).status_code in (403, 422), role
        assert world.put(role, "/api/alarms/nope/resolve", json={}).status_code in (403, 404), role


@pytest.mark.xfail(strict=True, reason="BOT5-17 липсва")
def test_026b_alarm_rules_have_a_screen():
    assert re.search(r"alarm-rules", "\n".join(
        (SRC / "pages" / n).read_text(encoding="utf-8") for n in ("AlarmsDashboardPage.js",))), \
        "AlarmsDashboardPage does not use /alarm-rules — the rules have no screen"


@pytest.mark.xfail(strict=True, reason="BOT5-18 липсва")
def test_026c_five_levels_and_ignore_needs_a_reason():
    eng = (SRC.parents[1] / "backend" / "app" / "services" / "alarm_engine.py").read_text(encoding="utf-8")
    levels = set(re.findall(r'"(info|low|medium|high|critical|warning|urgent|blocker|notice)"', eng))
    assert len(levels) >= 5, ("levels in the engine", sorted(levels))
    assert "ignore" in (SRC.parents[1] / "backend" / "app" / "routes" / "alarms.py").read_text(encoding="utf-8")


# ═══════════════════════════════════════════════ FLOW-015 Табла
@pytest.mark.parametrize("role", FIELD)
@pytest.mark.parametrize("path", ["/api/dashboard/pending-payments", "/api/finance/stats", "/api/cashflow/forecast",
                                  "/api/org/pnl-attribution", "/api/finance/aging-report"])
def test_015_company_money_dashboards_are_closed_to_the_field(world, role, path):
    r = world.get(role, path)
    assert r.status_code in (403, 404), (role, path, r.status_code)
    if r.status_code == 200:
        assert money_leaks(r.json()) == []


@pytest.mark.parametrize("role", ["Owner", "Admin", "Accountant"])
def test_015b_the_company_dashboard_opens_for_the_finance_roles(world, role):
    assert world.get(role, "/api/dashboard/stats").status_code == 200
