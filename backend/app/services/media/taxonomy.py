"""
RC90 WP-10 — the fixed vocabulary of a media file (FLOW-029 §Категории, §Статуси; FLOW-016).

Everything here is a FIELD of the existing ``media_files`` row (no new collection):
``category``, ``status``, ``tags`` and the ``relations[]`` types. Codes are stored; the
Bulgarian label is for the screen.
"""
from typing import Dict, List

# FLOW-029 §Категории — code → label (bg). Stored value = code.
CATEGORIES: Dict[str, str] = {
    "general": "Общи снимки",
    "before": "Преди започване",
    "during": "По време на работа",
    "after": "След изпълнение",
    "hidden_work": "Скрито СМР",
    "act": "Актуване",
    "delivery": "Доставка на материали",
    "tools": "Инструменти и машини",
    "defect": "Проблем/дефект/забележка",
    "extra_work": "Допълнително СМР",
    "investor": "Инвеститорски въпрос",
    "portfolio": "Портфолио/реклама",
    "documents": "Документи/табели/протоколи",
    "receipt": "Бележка / фактура",
    "other": "Друго",
}
DEFAULT_CATEGORY = "general"

# FLOW-029 §Статуси — code → label (bg).
STATUS_UPLOADED = "uploaded"
STATUS_ARCHIVED = "archived"
STATUSES: Dict[str, str] = {
    STATUS_UPLOADED: "Качена",
    "checked": "Проверена",
    "approved_archive": "Одобрена за архив",
    "for_act": "За актуване",
    "for_report": "За отчет",
    "for_portfolio": "За портфолио",
    "hidden": "Скрита",
    STATUS_ARCHIVED: "Архивирана",
}
# "Архивирана" is reached only through archive (reason + AuditEvent), never by PATCH.
SETTABLE_STATUSES = [s for s in STATUSES if s != STATUS_ARCHIVED]

# Relation types (= the context types of deps/media_acl.MEDIA_CONTEXT_TYPES) → label and
# whether the linked record carries money (a receipt / an invoice: В8, R20 — a non-finance
# role sees such a photo only as its uploader, never through the project gallery).
RELATION_TYPES: Dict[str, Dict[str, object]] = {
    "project": {"label": "Обект", "money": False},
    "site": {"label": "Обект (стар)", "money": False},
    "workReport": {"label": "Отчет (стар)", "money": False},
    "dailyReport": {"label": "Дневен отчет", "money": False},
    "attendance": {"label": "Присъствие", "money": False},
    "delivery": {"label": "Доставка", "money": False},
    "materialRequest": {"label": "Заявка за материали", "money": False},
    "machine": {"label": "Машина", "money": False},
    "missingSMR": {"label": "Липсващо СМР", "money": False},
    "extraWork": {"label": "Допълнително СМР", "money": False},
    "profile": {"label": "Профил", "money": False},
    "message": {"label": "Съобщение", "money": False},
    "ocrIntake": {"label": "Бележка / бон", "money": True},
    "supplierInvoice": {"label": "Фактура от доставчик", "money": True},
}
MONEY_RELATIONS = frozenset(k for k, v in RELATION_TYPES.items() if v["money"])
# BOT6-03 (Р200 В8, R20): a photo of a receipt / an invoice shows its sum, whatever ELSE the
# file is linked to. Such a file is known by its category, by the context the old receipt
# upload writes, by a money relation, or by a money record that holds its ``media_id``.
MONEY_CATEGORIES = frozenset({"receipt"})
MONEY_CONTEXTS = frozenset({"ocr_invoice"})
MONEY_HOLDERS = ("ocr_invoice_intake", "pending_expenses", "scan_docs")
# A file linked to anything beyond these is "in use" (Р83): only the Owner archives it.
FREE_RELATIONS = frozenset({"project", "site", "profile", "message"})

# Default tag list (Master Data seed, FLOW-029 „тагове … Master Data, алиаси“). A tenant
# replaces it through PUT /media/tags; a file only takes codes from the list.
DEFAULT_TAGS: List[Dict[str, object]] = [
    {"code": "facade", "label": "Фасада", "aliases": ["фасада"]},
    {"code": "roof", "label": "Покрив", "aliases": ["покрив"]},
    {"code": "bathroom", "label": "Баня", "aliases": ["баня", "санитарен възел"]},
    {"code": "kitchen", "label": "Кухня", "aliases": ["кухня"]},
    {"code": "waterproofing", "label": "Хидроизолация", "aliases": ["хидроизолация"]},
    {"code": "electrical", "label": "Ел. инсталация", "aliases": ["ел", "електро"]},
    {"code": "plumbing", "label": "ВиК", "aliases": ["вик", "водопровод"]},
    {"code": "floor", "label": "Под", "aliases": ["под", "замазка"]},
    {"code": "walls", "label": "Стени", "aliases": ["стени", "шпакловка"]},
    {"code": "damage", "label": "Повреда", "aliases": ["повреда", "счупено"]},
]

PHOTO_TYPES = ["image/jpeg", "image/png", "image/webp", "image/heic"]
DOCUMENT_TYPES = ["application/pdf"]
