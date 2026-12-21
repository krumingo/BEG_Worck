"""
Pydantic models - HR / Payroll (M4).
"""
from pydantic import BaseModel
from typing import Optional, List

PAY_TYPES = ["Monthly", "Akord"]
PAY_SCHEDULES = ["Weekly", "Monthly"]
ADVANCE_TYPES = ["Advance", "Loan"]
ADVANCE_STATUSES = ["Open", "Closed"]
PAYROLL_STATUSES = ["Draft", "Finalized", "Paid"]
PAYSLIP_STATUSES = ["Draft", "Finalized", "Paid"]
PAYMENT_METHODS = ["Cash", "BankTransfer"]

class EmployeeProfileCreate(BaseModel):
    user_id: str
    pay_type: str = "Monthly"
    position: Optional[str] = None
    hourly_rate: Optional[float] = None
    daily_rate: Optional[float] = None
    monthly_salary: Optional[float] = None
    akord_note: Optional[str] = None
    insurance_pct: Optional[float] = None      # employer social-security %, e.g. 0.328
    insurance_amount: Optional[float] = None   # optional fixed осигуровки amount (overrides %)
    standard_hours_per_day: float = 8
    working_days_per_month: float = 22
    pay_schedule: str = "Monthly"
    active: bool = True
    start_date: Optional[str] = None
    # RC90 WP-04: Р120 salary account; FLOW-002 rate change reason / date (rate history)
    pay_account_id: Optional[str] = None
    rate_change_reason: Optional[str] = None
    rate_effective_from: Optional[str] = None

class EmployeeProfileUpdate(BaseModel):
    pay_type: Optional[str] = None
    position: Optional[str] = None
    hourly_rate: Optional[float] = None
    daily_rate: Optional[float] = None
    monthly_salary: Optional[float] = None
    akord_note: Optional[str] = None
    insurance_pct: Optional[float] = None
    insurance_amount: Optional[float] = None
    standard_hours_per_day: Optional[float] = None
    working_days_per_month: Optional[float] = None
    pay_schedule: Optional[str] = None
    active: Optional[bool] = None
    start_date: Optional[str] = None
    # RC90 WP-04: Р120 salary account ("" clears it); FLOW-002 rate change reason / date
    pay_account_id: Optional[str] = None
    rate_change_reason: Optional[str] = None
    rate_effective_from: Optional[str] = None

class AdvanceLoanCreate(BaseModel):
    user_id: Optional[str] = None
    guest_name: Optional[str] = None
    # W0-03E (§4.5): the official Master Person. Read only when
    # MASTER_DATA_MODE=enforce, where a new advance cannot be created without one.
    person_id: Optional[str] = None
    type: str = "Advance"
    amount: float
    currency: str = "EUR"
    account_id: Optional[str] = None
    project_id: Optional[str] = None
    installment_amount: Optional[float] = None
    installment_period: Optional[str] = None
    issued_date: Optional[str] = None
    note: Optional[str] = None
    # BOT3-06 (Р118): the approval of a second person, when the amount is above the limit
    approval_id: Optional[str] = None

class PayrollRunCreate(BaseModel):
    period_type: str = "Monthly"
    period_start: str
    period_end: str

class SetDeductionsRequest(BaseModel):
    deductions_amount: float = 0
    advances_to_deduct: List[dict] = []

class MarkPaidRequest(BaseModel):
    method: str = "Cash"
    reference: Optional[str] = None
    note: Optional[str] = None
