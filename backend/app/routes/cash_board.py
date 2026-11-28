"""
Routes — BOARD-01 object cash board (Р102, Р103, Р105, Р106). READ-ONLY.

  GET /api/projects/{project_id}/cash-board   — R20-2 (project money: Owner/Admin/Accountant)
  GET /api/cash-board/all-projects            — R20-1 (company finance: Owner/Admin/Accountant)

Both are rows of the SEC-02 registry (``app/permissions/finance_read.py``); the decision is
``require_finance_read`` (all three PERMISSION_SERVICE_MODEs). No write of any kind.
"""
from fastapi import APIRouter, Depends, HTTPException

from app.deps.auth import get_current_user
from app.permissions.money_write import require_finance_read
from app.services.cash_board import all_projects_cash_board, project_cash_board

router = APIRouter(tags=["Cash Board"])


@router.get("/projects/{project_id}/cash-board")
async def get_project_cash_board(
    project_id: str,
    _sec02: dict = Depends(require_finance_read(
        "finance.project_cash_board.read", module=None, resource_type="project_cash_board")),  # SEC-02 (R20-2): before any read
    user: dict = Depends(get_current_user)):
    """„Парични потоци" of one object + its invoices, labor by SMR and materials."""
    board = await project_cash_board(user["org_id"], project_id)
    if board is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return board


@router.get("/cash-board/all-projects")
async def get_all_projects_cash_board(
    _sec02: dict = Depends(require_finance_read(
        "finance.cash_board_all_projects.read", module=None, resource_type="cash_board")),  # SEC-02 (R20-1): before any read
    user: dict = Depends(get_current_user)):
    """Всички обекти: the three numbers per object and in total, against Каса + Банка."""
    return await all_projects_cash_board(user["org_id"])
