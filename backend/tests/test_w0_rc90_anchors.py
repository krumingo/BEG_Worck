"""RC90 WP-00 — the anchor blocks in the shared "hot" files stay intact.

docs/ops/MASTER_PLAN_90.md B1.3: in every hot file each package has its own block
``=== RC90 WP-NN [TAG] BEGIN ===`` … ``=== RC90 WP-NN [TAG] END ===`` and writes only
between those two lines; at least one line that is not an anchor separates two blocks,
so git merges parallel packages without a conflict. This DB-free test (gate w0) fails
when a block is missing, duplicated, nested, unbalanced or glued to its neighbour.
docs/ops/RC90_ANCHORS.md lists the blocks.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

BACK = ["01", "03", "04", "05", "07", "09", "10", "11", "12", "13", "14", "15", "16"]
FRONT = ["01", "02", "03", "04", "05", "06", "08", "10", "11", "12", "13", "14", "15", "16"]

# file -> {tag: [packages]}; tag "" = the file's only region
EXPECTED = {
    "backend/server.py": {"ROUTERS": BACK, "STARTUP": BACK},
    "backend/app/tenancy/ownership.py": {"": BACK},
    "backend/app/models/__init__.py": {"": BACK},
    "ops/ci/gates.py": {"": BACK},
    "backend/app/permissions/finance_read.py": {"FINANCE_READS": BACK, "NOT_MONEY": BACK},
    "backend/app/permissions/money_write.py": {"": BACK},
    "frontend/src/App.js": {"IMPORTS": FRONT, "ROUTES": FRONT},
    "frontend/src/lib/analytics.js": {"": FRONT},
    "frontend/src/components/DashboardLayout.js": {"IMPORTS": FRONT, "NAV": FRONT, "TABS": ["01"]},
    # RC90 WP-12: the project page is WP-12's; it keeps blocks for the WP-13 / WP-15 tabs
    "frontend/src/pages/ProjectDetailPage.js": {"IMPORTS": ["13", "15"], "TABS": ["13", "15"],
                                              "OVERVIEW": ["13"], "PANELS": ["13", "15"]},
}

ANCHOR = re.compile(r"^\s*(?:#|//|\{/\*)\s*=== RC90 WP-(\d{2})(?: ([A-Z_]+))? (BEGIN|END) ===(?:\s*\*/\})?\s*$")
LOOSE = re.compile(r"RC90 WP-\d")


def _blocks(rel):
    lines = (ROOT / rel).read_text(encoding="utf-8").splitlines()
    blocks, open_block, last_end = [], None, None
    for no, line in enumerate(lines, 1):
        m = ANCHOR.match(line)
        if not m:
            assert not (LOOSE.search(line) and "===" in line), f"{rel}:{no}: malformed anchor: {line!r}"
            continue
        wp, tag, kind = m.group(1), m.group(2) or "", m.group(3)
        if kind == "BEGIN":
            assert open_block is None, f"{rel}:{no}: WP-{wp} {tag} BEGIN inside WP-{open_block[0]} block"
            assert last_end != no - 1, f"{rel}:{no}: no free line between two blocks"
            open_block = (wp, tag, no)
        else:
            assert open_block and open_block[:2] == (wp, tag), f"{rel}:{no}: END without its BEGIN"
            blocks.append((wp, tag))
            open_block, last_end = None, no
    assert open_block is None, f"{rel}: WP-{open_block[0]} {open_block[1]} BEGIN without END"
    return blocks


@pytest.mark.parametrize("rel", sorted(EXPECTED))
def test_hot_file_has_every_block_once(rel):
    blocks = _blocks(rel)
    assert len(blocks) == len(set(blocks)), f"{rel}: a block appears twice"
    expected = {(wp, tag) for tag, wps in EXPECTED[rel].items() for wp in wps}
    assert set(blocks) == expected, (
        f"{rel}: missing {sorted(expected - set(blocks))}, unexpected {sorted(set(blocks) - expected)}")
