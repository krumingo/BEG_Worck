"""RC90 guard — no new MongoDB collection without Krum's decision.

Krum's rule: no new tables (collections) that duplicate existing ones. This
DB-free test collects every collection name the backend code uses and fails
when one is not in the checked-in allow-list ``docs/ops/COLLECTIONS_ALLOWLIST.txt``.
A new name goes into that file only together with an explicit decision
Р-number from Krum (see the file header).

What counts as "uses a collection" (static, by AST, outside backend/tests):
  * ``<db-ish>.<name>`` — attribute access on a database-like receiver
    (``db``, ``tenant``, ``tdb``, ``sys_db``, ``self._db``, ``op``, ``sy``, …)
    that is not a method/property of the database object itself;
  * ``<db-ish>["<name>"]`` — subscript with a string literal or a string
    constant defined at module level;
  * ``.get_collection("<name>")`` / ``.collection("<name>")`` on any receiver.
Names built at run time (``db[variable]``) cannot be resolved statically and
are not checked.

    python backend/tests/test_w0_rc90_collections_allowlist.py   # print the names in use
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
ALLOWLIST = ROOT / "docs" / "ops" / "COLLECTIONS_ALLOWLIST.txt"

# Code that talks to MongoDB (tests and fixtures are excluded on purpose).
SCAN = ["app", "scripts", "tools", "server.py", "w0_02_validation_env.py"]

# A receiver is "database-like" when its last identifier matches this.
DB_RECEIVER = re.compile(r"^(?:.*_)?(?:db|database|tenant|tdb)$|^(?:sy|op)$")

# Attributes of a database / TenantData object that are not collections.
NOT_COLLECTIONS = frozenset({
    "client", "name", "command", "org_id", "collection", "entity", "get_collection",
    "list_collection_names", "list_collections", "drop_collection", "create_collection",
    "transaction_client", "with_options", "codec_options", "read_preference",
    "write_concern", "read_concern", "aggregate", "watch", "validate_collection",
    "dereference", "cursor_command", "get_database", "for_user", "for_context",
    "for_resolved_org", "for_owner_of",
})
# Keys of a tenant-registry record read as ``tenant["id"]`` — not collections.
RECORD_KEYS = frozenset({"id", "org_id", "name", "status", "db_name", "database"})
ACCESSOR_CALLS = frozenset({"get_collection", "collection"})
VALID_NAME = re.compile(r"^[a-z][a-z0-9_]*$")


def _files():
    for entry in SCAN:
        path = BACKEND / entry
        if path.is_file():
            yield path
        elif path.is_dir():
            yield from sorted(p for p in path.rglob("*.py") if "__pycache__" not in p.parts)


def _last_ident(node) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _module_constants(tree) -> dict:
    out = {}
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            value = node.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                for t in targets:
                    if isinstance(t, ast.Name):
                        out[t.id] = value.value
    return out


def _parse_all():
    trees = {}
    for path in _files():
        trees[path] = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return trees


def collect_collections() -> dict:
    """{collection name: sorted list of 'path:line' where it is used}."""
    trees = _parse_all()
    local = {p: _module_constants(t) for p, t in trees.items()}
    global_consts: dict = {}
    for consts in local.values():
        for k, v in consts.items():
            global_consts.setdefault(k, set()).add(v)

    def resolve(node, path):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name):
            if node.id in local[path]:
                return local[path][node.id]
            vals = global_consts.get(node.id)
            if vals and len(vals) == 1:
                return next(iter(vals))
        return None

    found: dict = {}

    def add(name, path, node):
        if name and VALID_NAME.match(name):
            rel = path.relative_to(ROOT).as_posix()
            found.setdefault(name, set()).add(f"{rel}:{node.lineno}")

    for path, tree in trees.items():
        called = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                recv = _last_ident(node.value)
                if (recv and DB_RECEIVER.match(recv) and node.attr not in NOT_COLLECTIONS
                        and not node.attr.startswith("_") and id(node) not in called
                        and isinstance(node.ctx, ast.Load)):
                    add(node.attr, path, node)
            elif isinstance(node, ast.Subscript):
                recv = _last_ident(node.value)
                name = resolve(node.slice, path) if recv and DB_RECEIVER.match(recv) else None
                if name and name not in RECORD_KEYS:
                    add(name, path, node)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr in ACCESSOR_CALLS and node.args:
                    add(resolve(node.args[0], path), path, node)
    return {k: sorted(v) for k, v in sorted(found.items())}


def load_allowlist() -> set:
    names = set()
    for raw in ALLOWLIST.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            names.add(line)
    return names


def test_allowlist_file_is_well_formed():
    names = load_allowlist()
    assert names, "COLLECTIONS_ALLOWLIST.txt is empty"
    bad = sorted(n for n in names if not VALID_NAME.match(n))
    assert not bad, f"invalid collection names in the allow-list: {bad}"


def test_every_collection_in_code_is_allow_listed():
    used = collect_collections()
    allowed = load_allowlist()
    new = {name: where for name, where in used.items() if name not in allowed}
    assert not new, (
        "Collections used in code but missing from docs/ops/COLLECTIONS_ALLOWLIST.txt.\n"
        "Krum's rule: no new collection that duplicates an existing one. Reuse an existing\n"
        "collection, or add the name to the allow-list WITH Krum's decision Р-number:\n"
        + "\n".join(f"  {n}: {', '.join(w[:3])}" for n, w in new.items()))


if __name__ == "__main__":
    for name, where in collect_collections().items():
        print(f"{name}\t{len(where)}\t{where[0]}")
    sys.exit(0)
