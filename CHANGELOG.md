# Changelog

All notable changes to the RRA EBM Connector are documented here.

---

## [3.1.5] - 2026-06-18

### Purchase Flow Hardening, Payload Spec Fixes, and `float/Decimal` Arithmetic Fixes

---

#### 1. `float / Decimal` Arithmetic Bug in All Three Stock IO Paths [CRITICAL]

**Bug:** Three separate enqueue methods each crashed with
`TypeError: unsupported operand type(s) for /: 'float' and 'decimal.Decimal'` when computing
`prc` (unit price = splyAmt ÷ qty). The exception was swallowed by `except Exception as e:`
in `_write_back_to_source`, so the queue item showed "Sent" but no stockIO was ever enqueued.

**Root cause:** `_q()` returns a Python `float`. Each method computed `sply_r = _q(...)` and
then used `sply_r / Decimal(str(qty))` — dividing a `float` by a `Decimal`. Python 3 does not
support mixed-type arithmetic between `float` and `Decimal`.

**Affected methods:**
- `_enqueue_purchase_stock_io` (purchase stockIO) — `account_move.py`
- `_enqueue_synthetic_stock_io` (sales stockIO) — `account_move.py`
- `_enqueue_synthetic_stock_refund_io` (refund stockIO) — `account_move.py`

**Fix:** Keep `sply_d` as a `Decimal` throughout all intermediate arithmetic. Only call `_q()`
when writing into the payload dict (for JSON serialisation). The problematic division is now
`_q(sply_d / Decimal(str(qty)))` where both operands are `Decimal`.

```python
# Before (broken):
sply_r = _q(Decimal(str(line.price_unit)) * Decimal(str(qty)))  # _q() → float
prc_r  = _q(sply_r / Decimal(str(qty)))                         # float / Decimal → TypeError

# After (fixed):
sply_d = Decimal(str(line.price_unit)) * Decimal(str(qty))      # stays Decimal
sply_r = _q(sply_d)                                             # float only in the dict
prc_r  = _q(sply_d / Decimal(str(qty)))                         # Decimal / Decimal → OK
```

**Files:** `models/account_move.py`

---

#### 2. Rounding Mismatch Between `savePurchases` and `saveStockItems` [BUG]

**Bug:** `taxAmt` and `totAmt` differed by ±0.01 between the savePurchases and saveStockItems
payloads for the same bill — RRA received two different tax totals for a single transaction.

**Example:** `savePurchases` sent `taxAmt: 305.08`; `saveStockItems` sent `taxAmt: 305.09`.

**Root cause:** `_enqueue_purchase_stock_io` recomputed `tax_amt = taxbl_amt × rate / 100`
independently, producing a different rounding result than `action_confirm_ebm_purchase`, which
derived `tax_r = price_total − price_subtotal` (Odoo's already-rounded value).

**Fix:** `_enqueue_purchase_stock_io` now derives `tax_amt` from `line.price_total − line.price_subtotal`
— identical to what `action_confirm_ebm_purchase` uses — so both payloads carry the exact same
value:

```python
# Before:
tax_amt = (taxbl_amt * Decimal(str(tax_rt)) / Decimal('100')).quantize(...)

# After:
tax_amt = Decimal(str((line.price_total or 0) - (line.price_subtotal or 0))).quantize(...)
```

**Files:** `models/account_move.py`

---

#### 3. `orgInvcNo` Incorrectly Populated on Purchase Submissions [BUG]

**Bug:** `savePurchases` payloads sent `orgInvcNo: 65` (or similar non-zero value) for normal
purchase approvals (`pchsSttsCd: "02"`).

**Root cause:** `action_confirm_ebm_purchase` was computing `orgInvcNo` from `self.ref`
(the bill's freeform "Payment Reference" field) via `int(self.ref) if self.ref and self.ref.isdigit() else 0`.
When `self.ref` happened to be a digit string (e.g. the vendor's own invoice number), it was
interpreted as the EBM original invoice number.

**Per spec:** `orgInvcNo` (Original Invoice Number) is only meaningful for cancellations and
refunds — never for a standard purchase approval.

**Fix:** Hardcoded to `0` for all `pchsSttsCd: "02"` submissions:

```python
'orgInvcNo': 0,   # was: int(self.ref) if self.ref and self.ref.isdigit() else 0
```

**Files:** `models/account_move.py`

---

#### 4. `regTyCd` Always `"M"` Even for Formal (Inbox-Fetched) Purchases [BUG]

**Bug:** Both `action_confirm_ebm_purchase` (bill confirmation) and `_send_purchase_decision_to_rra`
(inbox approve/reject) always sent `regTyCd: "M"` (Manual), even when the purchase was fetched
from RRA's `selectTrnsPurchaseSales` inbox — which is by definition an automatic match.

**Per spec:**
- `"A"` = Automatic — supplier's SDC already submitted the sale; buyer is acknowledging the match
- `"M"` = Manual — buyer is submitting a purchase without a prior RRA match

**Fix (bill confirmation):** `action_confirm_ebm_purchase` now walks `bill → PO → ebm_purchase_inbox_id`
to determine whether the purchase is formal. If linked to an inbox: `"A"`. Otherwise: `"M"`.
Also populates `spplrInvcNo` with `purchase_inbox.rra_invc_no` when `"A"`:

```python
po = self._get_purchase_order()
purchase_inbox = po.ebm_purchase_inbox_id if po else self.env['ebm.purchase.inbox']
is_formal = bool(purchase_inbox)
reg_ty_cd = 'A' if is_formal else 'M'
spplr_invc_no = purchase_inbox.rra_invc_no if is_formal else None
```

**Fix (inbox decisions):** `_send_purchase_decision_to_rra` now always sends `"A"` — all inbox
records are by definition fetched from RRA (automatic).

**Files:** `models/account_move.py`, `models/ebm_purchase_inbox.py`

---

#### 5. `rcptTyCd: "S"` on Purchase Inbox Approve/Reject Submissions [SPEC VIOLATION]

**Bug:** When approving or rejecting a purchase from the inbox, the payload contained
`rcptTyCd: "S"` (Sale) — a code from the Sales Receipt Type table (§4.9), not the Purchase
Receipt Type table (§4.13).

**Root cause:** `_send_purchase_decision_to_rra` was copying `rcptTyCd` verbatim from the raw
RRA response (`raw.get('rcptTyCd', 'P')`). The raw response reflects the **supplier's** sales
perspective — they recorded it as `"S"` (Sale). When we submit back as a purchase, valid values
are only `"P"` (Purchase) or `"R"` (Refund after Purchase).

**Fix:** Hardcoded to `"P"` — the supplier's sales `rcptTyCd` is never relevant for a purchase
submission:

```python
'rcptTyCd': 'P',   # was: raw.get('rcptTyCd', 'P') or 'P'
```

**Files:** `models/ebm_purchase_inbox.py`

---

#### 6. Purchase Inbox Status Not Updated After Bill Confirmation [BUG]

**Bug:** After a vendor bill was confirmed and `savePurchases` succeeded, the purchase inbox
record remained in `"pending"` status. `rra_confirmed` and `status: "approved"` were only
written when the user explicitly clicked "Approve with RRA" from the inbox form.

**Root cause:** `_write_back_to_source` in `ebm_queue.py` only updated the purchase inbox via
`elif self.purchase_inbox_id:` — a branch that is only reachable when the queue item itself
carries `purchase_inbox_id`. Queue items created by `action_confirm_ebm_purchase` carry
`move_id` (the bill) but not `purchase_inbox_id`.

**Fix:** Added an `elif self.operation == 'purchase':` block inside the `if self.move_id:` branch
that walks `bill → PO → ebm_purchase_inbox_id` and writes `rra_confirmed=True`, `status='approved'`:

```python
elif self.operation == 'purchase':
    po = self.move_id._get_purchase_order()
    inbox = po.ebm_purchase_inbox_id if po else None
    if inbox and not inbox.rra_confirmed:
        inbox.sudo().write({'rra_confirmed': True, 'status': 'approved'})
```

The `not inbox.rra_confirmed` guard prevents double-writes if the inbox was already approved
via the direct inbox flow.

**Files:** `models/ebm_queue.py`

---

#### 7. `InFailedSqlTransaction` on Bill Confirmation — `ref` NOT NULL Violation [BUG]

**Bug:** Confirming a vendor bill raised `RPC_ERROR: Odoo Server Error` with the root cause:
`null value in column "ref" of relation "ebm_queue" violates not-null constraint`.

The bill was left in `draft` state, the transaction was rolled back, and the user had to retry.

**Root cause:** `action_confirm_ebm_purchase` called `enqueue(ref=self.name, ...)` where
`self.name` was `''` (empty string → `False` in Odoo ORM) at the time of execution.

In Odoo 17+, `action_post` writes the sequence number (bill name) via a **deferred ORM flush**
— the DB record is not updated until `env.cr.flush()` is called. Our code was calling
`_trigger_purchase_ebm` before that flush, so `self.name` returned the pre-flush empty value.

**Fix (two-layer):**

1. Added `self.env['account.move'].flush_model(['name', 'state'])` immediately after
   `super().action_post()` to materialise the sequence before any EBM code reads `self.name`.

2. Added a `move.state == 'posted'` guard so `_trigger_purchase_ebm` is never called for a
   bill that wasn't actually posted:
   ```python
   elif move.move_type == 'in_invoice' and move.state == 'posted':
       move._trigger_purchase_ebm(company)
   ```

3. Defensive fallback in `enqueue()` call: `ref=self.name or str(self.id)` so a missing name
   never causes a NOT NULL crash even if the flush somehow fails:
   ```python
   operation='purchase', ref=self.name or str(self.id), ...
   ```

**Files:** `models/account_move.py`

---

#### 8. Inbox Status Field Renamed to Match RRA Spec Terminology

**Change:** The `status` selection field on both `ebm.purchase.inbox` and `ebm.import.inbox`
was renamed from an ad-hoc set of internal labels (`new`, `received`, `converted`, `ignored`,
`confirmed`, `product_created`) to the three states the RRA spec defines:

| Value | Meaning |
|---|---|
| `pending` | Fetched from RRA but not yet decided |
| `approved` | Approved with RRA (acknowledged) |
| `rejected` | Rejected/cancelled with RRA |

A SQL `UPDATE` was run to migrate existing records from old values to the nearest equivalent.
The module was upgraded (`-u rra_ebm_connector`) to push the new field metadata to the DB so
badge widgets rendered correctly in the Odoo client.

**Files:** `models/ebm_purchase_inbox.py`, `models/ebm_import_inbox.py`,
`views/ebm_purchase_inbox_views.xml`, `views/ebm_import_inbox_views.xml`,
`views/ebm_inbox_hub_views.xml`

---

#### 9. Per-Record Fetch Timestamp on Inbox Items

**Change:** `last_req_dt` on both inbox models was previously a **computed field** that mirrored
the company-level `ebm_last_purchase_req_dt` / `ebm_last_import_req_dt` cursor — meaning every
record showed the same timestamp (the last global fetch time).

It is now a **stored field** stamped at creation time. Each inbox record shows when it was
individually fetched from RRA.

The global company-level cursors are unchanged — they continue to serve as the `lastReqDt`
parameter sent to RRA to fetch only new items.

**Files:** `models/ebm_purchase_inbox.py`, `models/ebm_import_inbox.py`

---

#### 10. Import Inbox Wizard Always Uses PO Flow

**Change:** The "Receive into Stock" wizard for import inbox items previously offered a toggle
("Purchase Order Flow") that let the user choose between creating a PO (formal flow) or a
direct stock receipt (lean flow). It also showed an "Also Create Vendor Bill" checkbox for the
lean path.

Both options have been removed. The import flow is now **always** the PO flow — identical to
the purchase inbox — because:
- Imports require a vendor bill for customs duty accounting
- The PO flow auto-creates the draft bill alongside the PO
- There is no valid business case to bypass PO for customs imports

The vendor field is now visible for imports (previously hidden), since PO creation requires a
vendor.

When the PO flow completes for an import, the created bill is written back to
`import_inbox_id.move_id` (same as the purchase inbox already did).

**Files:** `wizard/ebm_receive_wizard.py`, `wizard/ebm_receive_wizard_views.xml`

---

## [3.1.4] - 2026-06-17

### Unified PO Hub Architecture — Symmetric Fiscal Event Rule for Purchases

This release implements the full purchase-side counterpart of the existing sale-side fiscal event
architecture (Decision 3). Every VSDC call for purchases now fires at bill confirmation, and
no physical receipt can be validated without a prior posted bill (formal paths also require VSDC
acknowledgment). Physical receipts (GRN) are Odoo-only and never ping VSDC.

#### 1. New: `purchase.order` as the EBM Hub

**Files:** `models/purchase_order.py` (new), `models/__init__.py`, `__manifest__.py`,
`views/purchase_order_views.xml` (new)

Added two fields to `purchase.order`:
- `ebm_purchase_inbox_id` — set when the PO was created from an RRA purchase inbox entry
- `ebm_import_inbox_id` — set when the PO was created from an RRA import inbox entry

The PO is now the central hub linking:
- The stock receipt (`picking_ids`)
- The vendor bill (`invoice_ids`)
- The RRA source (`ebm_purchase_inbox_id` or `ebm_import_inbox_id`)

The "EBM / RRA" tab on the PO form shows the linked inbox entry (hidden when no inbox is linked).

#### 2. Receive Wizard Now Links Inbox to PO

**File:** `wizard/ebm_receive_wizard.py`

When the receive wizard creates a PO (PO flow), it now writes the inbox IDs onto the PO in
addition to the picking. Previously only the picking was linked; the PO had no inbox reference.

#### 3. Purchase VSDC Calls Fire at Bill Confirmation (Fiscal Event)

**File:** `models/account_move.py`

Three new methods on `account.move`:

- **`_get_purchase_order()`** — returns the `purchase.order` linked to a vendor bill via PO
  line references (`invoice_line_ids.purchase_line_id.order_id`).

- **`_enqueue_purchase_stock_io(sar_ty_cd)`** — builds and enqueues a `saveStockItems` payload
  for an incoming vendor bill. Fires immediately (`_try_dispatch_now`); cron retries on failure.
  `sar_ty_cd` values: `'02'` = Purchase Incoming (formal), `'01'` = Import Incoming (formal),
  `'06'` = Adjustment Incoming (informal).

- **`_trigger_purchase_ebm(company)`** — orchestrates the full purchase VSDC sequence at bill
  confirmation:

  | PO type | savePurchases? | stockIO sarTyCd |
  |---|---|---|
  | PO → purchase inbox | Yes (dispatched immediately) | `02` |
  | PO → import inbox | Yes (dispatched immediately) | `01` |
  | PO with no inbox (informal) | No | `06` |

  `action_post` now calls `_trigger_purchase_ebm(company)` for every `in_invoice`.

**Correctness guarantees enforced:**
- `UserError` from `action_confirm_ebm_purchase` (invalid TIN, missing item class) propagates —
  the bill post fails with a clear error. Stock IO is not attempted.
- Non-`UserError` failures during enqueue cause early return — stock IO is never sent without
  a successful savePurchases queue entry.
- `savePurchases` is dispatched immediately (same pattern as sales invoices) so the receipt gate
  can resolve without waiting for the cron.

#### 4. Receipt Gate — Physical Receipt Requires Prior Bill Confirmation

**File:** `models/stock_picking.py`

`_action_done` now blocks incoming receipt (`picking_type_code == 'incoming'`) validation on
PO-linked receipts unless the fiscal document is confirmed:

- **Formal (inbox-linked PO):** vendor bill must be `state == 'posted'` AND `ebm_status == 'sent'`
- **Informal (no inbox link):** vendor bill must be `state == 'posted'`
- **Bypass:** `company.ebm_allow_delivery_without_invoice = True` (same flag as outgoing gate)

The old stockIO trigger in `_action_done` for inbox-linked pickings has been removed. VSDC is
never called from picking validation for purchases — that happened at bill confirmation.

---

## [3.1.3] - 2026-06-16

### Critical Bug Fixes

#### 1. Vendor Bills Were Being Submitted to VSDC as Customer Sales [CRITICAL]

**Bug:** Every time a vendor bill (`in_invoice`) was confirmed (`action_post`), it was being
submitted to RRA's `saveSales` endpoint — as if it were a customer sale.

**Root cause (two bugs compounding):**

1. In `action_post`, the line `queue_item = move._enqueue_to_ebm()` was not gated by move_type.
   It ran for ALL invoice types: `out_invoice`, `out_refund`, `in_invoice`, `in_refund`. The
   `elif move.move_type in ('in_invoice', 'in_refund') and company.ebm_auto_submit_purchases:`
   block below it was structural dead code — unreachable because `_enqueue_to_ebm()` always
   ran first and returned a queue item.

2. Inside `_enqueue_to_ebm`, the operation assignment was:
   ```python
   operation = 'refund' if self.move_type in ('out_refund', 'in_refund') else 'sale_invoice'
   ```
   `in_invoice` is not a refund → fell to `'sale_invoice'` → built a sale payload and submitted
   it to the `saveSales` VSDC endpoint.

**Impact:** Every posted vendor bill was sending incorrect data to RRA (reporting a purchase as
a sale, with reversed buyer/seller roles, wrong amounts, wrong direction).

**Fix:**
- `action_post`: wrapped the enqueue/dispatch block in
  `if move.move_type in ('out_invoice', 'out_refund'):`. Vendor bills now do nothing on post
  (correct per Decision 16 — purchases are pull-only from the RRA inbox).
- `_enqueue_to_ebm`: added hard guard at the top — raises `UserError` if called for
  `in_invoice` or `in_refund`. Prevents any other call path from accidentally submitting a
  bill as a sale.
- `operation` assignment: simplified to only map `out_refund` → `'refund'`; all other cases
  → `'sale_invoice'` (unreachable for `in_invoice` due to the guard above).

**Files:** `models/account_move.py`

---

#### 2. POS Purchase Code Dialog Skipped on Order Retry

**Bug:** When a B2B order failed at the Odoo level (payment rejected, network error, order held)
after the purchase code had already been entered, retrying the same order silently skipped the
purchase code dialog. The code was already set on the order in memory (`order.ebm_purchase_code`)
so `!order.ebm_purchase_code` evaluated to `false`, and the dialog was never shown. The wrong or
stale code was submitted automatically.

**Fix:**
- Dialog now shows whenever `order.ebm_status !== 'sent'` — i.e., whenever the order has not
  been successfully confirmed by VSDC yet, regardless of whether a code is already in memory.
- Dialog is pre-filled with the existing code (if any) so a correct code requires only one
  click to confirm; a wrong code can be corrected in place.
- When a pre-existing code is shown, the dialog header changes to a red warning:
  *"Previous code was not confirmed — correct it if needed."*

**Files:** `static/src/js/pos_ebm.js`, `static/src/xml/ebm_purchase_code_dialog.xml`

---

#### 3. POS Payment Screen Blocked by VSDC Round-Trip

**Bug:** The "Amount Paid / Some processes are still running, please wait..." screen in the POS
remained visible for the full duration of the VSDC `process_ebm_sync` HTTP call (typically 2–5
seconds), blocking the cashier from starting the next customer's order.

**Root cause:** `afterOrderValidation` was `await`-ing the `process_ebm_sync` ORM call. Since
the POS payment screen stays open while `afterOrderValidation` is pending, every payment was
held for the VSDC round-trip.

**Fix:** The VSDC sync is now fire-and-forget. `afterOrderValidation` only `await`s the two
quick ORM writes (persist purchase code, refund reason, and sales type — typically < 200ms).
The `process_ebm_sync` call runs in `_syncEbmBackground()` via `.then()/.catch()` — the
payment screen is unblocked immediately.

**Trade-off:** If the cashier prints the receipt before the background sync completes, the
printout will be provisional (no QR/signature). Since the VSDC bridge is local, sync typically
finishes in < 1–2 seconds — well before the cashier clicks "Print." Failures are queued for
cron retry. [881] purchase-code rejections still surface as sticky error notifications.

**Files:** `static/src/js/pos_ebm.js`

---

## [3.1.2] - 2026-06-15

### Purchase Model Correction & Stock IO Gating

#### 1. Purchases are Pull-Only (from RRA Inbox), Not Push-Based

**Spec Clarification:** RRA EBM spec does not document a way for buyers to initiate/submit
purchases to VSDC. The documented flow is:
- Supplier submits their sale → RRA forwards to buyer's inbox
- Buyer confirms/receives what the supplier reported

**Change:** Removed the conceptual "manual vendor bill submission" path. Vendor bills are never
submitted to VSDC. The `purchase` operation remains in `ebm.queue` only for confirming purchases
already reported by suppliers (not implemented in this version; reserved for future use).

**Files affected:** Conceptual removal only; code was gated but not actively used.

---

#### 2. Stock IO Gating by RRA Source (Purchase/Import Inbox Link)

**Problem:** Physical receipts from manual POs or informal purchases were triggering Stock IO
submissions to VSDC, even though they weren't sourced from RRA and shouldn't be reported back.

**Solution:** Stock IO now only fires if the picking is linked to an RRA source:
- `stock.picking.ebm_purchase_inbox_id` — receipt created from purchase inbox
- `stock.picking.ebm_import_inbox_id` — receipt created from import inbox

In `_action_done`, stock IO enqueue is gated:
```python
if picking.ebm_purchase_inbox_id or picking.ebm_import_inbox_id:
    picking._enqueue_stock_to_ebm_and_dispatch()
```

**Non-RRA Receipts** (informal purchases, internal adjustments, manual stock moves):
- Physical stock updates in Odoo
- NO Stock IO submitted to VSDC
- No impact on shadow stock
- Divergence between physical and shadow qty is expected and auditable

**Result:** Only RRA-authorized stock gets reported back to RRA.

---

#### 3. Immediate Dispatch for Stock IO on GRN Validation

**Previous behavior:** Stock IO was queued and awaited cron job (up to 1 minute lag).

**New behavior:** When a GRN is validated:
1. Stock IO is enqueued
2. `_try_dispatch_now()` fires immediately (in a savepoint)
3. If successful, RRA gets the update instantly
4. If network/VSDC failure, queue item reverts to pending, cron handles retry

**Method:** `_enqueue_stock_to_ebm_and_dispatch()` replaces manual "Send to EBM" button behavior.

**Benefit:** Stock movements are reported to RRA immediately upon warehouse confirmation, no lag.

---

#### 4. Receive Wizard Links Picking to Inbox

When the receive wizard creates a picking from a purchase/import inbox, it now sets:
- `picking.ebm_purchase_inbox_id = inbox.id` (purchase flow)
- `picking.ebm_import_inbox_id = inbox.id` (import flow)

This link is what gates the Stock IO submission. Manual pickings (outside the wizard) have no link
and therefore don't trigger Stock IO.

---

## [3.1.1] - 2026-06-15

### Menu Restructure, Shadow Stock Sentinel Fix, and Display Improvements

#### 1. Menu Restructure

The top-level navigation is now semantically grouped:

| Menu | Contents |
|---|---|
| **Purchases** | Purchase Inbox · Fetch Purchases from RRA · Import Inbox · Fetch Imports from RRA |
| **Sales** | Customers · Invoices & Sales (queue filtered) · Refunds (queue filtered) |
| **Stock** | Products (EBM-registered list with physical & shadow qty) · VSDC Items |
| **Operations** | Submission Queue · VSDC Notices · Transaction Logs |
| **Reports** | X / Z / PLU / Closing Stock reports |
| **Configuration** | Companies / Branches · Branches · Sync RRA Codes · Item Class Codes · RRA Standard Codes · Settings |

Changes from 3.1.0:
- "Customers" top-level menu renamed to **Sales**; RRA Customers submenu stays, two queue
  filtered views added (Invoices & Sales / Refunds).
- "Products" top-level menu renamed to **Stock**.
- **Operations** moved to sequence 45 — now sits between Stock and Reports.
- **Branches** moved from Customers to Configuration.
- New **Stock → Products** list: standalone view restricted to `ebm_registered=True` products,
  showing Qty (Physical), Qty (RRA), Tax Type, Item Class, EBM Code.

#### 2. `ebm_rsd_initialized` Boolean Sentinel (replaces `>= 0` guard)

**Problem:** Using `ebm_rsd_qty < 0` to mean "not yet initialized" conflates the sentinel with
genuine negative stock (e.g. selling 1 unit from 0 stock produces `ebm_rsd_qty = -1.0` which is
identical to the default sentinel).

**Fix:** Added `ebm_rsd_initialized = Boolean(default=False)` to `product.template`.
- Shadow qty update (`_update_ebm_shadow_qty`) sets `ebm_rsd_initialized = True` on first write.
- All `>= 0` guards in `ebm_queue.py` replaced with `ebm_rsd_initialized`.
- Dashboard divergence query filters on `('ebm_rsd_initialized', '=', True)`.
- Any real qty — including genuine negatives — now displays and reports correctly.

#### 3. `ebm_rsd_qty_display` Char Field

Added a computed `Char` field on `product.template` that renders `—` when
`not ebm_rsd_initialized` and the formatted float otherwise. Used in the Stock → Products list
column to avoid the misleading `-1.00` display for uninitialized products.

#### 4. Bug Fix: POS Order View Decoration Scope

`decoration-danger/warning/success` attributes on the EBM Stock Movements inline list were placed
on `<field name="ebm_stock_line_ids">` — Odoo validates those expressions against the parent model
(`pos.order`), which doesn't have `vsdc_confirmed` or `undelivered_qty`. Moved to the inner
`<list>` tag where they evaluate against `ebm.stock.line` rows.

---

## [3.1.0] - 2026-06-15

### EBM Shadow Stock Tracking, Refund Flows, and TIN Validation

#### 1. EBM Shadow Stock (`ebm_rsd_qty`) — Correct `rsdQty` in StockMaster

**Problem:** Every `stockMaster` payload sent to VSDC used `product.qty_available` (from Odoo's
`stock.quant`) as `rsdQty`. Since synthetic stock IO fires at invoice/POS confirmation time —
before the physical delivery — `stock.quant` hasn't changed. Every `stockMaster` therefore reported
the same stale quantity regardless of how many sales had been confirmed.

**Fix:** Added `ebm_rsd_qty` (Float, default `-1`) to `product.template`. This is the shadow
quantity representing what RRA's own ledger holds.

- **Seeding:** On the first-ever confirmed stockIO for a product, `ebm_rsd_qty` is seeded from
  `product.qty_available` and the sale delta is applied.
- **Update cadence:** Updated only inside the PostgreSQL advisory lock, after VSDC confirms the
  `stock_io` queue item — never at enqueue time. This eliminates race conditions between concurrent
  invoice confirmations.
- **StockMaster reads shadow, not actual:** `_enqueue_stock_master_for_invoice` and
  `_enqueue_stock_master_for_pos` now use `tmpl.ebm_rsd_qty if tmpl.ebm_rsd_qty >= 0 else
  product.qty_available`. Physical picking stockMaster (`_enqueue_stock_master_for_picking`)
  is unchanged — it fires after actual stock movement.

**Files:** `models/product_template.py`, `models/ebm_queue.py`

---

#### 2. New Model: `ebm.stock.line` — Synthetic Stock Movement Tracker

Each successful synthetic `stock_io` now creates one `ebm.stock.line` record per storable product
line. This model is the authoritative log of what has been reported to RRA's stock ledger.

**Fields:**

| Field | Description |
|---|---|
| `product_id` | Product reported |
| `qty` | Signed delta: negative = outgoing (sale), positive = incoming (purchase/return) |
| `rsd_qty` | Remaining qty written to `ebm_rsd_qty` after VSDC confirmation |
| `sar_ty_cd` | RRA type code: `11`=Sale, `03`=Return, `01`=Import, `02`=Purchase |
| `move_id` | Linked invoice or credit note |
| `pos_order_id` | Linked POS order |
| `sale_id` | Linked sale order (denormalized for unified view) |
| `picking_id` | Physical delivery/receipt (linked at enqueue or at picking validation) |
| `picking_state` | `none` / `pending` / `done` |
| `physical_qty` | Qty actually done on the picking (demand if pending, done qty if validated) |
| `undelivered_qty` | `abs(qty) − physical_qty`; 0 = fully matched, positive = gap |
| `vsdc_confirmed` | True after VSDC responds OK; `rsd_qty` and `ebm_rsd_qty` written at this point |
| `ebm_queue_id` | The queue item that sent this movement |

**Creation:** records are created at `_enqueue_synthetic_stock_io/refund_io` time with
`vsdc_confirmed=False`. The `rsd_qty` and shadow qty are filled in `_update_ebm_shadow_qty()`
which runs inside the advisory lock after VSDC confirms.

**Physical linking:**
- POS orders: `picking_id` is set at creation time from `pos_order.picking_id`.
- Invoice orders: `picking_id` is linked when the sale order's delivery picking is validated
  (hook in `stock_picking.py`).

**Files:** `models/ebm_stock_line.py`, `models/__init__.py`, `models/account_move.py`,
`models/pos_order.py`, `models/ebm_queue.py`, `models/stock_picking.py`,
`security/ir.model.access.csv`

---

#### 3. Dashboard: Stock Divergence and Unmatched Moves

Two new KPI cards added to the EBM dashboard:

- **Unmatched Stock Moves** — count of confirmed synthetic `stock_io` records for invoice-sourced
  orders that have no validated physical picking. Clicking navigates to the filtered `ebm.stock.line`
  list. POS orders are excluded because POS pickings are auto-created at session close.
- **Stock Divergences** — count of storable products where `ebm_rsd_qty ≠ qty_available`. A
  divergence is expected during normal operations (deliveries lag invoices); the widget flags
  products where the gap is structural or unexpected.

A new **Stock Divergences** table section appears below the failed submissions list when any
diverged products exist, showing: product name, EBM qty (what RRA knows), actual qty (stock.quant),
and the difference.

`get_dashboard_data` on `ebm.queue` is extended to return a `stock` dict with `diverged`,
`diverged_count`, and `unmatched_count`.

**Files:** `models/ebm_queue.py`, `static/src/js/ebm_dashboard.js`,
`static/src/xml/ebm_dashboard.xml`

---

#### 4. Smart Buttons: Invoice, Sale Order, POS Order

- **`account.move` (invoice/credit note):** "EBM Stock" stat button (hidden when 0) opens the
  list of `ebm.stock.line` records for that invoice.
- **`sale.order`:** "EBM Stock" stat button opens all stock lines linked to that sale order
  (covering all invoices and returns).
- **`pos.order`:** "EBM Stock" stat button + a new **"EBM Stock Movements" tab** embedded inline,
  showing the per-product delta between what was reported to RRA and what's been physically
  delivered. Color-coded: green = matched, orange = pending/gap, red = VSDC not yet confirmed.

**Files:** `models/account_move.py`, `models/sale_order.py`, `models/pos_order.py`,
`views/account_move_views.xml`, `views/sale_order_views.xml`, `views/pos_order_views.xml` (new),
`views/ebm_stock_line_views.xml` (new), `__manifest__.py`

---

#### 5. Refund Reason Dialog — Timing Fix

**Problem:** The `EbmRefundReasonDialog` was shown in `afterOrderValidation`, which runs after
`super.afterOrderValidation()` navigates the POS to the receipt screen. The dialog either appeared
over the receipt (confusing) or was obscured by the UI unblock animation, making it invisible on
the first attempt. Users had to cancel and retry to see it.

**Fix:** Moved the refund reason gate to `validateOrder`, before `super.validateOrder()` commits
the order. The dialog now appears immediately when the cashier taps Validate, in the same way the
purchase code dialog does.

- If the cashier cancels, `validateOrder` returns early — the order is never committed.
- After the order is committed and has an integer server ID, `afterOrderValidation` writes both
  `ebm_refund_reason` and `ebm_purchase_code` to the server in a single batched `orm.write` call.

The server-side "refund reason race correction" block in `process_ebm_sync` remains as a safety
net but should no longer be needed in normal operation.

**Files:** `static/src/js/pos_ebm.js`

---

#### 6. B2B Refund — Purchase Code Auto-Population

**Problem:** The purchase code gate in `validateOrder` applied to all orders including refunds,
requiring the cashier to manually re-enter a code that was already captured on the original sale.

**Fix:** The refund path in `validateOrder` now:
1. Looks up the original order via `order.lines.find(l => l.refunded_orderline_id)
   ?.refunded_orderline_id?.order_id`.
2. If the original order has `ebm_purchase_code`, copies it to the refund silently — no dialog.
3. Only falls back to the `EbmPurchaseCodeDialog` if the original had no code and the customer is
   B2B (which should be rare).

**Files:** `static/src/js/pos_ebm.js`

---

#### 7. Synthetic Stock Refund IO (`sarTyCd = '03'`)

**Problem:** Returns/refunds did not fire a reverse stock IO to RRA, leaving the EBM ledger
permanently decremented with no corresponding return.

**Fix:** Added `_enqueue_synthetic_stock_refund_io()` to both `account.move` and `pos.order`.
Called from `_write_back_to_source` after the credit note / POS refund is confirmed sent.

- `sarTyCd = '03'` (Incoming-Return, VSDC spec §4.15).
- `orgSarNo` references the original invoice/order so RRA can link the return.
- Quantities and amounts are absolute values (sign is conveyed by the type code).
- Fires via `_try_dispatch_now` with queue fallback.

**Files:** `models/account_move.py`, `models/pos_order.py`, `models/ebm_queue.py`

---

#### 8. Stock Master Refund Fix

**Problem:** `_enqueue_stock_master_for_pos` filtered POS order lines with `l.qty > 0`, which
excluded refund lines (qty < 0). Refund stock IOs were therefore never followed by a stock master
update.

**Fix:** Changed filter to `l.qty != 0`.

**Files:** `models/ebm_queue.py`

---

#### 9. Global TIN Validity Check (`check_tin_with_rra`)

Added `@api.model check_tin_with_rra(tin, company=None)` to `res.partner`. Returns
`{'valid': bool, 'name': str|None, 'error': str|None}`.

Currently uses the bulk TIN list scan as a fallback (the per-TIN endpoint,
`/customers/selectCustomer` with `custmTin`, is not yet activated by RRA per spec §3.3.2.3).
Once RRA enables it, only a small code block needs to be swapped.

Callable from anywhere: `self.env['res.partner'].check_tin_with_rra('123456789')`

`action_validate_tin_ebm` on the partner form now delegates entirely to this method.

**Files:** `models/res_partner.py`, `vsdc_client.py`

---

#### 10. POS Receipt Layout Fixes

- SDC Information section: labels left-aligned, values right-aligned (using flexbox `justify-content-between`).
- RECEIPT NUMBER and its value are now on a single row instead of two separate divs.
- Email line uses `word-break: break-all` to prevent the "Email:" label wrapping away from the address.

**Files:** `static/src/xml/pos_receipt.xml`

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

