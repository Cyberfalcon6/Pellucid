# Changelog

All notable changes to the RRA EBM Connector are documented here.

---

## [3.0.10] - 2026-06-12

### POS Purchase Code — Clear on 88x Rejection

**Problem:** After RRA rejected a purchase code with `[882] Purchase Code is invalid`, the bad
code remained on the order in the POS frontend. The next payment attempt would skip the dialog
entirely (because `order.ebm_purchase_code` was already set), making it impossible to retry with
a correct code without special intervention.

**Fix (`static/src/js/pos_ebm.js`):**
- In `afterOrderValidation`, the `catch` block now detects `[881–884]` patterns in the RPC error
  message.
- On detection: clears `order.ebm_purchase_code = null` on the frontend, writes `false` back to
  the server (best-effort), and shows a sticky danger notification with the exact RRA error text.
- Non-purchase-code errors continue to fall through to the silent `console.error` path (cron
  retries those).
- The next `validateOrder` call sees no purchase code → re-opens the dialog with an empty field.

**Files:** `static/src/js/pos_ebm.js`, `__manifest__.py` (version bump to 3.0.10)

---

## [3.0.9] - 2026-06-09

### Major Architectural Changes

#### 1. Synthetic Stock IO & Stock Master at Fiscal Event
- **Change:** Stock IO and Stock Master are now submitted to RRA at **invoice confirmation** and
  **POS order payment**, not at physical delivery.
- **Why:** RRA EBM 2.1 requires stock reporting tied to the fiscal event (the receipt), not the
  warehouse movement.
- **Files:** `models/account_move.py` (`_enqueue_synthetic_stock_io`),
  `models/pos_order.py` (`_enqueue_synthetic_stock_io`),
  `models/ebm_queue.py` (`_write_back_to_source`, `_enqueue_stock_master_for_invoice`,
  `_enqueue_stock_master_for_pos`)
- **Delivery pickings suppressed:** `models/stock_picking.py` — all outgoing pickings now set
  `ebm_status = 'not_required'` and return early to prevent double-counting.

#### 2. Immediate Dispatch with Queue Fallback
- **Change:** EBM submissions now attempt immediate dispatch (`_try_dispatch_now`) in a savepoint.
  The cron job is a fallback, not the primary path.
- **Why:** Cashiers and accountants see the EBM result synchronously; the PENDING state is now
  the exception rather than the rule.
- **Files:** `models/ebm_queue.py`

#### 3. Purchase Code Errors Surface Immediately (881–884)
- **Change:** When RRA rejects a purchase code, the error is raised as a `UserError` immediately
  to the user instead of being silently retried by cron.
- **Why:** Purchase code errors (881–884) are terminal — retrying with the same bad code will
  never succeed. The user must act.
- **Implementation:** `extract_purchase_code_error()` in `vsdc_client.py` uses
  `re.search(r'\[(88[1-4])\]', ...)` to detect structured 88x codes only (avoids false positives
  from amounts). `_mark_failed()` in the queue marks 88x items as `dead` immediately with no
  retry schedule.
- **Files:** `vsdc_client.py`, `models/ebm_queue.py`, `models/account_move.py`

#### 4. POS B2B Purchase Code Gate — Universal Hook
- **Change:** Moved from `PaymentScreen.validateOrder` to `OrderPaymentValidation.validateOrder`.
- **Why:** Fast-pay (restaurant mode) bypasses `PaymentScreen.validateOrder`, so the gate was
  silently skipped. `OrderPaymentValidation.validateOrder` is the universal payment hook in
  Odoo 19 POS.
- **API note:** `order.getPartner()` (camelCase) — not `get_partner()`.
- **Files:** `static/src/js/pos_ebm.js`

#### 5. Inbox Auto-Approval
- **Change:** Receiving a purchase (confirming receipt) or import now implicitly approves the
  RRA inbox entry — no separate approval step required.
- **Files:** `models/ebm_purchase_inbox.py`, `models/ebm_import_inbox.py`

#### 6. Zero-Price Invoice Validation
- **Change:** Invoices with a zero price on any line are blocked at post time with a clear
  `UserError` before any wizard fires.
- **Files:** `models/account_move.py` (`_check_ebm_line_prices`)

#### 7. SO Reconciliation Tracking
- **Change:** Added `ebm_qty_reported`, `ebm_qty_to_deliver`, and `ebm_stock_reconciliation`
  fields on SO lines/orders so staff can see what RRA thinks has been delivered vs what
  physically shipped.
- **Files:** `models/sale_order.py`, `views/sale_order_views.xml`

#### 8. Electronic Journal Compliance
- **Change:** EBM journal report now includes Invoice No, Customer TIN, Customer Mobile, formatted
  Receipt Date (`dd/MM/yyyy HH:mm:ss`), and SDC ID.
- **Files:** `views/report_ebm_journal.xml`, `models/ebm_log.py` (`get_formatted_vsdc_date`)

#### 9. Company Settings Additions
- `ebm_auto_confirm_imports` (default True)
- `ebm_allow_delivery_without_invoice` (default False)
- **Files:** `models/res_company.py`

#### 10. Test Suite Foundation
- `tests/common.py` — `EBMTestCommon` base class with fixtures, `mock_vsdc` context manager
- `tests/test_smoke.py` — smoke tests for fixture integrity and invoice → stock chain
- **Files:** `tests/common.py`, `tests/test_smoke.py`, `tests/__init__.py`

---

## [Latest] - 2026-06-03

### 🔧 Critical Fixes

#### 1. Receipt Total Precision (Rounding Order)
- **Issue**: Receipt totals showed `.00` instead of matching item line decimals (e.g., `.88`)
- **Root Cause**: Currency decimal places set to 0 instead of 2
- **Fix**: Updated receipt calculation to match payload rounding order (sum of rounded items, not round of sum)
- **Documentation**: CONFIGURATION.md (Currency Setup), TROUBLESHOOTING.md (Receipt Decimals)

#### 2. Stock Movement Date Format (ocrnDt)
- **Issue**: Error 910 "ocrnDt must be valid date in yyyyMMdd format"
- **Root Cause**: `ocrnDt` was being sent with time (YYYYMMDDHHMMSS) instead of date-only
- **Files**: `stock_move.py`
- **Fix**: Changed format from `%Y%m%d%H%M%S` to `%Y%m%d`

#### 3. Inventory Adjustment Customer Fields
- **Issue**: Error 910 "custTin/custNm validation error"
- **Root Cause**: Sending empty strings `""` instead of `null` for inventory operations with no customer
- **Files**: `stock_move.py`, `stock_scrap.py`
- **Fix**: Changed from `'custTin': ''` to `'custTin': None`

#### 4. Import/Purchase Fetch Logging
- **Issue**: `AttributeError: 'NoneType' has no attribute 'keys'` when RRA returns `data: null`
- **Root Cause**: Logging code assumed `result.get('data', {})` would always be a dict, but RRA can return `null`
- **Files**: `ebm_import_inbox.py`, `ebm_purchase_inbox.py`
- **Fix**: Added defensive check: `data = result.get('data') or {}`

#### 5. Purchase Code (prcOrdCd) Conditional
- **Issue**: Sending purchase code for individual customers (spec says optional for individuals)
- **Root Cause**: Always generating and sending prcOrdCd regardless of customer type
- **Files**: `account_move.py`, `pos_order.py`
- **Fix**: Only send prcOrdCd for business customers (is_company=True); empty for individuals
- **Documentation**: CONFIGURATION.md (Purchase Code), FAQ.md (Business vs Individual)

#### 6. Device Re-initialization (Error 902)
- **Issue**: When device already initialized, Odoo was overwriting MRC number
- **Root Cause**: Not checking for error 902 before applying initialization data
- **File**: `res_company.py`
- **Fix**: Added check for error 902 to prevent MRC overwrite; provide clear user message
- **Documentation**: TROUBLESHOOTING.md (Error 902), FAQ.md (Device Registration)

---

### 📚 Documentation Updates

#### CONFIGURATION.md
- ⚠️ **CRITICAL**: Added currency decimal places requirement (must be 2+, not 0)
- Added MRC Number section explaining permanence and re-initialization
- Added Purchase Code section for business vs individual customers

#### TROUBLESHOOTING.md
- **Receipt Decimals Issue**: Explains `.00` vs `.88` problem and currency fix
- **Import/Fetch Empty Results**: Explains `lastReqDt` timezone/format precision
- **Error 910**: Explains ocrnDt format and custTin validation
- **Error 902**: Device already initialized — solutions and options

#### FAQ.md
- Q: Why whole numbers instead of decimals? (Decimal places fix)
- Q: Inclusive vs Exclusive pricing?
- Q: What's a Purchase Code and when needed?
- Q: How does system identify business vs individual?
- Q: Why Fetch Imports returns nothing? (lastReqDt timing)
- Q: Why receipt total differs? (Rounding order explanation)
- Q: What is MRC No and can I change it? (Permanent assignment)
- Q: Why did initialization fail with error 902?
- Q: My MRC differs from RRA's — what do I do?

---

### 💾 Code Changes Summary

| Component | File | Change | Impact |
|-----------|------|--------|--------|
| Receipt Totals | account_move.py | Fixed rounding order in `_get_ebm_receipt_totals()` | Decimals now match payload |
| Stock Movements | stock_move.py | Fixed ocrnDt format and custTin/custNm | Error 910 resolved |
| Stock Scraps | stock_scrap.py | Fixed custTin/custNm to null | Error 910 resolved |
| Import Fetch | ebm_import_inbox.py | Added defensive None check in logging | Handles RRA null responses |
| Purchase Fetch | ebm_purchase_inbox.py | Added defensive None check in logging | Handles RRA null responses |
| Purchase Code | account_move.py | Made prcOrdCd conditional on is_company | Spec-compliant B2B/B2C handling |
| Purchase Code | pos_order.py | Made prcOrdCd conditional on is_company | Spec-compliant B2B/B2C handling |
| Device Init | res_company.py | Added error 902 check to prevent MRC overwrite | Consistency with RRA |

---

### ✅ Testing Checklist

- [x] Currency decimal places set to 2 — receipts show correct decimals
- [x] Stock movements send correct ocrnDt format (date-only)
- [x] Inventory adjustments with no customer don't cause error 910
- [x] Import/purchase fetch handles null data responses
- [x] Business customers get purchase code wizard; individuals don't
- [x] Re-initialization with error 902 doesn't overwrite MRC
- [x] Receipt totals match what was sent to RRA payload

---

### 🚀 Deployment Notes

1. **Database**: No schema changes required
2. **Backward Compatible**: Yes — all changes are fixes, no breaking changes
3. **Configuration Required**: Yes
   - Check currency decimal places (CONFIGURATION.md)
   - Verify MRC No is set correctly (TROUBLESHOOTING.md → Error 902)
4. **User Communication**: See FAQ.md for answers to common questions

---

### 📖 Reference

- **RRA API Specification**: prcOrdCd mandatory for B2B, optional for B2C
- **Odoo Pricing**: Decimal places control all financial calculations
- **Receipt Totals**: sum(round(items)) ≠ round(sum(items))
- **Device MRC**: Permanently assigned by RRA, cannot be changed


---

## [Patch] - MRC No Validation

### 🐛 Fixed: MRC No Field Validation

**Issue:** MRC No field accepted any length; user had to submit form to get error

**Fix:** Added dual validation:
- **Frontend**: maxlength="11" prevents typing beyond limit
- **Backend**: @api.constrains validates exactly 11 characters
- **UX**: Clear placeholder showing format and requirement

**Format:** Exactly 11 characters (e.g., `STR00000060`)

**Files Updated:**
- `wizard/ebm_init_wizard.py` - Added constraint
- `wizard/ebm_init_wizard_views.xml` - Added maxlength and better placeholder
- `models/res_company.py` - Enhanced error message
- `docs/CONFIGURATION.md` - Documented format requirement

