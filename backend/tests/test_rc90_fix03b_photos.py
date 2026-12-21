"""
RC90 fix-03b — „Guidance photos" в картата на обекта: снимка на бон не се дава на екипа (Р200, В8).

    PYTHONPATH=. pytest tests/test_rc90_fix03b_photos.py -q --noconftest -p no:cacheprovider
"""


def test_the_object_card_does_not_name_a_receipt_photo_to_the_crew(monkeypatch, tmp_path):
    from tests.rc90_bot6_common import P as OBJ, ROLES, intake_from_photo, photo, run as run6, upload
    from tests.rc90_bot6_common import ORG as FIRM
    import app.routes.technician as tech_routes

    async def scenario(c, op, fake):
        receipt, _ = await intake_from_photo(c, "tech")
        plain = (await upload(c, "sm", photo("plan"), name="plan.png", context_type="project", context_id=OBJ)).json()["id"]
        await op.media_files.insert_one({"id": "old", "org_id": FIRM, "context_type": "project", "context_id": OBJ,
                                         "url": "/x", "filename": "old.png", "status": "archived"})

        async def shown(who):
            card = await tech_routes.get_site_detail(OBJ, {"id": who, "org_id": FIRM, "role": ROLES[who]})
            assert all(set(p) == {"id", "url", "filename"} for p in card["guidance_photos"])
            return {p["id"] for p in card["guidance_photos"]}
        assert await shown("tech2") == {plain}
        assert await shown("owner") == {plain, receipt}
    run6(monkeypatch, tmp_path, scenario)
