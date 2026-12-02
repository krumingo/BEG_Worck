"""
Pydantic models - Finance (M5).
"""
from pydantic import BaseModel, field_validator
from typing import Optional, List

ACCOUNT_TYPES = ["Cash", "Bank"]
INVOICE_DIRECTIONS = ["Issued", "Received"]
INVOICE_STATUSES = ["Draft", "Sent", "PartiallyPaid", "Paid", "Overdue", "Cancelled"]
PAYMENT_DIRECTIONS = ["Inflow", "Outflow"]
COST_CATEGORIES = ["Materials", "Labor", "Subcontract", "Other"]


def _strict_number(value):
    from app.services.money_amount import strict_number
    return strict_number(value)


# ── Counterparty (Supplier/Client) ─────────────────────────────────
class CounterpartyCreate(BaseModel):
    name: str
    type: str = "supplier"  # supplier, client, both
    eik: Optional[str] = None  # Bulgarian company ID
    vat_number: Optional[str] = None
    address: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    contact_person: Optional[str] = None
    payment_terms_days: int = 30
    notes: Optional[str] = None
    active: bool = True

class CounterpartyUpdate(BaseModel):
    name: Optional[str] = None
    type: Optional[str] = None
    eik: Optional[str] = None
    vat_number: Optional[str] = None
    address: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    contact_person: Optional[str] = None
    payment_terms_days: Optional[int] = None
    notes: Optional[str] = None
    active: Optional[bool] = None

class FinancialAccountCreate(BaseModel):
    name: str
    type: str = "Cash"
    currency: str = "EUR"
    opening_balance: float = 0
    active: bool = True

class FinancialAccountUpdate(BaseModel):
    name: Optional[str] = None
    type: Optional[str] = None
    opening_balance: Optional[float] = None
    active: Optional[bool] = None

class InvoiceLineInput(BaseModel):
    description: str
    unit: Optional[str] = None
    qty: float = 1
    unit_price: float = 0
    project_id: Optional[str] = None
    cost_category: Optional[str] = None

class InvoiceCreate(BaseModel):
    direction: str
    kind: str = "Invoice"  # Invoice | Proforma | CreditNote | DebitNote
    invoice_no: Optional[str] = None  # Auto-generated if empty
    project_id: Optional[str] = None
    counterparty_name: Optional[str] = None
    counterparty_eik: Optional[str] = None  # Bulgarian company ID (ЕИК)
    counterparty_vat_no: Optional[str] = None  # VAT number (ДДС номер)
    counterparty_address: Optional[str] = None  # Address
    counterparty_mol: Optional[str] = None  # Contact person (МОЛ)
    counterparty_email: Optional[str] = None  # Email
    counterparty_phone: Optional[str] = None  # Phone
    supplier_counterparty_id: Optional[str] = None  # Reference to counterparties collection
    scan_doc_id: Optional[str] = None  # Reference to scanned document
    issue_date: str
    due_date: str
    currency: str = "EUR"
    vat_percent: float = 20.0
    notes: Optional[str] = None
    lines: List[InvoiceLineInput] = []

class InvoiceUpdate(BaseModel):
    invoice_no: Optional[str] = None
    kind: Optional[str] = None
    counterparty_name: Optional[str] = None
    counterparty_eik: Optional[str] = None
    counterparty_vat_no: Optional[str] = None
    counterparty_address: Optional[str] = None
    counterparty_mol: Optional[str] = None
    counterparty_email: Optional[str] = None
    counterparty_phone: Optional[str] = None
    supplier_counterparty_id: Optional[str] = None
    scan_doc_id: Optional[str] = None
    project_id: Optional[str] = None
    issue_date: Optional[str] = None
    due_date: Optional[str] = None
    vat_percent: Optional[float] = None
    notes: Optional[str] = None

class InvoiceLinesUpdate(BaseModel):
    lines: List[InvoiceLineInput]
    # WHFIX81-06: a destination change on an invoice with money paid on it is a
    # correction — the reason is required (versioned, AuditEvent).
    correction_reason: Optional[str] = None

class PaymentCreate(BaseModel):
    direction: str
    amount: float
    currency: str = "EUR"
    date: str
    method: str = "Cash"
    account_id: str
    counterparty_name: Optional[str] = None
    reference: Optional[str] = None
    note: Optional[str] = None
    # П2 step 2 (Р118): the approved second-person request this payment executes
    approval_id: Optional[str] = None

    @field_validator("amount", mode="before")
    @classmethod
    def _amount_is_number(cls, v):
        """PAY-01-C01 L1: a JSON number only — `true` / "12" are refused before coercion (422)."""
        return _strict_number(v)

class AllocationInput(BaseModel):
    invoice_id: str
    amount: float

    @field_validator("amount", mode="before")
    @classmethod
    def _amount_is_number(cls, v):
        """PAY-01-C01 L1: a JSON number only (see PaymentCreate)."""
        return _strict_number(v)

class AllocatePaymentRequest(BaseModel):
    allocations: List[AllocationInput]


class AdvanceOffsetCreate(BaseModel):
    """FIX-INV-01 (FLOW-008 „прихванат аванс“): the proforma whose PAID advance this final
    invoice offsets, and how much of it (с ДДС). Not a payment (FLOW-006 untouched)."""
    proforma_id: str
    amount: float
    note: Optional[str] = None

    @field_validator("amount", mode="before")
    @classmethod
    def _amount_is_number(cls, v):
        return _strict_number(v)
