# RC90 WP-07 — бонове от снимка и подотчетни пари (API за WP-08)

Канон: Р59, Р123, Р194, Р196, Р197, Р198, Р202; В5, В8, В11 (MASTER_PLAN_90 част В); FLOW-006, FLOW-020.
Код: `backend/app/routes/receipts.py`, `backend/app/services/receipts.py`, `backend/app/services/accountable.py`.
Тестове: `backend/tests/test_wp07_01_receipts_flow.py`.

## Поток

```
📷 снимка / ръчно (🧪)  →  чернова в ocr_invoice_intake (flow="receipt", status=draft)
   →  „Изпрати“         →  Draft фактура в invoices + invoice_lines с allocations (още НЕ е разход, Р99)
   →  проверка по ред   →  invoice_line_site_checks: ✓ техник / ⚠ част / ✗ не е за обекта / ✓ сам (В5) / ✓ офис
   →  „✓ Одобри всичко“ →  фактурата става официална (разход по обектите веднъж) + плащане през Payment Core:
                            💵 служебни → от подотчетната сметка на купувача
                            👛 мои      → от същата сметка; салдо < 0 = фирмата дължи → „Изплати“ (Р123)
                            💳 карта    → от избраната фирмена сметка; без заявка по Р118 при никаква сума
                                          (парите вече са излезли) — вторият човек е одобряващият ≠ купувача (В5)
                            🏦 по банка → остава неплатена фактура към доставчика
Р198: бон на Owner (Крум) се одобрява в същата стъпка („разход веднага“).
```

`pending_expenses` и `advances` не се пишат никъде в този поток.

## Бонове

| Метод | Път | Кой | Тяло / бележка |
|---|---|---|---|
| POST | `/api/receipts` | всеки служител; Viewer → 403 `RECEIPT_READ_ONLY` | `Idempotency-Key`. `doc_kind` goods/fuel/vehicle, `doc_subkind`, `document_type` invoice/cash_receipt, `paid_with` accountable/own/card/bank, `supplier_name`, `supplier_eik`, `receipt_no`, `receipt_date`, `currency` (EUR/BGN; бон в BGN се брои в евро по 1,95583 — виж „Бон в левове“), `project_id` (целият бон за един обект), `vehicle_id`, `media_id`, `unreadable`, `total_amount`, `note`, `buyer_user_id` (само офисът), `lines[]` |
| POST | `/api/receipts/photo` | всеки | multipart `file`, `project_id` — пази оригинала, после чернова |
| POST | `/api/receipts/from-intake/{intake_id}` | авторът / офисът | OCR чернова → бон; `detected_data.items` (WP-09) стават редове с `confidence` |
| GET | `/api/receipts/my?status=` | всеки | своите бонове със сумите; Worker — без ДДС |
| GET | `/api/receipts/inbox?status=submitted` | офис | `checks`, `can_approve`, `approve_blockers`, `media_url`, `buyer`; `approvable` |
| GET | `/api/receipts/site-checks` | техник на обекта | редовете за проверка; суми само на своите бонове (В8); `open` |
| GET | `/api/receipts/{id}` | купувач / офис / техник на обекта | техникът на чужд бон — без цени |
| PUT | `/api/receipts/{id}` | купувач (draft/returned), офис (и submitted) | поправка (Р197(1)); `line_kind` само офисът |
| POST | `/api/receipts/{id}/submit` | купувачът / офис | „Изпрати“; нечетлив без редове — „Изпрати така“ |
| POST | `/api/receipts/{id}/lines/{line_id}/check` | техник | `{project_id, decision: confirmed / partial / not_for_this_project, qty_present, note}` |
| POST | `/api/receipts/{id}/lines/{line_id}/office-check` | офис | `{dest_type, dest_ref_id, note}`; над ⚠/✗ — бележка задължителна |
| POST | `/api/receipts/{id}/approve` | офис (не купувачът — иначе 403 `FOUR_EYES`; Owner може своя, Р198) | `{account_id (карта)}` → 201; без 202 и при карта над лимита |
| POST | `/api/receipts/approve-batch` | офис | `{receipt_ids: [...]}` → резултат по бон (`ok`, `status` или `status_code` + `detail`) |
| POST | `/api/receipts/{id}/return` | офис | `{reason}` — вижда се при човека |
| POST | `/api/receipts/{id}/reject` | офис | `{reason}` — Draft фактурата → Cancelled |

Ред (`lines[]`): `id`, `description`, `unit`, `qty`, `unit_price` (без ДДС), `vat_percent`, `line_kind` (material/consumable/tool/machine — само офисът), `allocations[]` (`{type: project / company_asset / vehicle, ref_id, qty}`), `split_projects` (поравно, стотинките остават на последния), `request_id`, `holder_user_id`.

Инструмент / машина (Р197(3)): разпределението винаги е `{type: company_asset, ref_id: "company"}` (🏢 Фирма — имущество, не разход по обекта); `holder_user_id` е купувачът, освен ако офисът не посочи друг човек от фирмата. При човека редът е заключен. Картата в „Инструменти“ и отговорността („Прието“, FLOW-011) са на WP-11.

Касов бон (Р59 + Р202 „Без граница“): касов бон от магазин или бензиностанция без контрагент се приема при всяка сума, но със снимка; фактура иска доставчик. `organizations.small_receipt_limit_eur` е незадължителен таван на фирмата, по подразбиране изключен.

## Подотчетни пари

| Метод | Път | Кой | Тяло / бележка |
|---|---|---|---|
| GET | `/api/accountable/accounts` | офис | салдо, „връща“, „дължим“, чакащи „Получих“, отворени бонове |
| POST | `/api/accountable/accounts` | офис | `{holder_user_id}` — отваря сметката (една на човек) |
| GET | `/api/accountable/my` | човекът | своята сметка + отчет (Worker — без ДДС) |
| GET | `/api/accountable/accounts/{id}/report` | офис / човекът | получени, похарчени, свои, върнати, изплатени, по обекти, по документи, `blockers`, `can_settle` |
| POST | `/api/accountable/issue` | офис | `{holder_user_id, amount, from_account_id, date, note}` — каса → човек (Р132, без втори човек) |
| POST | `/api/accountable/handovers/{transfer_id}/received` | човекът | „Получих“ |
| POST | `/api/accountable/accounts/{id}/reimburse` | офис | `{from_account_id, amount?, approval_id?}` — „Изплати“ свои пари; над лимита (В11: 1 000 €) 202 — втори човек по Р118 |
| POST | `/api/accountable/accounts/{id}/return` | офис | `{to_account_id, amount?}` — „Върна ми“ |
| POST | `/api/accountable/accounts/{id}/settle` | офис | `{note}` — „уреден“; само без чакащи бонове и „Получих“ |

`POST /api/finance/transfers` към подотчетна сметка също записва „чака Получих“.

## Нови полета (без нова колекция)

- `ocr_invoice_intake`: `flow`, `doc_kind`, `doc_subkind`, `document_type`, `paid_with`, `buyer_user_id`, `buyer_role`, `supplier_eik`, `receipt_no`, `receipt_date`, `due_date`, `vehicle_id`, `account_id`, `unreadable`, `office_entered`, `lines[]`, `totals`, `history[]`, `submitted_at/by`, `return_reason`, `rejection_reason`, `decided_by/at`, `payment_id`, `payment_approval_id`, `approval_rule`, `settlement_id`, `settled_at/by`, `rule`.
- `invoices`: `source_intake_id`, `document_type`, `paid_with`, `buyer_user_id`, `doc_kind`, `doc_subkind`, `rc90_flow`, `approved_by/at`, `approval_key`.
- `invoice_lines`: `line_kind`, `request_id`, `source_intake_id`, `holder_user_id`; нови `allocations[].type`: `company_asset`, `vehicle`.
- `invoice_line_site_checks`: изходи `partial` (+`qty_present`), `office_confirmed`, `self_confirmed`; `dest_type`, `dest_ref_id`, `source`.
- `financial_accounts`: `kind = "accountable"`, `holder_user_id`, `handovers[]`, `settlements[]`, `created_by`.
- `finance_payments`: `accountable_kind` (issue / reimburse / return / receipt), `accountable_holder`, `paid_with`, `receipt_id`, `buyer_user_id`.
- `organizations.small_receipt_limit_eur` (незадължителен таван; по подразбиране изключен — Р202).

## Бон в левове (BOT3-07)

Бонът пази написаното на него: `currency: "BGN"`, цените в `lines[]` и `totals` са в левове. Новите полета `totals_eur` и `fx_rate` (1,95583) дават същото в евро. Фактурата, редовете ѝ, разходът по обекта, плащането, подотчетната сметка и таванът `small_receipt_limit_eur` са само в евро.

| Колекция | Ново поле | Съдържание |
|---|---|---|
| `ocr_invoice_intake` | `totals_eur`, `fx_rate` | сумите в евро; курсът (`null` за бон в евро) |
| `invoices` | `original_currency`, `original_total`, `fx_rate` | какво пише на бона (`null` за бон в евро) |
| `invoice_lines` | `original_unit_price` | цената в левове |

Сборът в евро е сборът в левове, разделен на 1,95583. Остатъкът от закръгляването отива в най-големия ред.
