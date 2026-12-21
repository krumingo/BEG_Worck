"""
RC90 fix-04 / fix-04b (BOT3-03, BOT3-04, BOT3-05; CLAUDE.md §14 validation): the one check of
an expense amount typed on the overhead screens — the monthly fixed expenses and the overhead
costs. A JSON number, finite, not negative (zero stays allowed, as on the screen); otherwise
422 with the expense's name in Bulgarian, before anything is written.
"""
import math
from typing import Any

from fastapi import HTTPException

from app.services.money_amount import is_number


def expense_amount(value: Any, name: str) -> Any:
    """``value`` as it came when it is a valid expense amount, else 422 naming ``name``."""
    if value is None:
        problem = "Въведете сума за „%s“"
    elif not is_number(value) or not math.isfinite(value):
        problem = "Сумата за „%s“ трябва да е число"
    elif value < 0:
        problem = "Сумата за „%s“ не може да е отрицателна"
    else:
        return value
    raise HTTPException(status_code=422, detail=problem % name)
