| path | route | entity (collection) | access (lookup key) | tenant predicate | risk | action |
|---|---|---|---|---|---|---|
| app/routes/finance.py:_require_tenant_project | (helper) | projects | get(id = project_id) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:_resolve_payment_account | (helper) | financial_accounts | find_one(is_default) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:_resolve_payment_account | (helper) | financial_accounts | find_one(type) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:_resolve_payment_account | (helper) | financial_accounts | insert_one(default) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:_resolve_payment_account | (helper) | financial_accounts | get(id = account_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:_resolve_payment_account | (helper) | financial_accounts | insert_one(cash) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:update_invoice_status | (helper) | invoices | get(id = invoice_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:update_invoice_status | (helper) | invoices | update_one(id, status) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:update_invoice_status | (helper) | payment_allocations | find(active_allocations({'invoice_id': invoic) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:get_invoice_settings | (helper) | invoice_settings | find_one((tenant only)) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:get_invoice_settings | (helper) | invoice_settings | insert_one(settings) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:get_next_invoice_no | (helper) | invoices | find_one(invoice_no) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:get_next_invoice_no | (helper) | invoices | find(invoice_no) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:validate_invoice_no_unique | (helper) | invoices | find_one(query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:get_safe_starting_number | (helper) | invoices | find_one(direction, invoice_no) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:get_settings | GET /finance/invoice-settings | invoices | find_one(direction) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:update_settings | PUT /finance/invoice-settings | invoice_settings | update_one((tenant only)) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:update_settings | PUT /finance/invoice-settings | invoice_settings | find_one((tenant only)) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:list_accounts | GET /finance/accounts | finance_payments | aggregate(pipeline) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:list_accounts | GET /finance/accounts | financial_accounts | find((tenant only)) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:create_transfer | POST /finance/transfers | financial_accounts | get(id = from_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:create_transfer | POST /finance/transfers | financial_accounts | get(id = to_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:fund_account | POST /finance/account-funding | financial_accounts | get(id = to_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:create_other_expense | POST /finance/other-expense | financial_accounts | get(id = account_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:create_other_income | POST /finance/other-income | financial_accounts | get(id = account_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:create_account | POST /finance/accounts | financial_accounts | insert_one(account) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:update_account | PUT /finance/accounts/{account_id} | financial_accounts | get(id = account_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:update_account | PUT /finance/accounts/{account_id} | financial_accounts | update_one(id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:delete_account | DELETE /finance/accounts/{account_id} | finance_payments | count(account_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:delete_account | DELETE /finance/accounts/{account_id} | financial_accounts | find_one_and_delete(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:list_invoices | GET /finance/invoices | projects | get_many(id ∈ (inv.get('project_id') for inv in invoic) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:list_invoices | GET /finance/invoices | project_team→projects | assigned_project_ids(org_id+user_id → tenant projects) | data_access helper | new read | SAFE |
| app/routes/finance.py:list_invoices | GET /finance/invoices | invoices | find(query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:list_subcontractor_documents | GET /finance/subcontractor-documents | project_team→projects | assigned_project_ids(org_id+user_id → tenant projects) | data_access helper | new read | SAFE |
| app/routes/finance.py:list_subcontractor_documents | GET /finance/subcontractor-documents | subcontractors | get(id = sub_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:list_subcontractor_documents | GET /finance/subcontractor-documents | projects | get(id = proj_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:list_subcontractor_documents | GET /finance/subcontractor-documents | subcontractor_payments | find(query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:create_invoice | POST /finance/invoices | invoices | insert_one(dict(invoice)) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:get_invoice | GET /finance/invoices/{invoice_id} | invoices | get(id = invoice_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:get_invoice | GET /finance/invoices/{invoice_id} | projects | get(id = invoice['project_id']) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:get_invoice | GET /finance/invoices/{invoice_id} | finance_payments | get(id = alloc.get('payment_id')) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:get_invoice | GET /finance/invoices/{invoice_id} | project_team→projects | assigned_project_ids(org_id+user_id → tenant projects) | data_access helper | new read | SAFE |
| app/routes/finance.py:get_invoice | GET /finance/invoices/{invoice_id} | payment_allocations | find(active_allocations({'invoice_id': invoic) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:list_invoice_versions | GET /finance/invoices/{invoice_id}/versions | invoice_versions | find(invoice_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:update_invoice | PUT /finance/invoices/{invoice_id} | invoices | get(id = invoice_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:update_invoice | PUT /finance/invoices/{invoice_id} | invoices | find_one(direction, invoice_no, id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:update_invoice | PUT /finance/invoices/{invoice_id} | invoices | update_one(id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:update_invoice | PUT /finance/invoices/{invoice_id} | invoice_versions | count(invoice_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:update_invoice | PUT /finance/invoices/{invoice_id} | invoice_versions | insert_one(id, invoice_id, version_no, snapshot, edited_by, edited_by_n) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:_stamp_and_refresh | (helper) | invoices | find_one(id) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:update_invoice_lines | PUT /finance/invoices/{invoice_id}/lines | invoices | get(id = invoice_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:update_invoice_lines | PUT /finance/invoices/{invoice_id}/lines | invoices | update_one(id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:update_invoice_lines | PUT /finance/invoices/{invoice_id}/lines | invoice_versions | count(invoice_id) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:update_invoice_lines | PUT /finance/invoices/{invoice_id}/lines | invoice_versions | insert_one(id, invoice_id, version_no, snapshot, edited_by, edited_at, ) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:send_invoice | POST /finance/invoices/{invoice_id}/send | invoices | get(id = invoice_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:send_invoice | POST /finance/invoices/{invoice_id}/send | invoices | update_one(id, status) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:cancel_invoice | POST /finance/invoices/{invoice_id}/cancel | invoices | get(id = invoice_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:cancel_invoice | POST /finance/invoices/{invoice_id}/cancel | payment_allocations | count(active_allocations({'invoice_id': invoic) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:cancel_invoice | POST /finance/invoices/{invoice_id}/cancel | invoices | update_one(id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:delete_invoice | DELETE /finance/invoices/{invoice_id} | invoices | get(id = invoice_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:delete_invoice | DELETE /finance/invoices/{invoice_id} | invoices | delete_one(id, status) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:delete_invoice | DELETE /finance/invoices/{invoice_id} | payment_allocations | count(invoice_id) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:list_invoice_payments | GET /finance/invoices/{invoice_id}/payments | invoices | get(id = invoice_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:list_invoice_payments | GET /finance/invoices/{invoice_id}/payments | finance_payments | get(id = alloc.get('payment_id')) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:list_invoice_payments | GET /finance/invoices/{invoice_id}/payments | financial_accounts | get(id = payment.get('account_id')) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:list_invoice_payments | GET /finance/invoices/{invoice_id}/payments | payment_allocations | find(active_allocations({'invoice_id': invoic) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:add_invoice_payment | POST /finance/invoices/{invoice_id}/payments | invoices | get(id = invoice_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:_quick_pay_locked | (helper) | invoices | get(id = invoice_id) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:_quick_pay_locked | (helper) | financial_accounts | get(id = account_id) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:_invoice_lock | (helper) | invoices | update_one(flt) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:_invoice_lock | (helper) | invoices | get(id = invoice_id) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:_invoice_remaining | (helper) | payment_allocations | find(active_allocations(flt)) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:remove_invoice_payment | DELETE /finance/invoices/{invoice_id}/payments/{allocation_id} | invoices | get(id = invoice_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:remove_invoice_payment | DELETE /finance/invoices/{invoice_id}/payments/{allocation_id} | payment_allocations | find_one(id, invoice_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:remove_invoice_payment | DELETE /finance/invoices/{invoice_id}/payments/{allocation_id} | finance_payments | get(id = alloc['payment_id']) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:remove_invoice_payment | DELETE /finance/invoices/{invoice_id}/payments/{allocation_id} | payment_allocations | count(active_allocations({'payment_id': alloc[) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:_cancel_allocation | (helper) | payment_allocations | count(active_allocations({'payment_id': alloc[) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:_cancel_allocation | (helper) | finance_payments | get(id = alloc['payment_id']) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:_refuse_if_offset | (helper) | advance_offsets | count(active({'$or': [{'final_invoice_id': inv) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:list_advance_offsets | GET /finance/invoices/{invoice_id}/advance-offsets | invoices | get(id = invoice_id) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:list_advance_offsets | GET /finance/invoices/{invoice_id}/advance-offsets | advance_offsets | find($or) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:create_advance_offset | POST /finance/invoices/{invoice_id}/advance-offsets | invoices | get(id = invoice_id) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:_create_offset_locked | (helper) | invoices | get(id = invoice_id) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:_create_offset_locked | (helper) | invoices | get(id = data.proforma_id) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:_create_offset_locked | (helper) | advance_offsets | get(id = offset_id) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:_create_offset_locked | (helper) | advance_offsets | update_one(id) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:reverse_advance_offset | POST /finance/invoices/{invoice_id}/advance-offsets/{offset_id}/reverse | advance_offsets | get(id = offset_id) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:reverse_advance_offset | POST /finance/invoices/{invoice_id}/advance-offsets/{offset_id}/reverse | advance_offsets | find_one_and_update(ao.active({'id': offset_id})) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:reverse_advance_offset | POST /finance/invoices/{invoice_id}/advance-offsets/{offset_id}/reverse | advance_offsets | update_one(id) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:reverse_advance_offset | POST /finance/invoices/{invoice_id}/advance-offsets/{offset_id}/reverse | invoices | get(id = invoice_id) | TenantData org_id (session) | new read | SAFE |
| app/routes/finance.py:list_payments | GET /finance/payments | financial_accounts | get(id = pay.get('account_id')) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:list_payments | GET /finance/payments | invoices | get(id = a.get('invoice_id')) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:list_payments | GET /finance/payments | payment_allocations | find(active_allocations({'payment_id': pay['i) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:list_payments | GET /finance/payments | finance_payments | find(query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:create_payment | POST /finance/payments | financial_accounts | get(id = account_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:get_payment | GET /finance/payments/{payment_id} | finance_payments | get(id = payment_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:get_payment | GET /finance/payments/{payment_id} | financial_accounts | get(id = payment.get('account_id')) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:get_payment | GET /finance/payments/{payment_id} | invoices | get(id = alloc.get('invoice_id')) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:get_payment | GET /finance/payments/{payment_id} | payment_allocations | find(active_allocations({'payment_id': paymen) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:allocate_payment | POST /finance/payments/{payment_id}/allocate | finance_payments | get(id = payment_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:allocate_payment | POST /finance/payments/{payment_id}/allocate | payment_allocations | find(active_allocations({'payment_id': paymen) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:allocate_payment | POST /finance/payments/{payment_id}/allocate | invoices | get(id = alloc.invoice_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:delete_payment | DELETE /finance/payments/{payment_id} | finance_payments | get(id = payment_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:delete_payment | DELETE /finance/payments/{payment_id} | payment_allocations | count(active_allocations({'payment_id': leg['i) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:delete_payment | DELETE /finance/payments/{payment_id} | finance_payments | find(transfer_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:delete_payment | DELETE /finance/payments/{payment_id} | finance_payments | get(id = leg['id']) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:delete_payment | DELETE /finance/payments/{payment_id} | finance_payments | find(transfer_id, status) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/finance.py:get_finance_stats | GET /finance/stats | invoices | aggregate(pipeline) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:get_finance_stats | GET /finance/stats | financial_accounts | find((tenant only)) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:get_finance_stats | GET /finance/stats | invoices | find(direction, status) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:get_finance_stats | GET /finance/stats | finance_payments | aggregate(pipeline) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:export_invoice_pdf | GET /finance/invoices/{invoice_id}/pdf | invoices | get(id = invoice_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:export_invoice_pdf | GET /finance/invoices/{invoice_id}/pdf | organizations | own_organization(id = tenant org_id) | TenantData | scoped@base | SAFE |
| app/routes/finance.py:export_invoice_pdf | GET /finance/invoices/{invoice_id}/pdf | projects | get(id = invoice['project_id']) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:aging_report | GET /finance/aging-report | invoices | find(direction, status) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/finance.py:upcoming_payments | GET /finance/upcoming-payments | invoices | find(direction, status, due_date) | TenantData org_id (session) | scoped@base | SAFE |
| app/services/payment_core.py:_has_keyed_event | (helper) | <dynamic> | find_one(action, entity_id, idempotency_key) | literal ctx.org_id | new read | SAFE |
| app/services/payment_core.py:payment_lock | (helper) | finance_payments | update_one(flt) | TenantData org_id (session) | new read | SAFE |
| app/services/payment_core.py:payment_lock | (helper) | finance_payments | get(id = payment_id) | TenantData org_id (session) | new read | SAFE |
| app/services/payment_core.py:record_payment | (helper) | finance_payments | insert_one(payment) | TenantData org_id (session) | new read | SAFE |
| app/services/payment_core.py:record_payment | (helper) | finance_payments | update_one(id) | TenantData org_id (session) | new read | SAFE |
| app/services/payment_core.py:transfer | (helper) | finance_payments | insert_many([out_entry, in_entry]) | TenantData org_id (session) | new read | SAFE |
| app/services/payment_core.py:allocate | (helper) | payment_allocations | update_one(id) | TenantData org_id (session) | new read | SAFE |
| app/services/payment_core.py:cancel_allocation | (helper) | payment_allocations | update_one(active_allocations({'id': allocation_id,) | TenantData org_id (session) | new read | SAFE |
| app/services/payment_core.py:write_reversal_row | (helper) | finance_payments | update_one(id) | TenantData org_id (session) | new read | SAFE |
| app/services/payment_core.py:reverse_payment | (helper) | finance_payments | get(id = payment_id) | TenantData org_id (session) | new read | SAFE |
| app/services/payment_core.py:reverse_payment | (helper) | finance_payments | find_one_and_update(active_payments({'id': payment_id, 'part) | TenantData org_id (session) | new read | SAFE |
| app/services/payment_core.py:reverse_payment_part | (helper) | finance_payments | get(id = payment_id) | TenantData org_id (session) | new read | SAFE |
| app/services/payment_core.py:reverse_payment_part | (helper) | finance_payments | update_one(id) | TenantData org_id (session) | new read | SAFE |
| app/services/payment_core.py:reverse_payment_part | (helper) | finance_payments | find_one_and_update(active_payments({'id': payment_id, 'part) | TenantData org_id (session) | new read | SAFE |
| app/services/payment_core.py:approval_limit | (helper) | settings | find_one(_id) | TenantData org_id (session) | new read | SAFE |
| app/services/payment_core.py:set_approval_limit | (helper) | settings | find_one(_id) | TenantData org_id (session) | new read | SAFE |
| app/services/payment_core.py:set_approval_limit | (helper) | settings | update_one(_id) | TenantData org_id (session) | new read | SAFE |
| app/services/payment_core.py:approval_gate | (helper) | payment_approvals | find_one(id) | TenantData org_id (session) | new read | SAFE |
| app/services/payment_core.py:request_approval | (helper) | payment_approvals | find_one(id) | TenantData org_id (session) | new read | SAFE |
| app/services/payment_core.py:request_approval | (helper) | payment_approvals | insert_one(doc) | TenantData org_id (session) | new read | SAFE |
| app/services/payment_core.py:decide_approval | (helper) | payment_approvals | find_one(id) | TenantData org_id (session) | new read | SAFE |
| app/services/payment_core.py:decide_approval | (helper) | payment_approvals | find_one_and_update(flt) | TenantData org_id (session) | new read | SAFE |
| app/services/payment_core.py:use_approval | (helper) | payment_approvals | update_one(id, $or) | TenantData org_id (session) | new read | SAFE |
| app/services/payment_core.py:release_approval | (helper) | payment_approvals | update_one(id, status, used_by_key) | TenantData org_id (session) | new read | SAFE |
| app/routes/offers.py:can_access_project | (helper) | project_team→projects | is_project_member(org_id+project_id+user_id[+role]) | data_access helper | new read | SAFE |
| app/routes/offers.py:can_read_project | (helper) | projects | get(id = project_id) | TenantData org_id (session) | new read | SAFE |
| app/routes/offers.py:can_manage_project | (helper) | project_team→projects | is_project_member(org_id+project_id+user_id[+role]) | data_access helper | new read | SAFE |
| app/routes/offers.py:get_next_offer_no | (helper) | offers | find_one((tenant only)) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/offers.py:_draft_was_used | (helper) | offer_events | find_one(offer_id, event_type) | TenantData org_id (session) | new read | SAFE |
| app/routes/offers.py:_check_evidence_file | (helper) | media_files | get(id = file_id) | TenantData org_id (session) | new read | SAFE |
| app/routes/offers.py:_has_newer_version | (helper) | offers | find_one(parent_offer_id) | TenantData org_id (session) | new read | SAFE |
| app/routes/offers.py:_family_guard | (helper) | offers | update_one(id) | TenantData org_id (session) | new read | SAFE |
| app/routes/offers.py:_family_guard | (helper) | offers | get(id = pid) | TenantData org_id (session) | new read | SAFE |
| app/routes/offers.py:_family_guard | (helper) | offers | find(parent_offer_id) | TenantData org_id (session) | new read | SAFE |
| app/routes/offers.py:create_offer | POST /offers | projects | get(id = data.project_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/offers.py:create_offer | POST /offers | offers | insert_one(offer) | TenantData org_id (session) | new read | SAFE |
| app/routes/offers.py:list_offers | GET /offers | projects | get_many(id ∈ (o.get('project_id') for o in offers)) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/offers.py:list_offers | GET /offers | project_team→projects | assigned_project_ids(org_id+user_id → tenant projects) | data_access helper | new read | SAFE |
| app/routes/offers.py:list_offers | GET /offers | offers | find(query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/offers.py:get_offer | GET /offers/{offer_id} | offers | get(id = offer_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/offers.py:get_offer | GET /offers/{offer_id} | projects | get(id = offer.get('project_id')) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/offers.py:update_offer | PUT /offers/{offer_id} | offers | get(id = offer_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/offers.py:update_offer | PUT /offers/{offer_id} | offers | update_one(id, updated_at) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/offers.py:update_offer_lines | PUT /offers/{offer_id}/lines | offers | get(id = offer_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/offers.py:update_offer_lines | PUT /offers/{offer_id}/lines | offers | update_one(id, updated_at) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/offers.py:send_offer | POST /offers/{offer_id}/send | offers | get(id = offer_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/offers.py:send_offer | POST /offers/{offer_id}/send | offers | update_one(id, updated_at) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/offers.py:send_offer | POST /offers/{offer_id}/send | offer_versions | find_one(offer_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/offers.py:send_offer | POST /offers/{offer_id}/send | offer_versions | insert_one(id, project_id, offer_id, version_number, created_at, create) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/offers.py:send_offer | POST /offers/{offer_id}/send | offer_events | insert_one(id, offer_id, event_type, actor, created_at, details) | TenantData org_id (session) | new read | SAFE |
| app/routes/offers.py:accept_offer | POST /offers/{offer_id}/accept | offers | get(id = offer_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/offers.py:accept_offer | POST /offers/{offer_id}/accept | offers | find_one_and_update(id, status, superseded_by, version) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/offers.py:reject_offer | POST /offers/{offer_id}/reject | offers | get(id = offer_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/offers.py:reject_offer | POST /offers/{offer_id}/reject | offers | find_one_and_update(id, status, superseded_by, version) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/offers.py:create_offer_version | POST /offers/{offer_id}/new-version | offers | get(id = offer_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/offers.py:create_offer_version | POST /offers/{offer_id}/new-version | offers | update_one(id, status, superseded_by, updated_at) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/offers.py:create_offer_version | POST /offers/{offer_id}/new-version | offers | insert_one(new_offer) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/offers.py:cancel_offer | POST /offers/{offer_id}/cancel | offers | get(id = offer_id) | TenantData org_id (session) | new read | SAFE |
| app/routes/offers.py:cancel_offer | POST /offers/{offer_id}/cancel | offers | find_one_and_update(id, status, superseded_by) | TenantData org_id (session) | new read | SAFE |
| app/routes/offers.py:delete_offer | DELETE /offers/{offer_id} | offers | get(id = offer_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/offers.py:delete_offer | DELETE /offers/{offer_id} | offers | delete_one(id, review_token, parent_offer_id, updated_at) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/offers.py:list_activity_catalog | GET /activity-catalog | activity_catalog | find(query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/offers.py:create_activity | POST /activity-catalog | projects | get(id = data.project_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/offers.py:create_activity | POST /activity-catalog | activity_catalog | insert_one(item) | TenantData org_id (session) | new read | SAFE |
| app/routes/offers.py:update_activity | PUT /activity-catalog/{item_id} | activity_catalog | find_one(id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/offers.py:update_activity | PUT /activity-catalog/{item_id} | activity_catalog | update_one(id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/offers.py:delete_activity | DELETE /activity-catalog/{item_id} | activity_catalog | find_one(id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/offers.py:delete_activity | DELETE /activity-catalog/{item_id} | activity_catalog | delete_one(id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/offers.py:export_offer_pdf | GET /offers/{offer_id}/pdf | offers | get(id = offer_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/offers.py:export_offer_pdf | GET /offers/{offer_id}/pdf | organizations | own_organization(id = tenant org_id) | TenantData | scoped@base | SAFE |
| app/routes/offers.py:export_offer_pdf | GET /offers/{offer_id}/pdf | projects | get(id = offer.get('project_id')) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/offers.py:export_offer_xlsx | GET /offers/{offer_id}/xlsx | offers | get(id = offer_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/offers.py:export_offer_xlsx | GET /offers/{offer_id}/xlsx | organizations | own_organization(id = tenant org_id) | TenantData | scoped@base | SAFE |
| app/routes/offers.py:export_offer_xlsx | GET /offers/{offer_id}/xlsx | projects | get(id = offer.get('project_id')) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/offers.py:import_offer_confirm | POST /offers/import-confirm | projects | get(id = project_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/offers.py:import_offer_confirm | POST /offers/import-confirm | offers | insert_one(offer) | TenantData org_id (session) | new read | SAFE |
| app/routes/offers.py:get_offer_review | GET /offers/review/{review_token} | offers | resolve_review_token(review_token (unique, fail-closed)) | data_access helper | BARE@base | FIXED |
| app/routes/offers.py:get_offer_review | GET /offers/review/{review_token} | projects | get(id = offer.get('project_id')) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/offers.py:get_offer_review | GET /offers/review/{review_token} | organizations | own_organization(id = tenant org_id) | TenantData | scoped@base | SAFE |
| app/routes/offers.py:get_offer_review | GET /offers/review/{review_token} | offers | update_one(id, review_token) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/offers.py:get_offer_review | GET /offers/review/{review_token} | offer_events | find_one(offer_id, event_type) | literal offer['org_id'] | scoped@base | SAFE |
| app/routes/offers.py:respond_to_offer | POST /offers/review/{review_token}/respond | offers | resolve_review_token(review_token (unique, fail-closed)) | data_access helper | BARE@base | FIXED |
| app/routes/offers.py:respond_to_offer | POST /offers/review/{review_token}/respond | offers | update_one(id, review_token, status, superseded_by, version, review_tok) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/offers.py:respond_to_offer | POST /offers/review/{review_token}/respond | offer_events | insert_one(id, offer_id, event_type, actor, created_at, details) | TenantData org_id (session) | new read | SAFE |
| app/routes/offers.py:respond_to_offer | POST /offers/review/{review_token}/respond | offers | get(id = offer['id']) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/offers.py:get_offer_events | GET /offers/{offer_id}/events | offers | get(id = offer_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/offers.py:get_offer_events | GET /offers/{offer_id}/events | offer_events | find(offer_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/reports.py:get_price_history | GET /prices | invoices | $lookup(? → id) | TenantData.lookup $filter org_id | new read | SAFE |
| app/routes/reports.py:get_price_history | GET /prices | invoice_lines | aggregate(pipeline) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/reports.py:get_price_history | GET /prices | counterparties | get(id = item['supplier_id']) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/reports.py:get_price_history | GET /prices | users | get(id = item['purchased_by_user_id']) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/reports.py:get_price_history | GET /prices | projects | get(id = a.get('ref_id')) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/reports.py:get_price_history | GET /prices | warehouses | get(id = a.get('ref_id')) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/reports.py:get_turnover_by_counterparty | GET /reports/turnover-by-counterparty | invoices | aggregate(pipeline) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/reports.py:get_turnover_by_counterparty | GET /reports/turnover-by-counterparty | counterparties | get(id = counterparty_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/reports.py:get_counterparty_invoices | GET /reports/turnover-by-counterparty/{counterparty_id}/invoices | invoices | count(query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/reports.py:get_counterparty_invoices | GET /reports/turnover-by-counterparty/{counterparty_id}/invoices | counterparties | get(id = counterparty_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/reports.py:get_counterparty_invoices | GET /reports/turnover-by-counterparty/{counterparty_id}/invoices | invoices | find(query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/reports.py:get_turnover_by_client | GET /reports/turnover-by-client | invoices | aggregate(pipeline) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/reports.py:get_turnover_by_client | GET /reports/turnover-by-client | counterparties | find_one(id, type) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/reports.py:get_company_finance_summary | GET /reports/company-finance-summary | invoices | find(direction, issue_date) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/reports.py:get_company_finance_summary | GET /reports/company-finance-summary | cash_transactions | find(date) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/reports.py:get_company_finance_summary | GET /reports/company-finance-summary | overhead_transactions | find(date) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/reports.py:get_company_finance_summary | GET /reports/company-finance-summary | bonus_payments | find(date) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/reports.py:get_month_finance_totals | (helper) | invoices | find(direction, issue_date) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/reports.py:get_month_finance_totals | (helper) | cash_transactions | find(date) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/reports.py:get_month_finance_totals | (helper) | overhead_transactions | find(date) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/reports.py:get_month_finance_totals | (helper) | bonus_payments | find(date) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/reports.py:list_cash_transactions | GET /finance/cash-transactions | cash_transactions | count(query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/reports.py:list_cash_transactions | GET /finance/cash-transactions | cash_transactions | find(query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/reports.py:create_cash_transaction | POST /finance/cash-transactions | cash_transactions | find_one(id) | TenantData org_id (session) | new read | SAFE |
| app/routes/reports.py:create_cash_transaction | POST /finance/cash-transactions | cash_transactions | insert_one(mw.unique(txn)) | TenantData org_id (session) | new read | SAFE |
| app/routes/reports.py:list_overhead_transactions | GET /finance/overhead-transactions | overhead_transactions | count(query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/reports.py:list_overhead_transactions | GET /finance/overhead-transactions | overhead_transactions | find(query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/reports.py:create_overhead_transaction | POST /finance/overhead-transactions | overhead_transactions | find_one(id) | TenantData org_id (session) | new read | SAFE |
| app/routes/reports.py:create_overhead_transaction | POST /finance/overhead-transactions | overhead_transactions | insert_one(mw.unique(txn)) | TenantData org_id (session) | new read | SAFE |
| app/routes/reports.py:list_bonus_payments | GET /finance/bonus-payments | bonus_payments | count(query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/reports.py:list_bonus_payments | GET /finance/bonus-payments | bonus_payments | find(query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/reports.py:create_bonus_payment | POST /finance/bonus-payments | bonus_payments | find_one(id) | TenantData org_id (session) | new read | SAFE |
| app/routes/reports.py:create_bonus_payment | POST /finance/bonus-payments | bonus_payments | insert_one(mw.unique(payment)) | TenantData org_id (session) | new read | SAFE |
| app/routes/reports.py:export_company_finance | GET /reports/company-finance-export | organizations | own_organization(id = tenant org_id) | TenantData | scoped@base | SAFE |
| app/routes/reports.py:export_company_finance | GET /reports/company-finance-export | invoices | find(direction, issue_date) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/reports.py:export_company_finance | GET /reports/company-finance-export | cash_transactions | find(date) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/reports.py:export_company_finance | GET /reports/company-finance-export | overhead_transactions | find(date) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/reports.py:export_company_finance | GET /reports/company-finance-export | bonus_payments | find(date) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/dashboard.py:get_pending_payments | GET /dashboard/pending-payments | invoices | find(direction, status) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/dashboard.py:get_personnel_today | GET /dashboard/personnel-today | projects | get_many(id ∈ all_project_ids) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/dashboard.py:get_personnel_today | GET /dashboard/personnel-today | users | find(is_active) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/dashboard.py:get_personnel_today | GET /dashboard/personnel-today | employee_profiles | find(user_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/dashboard.py:get_personnel_today | GET /dashboard/personnel-today | worker_calendar | find(date, worker_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/dashboard.py:get_personnel_today | GET /dashboard/personnel-today | site_daily_rosters | find(date) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/dashboard.py:get_personnel_today | GET /dashboard/personnel-today | employee_daily_reports | find(date, worker_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/dashboard.py:get_dashboard_activity | GET /dashboard/activity | audit_logs | count(query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/dashboard.py:get_dashboard_activity | GET /dashboard/activity | audit_logs | find(query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/dashboard.py:get_finance_series | GET /reports/company-finance-series | invoices | find(direction, issue_date) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/dashboard.py:get_finance_series | GET /reports/company-finance-series | cash_transactions | find(date, type) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/dashboard.py:get_finance_series | GET /reports/company-finance-series | overhead_transactions | find(date) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/dashboard.py:get_finance_series | GET /reports/company-finance-series | bonus_payments | find(date) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/dashboard.py:get_finance_details_summary | GET /reports/finance-details/summary | invoices | find(issued_query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/dashboard.py:get_finance_details_summary | GET /reports/finance-details/summary | invoices | find(received_query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/dashboard.py:get_finance_details_summary | GET /reports/finance-details/summary | cash_transactions | find(cash_query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/dashboard.py:get_finance_details_summary | GET /reports/finance-details/summary | overhead_transactions | find(overhead_query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/dashboard.py:get_finance_details_summary | GET /reports/finance-details/summary | bonus_payments | find(bonus_query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/dashboard.py:get_finance_by_counterparty | GET /reports/finance-details/by-counterparty | invoices | aggregate(pipeline) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/dashboard.py:get_finance_by_counterparty | GET /reports/finance-details/by-counterparty | counterparties | find(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/dashboard.py:get_finance_by_project | GET /reports/finance-details/by-project | projects | find(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/dashboard.py:_finance_by_project_rows | (helper) | invoices | find(issue_date) | TenantData org_id (session) | new read | SAFE |
| app/routes/dashboard.py:get_finance_transactions | GET /reports/finance-details/transactions | invoices | find(inv_query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/dashboard.py:get_finance_transactions | GET /reports/finance-details/transactions | cash_transactions | find(cash_query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/dashboard.py:get_finance_transactions | GET /reports/finance-details/transactions | overhead_transactions | find(date) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/dashboard.py:get_finance_transactions | GET /reports/finance-details/transactions | bonus_payments | find(date) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/dashboard.py:get_top_counterparties | GET /reports/finance-details/top-counterparties | invoices | aggregate(pipeline) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/dashboard.py:get_top_counterparties | GET /reports/finance-details/top-counterparties | counterparties | find(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/master_data/legacy_adapter.py:_resolve_row | (helper) | <dynamic> | find_one(_id) | literal tenant_id | scoped@base | SAFE |
| app/master_data/legacy_adapter.py:require_tenant_identity | (helper) | <dynamic> | find_one(id) | literal ctx.org_id | scoped@base | SAFE |
| app/master_data/legacy_adapter.py:count_usage | (helper) | <dynamic> | count_documents(ref.field) | literal org_id | BARE@base | FIXED |
| app/master_data/legacy_adapter.py:guarded_identity_delete | (helper) | <dynamic> | find_one(id) | literal org_id | BARE@base | FIXED |
| app/master_data/legacy_adapter.py:guarded_identity_delete | (helper) | <dynamic> | find_one(_id) | literal ctx.tenant_id | BARE@base | FIXED |
| app/master_data/legacy_adapter.py:guarded_identity_delete | (helper) | <dynamic> | delete_one(id) | literal ctx.org_id | BARE@base | FIXED |
| app/master_data/legacy_adapter.py:guarded_identity_delete | (helper) | <dynamic> | update_one(id) | literal ctx.org_id | BARE@base | FIXED |
| app/master_data/legacy_adapter.py:advance_mapping_report | (helper) | advances | find(guest_name) | TenantData org_id (session) | scoped@base | SAFE |
| app/master_data/legacy_adapter.py:advance_mapping_report | (helper) | md_person | find(status) | literal tenant_id | scoped@base | SAFE |
| app/master_data/legacy_adapter.py:advance_mapping_report | (helper) | <dynamic> | find(status) | literal tenant_id | scoped@base | SAFE |
| app/master_data/legacy_adapter.py:advance_mapping_report | (helper) | <dynamic> | find((tenant only)) | literal org_id | scoped@base | SAFE |
| app/master_data/legacy_plan.py:load_state | (helper) | <legacy collection> | count_ownerless(org_id null/missing (no tenant data)) | data_access helper | new read | SAFE |
| app/master_data/legacy_plan.py:load_state | (helper) | <dynamic> | find((tenant only)) | literal tenant_id | BARE@base | FIXED |
| app/master_data/legacy_plan.py:load_state | (helper) | <dynamic> | find((tenant only)) | literal org_id | BARE@base | FIXED |
| app/master_data/legacy_migration.py:_audit_once | (helper) | <dynamic> | find_one(action, idempotency_key, result) | literal ctx.tenant_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:_take_lock | (helper) | <dynamic> | update_one(_id, holder) | literal tenant_id | new read | SAFE |
| app/master_data/legacy_migration.py:_take_lock | (helper) | <dynamic> | find_one(_id) | literal tenant_id | new read | SAFE |
| app/master_data/legacy_migration.py:_take_lock | (helper) | <dynamic> | update_one(_id, holder, attempt, interrupted) | literal tenant_id | new read | SAFE |
| app/master_data/legacy_migration.py:_release_lock | (helper) | <dynamic> | update_one(_id, holder, attempt) | literal tenant_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:_mark_interrupted | (helper) | <dynamic> | update_one(_id, holder, attempt) | literal tenant_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:_insert_master | (helper) | <dynamic> | find_one(id) | literal doc['tenant_id'] | scoped@base | SAFE |
| app/master_data/legacy_migration.py:_attach | (helper) | <dynamic> | update_one(id, status) | literal tenant_id | new read | SAFE |
| app/master_data/legacy_migration.py:_attach | (helper) | <dynamic> | find_one(id) | literal tenant_id | new read | SAFE |
| app/master_data/legacy_migration.py:_attach | (helper) | <dynamic> | update_one(id, identifiers.key) | literal tenant_id | new read | SAFE |
| app/master_data/legacy_migration.py:_write_ref | (helper) | <dynamic> | find_one(_id) | literal row['tenant_id'] | new read | SAFE |
| app/master_data/legacy_migration.py:_write_ref | (helper) | <dynamic> | update_one(_id, status, run_id) | literal row['tenant_id'] | new read | SAFE |
| app/master_data/legacy_migration.py:_source_unchanged | (helper) | <dynamic> | find_one(id) | literal org_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:verify_items | (helper) | <dynamic> | find_one(_id) | literal tenant_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:verify_items | (helper) | <dynamic> | find_one(id) | literal tenant_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:reconcile_state | (helper) | <dynamic> | find((tenant only)) | literal tenant_id | BARE@base | FIXED |
| app/master_data/legacy_migration.py:reconcile_state | (helper) | <dynamic> | find((tenant only)) | literal org_id | BARE@base | FIXED |
| app/master_data/legacy_migration.py:run_status | (helper) | <dynamic> | find_one(_id) | literal ctx.tenant_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:_begin | (helper) | <dynamic> | find_one(id) | literal tenant_id | BARE@base | FIXED |
| app/master_data/legacy_migration.py:execute | (helper) | <dynamic> | find_one(_id) | literal tenant_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:execute | (helper) | <dynamic> | update_one(_id) | literal tenant_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:_begin_readonly | (helper) | <dynamic> | find_one(id) | literal tenant_id | BARE@base | FIXED |
| app/master_data/legacy_migration.py:_record_interruption | (helper) | <dynamic> | update_one(_id, status) | literal tenant_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:_rollback_state | (helper) | <dynamic> | find_one(_id) | literal tenant_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:_rollback_state | (helper) | <dynamic> | find(run_id) | literal tenant_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:_rollback_state | (helper) | <dynamic> | find_one(merged_into) | literal tenant_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:_rollback_state | (helper) | <dynamic> | find(migration_run_id) | literal tenant_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:_rollback_state | (helper) | <dynamic> | find_one(rel, migration_run_id) | literal tenant_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:_rollback_state | (helper) | <dynamic> | find(legacy_refs.run_id, migration_run_id) | literal tenant_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:_rollback_state | (helper) | md_pending_mapping | find((tenant only)) | literal tenant_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:rollback | (helper) | <dynamic> | update_one(_id) | literal tenant_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:rollback | (helper) | <dynamic> | update_one(id) | literal tenant_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:rollback | (helper) | <dynamic> | update_one(id, status, migration_run_id) | literal tenant_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:rollback | (helper) | <dynamic> | update_one(_id, run_id, status) | literal tenant_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:list_mappings | (helper) | <dynamic> | find((tenant only)) | literal ctx.tenant_id | BARE@base | FIXED |
| app/master_data/legacy_migration.py:resolve_mapping | (helper) | <dynamic> | find_one(_id) | literal tenant_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:resolve_mapping | (helper) | <dynamic> | find_one(id) | literal org_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:resolve_mapping | (helper) | <dynamic> | find_one(id) | literal tenant_id | scoped@base | SAFE |
| app/master_data/legacy_migration.py:resolve_mapping | (helper) | <dynamic> | update_one(_id, status) | literal tenant_id | scoped@base | SAFE |
| app/routes/ocr_invoice.py:upload_invoice | POST /ocr-invoice/upload | media_files | insert_one(media) | TenantData org_id (session) | new read | SAFE |
| app/routes/ocr_invoice.py:from_media | POST /ocr-invoice/from-media | media_files | find_one(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/ocr_invoice.py:list_intakes | GET /ocr-invoice | ocr_invoice_intake | find((tenant only)) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/ocr_invoice.py:get_intake | GET /ocr-invoice/{intake_id} | ocr_invoice_intake | find_one(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/ocr_invoice.py:get_raw_text | GET /ocr-invoice/{intake_id}/raw-text | ocr_invoice_intake | find_one(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/ocr_invoice.py:review_intake | PUT /ocr-invoice/{intake_id}/review | ocr_invoice_intake | find_one(id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/ocr_invoice.py:review_intake | PUT /ocr-invoice/{intake_id}/review | ocr_invoice_intake | update_one(id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/ocr_invoice.py:approve_intake | PUT /ocr-invoice/{intake_id}/approve | ocr_invoice_intake | find_one(id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/ocr_invoice.py:approve_intake | PUT /ocr-invoice/{intake_id}/approve | pending_expenses | insert_one(expense) | TenantData org_id (session) | new read | SAFE |
| app/routes/ocr_invoice.py:approve_intake | PUT /ocr-invoice/{intake_id}/approve | ocr_invoice_intake | update_one(id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/ocr_invoice.py:reject_intake | PUT /ocr-invoice/{intake_id}/reject | ocr_invoice_intake | find_one(id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/ocr_invoice.py:reject_intake | PUT /ocr-invoice/{intake_id}/reject | ocr_invoice_intake | update_one(id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/assets_batch_intake.py:_match_existing_item | (helper) | asset_items | find(is_active) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/assets_batch_intake.py:recognize | POST /assets/batch-intake/recognize | asset_item_types | find((tenant only)) | TenantData org_id (session) | scoped@base | SAFE |
| app/services/paid_labor.py:paid_labor_v3 | (helper) | payment_slips | find(status, archived, paid_at) | TenantData org_id (session) | scoped@base | SAFE |
| app/services/paid_labor.py:_paid_alloc_rows | (helper) | projects | find_one(name) | TenantData org_id (session) | scoped@base | SAFE |
| app/services/paid_labor.py:_paid_alloc_rows | (helper) | pay_runs | find(status, archived) | TenantData org_id (session) | scoped@base | SAFE |
| app/services/slip_payment_state.py:paid_run_ids | (helper) | pay_runs | distinct('id') | TenantData org_id (session) | new read | SAFE |
| app/services/slip_payment_state.py:_run_statuses | (helper) | pay_runs | find(id) | TenantData org_id (session) | new read | SAFE |
| app/deps/modules.py:check_module_access_for_org | (helper) | subscriptions | find_one((tenant only)) | TenantData org_id (session) | scoped@base | SAFE |
| app/deps/modules.py:check_module_access_for_org | (helper) | subscriptions | update_one((tenant only)) | TenantData org_id (session) | scoped@base | SAFE |
| app/deps/modules.py:get_plan_limits | (helper) | subscriptions | find_one((tenant only)) | TenantData org_id (session) | scoped@base | SAFE |
| app/deps/modules.py:enforce_limit | (helper) | users | count_documents((tenant only)) | TenantData org_id (session) | scoped@base | SAFE |
| app/deps/modules.py:enforce_limit | (helper) | projects | count_documents((tenant only)) | TenantData org_id (session) | scoped@base | SAFE |
| app/deps/modules.py:enforce_limit | (helper) | invoices | count_documents(created_at) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/projects.py:import_client_invoice | POST /projects/{project_id}/import-client-invoice | projects | get(id = project_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/projects.py:import_client_invoice | POST /projects/{project_id}/import-client-invoice | projects | update_one(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/projects.py:import_client_invoice | POST /projects/{project_id}/import-client-invoice | companies | get(id = owner_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/projects.py:import_client_invoice | POST /projects/{project_id}/import-client-invoice | clients | get(id = owner_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/projects.py:import_client_invoice | POST /projects/{project_id}/import-client-invoice | persons | get(id = owner_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/projects.py:update_person | PUT /persons/{person_id} | persons | get(id = person_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/projects.py:update_person | PUT /persons/{person_id} | persons | update_one(id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/projects.py:delete_person | DELETE /persons/{person_id} | persons | get(id = person_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/projects.py:delete_person | DELETE /persons/{person_id} | projects | count(owner_type, owner_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/projects.py:delete_person | DELETE /persons/{person_id} | persons | delete_one(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/projects.py:update_company | PUT /companies/{company_id} | companies | get(id = company_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/projects.py:update_company | PUT /companies/{company_id} | companies | update_one(id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/projects.py:delete_company | DELETE /companies/{company_id} | companies | get(id = company_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/projects.py:delete_company | DELETE /companies/{company_id} | projects | count(owner_type, owner_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/projects.py:delete_company | DELETE /companies/{company_id} | companies | delete_one(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/hr.py:list_advances | GET /advances | users | get(id = adv['user_id']) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/hr.py:list_advances | GET /advances | advances | find(query) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/hr.py:create_advance | POST /advances | users | get(id = data.user_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/hr.py:create_advance | POST /advances | financial_accounts | get(id = data.account_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/hr.py:create_advance | POST /advances | advances | find_one(id) | TenantData org_id (session) | new read | SAFE |
| app/routes/hr.py:create_advance | POST /advances | advances | insert_one(mw.unique(advance)) | TenantData org_id (session) | new read | SAFE |
| app/routes/hr.py:create_advance | POST /advances | finance_payments | insert_one(mw.unique({'id': payment_id, 'org_id': o) | TenantData org_id (session) | new read | SAFE |
| app/routes/clients.py:update_client | PUT /clients/{client_id} | clients | get(id = client_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/clients.py:update_client | PUT /clients/{client_id} | clients | update_one(id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/clients.py:update_client | PUT /clients/{client_id} | clients | find_one(phone_normalized, id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/clients.py:delete_client | DELETE /clients/{client_id} | clients | get(id = client_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/clients.py:delete_client | DELETE /clients/{client_id} | counterparties | count(client_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/clients.py:delete_client | DELETE /clients/{client_id} | clients | delete_one(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/clients.py:delete_client | DELETE /clients/{client_id} | clients | update_one(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/counterparties.py:update_counterparty | PUT /counterparties/{counterparty_id} | counterparties | get(id = counterparty_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/counterparties.py:update_counterparty | PUT /counterparties/{counterparty_id} | counterparties | update_one(id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/counterparties.py:update_counterparty | PUT /counterparties/{counterparty_id} | counterparties | find_one(eik, id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/counterparties.py:delete_counterparty | DELETE /counterparties/{counterparty_id} | counterparties | get(id = counterparty_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/counterparties.py:delete_counterparty | DELETE /counterparties/{counterparty_id} | invoices | count(supplier_counterparty_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/counterparties.py:delete_counterparty | DELETE /counterparties/{counterparty_id} | counterparties | delete_one(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/counterparties.py:delete_counterparty | DELETE /counterparties/{counterparty_id} | counterparties | update_one(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/locations.py:update_location | PUT /locations/{node_id} | location_nodes | find_one(id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/locations.py:update_location | PUT /locations/{node_id} | location_nodes | update_one(id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/locations.py:delete_location | DELETE /locations/{node_id} | location_nodes | find_one(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/locations.py:delete_location | DELETE /locations/{node_id} | location_nodes | count_documents(parent_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/locations.py:delete_location | DELETE /locations/{node_id} | missing_smr | count_documents(location_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/locations.py:delete_location | DELETE /locations/{node_id} | extra_work_drafts | count_documents(location_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/locations.py:delete_location | DELETE /locations/{node_id} | location_nodes | delete_one(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/smr_groups.py:update_group | PUT /smr-groups/{group_id} | smr_groups | find_one(id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/smr_groups.py:update_group | PUT /smr-groups/{group_id} | smr_groups | update_one(id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/smr_groups.py:delete_group | DELETE /smr-groups/{group_id} | smr_groups | find_one(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/smr_groups.py:delete_group | DELETE /smr-groups/{group_id} | missing_smr | update_many(group_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/smr_groups.py:delete_group | DELETE /smr-groups/{group_id} | extra_work_drafts | update_many(group_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/smr_groups.py:delete_group | DELETE /smr-groups/{group_id} | smr_groups | delete_one(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/smr_groups.py:delete_group | DELETE /smr-groups/{group_id} | smr_analyses | update_one(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/smr_groups.py:delete_group | DELETE /smr-groups/{group_id} | smr_analyses | find(lines.group_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/assets_items.py:update_asset_item | PUT /assets/items/{item_id} | asset_items | find_one_and_update(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/assets_items.py:update_asset_item | PUT /assets/items/{item_id} | asset_items | find_one(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/assets_items.py:delete_asset_item | DELETE /assets/items/{item_id} | asset_items | find_one_and_delete(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/assets_items.py:delete_asset_item | DELETE /assets/items/{item_id} | asset_items | find_one(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/assets_units.py:update_asset_unit | PUT /assets/units/{unit_id} | asset_units | find_one_and_update(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/assets_units.py:update_asset_unit | PUT /assets/units/{unit_id} | asset_units | find_one(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/assets_units.py:delete_asset_unit | DELETE /assets/units/{unit_id} | asset_units | find_one_and_delete(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/assets_units.py:delete_asset_unit | DELETE /assets/units/{unit_id} | asset_units | find_one(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/auth.py:update_user | PUT /users/{user_id} | users | get(id = user_id) | TenantData org_id (session) | new read | SAFE |
| app/routes/auth.py:update_user | PUT /users/{user_id} | users | update_one(id) | TenantData org_id (session) | new read | SAFE |
| app/routes/auth.py:delete_user | DELETE /users/{user_id} | users | get(id = user_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/auth.py:delete_user | DELETE /users/{user_id} | users | delete_one(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/items.py:get_item | GET /items/{item_id} | items | require(id = item_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/subcontractors.py:get_subcontractor | GET /subcontractors/{sub_id} | subcontractors | get(id = sub_id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/warehouses.py:delete_warehouse | DELETE /warehouses/{warehouse_id} | warehouses | get(id = warehouse_id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/warehouses.py:delete_warehouse | DELETE /warehouses/{warehouse_id} | warehouses | update_one(id) | TenantData org_id (session) | BARE@base | FIXED |
| app/routes/warehouses.py:dev_reset_warehouses | POST /dev/reset-warehouses | warehouse_transactions | count_documents(ledger_sequence) | TenantData org_id (session) | new read | SAFE |
| app/routes/warehouses.py:dev_reset_warehouses | POST /dev/reset-warehouses | warehouses | delete_one(id) | TenantData org_id (session) | scoped@base | SAFE |
| app/routes/warehouses.py:dev_reset_warehouses | POST /dev/reset-warehouses | warehouses | find((tenant only)) | TenantData org_id (session) | scoped@base | SAFE |

Totals: 417 accesses — FIXED 130, SAFE 287
