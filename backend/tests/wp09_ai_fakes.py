"""
RC90 WP-09 — test doubles for the AI adapter (``app/services/ai/provider.py``).

No test ever reaches Anthropic: the SDK client is replaced by :class:`FakeClient`
(``provider.client_factory``). :func:`install_configured_ai` additionally makes
AI "available" without touching any database (key/model/switch resolved by a
stub, the call's AuditEvent collected in memory) — for the older suites that
only need an AI answer (PLATFORMA-01 BGN→EUR, W0-03E-C02 match logic).

Not a test module (no ``test_`` prefix): imported by the suites that need it.
"""
from __future__ import annotations

import json
import types
from typing import Any, Callable, Dict, List, Optional, Union

Answer = Union[str, Dict[str, Any], Callable[[Dict[str, Any]], Any]]


class FakeMessages:
    def __init__(self, owner: "FakeClient"):
        self._owner = owner

    async def create(self, **kw):
        o = self._owner
        o.calls.append(kw)
        if o.fail is not None:
            raise o.fail
        ans = o.answer(kw) if callable(o.answer) else o.answer
        text = ans if isinstance(ans, str) else json.dumps(ans, ensure_ascii=False)
        return types.SimpleNamespace(
            content=[types.SimpleNamespace(type="text", text=text)],
            stop_reason=o.stop_reason,
            usage=types.SimpleNamespace(input_tokens=o.usage[0], output_tokens=o.usage[1]))


class FakeModels:
    """``client.models.list()`` — an async iterator, as the SDK's paginator."""

    def __init__(self, owner: "FakeClient"):
        self._owner = owner

    def list(self, **kw):
        self._owner.model_lists.append(kw)

        async def _pages():
            if self._owner.models_fail is not None:
                raise self._owner.models_fail
            for m in self._owner.model_rows:
                yield m
        return _pages()


class FakeClient:
    """Callable like ``client_factory(api_key)``; records keys and request kwargs."""

    def __init__(self, answer: Answer = "{}", fail: Optional[BaseException] = None,
                 stop_reason: str = "end_turn", usage=(120, 45)):
        self.answer, self.fail, self.stop_reason, self.usage = answer, fail, stop_reason, usage
        self.calls: List[Dict[str, Any]] = []
        self.keys: List[str] = []
        self.model_rows: List[Any] = []
        self.model_lists: List[Dict[str, Any]] = []
        self.models_fail: Optional[BaseException] = None
        self.models = FakeModels(self)
        self.messages = FakeMessages(self)
        self.beta = types.SimpleNamespace(messages=FakeMessages(self))

    def __call__(self, api_key: str):
        self.keys.append(api_key)
        return self

    def sent_text(self, i: int = -1) -> str:
        """The text block(s) of request ``i``."""
        content = self.calls[i]["messages"][0]["content"]
        return "\n".join(b["text"] for b in content if b.get("type") == "text")


def install_configured_ai(setattr_fn: Callable[[Any, str, Any], None], answer: Answer,
                          model: str = "test-only-model", *, db=None,
                          upload_dir=None) -> Dict[str, Any]:
    """AI available for every tenant, answering ``answer``; returns
    ``{"client": FakeClient, "events": [...]}``. ``setattr_fn`` is
    ``monkeypatch.setattr`` (restored after the test) or ``setattr`` (a child
    process that ends anyway). ``db`` / ``upload_dir``: where stored originals
    of the photo paths go (``app/services/media/storage.upload_dir``)."""
    from app.services.ai import files, provider
    client = FakeClient(answer)
    events: List[Dict[str, Any]] = []

    async def _require(org_id):
        return {"api_key": "test-only-key", "model": model, "enabled": True,
                "key_source": "env", "model_source": "env", "key_last4": None,
                "stored_key_unreadable": False}

    async def _record(org_id, user_id, feature, outcome, model_, usage, error_type=None, file_id=None):
        events.append({"org_id": org_id, "feature": feature, "outcome": outcome})

    setattr_fn(provider, "require_ai", _require)
    setattr_fn(provider, "client_factory", client)
    setattr_fn(provider, "_record_call", _record)
    if db is not None:
        setattr_fn(files, "db", db)
    if upload_dir is not None:
        from pathlib import Path
        from app.services.media import storage
        setattr_fn(storage, "upload_dir", lambda: Path(upload_dir))
    return {"client": client, "events": events}


#: The smallest valid PNG (1×1, transparent) — a real photo for the photo paths.
TINY_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")
