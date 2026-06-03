# Changelog

All notable changes to the RRA EBM Connector are documented here.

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

