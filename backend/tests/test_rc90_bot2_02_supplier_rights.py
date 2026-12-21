"""
BOT-2 «Склад» — доставка от доставчик (Р128, Р130, Р188(3)) и полевите складови права
зад флаг RC90_FIELD_WAREHOUSE_RIGHTS (WP-01b). Само сценарии, които МИНАВАТ.
"""
import uuid

import pytest

from tests.rc90_bot2_support import GLUE, P1, P2, SUP, WH, World, code


@pytest.fixture
def w(monkeypatch):
    world = World(monkeypatch)
    world.stock(GLUE, 100)
    yield world
    world.close()


@pytest.fixture
def off(monkeypatch):
    world = World(monkeypatch, flag=False)
    world.stock(GLUE, 100)
    yield world
    world.close()


def _supplier_delivery(w, qty=10, invoice=("file-inv-1",), before_depart=True):
    req = w.approved(source="supplier")
    r = w.take(req)
    tid = r.json()["trip"]["id"]
    w.load_all(tid)
    if invoice and before_depart:
        assert w.post("drv", "/deliveries/%s/invoice" % tid,
                      {"file_ids": list(invoice)}).status_code == 200
    r = w.depart(tid, without_invoice=not invoice)
    assert r.status_code == 200, r.text
    w.unload(tid)
    r = w.accept(tid, req, {0: qty})
    assert r.status_code == 200, r.text
    return req, tid


def _inbox(w):
    r = w.get("owner", "/material-matching/office-inbox")
    assert r.status_code == 200, r.text
    return r.json()["receipts"]


def _resolve(w, movement_id, who="owner", **body):
    return w.post(who, "/material-matching/receipts/%s/resolve" % movement_id, body)


# ═══════════════════════════════════════════════════════ Р128 / Р130
def test_supplier_leaves_only_with_an_invoice_photo_or_an_explicit_choice(w):
    req = w.approved(source="supplier")
    tid = w.take(req).json()["trip"]["id"]
    w.load_all(tid)
    assert code(w.depart(tid)) == "INVOICE_PHOTO_MISSING"
    assert w.depart(tid, without_invoice=True).status_code == 200
    assert any("без снимка" in h["text"] for h in w.history(req["id"]))
    assert w.movements("dispatch_warehouse_to_project") == []     # nothing from our stock


def test_supplier_delivery_is_quantity_only_and_signals_the_office(w):
    req, _ = _supplier_delivery(w)
    [mv] = w.movements("receive_from_supplier_to_project")
    assert float(str(mv.get("unit_value") or 0)) == 0
    assert mv["destination"]["location_id"] == P1 and mv["actor_id"] == "tech"
    assert "file-inv-1" in mv["file_ids"]
    assert w.req(req["id"])["invoice_file_ids"] == ["file-inv-1"]
    assert {n["user_id"] for n in w.db.notifications.find(
        {"type": "material_receipt_needs_invoice"})} >= {"owner", "admin"}
    [row] = _inbox(w)
    assert row["movement_id"] == mv["movement_id"] and row["status"] == "pending"


def test_invoice_photo_after_departure_is_still_linked_to_the_request(w):
    req = w.approved(source="supplier")
    tid = w.to_the_road(req, without_invoice=True)
    assert w.post("drv", "/deliveries/%s/invoice" % tid,
                  {"file_ids": ["file-late"]}).status_code == 200
    assert w.req(req["id"])["invoice_file_ids"] == ["file-late"]
    assert w.post("drv", "/deliveries/%s/invoice" % tid, {"file_ids": []}).status_code == 422
    assert w.post("drv2", "/deliveries/%s/invoice" % tid,
                  {"file_ids": ["x"]}).status_code == 403


def test_the_signal_closes_only_with_a_document_or_client_material(w):
    _supplier_delivery(w)
    mid = _inbox(w)[0]["movement_id"]
    assert code(_resolve(w, mid, kind="other", note="x")) == "RESOLUTION_REMOVED"
    assert code(_resolve(w, mid, kind="client_supplied", explanation="x")) == "RESOLUTION_REMOVED"
    assert code(_resolve(w, mid, kind="whatever")) == "UNKNOWN_RESOLUTION"
    assert code(_resolve(w, mid, kind="invoice_line")) == "INVOICE_LINE_REQUIRED"
    assert code(_resolve(w, mid, kind="warehouse_issue")) == "WAREHOUSE_MOVEMENT_REQUIRED"
    for who in ("tech", "sm", "drv", "worker", "whk", "viewer"):
        assert _resolve(w, mid, who=who, kind="client_supplied").status_code == 403, who
    assert [r["movement_id"] for r in _inbox(w)] == [mid]          # still open
    r = _resolve(w, mid, kind="client_supplied", note="донесено от клиента")
    assert r.status_code == 200, r.text
    assert _inbox(w) == []


# ═══════════════════════════════════════════════════════ WP-01b rights
def _move(w, who, action, **kw):
    body = {"action": action, "item_id": GLUE, "unit": "чувал", "quantity": "1",
            "idempotency_key": "bot2-" + uuid.uuid4().hex}
    body.update(kw)
    return w.post(who, "/warehouse/canonical/movements", body)


def _receive(w, who, project):
    return _move(w, who, "receive_from_supplier_to_project",
                 source={"location_type": "supplier", "location_id": SUP},
                 destination={"location_type": "project", "location_id": project})


def _dispatch(w, who, project):
    return _move(w, who, "dispatch_warehouse_to_project",
                 source={"location_type": "central_warehouse", "location_id": WH}, project_id=project)


def test_flag_off_driver_and_technician_are_refused(off):
    req = off.approved()
    tid = off.take(req).json()["trip"]["id"]
    off.load_all(tid)
    assert off.depart(tid).status_code == 403                      # Driver
    assert off.movements("dispatch_warehouse_to_project") == []
    for who in ("drv", "tech", "sm", "worker", "viewer"):
        assert _dispatch(off, who, P1).status_code == 403, who
        assert _receive(off, who, P1).status_code == 403, who
    mine = off.approved(mode="technician_self")
    r = off.post("tech", "/material-requests/%s/accept" % mine["id"],
                 {"lines": [{"line_id": mine["lines"][0]["id"], "qty": 10}]})
    assert r.status_code == 403, r.text                            # Technician
    sup = off.approved(source="supplier")
    t2 = off.take(sup, "drv2").json()["trip"]["id"]
    off.load_all(t2, "drv2")
    assert off.depart(t2, "drv2", without_invoice=True).status_code == 200
    off.unload(t2, P1, "drv2")
    assert off.accept(t2, sup, {0: 10}).status_code == 403         # Technician, supplier
    assert off.movements("receive_from_supplier_to_project") == []
    assert off.req(sup["id"])["lines"][0]["qty_fulfilled"] == 0


def test_flag_on_technician_only_on_the_objects_of_his_team(w):
    assert _receive(w, "tech", P1).status_code == 200
    assert _receive(w, "tech", P2).status_code == 403
    assert _dispatch(w, "tech", P2).status_code == 403
    assert _receive(w, "tech2", P1).status_code == 403
    assert _dispatch(w, "tech", P1).status_code == 200
    req = w.approved(project=P2, who="tech2")
    tid = w.unloaded(req, project=P2)
    assert w.accept(tid, req, {0: 10}, project=P2, who="tech").status_code == 403
    assert w.accept(tid, req, {0: 10}, project=P2, who="tech2").status_code == 200


def test_flag_on_driver_gets_dispatch_only(w):
    assert _receive(w, "drv", P1).status_code == 403
    assert _move(w, "drv", "receive_from_supplier",
                 source={"location_type": "supplier", "location_id": SUP},
                 destination={"location_type": "central_warehouse", "location_id": WH}).status_code == 403
    for action in ("accept_project_delivery", "consume_smr", "write_off"):
        r = _move(w, "drv", action, project_id=P1,
                  source={"location_type": "project", "location_id": P1})
        assert r.status_code in (403, 422), (action, r.text)
    assert w.movements("receive_from_supplier_to_project") == []
    assert w.movements("accept_project_delivery") == []


def test_flag_on_gives_nothing_to_worker_or_viewer_and_sm_no_dispatch(w):
    for who in ("worker", "viewer"):
        assert _dispatch(w, who, P1).status_code == 403, who
        assert _receive(w, who, P1).status_code == 403, who
    assert _dispatch(w, "sm", P1).status_code == 403
    assert _receive(w, "sm", P1).status_code == 200
    assert _receive(w, "sm", P2).status_code == 403
