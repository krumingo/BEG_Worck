"""RC90 WP-12 / BOT4-20 — „Приеми“ само с писмен носител (FLOW-003 Interim Approval Receipt).

Старите приемания (OFF-01, внос Р172) остават валидни без преглед. Данните са измислени.
    TX: виж tests/rc90_bot4_support.py (real = replica set)
"""
from tests import rc90_bot4_support as support
from tests.rc90_bot4_support import (OFFER, ORG_A, PRJ, accepted_act, act_from_offer, code_of, events,
                                     hdr, invoice_of, ok, real, run)
from tests.test_rc90_bot4_03_offer_act import new_offer

PDF = {"mime_type": "application/pdf", "content_type": "application/pdf", "status": "uploaded"}


async def _file(op, fid, org=ORG_A, **kw):
    await op.media_files.insert_one({"id": fid, "file_id": fid, "org_id": org, "owner_user_id": "acct-a",
                                     "context_type": None, "context_id": None, **PDF, **kw})


def _signed(fid):
    return {"approval_method": "signed_pdf", "evidence_file_id": fid}


async def _accept(c, oid, body, who="acct-a", key=None):
    return await c.post("/api/offers/%s/accept" % oid, headers=hdr(who, key), json=body)


def _rel(kind, rid, **kw):
    return {"type": kind, "id": rid, "project_id": rid, **kw}


@real
def test_01_the_carrier_is_a_live_pdf_of_the_same_company(monkeypatch):
    async def sc(c, op):
        offer = ok(await new_offer(c), 201)
        oid = offer["id"]
        # чернова: първо статусът
        assert (await _accept(c, oid, None)).status_code == 400
        ok(await c.post("/api/offers/%s/send" % oid, headers=hdr("owner-a")))
        await _file(op, "f-ok")
        await _file(op, "f-b", org="org-b")
        await _file(op, "f-arch", status="archived")
        await _file(op, "f-jpg", mime_type="image/jpeg", content_type="application/pdf")
        await _file(op, "f-other", context_type="project", context_id="prj-other",
                    relations=[_rel("project", "prj-other")])
        await _file(op, "f-gone", context_type="project", context_id="prj-other",
                    relations=[_rel("project", "prj-other"),
                               _rel("project", PRJ, removed_at="2026-12-01T00:00:00+00:00")])
        for body, want in ((None, "APPROVAL_CARRIER_REQUIRED"),
                           ({"approval_method": "internal_unspecified", "evidence_file_id": "f-ok"},
                            "APPROVAL_CARRIER_REQUIRED"),
                           ({"approval_method": "verified_email"}, "VERIFIED_EMAIL_NOT_SUPPORTED"),
                           ({"approval_method": "signed_pdf"}, "EVIDENCE_FILE_REQUIRED"),
                           (_signed("f-b"), "EVIDENCE_FILE_NOT_FOUND"),
                           (_signed("f-arch"), "EVIDENCE_FILE_ARCHIVED"),
                           (_signed("f-jpg"), "EVIDENCE_FILE_NOT_PDF"),
                           (_signed("f-other"), "EVIDENCE_FILE_NOT_LINKABLE"),
                           (_signed("f-gone"), "EVIDENCE_FILE_NOT_LINKABLE")):
            r = await _accept(c, oid, body)
            assert r.status_code == 422 and code_of(r) == want, (body, r.text)
        assert (await op.offers.find_one({"id": oid}))["status"] == "Sent"
        assert await events(op, "offers.offer.accepted") == 0
        r = await _accept(c, oid, _signed("f-ok"), who="site-a")
        assert r.status_code == 403
        done = ok(await _accept(c, oid, _signed("f-ok")))
        assert done["status"] == "Accepted" and done["approval"]["evidence_file_id"] == "f-ok"
        assert await events(op, "offers.offer.accepted") == 1
    run(monkeypatch, sc, backend="real")


@real
def test_02_a_file_linked_also_to_this_project_is_accepted(monkeypatch):
    """Същият файл може да има няколко връзки (WP-10) — важи и втората."""
    async def sc(c, op):
        oid = ok(await new_offer(c), 201)["id"]
        ok(await c.post("/api/offers/%s/send" % oid, headers=hdr("owner-a")))
        await _file(op, "f-two", context_type="project", context_id="prj-other",
                    relations=[_rel("project", "prj-other"), _rel("project", PRJ)])
        ok(await _accept(c, oid, _signed("f-two")))
    run(monkeypatch, sc, backend="real")


@real
def test_03_offers_accepted_before_the_rule_stay_as_they_are(monkeypatch):
    """OFF-01 / Р172: приета без носител — чете се, актува се и се фактурира без нова проверка."""
    async def sc(c, op):
        old = {"method": "internal_unspecified", "channel": "internal", "evidence_file_id": None,
               "note": "Договор от 2026", "version": 1, "accepted_by": "owner-a"}
        await op.offers.update_one({"id": OFFER}, {"$set": {"status": "Accepted", "approval": old}})
        got = ok(await c.get("/api/offers/%s" % OFFER, headers=hdr("acct-a")))
        assert got["status"] == "Accepted" and got["approval"]["method"] == "internal_unspecified"
        act = await accepted_act(c, 10)
        ok(await invoice_of(c, act), 201)
        ok(await act_from_offer(c, 5), 201)
        doc = await op.offers.find_one({"id": OFFER}, {"_id": 0})
        assert doc["approval"] == old and doc["status"] == "Accepted"
    run(monkeypatch, sc, backend="real")


@real
def test_04_the_office_uploads_the_pdf_and_accepts(monkeypatch, tmp_path):
    """Целият път на екрана: POST /media/upload без връзка → /accept; екипът на обекта не вижда файла."""
    monkeypatch.setenv("MEDIA_UPLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(support, "ROUTERS", tuple(support.ROUTERS) + ("media",))

    async def sc(c, op):
        oid = ok(await new_offer(c), 201)["id"]
        ok(await c.post("/api/offers/%s/send" % oid, headers=hdr("owner-a")))
        up = await c.post("/api/media/upload", headers=hdr("acct-a"),
                          files={"file": ("signed.pdf", b"%PDF-1.4 proba", "application/pdf")})
        assert up.status_code in (200, 201), up.text
        fid = up.json()["file_id"]
        ok(await _accept(c, oid, _signed(fid)))
        assert (await c.get("/api/media/%s" % fid, headers=hdr("site-a"))).status_code == 403
        assert (await c.get("/api/media/%s" % fid, headers=hdr("owner-a"))).status_code == 200
    run(monkeypatch, sc, backend="real")
