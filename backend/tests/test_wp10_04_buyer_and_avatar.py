"""
RC90 fix-10b — две правила за достъп до снимки.

1. Купувачът вижда снимката на СВОЯ бон и когато офисът я е качил вместо него (Р200 В8, R20):
   само чете, само своя бон. Колегите му на обекта не виждат нищо.
2. Публичният адрес за снимка на служител дава само снимката, която някой носи в момента
   (FG-540): сменената снимка остава само за качилия я, за човека и за Admin/Owner.
Само mongomock. Данните са измислени.

    PYTHONPATH=. pytest --noconftest -q -p no:cacheprovider tests/test_wp10_04_buyer_and_avatar.py
"""
import pytest

from tests.rc90_bot6_common import ORG, ORG_B, P, headers, key, photo, run, upload


# ═════════════════════════════════════════ the buyer and the photo of the receipt
async def _receipt(c, op, rid, buyer, *, uploader="acc", **form):
    """The office photographs a receipt and enters it for ``buyer``."""
    up = await upload(c, uploader, photo(), category="receipt", **form)
    assert up.status_code == 200, up.text
    await op.ocr_invoice_intake.insert_one({
        "id": rid, "org_id": ORG, "flow": "receipt", "project_id": P, "media_id": up.json()["id"],
        "created_by": uploader, "buyer_user_id": buyer, "created_at": "2026-12-21T10:00:00+00:00"})
    return up.json()


async def _doors(c, up, rid, who):
    mid, h = up["id"], headers(who)
    by_receipt = await c.get("/api/media?context_type=ocrIntake&context_id=%s" % rid, headers=h)
    gallery = await c.get("/api/media/gallery?project_id=%s" % P, headers=h)
    return {
        "card": (await c.get("/api/media/" + mid, headers=h)).status_code == 200,
        "file": (await c.get(up["url"], headers=h)).status_code == 200,
        "receipt": mid in [m["id"] for m in by_receipt.json()],
        "gallery": gallery.status_code == 200 and mid in [m["id"] for m in gallery.json()["items"]],
    }


@pytest.mark.parametrize("uploader", ["acc", "admin", "owner"])
def test_the_buyer_sees_the_photo_the_office_uploaded_for_them(monkeypatch, tmp_path, uploader):
    async def scenario(c, op, fake):
        up = await _receipt(c, op, "r-1", "tech", uploader=uploader)
        assert all((await _doors(c, up, "r-1", "tech")).values()), await _doors(c, up, "r-1", "tech")
        for who in ("tech2", "sm", "viewer", "outsider"):
            assert not any((await _doors(c, up, "r-1", who)).values()), who
    run(monkeypatch, tmp_path, scenario)


def test_only_their_own_receipt_not_the_next_one(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        mine = await _receipt(c, op, "r-1", "tech")
        his = await _receipt(c, op, "r-2", "tech2")
        nobody = await _receipt(c, op, "r-3", None)
        assert all((await _doors(c, mine, "r-1", "tech")).values())
        assert not any((await _doors(c, his, "r-2", "tech")).values())
        assert not any((await _doors(c, nobody, "r-3", "tech")).values())
        # the office gives the receipt to somebody else → the right moves with it
        await op.ocr_invoice_intake.update_one({"id": "r-1"}, {"$set": {"buyer_user_id": "tech2"}})
        assert not any((await _doors(c, mine, "r-1", "tech")).values())
        assert all((await _doors(c, mine, "r-1", "tech2")).values())
    run(monkeypatch, tmp_path, scenario)


def test_the_buyer_only_reads(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        for buyer in ("tech", "sm"):
            up = await _receipt(c, op, "r-" + buyer, buyer, uploader="admin", context_type="project", context_id=P)
            mid = up["id"]
            for r in (await c.patch("/api/media/" + mid, headers=headers(buyer), json={"category": "general"}),
                      await c.post("/api/media/bulk-tag", headers=headers(buyer),
                                   json={"file_ids": [mid], "add": ["roof"]}),
                      await c.post("/api/media/link", headers=headers(buyer),
                                   json={"media_id": mid, "context_type": "project", "context_id": P}),
                      await c.post("/api/media/%s/unlink" % mid, headers=headers(buyer),
                                   json={"context_type": "project", "context_id": P, "reason": "x"}),
                      await c.post("/api/media/%s/archive" % mid, headers=headers(buyer, key()),
                                   json={"reason": "x"})):
                assert r.status_code == 403, (buyer, r.request.url, r.text)
            row = (await c.get("/api/media/" + mid, headers=headers(buyer))).json()
            assert not [k for k in row if k.startswith("_")]
    run(monkeypatch, tmp_path, scenario)


def test_a_receipt_of_another_firm_and_an_archived_photo_give_nothing(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        up = (await upload(c, "acc", photo(), category="receipt")).json()
        await op.ocr_invoice_intake.insert_one({"id": "r-b", "org_id": ORG_B, "flow": "receipt",
                                                "media_id": up["id"], "buyer_user_id": "tech"})
        assert (await c.get(up["url"], headers=headers("tech"))).status_code == 403
        mine = await _receipt(c, op, "r-1", "tech")
        await op.media_files.update_one({"id": mine["id"]}, {"$set": {"status": "archived"}})
        assert (await c.get(mine["url"], headers=headers("tech"))).status_code == 410
    run(monkeypatch, tmp_path, scenario)


# ═════════════════════════════════════════ the photo of an employee
async def _face(c, op, uid, *, uploader="owner", coll="users", form="/api/media/avatar/%s"):
    up = (await upload(c, uploader, photo(), context_type="profile", context_id=uid)).json()
    name = up["url"].rsplit("/", 1)[-1]
    flt = {"id": uid} if coll == "users" else {"user_id": uid, "org_id": ORG}
    await op[coll].update_one(flt, {"$set": {"avatar_url": form % name}}, upsert=coll != "users")
    return up, name


def test_the_replaced_photo_is_no_longer_public(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        old, old_name = await _face(c, op, "tech2")
        assert (await c.get("/api/media/avatar/" + old_name)).status_code == 200
        new, new_name = await _face(c, op, "tech2")
        assert new_name != old_name
        assert (await c.get("/api/media/avatar/" + new_name)).status_code == 200
        assert (await c.get("/api/media/avatar/" + old_name)).status_code == 404
        for who, status in (("tech", 403), ("sm", 403), ("viewer", 403), ("acc", 403), ("b-owner", 404),
                            ("tech2", 200), ("admin", 200), ("owner", 200)):
            r = await c.get("/api/media/file/" + old_name, headers=headers(who))
            assert r.status_code == status, (who, r.text)
        # the bytes and the row stay (Р88): nothing was deleted
        assert (tmp_path / old_name).exists() and await op.media_files.find_one({"id": old["id"]})
    run(monkeypatch, tmp_path, scenario)


@pytest.mark.parametrize("coll,form", [("users", "/api/media/file/%s"),
                                       ("users", "https://firm.example/api/media/avatar/%s"),
                                       ("employee_profiles", "/api/media/avatar/%s")])
def test_the_current_photo_is_found_in_every_form_it_is_kept(monkeypatch, tmp_path, coll, form):
    async def scenario(c, op, fake):
        _, name = await _face(c, op, "tech2", coll=coll, form=form)
        assert (await c.get("/api/media/avatar/" + name)).status_code == 200
    run(monkeypatch, tmp_path, scenario)


def test_nothing_else_is_public(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        site = (await upload(c, "tech", photo(), context_type="project", context_id=P)).json()
        name = site["url"].rsplit("/", 1)[-1]
        assert (await c.get("/api/media/avatar/" + name)).status_code == 404
        # carried by somebody of ANOTHER firm only → still closed
        await op.users.update_one({"id": "b-owner"}, {"$set": {"avatar_url": "/api/media/avatar/" + name}})
        assert (await c.get("/api/media/avatar/" + name)).status_code == 404
        # a file nobody registered
        (tmp_path / "loose.png").write_bytes(photo())
        await op.users.update_one({"id": "tech"}, {"$set": {"avatar_url": "/api/media/avatar/loose.png"}})
        assert (await c.get("/api/media/avatar/loose.png")).status_code == 404
        # an archived photo is closed too
        up, face = await _face(c, op, "sm")
        await op.media_files.update_one({"id": up["id"]}, {"$set": {"status": "archived"}})
        assert (await c.get("/api/media/avatar/" + face)).status_code == 404
    run(monkeypatch, tmp_path, scenario)
