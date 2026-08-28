# Pellucid EBM Connector — Development Journey

---

## SECTION 1: MODULE IDENTITY (Read This First)

> **This section exists so that any developer dropped into a new session
> immediately understands what this module is, what it does, and what mental model to carry.**

### What This Module Is

`rra_ebm_connector` (marketed as **Pellucid EBM Connector**) is a custom Odoo 19 addon developed
by iConsult Ltd that connects an Odoo instance to Rwanda Revenue Authority's **EBM 2.1** system
via a local **VSDC** (Virtual Sales Data Controller) bridge.

Every taxable business in Rwanda must report sales, purchases, stock movements, and refunds to RRA
in real time using the EBM API. The VSDC is a locally-installed service (Tomcat/Jetty WAR) that
acts as a signing proxy between Odoo and RRA's central servers. Odoo talks to the VSDC, the VSDC
signs the transaction and returns a receipt number and QR code, and that signed data is printed on
the customer receipt.

### The Stack

- **Odoo**: 19 (OWL 2 frontend, Python 3.12 backend)
- **VSDC spec**: v1.0.5 (May 2023) — REST/JSON on `http://localhost:PORT`
- **Module path**: `/opt/odoo-stack/custom_addons/rra_ebm_connector/`
- **Current version**: 3.1.19

### Key Models at a Glance

| Model | Purpose |
|---|---|
| `ebm.queue` | Central submission queue. Every VSDC call passes through here. Advisory-locked, retryable. |
| `ebm.stock.line` | One record per product per synthetic stock IO. Tracks the delta between what was reported to RRA and what was physically delivered. |
| `ebm.log` | Immutable audit log of every VSDC interaction (success and failure). |
| `ebm.notice` | VSDC notices fetched from RRA (policy changes, system messages). |
| `ebm.purchase.inbox` | Incoming purchase records from RRA (goods your company received). |
| `ebm.import.inbox` | Incoming import records from RRA (goods imported into Rwanda). |
| `ebm.item.class` | RRA product classification tree (synced from VSDC). |
| `ebm.code` | RRA reference codes (tax types, units, countries, etc. — synced from VSDC). |
| `ebm.daily.report` | EBM daily Z-report records. |
| `ebm.branch` | Branch/BHF records from RRA. |

Extended models: `account.move`, `pos.order`, `sale.order`, `product.template`,
`product.product`, `res.company`, `res.partner`, `stock.picking`, `stock.move`, `stock.scrap`.

### What Goes Through the Queue

Every VSDC submission is enqueued in `ebm.queue` before firing. Operations:

| `operation` value | When enqueued |
|---|---|
| `sale_invoice` | Customer invoice confirmed |
| `refund` | Credit note confirmed |
| `proforma` | Proforma invoice confirmed |
| `purchase` | Vendor bill confirmed |
| `stock_io` | Synthetic stock movement (at fiscal event) OR physical picking validated |
| `stock_master` | After stock_io confirms — updates RRA's running stock balance per product |
| `pos_sale` | POS order paid/done |
| `import_item` | Import item approval sent to RRA |

### The Fiscal Event Rule

**RRA EBM 2.1 requires stock reporting to happen at the fiscal event** (when money changes hands,
i.e. when an invoice is confirmed or a POS sale is completed), not at physical delivery. This is
the fundamental design constraint that shapes most of the architecture.

---

## SECTION 2: ARCHITECTURE DECISIONS

Each decision is recorded as: **Problem → Decision → Why → Alternatives Rejected**.

---

### Decision 1: Queue-First Architecture with Advisory Lock

**Problem:** Multiple Odoo workers can confirm invoices simultaneously. Two workers calling the
VSDC at the same time with the same `sarNo` would produce duplicate receipt numbers at RRA — an
unrecoverable audit trail corruption.

**Decision:** Every VSDC submission writes to `ebm.queue` first (a DB row), then a single
scheduler processes the queue under a PostgreSQL advisory lock (`pg_try_advisory_xact_lock`).

**Why:**
- The advisory lock is transaction-scoped and non-blocking: if another worker holds the lock,
  `pg_try_advisory_xact_lock` returns false immediately, and that worker skips its turn. The next
  cron tick retries.
- Partial unique indexes (e.g. `UNIQUE (move_id, operation) WHERE status IN ('pending',
  'processing')`) prevent two workers from even creating duplicate queue entries for the same
  document. 
- Queue rows are never deleted — failed items become `dead`, old items are `cancelled`. This
  gives a permanent, queryable audit trail of every submission attempt.

**Alternatives rejected:**
- *Record-level pessimistic locking (`SELECT FOR UPDATE`)* — would block other workers for the
  entire VSDC HTTP round-trip (potentially seconds), degrading throughput unacceptably.
- *Idempotency keys only* — VSDC doesn't expose idempotency guarantees; RRA's behaviour on
  duplicate `sarNo` is undefined and observed to be inconsistent.

---

### Decision 2: Immediate Dispatch (`_try_dispatch_now`) with Cron Fallback

**Problem:** Queue-first means the user confirms an invoice and sees nothing happen — the VSDC
signing only occurs on the next cron tick (up to 1 minute later). Cashiers in POS need the receipt
QR code immediately, not a minute later.

**Decision:** After enqueuing, call `_try_dispatch_now()` which attempts synchronous VSDC dispatch
inside a **savepoint**. If it succeeds, the receipt is signed immediately. If it fails (network
timeout, VSDC offline), the savepoint rolls back the queue item to `pending` and the cron handles
it later.

**Why the savepoint matters:** Without a savepoint, a VSDC failure mid-dispatch could roll back
the entire transaction including the already-confirmed invoice. The savepoint isolates the VSDC
attempt so the invoice stays confirmed regardless of VSDC outcome.

**The cron remains as fallback** — it is not the primary path. The dashboard "Pending" count
should typically be 0 or 1 (current in-flight), not accumulating.

---

### Decision 3: Synthetic Stock IO at Fiscal Event, Not at Physical Delivery

**Problem:** RRA's EBM 2.1 spec requires `saveStockIO` to correlate with the fiscal receipt. If
you fire stock IO at physical delivery (which may happen days later), the VSDC ledger is out of
sync with the receipt ledger.

**Decision:** Fire `_enqueue_synthetic_stock_io` from within `_write_back_to_source` immediately
after VSDC confirms the invoice/POS sale. This makes the stock IO causally linked to the fiscal
receipt.

**Consequence — outgoing pickings suppressed:** Since the stock IO is already reported at invoice
time, the physical outgoing delivery picking must NOT also report to VSDC (it would double-count).
In `stock_picking._enqueue_stock_to_ebm`:
```python
if self.picking_type_code == 'outgoing':
    self.ebm_status = 'not_required'
    return
```
Only incoming receipts, internal transfers, and adjustments still report from the picking path.

**Why not fire from the picking?**
- Deliveries can be validated days or weeks after invoicing — the fiscal event has already passed.
- Multi-delivery orders (partial shipments) would over-count because the full invoice qty was
  already reported once.
- POS pickings are created at session close, not at payment — firing from there would be too late.

---

### Decision 4: EBM Shadow Stock (`ebm_rsd_qty`) for Correct StockMaster

**Problem (discovered during development):** `rsdQty` in every `saveStockMaster` payload was read
from `product.qty_available` (Odoo's `stock.quant`). Since synthetic stock IO fires at invoice
time before any delivery, `stock.quant` hasn't changed. Consecutive sales therefore all report the
same remaining quantity to RRA — the VSDC ledger never decrements.

Example of the broken behaviour:
```
stock.quant = 100 units (never changes during these invoices)

Invoice 1 confirmed → stockMaster: rsdQty = 100   ← wrong
Invoice 2 confirmed → stockMaster: rsdQty = 100   ← wrong
Invoice 3 confirmed → stockMaster: rsdQty = 100   ← wrong
```

**Decision:** Add `ebm_rsd_qty` (Float, default `-1`) to `product.template`. This is the shadow
quantity representing what RRA's ledger currently holds.

**Update protocol:**
1. `_enqueue_synthetic_stock_io` / `_enqueue_purchase_stock_io` creates `ebm.stock.line` records
   at enqueue time (one per storable product line) with `vsdc_confirmed=False`. Shadow stock is
   **not** touched at this stage.
2. When VSDC confirms the `stock_io` queue item, `_update_ebm_shadow_qty()` runs. For each stock
   line:
   ```python
   if tmpl.ebm_rsd_initialized:
       base = tmpl.ebm_rsd_qty
   elif sl.sar_ty_cd == '06':     # informal purchase — goods not yet in Odoo stock
       base = product.qty_available
   else:                           # formal purchase/sale — physical move already completed
       base = product.qty_available - sl.qty
   new_rsd = base + sl.qty        # qty is signed: negative = outgoing, positive = incoming
   tmpl.ebm_rsd_qty = new_rsd
   tmpl.ebm_rsd_initialized = True
   sl.rsd_qty = new_rsd
   sl.vsdc_confirmed = True
   ```
3. `_enqueue_stock_master_for_invoice/pos` then reads the freshly updated `ebm_rsd_qty`.

Correct behaviour:
```
stock.quant = 100 (unchanged)

Invoice 1 confirmed → stockIO VSDC OK → ebm_rsd_qty = 95 → stockMaster: rsdQty = 95
Invoice 2 confirmed → stockIO VSDC OK → ebm_rsd_qty = 92 → stockMaster: rsdQty = 92
Invoice 3 confirmed → stockIO VSDC OK → ebm_rsd_qty = 90 → stockMaster: rsdQty = 90
```

**Why inside the advisory lock?** If two invoices for the same product confirm simultaneously,
both would read `ebm_rsd_qty=100` and both compute `rsdQty=95` — a race condition. The advisory
lock ensures only one `_update_ebm_shadow_qty` runs at a time.

**Physical picking stockMaster unchanged:** `_enqueue_stock_master_for_picking` still uses
`product.qty_available` because by the time a physical picking is validated, the stock HAS
actually moved.

---

### Decision 5: `ebm.stock.line` Model — Why Track Per-Movement Records

**Problem:** After the shadow qty was implemented, there was no visible record of what had been
reported to RRA, when, and whether the physical world had caught up. Accountants needed to answer:
"We told RRA we sold 5 units of product X — has the delivery gone out yet?"

**Decision:** Create `ebm.stock.line` — one record per storable product per synthetic stock IO —
to serve as the bridge between the EBM ledger and the Odoo document world.

**Key design choices:**
- **Created at enqueue time, not at confirmation**: Records exist as soon as the intent is
  captured. `vsdc_confirmed` tracks whether VSDC actually accepted it.
- **Signed `qty`**: Negative = outgoing (sale), positive = incoming (return/purchase). Mirrors the
  mathematical direction needed for shadow qty computation.
- **`picking_id` populated eagerly for POS** (from `pos_order.picking_id` at creation), lazily
  for invoice orders (linked when the sale's delivery picking is validated in `_action_done`).
- **`undelivered_qty = abs(qty) − physical_qty`**: Zero means the physical world matches what was
  reported to RRA. Positive means delivery pending or short. This is the most actionable field.
- **`picking_state`**: Distinguishes `none` (no picking at all), `pending` (picking exists but
  not validated), and `done` (picking validated). More nuanced than a boolean `has_physical_move`.

---

### Decision 6: `OrderPaymentValidation.prototype` as the POS Payment Hook

**Problem:** B2B purchase code dialog was patched onto `PaymentScreen.validateOrder`. In
restaurant mode (fast-pay), Odoo bypasses `PaymentScreen` entirely. The gate was silently skipped
for every restaurant fast-pay B2B transaction.

**Decision:** Patch `OrderPaymentValidation.prototype` instead — this is the shared prototype that
both `PaymentScreen` and restaurant fast-pay inherit from.

**OWL note:** In the `patch(OrderPaymentValidation.prototype, {...})` pattern, `this` inside the
patched method is the **live component instance** (PaymentScreen or its restaurant equivalent),
not the prototype. Methods access `this.pos`, `this.order`, `this.env.services.orm` etc.

**`this.pos.orm` vs `this.env.services.orm`:** In standalone dialog methods called from button
handlers (`openRefundReasonDialog`, `openReceiptTypeDialog`), the correct accessor is
`this.env.services.orm`. In `afterOrderValidation` and `validateOrder` methods (which are part of
the OWL component lifecycle), `this.pos.orm` works because the PosStore exposes it. Never guess —
verify with a console log if a new method is added.

---

### Decision 7: Refund Reason Dialog in `validateOrder`, Not `afterOrderValidation`

**Problem:** The refund reason gate was in `afterOrderValidation`:
```javascript
async afterOrderValidation(...args) {
    const result = await super.afterOrderValidation(...args);  // ← navigates to receipt screen
    // ... dialog shown here — AFTER receipt screen navigation
```
`super.afterOrderValidation()` handles receipt printing, kitchen display, and navigates the POS to
the receipt screen. By the time our dialog tried to `this.pos.dialog.add(...)`, the UI had already
transitioned. On the first attempt, the dialog was invisible. Users had to fail once, come back to
the payment screen, and only then saw the dialog.

**Decision:** Move both the refund reason gate and the purchase code gate into `validateOrder`,
before `super.validateOrder()` commits anything:
```javascript
async validateOrder(isForceValidate) {
    if (isRefund) {
        // show EbmRefundReasonDialog here
        // show EbmPurchaseCodeDialog if B2B and no code
    } else {
        // show EbmPurchaseCodeDialog for normal B2B sales
    }
    return super.validateOrder(isForceValidate);  // only reached if all gates pass
}
```

Cancelling any dialog returns early without calling `super.validateOrder` — the order is never
committed, no server state is created.

**Persistence:** `ebm_refund_reason` and `ebm_purchase_code` are collected pre-commit but can only
be written to the server record after the order has a real integer ID. `afterOrderValidation`
batches both writes: `orm.write('pos.order', [order.id], {ebm_purchase_code, ebm_refund_reason})`.

---

### Decision 8: B2B Refund Purchase Code Auto-Population

**Problem:** A refund inherits the same B2B customer as the original sale. The cashier was being
asked to re-enter a purchase code they had already entered on the original sale — poor UX and
error-prone (they may not have the code to hand).

**Decision:** On a refund (`order.amount_total < 0`), try to look up the original order's purchase
code via the OWL line model:
```javascript
const refundLine = order.lines.find(l => l.refunded_orderline_id);
const originalOrder = refundLine?.refunded_orderline_id?.order_id;
if (originalOrder?.ebm_purchase_code) {
    order.ebm_purchase_code = originalOrder.ebm_purchase_code;
    // no dialog — silent copy
}
```
Only falls back to a dialog if the original order had no code (unusual for B2B) or the link
cannot be resolved.

---

### Decision 9: Synthetic Stock Refund IO (`sarTyCd = '03'`)

**Problem:** When a credit note or POS refund was processed, the synthetic stock IO reported a
sale (outgoing, `sarTyCd = '11'`). There was no corresponding return movement sent to RRA. The
EBM ledger therefore permanently underreported stock — goods came back into the warehouse but RRA
thought they were still gone.

**Decision:** Add `_enqueue_synthetic_stock_refund_io()` to both `account.move` and `pos.order`.
Called from `_write_back_to_source` after the refund/credit note is confirmed by VSDC.

- `sarTyCd = '03'` = Incoming-Return (VSDC spec §4.15).
- `orgSarNo` = the original invoice's `ebm_invoice_no` (links the return to the original sale at
  RRA's end).
- Quantities are **absolute values** — the sign is conveyed entirely by the type code.

**Guard conditions** (to avoid sending spurious returns):
- `account.move`: `self.move_type != 'out_refund'` → return early.
- `pos.order`: `self.amount_total >= 0` → return early.

---

### Decision 10: Write-Once Guard (`ebm_first_sent_ref`)

**Problem:** In rare race conditions (e.g. two workers both processing the same invoice
simultaneously during the window between queue item creation and advisory lock acquisition), a
document could theoretically be submitted twice. The second submission would overwrite the first's
receipt number.

**Decision:** Add `ebm_first_sent_ref` to both `account.move` and `pos.order` as a write-once
string. At the moment the first successful submission writes back to the source document:
```python
if not self.move_id.ebm_first_sent_ref:
    move_vals['ebm_first_sent_ref'] = self.move_id.name
```
Subsequent write-backs check `if not ebm_first_sent_ref` — if it's already set, the original
receipt number is preserved. The queue's partial unique index prevents the duplicate enqueue, but
`ebm_first_sent_ref` is a second layer of defence at the document level.

---

### Decision 11: Delivery Gate (`_compute_ebm_delivery_blocked`)

**Problem:** RRA's spec states that a stock movement (outgoing delivery) can only be recorded
AFTER the corresponding invoice has been submitted to EBM. Validating a delivery without a
confirmed EBM invoice would create a discrepancy in RRA's audit trail.

**Decision:** Block `_action_done` on outgoing sales pickings if no EBM-confirmed invoice exists
for the linked sale order. The gate can be bypassed per company with
`ebm_allow_delivery_without_invoice = True` (for companies that do advance-pay without invoice
first).

**Exception:** POS pickings are exempt. The POS order itself is the fiscal document — POS pickings
are a warehouse side-effect and do not need a separate invoice pre-condition.

---

### Decision 12: Purchase Code 88x Errors are Terminal

**Problem:** Purchase code rejections (RRA error codes 881–884: invalid, expired, already used,
etc.) were being retried by the cron like any other transient failure. Every retry sent the same
bad code and got the same rejection. After `MAX_RETRIES`, the item would die silently.

**Decision:** 88x codes are detected via `extract_purchase_code_error()` in `vsdc_client.py` and
treated as terminal:
- In the queue: `_mark_failed()` runs immediately with no retry schedule.
- In the POS `afterOrderValidation` catch block: clears `order.ebm_purchase_code = null` on the
  frontend, writes `false` to server, shows a sticky danger notification with the exact RRA error.
  The next `validateOrder` sees no code → re-opens the dialog with an empty field.

**Why not retry?** 88x codes represent user data errors (wrong code, already consumed code). No
amount of retrying fixes a wrong purchase code — the user must act.

---

### Decision 13: TIN Validity Check — Wired but Waiting for RRA

**Problem:** The spec (§3.3.2.3) describes a `/customers/selectCustomer` endpoint that accepts
`custmTin` for per-TIN lookup, returning the customer's registered name. This would allow real-time
TIN validation at the point of sale.

**Decision:** Implement `res.partner.check_tin_with_rra(tin)` using the **bulk list scan** as the
current implementation (same endpoint, `lastReqDt` field instead of `custmTin`, returns all TINs).
The per-TIN path is coded, documented, and ready to swap:

```python
# TO ACTIVATE once RRA enables per-TIN endpoint:
result = client.get_customer_by_tin(tin)
cust_list = (result or {}).get('data', {}).get('custList', []) or []
match = next((c for c in cust_list if (c.get('tin') or '').strip() == tin), None)
```

**Why not just remove it?** RRA has confirmed the endpoint exists in spec but is not yet activated
on their servers. The code is tested, the fallback is production-safe. When RRA enables it, the
switch is a 5-line change.

**Important:** Do NOT send `custmTin` as an empty string to the bulk endpoint — send `lastReqDt`
instead. The spec uses the same path for two different modes distinguished by which field is
present.

---

### Decision 14: `ebm_rsd_initialized` Boolean Replaces `>= 0` Sentinel Guard

**Problem (discovered post-3.1.0):** The "not yet initialized" state was encoded as `ebm_rsd_qty = -1.0` (the Float default). All guards used `tmpl.ebm_rsd_qty >= 0` to detect initialization. But selling 1 unit when physical stock is 0 produces `new_rsd = 0 + (-1) = -1.0` — arithmetically identical to the sentinel. The display logic `'—' if ebm_rsd_qty < 0` would then incorrectly hide a genuinely negative stock value.

**Decision:** Add `ebm_rsd_initialized = Boolean(default=False)` to `product.template`. This is the canonical initialization flag. `ebm_rsd_qty` becomes a pure quantity field that can hold any real value, including negatives.

**Changes:**
- `_update_ebm_shadow_qty`: seeds from `qty_available` when `not tmpl.ebm_rsd_initialized`, then writes `ebm_rsd_initialized = True` alongside the new qty.
- `_enqueue_stock_master_for_invoice/pos`: guards changed from `ebm_rsd_qty >= 0` to `ebm_rsd_initialized`.
- Dashboard divergence query: domain changed from `('ebm_rsd_qty', '>=', 0)` to `('ebm_rsd_initialized', '=', True)`.
- `ebm_rsd_qty_display` compute: `'—' if not rec.ebm_rsd_initialized else f'{rec.ebm_rsd_qty:,.2f}'`.

**Why not just use a different sentinel value (e.g. `-999999`)?** Any fixed sentinel is vulnerable to the same collision if the arithmetic happens to land on it. A dedicated boolean has no ambiguity by construction.

---

### Decision 15: Menu Restructure — Semantic Grouping Over Model Grouping

**Problem:** The original menu grouped items by Odoo model (Purchases → Purchase/Import Inboxes, Customers → RRA Customers/Branches, Products → Product Registration/VSDC Items). This left Fetch actions as siblings of their respective inboxes (looking like views rather than actions), put "Customers" as a standalone top-level next to "Purchases", and buried Operations before Purchases.

**Decision:** Restructure around business intent:
- **Purchases**: everything inbound from suppliers (inboxes + fetch triggers)
- **Sales**: customer-facing fiscal records — RRA Customers, filtered queue for invoices/sales, filtered queue for refunds
- **Stock**: product EBM data — enhanced Products list (registered products only, with both physical and shadow qty), VSDC Items
- **Operations**: administrative/technical views (queue, logs, notices) — moved to just before Reports
- **Configuration**: Branches moved here from Customers (BHF codes are company configuration, not customer data)

**The `<header>` list button lesson:** In Odoo 17+ list views, `<header>` buttons appear in the selection toolbar — they are NOT always-visible control-panel buttons. For actions that must work on an empty list (first-time fetch), a dedicated menu item is the reliable entry point.

---

### Decision 16: Purchases are Pull-Only (from RRA Inbox), Not Push-Based

**Problem (architectural misconception):** We initially assumed the module could submit vendor bills
to VSDC via a `savePurchases` endpoint. But reading the RRA EBM 2.1 spec carefully:
- Suppliers submit their sales to RRA
- RRA forwards them to buyers' inboxes
- Buyers **confirm/receive** what suppliers reported (not submit back)

The spec documents `selectTrnsPurchaseSales` (fetch purchases) and `savePurchases` (update/confirm
purchase status), but does NOT document a way for buyers to initiate/report new purchases.

**Decision:** Treat purchases as **pull-only**:
- Suppliers report to RRA
- You fetch from your RRA inbox
- You confirm receipt
- You do NOT submit the purchase back to VSDC

**What this means:**
- `ebm.purchase.inbox` and `ebm.import.inbox` are the authoritative sources
- Vendor bills are created FROM inbox records, not submitted TO VSDC
- If an informal supplier isn't EBM-compliant, they don't appear in your inbox (RRA never heard
  of them). You must either: (a) require them to register with EBM, or (b) buy from them
  informally (document locally, no VSDC submission).

**Why this matters:** RRA's system is fundamentally supplier-centric. You can't "make" RRA know
about your informal purchases by submitting them yourself. Compliance requires either formal
suppliers (who submit to RRA) or accepting the gap (informal sourcing tracked locally, divergence
is expected).

---

### Decision 17: Stock IO Gated by RRA Source Link (Inbox ID)

**Problem:** Physical receipts from **any** source (RRA inbox, manual PO, informal purchase,
inventory adjustment) were triggering Stock IO submissions to VSDC. This meant informal purchases
appeared in RRA's ledger incorrectly.

**Decision:** Gate Stock IO submission on the picking's RRA source:
- `stock.picking.ebm_purchase_inbox_id` — if set, this receipt came from purchase inbox
- `stock.picking.ebm_import_inbox_id` — if set, this receipt came from import inbox

In `_action_done`, only enqueue Stock IO if either link is set. Manual receipts (no link) skip VSDC.

**Implementation:**
- Receive wizard (`ebm.receive.wizard`) sets the link when creating a picking from an inbox
- Users can still create manual receipts for informal sourcing; they just won't trigger VSDC
- The audit trail is clean: divergence between physical and shadow qty is visible and explainable

**Why this works:**
1. **RRA-authorized stock:** Fetched from inbox → received via wizard → linked → Stock IO sent ✓
2. **Informal stock:** Created outside wizard → no link → no Stock IO, just local tracking ✓
3. **Divergence:** Is visible, auditable, and expected ✓

**This is safer than filtering at the PO/vendor level** because:
- A single company might have both formal and informal suppliers
- A user might split the order: formal part via PO, informal part via spot purchase
- The gating is at the document level (picking), not the vendor level, so it's flexible

---

### Decision 18: Immediate Dispatch for Stock IO (Synchronous with Fallback)

**Problem:** Stock IO was enqueued and sent to VSDC only on the next cron tick (up to 1 minute
later). For receipts, this meant a lag between "goods received" and "RRA notified."

**Decision:** Fire Stock IO immediately on GRN validation:
1. Picking validated → enqueue Stock IO
2. Call `_try_dispatch_now()` in a savepoint (synchronous VSDC call)
3. If success → VSDC response received immediately, receipt number populated
4. If timeout/failure → queue item reverts to pending, cron retries

**Why savepoint?** The GRN validation has already been committed. If the VSDC call fails
mid-dispatch, we want the receipt to stay validated and the queue item to retry, not roll back
the entire receipt.

**The cron remains as fallback:**
- Immediate dispatch fails? Cron picks up the pending item on the next tick
- Network momentarily offline? Cron retries when it comes back
- User cancels waiting? Item is safely queued and will eventually dispatch

**Benefit:** No user-facing lag. Stock movements are reported to RRA as soon as the warehouse
confirms them, not minutes later.

---

### Decision 19: Unified PO Hub — All Purchases Route Through a Purchase Order

**Problem:** The receive wizard created pickings directly from inbox records, with no standard
Odoo document linking the bill, the receipt, and the RRA inbox entry. This made it impossible
to enforce the receipt gate (cannot receive without a sent bill) because there was no structural
link between the bill and the receipt.

**Decision:** All purchases — formal (inbox-sourced) and informal (manual) — must go through
a `purchase.order`. The PO becomes the hub:

```
purchase.order
  ├── picking_ids      → the stock receipt
  ├── invoice_ids      → the vendor bill
  ├── ebm_purchase_inbox_id → RRA purchase source (formal)
  └── ebm_import_inbox_id   → RRA import source (formal)
```

The receive wizard, when `ebm_use_po_flow` is enabled, now creates a PO first and confirms it,
inheriting the inbox link. The picking and bill both reach the PO via Odoo's standard fields.

**Why not link bill directly to picking?** The Odoo-native link is through the PO. Bypassing it
with a direct bill→picking link would require custom fields and break standard Odoo purchase
reconciliation features (bill matching, received qty tracking, etc.).

**Informal purchases:** A manually created PO with no inbox link is also valid. It goes through
the same gate but only requires a posted bill (no VSDC acknowledgment) before the receipt can
be validated. This allows informal sourcing while still documenting the obligation before moving
physical goods.

---

### Decision 20: Fiscal Event Symmetry — Purchase VSDC Calls Fire at Bill Confirmation

**Problem:** Sales already fired all VSDC calls at the fiscal event (invoice confirmation —
Decision 3). But purchases were either pull-only (no push at all) or fired at picking validation.
This asymmetry was architecturally inconsistent and violated the same "no physical movement
without prior RRA notification" principle that governs sales.

**Decision:** Apply the same fiscal event rule to purchases:
- Sales: invoice confirmed → `saveSales` + `stockIO(11)` + `stockMaster`
- Purchases: bill confirmed → `savePurchases` + `stockIO(02/01/06)` + `stockMaster`

Physical receipts (GRN validation) are now Odoo-only. They update `qty_available` in Odoo's
stock but never ping VSDC. VSDC was already told at bill confirmation time.

**Why this is correct:** RRA tracks fiscal obligations, not warehouse movements. The fiscal event
is the moment goods are legally acknowledged — the bill, not the GRN. The GRN is an operational
event that happens to follow the fiscal event.

**sarTyCd dispatch:**

| PO type | `savePurchases`? | stockIO sarTyCd |
|---|---|---|
| PO → purchase inbox (formal) | Yes | `02` (Purchase Incoming) |
| PO → import inbox (formal) | Yes | `01` (Import Incoming) |
| PO with no inbox (informal) | No | `06` (Adjustment Incoming) |

---

### Decision 21: Receipt Gate — Physical Receipt Requires Prior Fiscal Document

**Problem:** Without enforcement, a user could validate a goods receipt without any vendor bill,
meaning stock enters Odoo without RRA knowing about it. This creates a silent divergence between
physical stock and RRA's ledger.

**Decision:** `stock.picking._action_done` now blocks incoming receipt validation unless:
- **Formal (inbox-linked PO):** at least one vendor bill for the PO is `state == 'posted'`
  AND `ebm_status == 'sent'` (VSDC has acknowledged the purchase)
- **Informal (no inbox link):** at least one vendor bill for the PO is `state == 'posted'`
  (no VSDC acknowledgment needed since there's no formal purchase to confirm)

The same `ebm_allow_delivery_without_invoice` company flag that bypasses the outgoing delivery
gate also bypasses the incoming receipt gate. Both enforce the same fiscal-event-first principle.

**Why require `ebm_status == 'sent'` for formal purchases?** For formal purchases, the VSDC call
(`savePurchases`) is what officially logs the transaction with RRA. A bill that's posted but not
yet acknowledged by RRA means the goods are moving without RRA's knowledge — same as the
outgoing delivery gate which requires an EBM-signed invoice.

---

### Decision 22: savePurchases Must Precede stockIO for Formal Purchases

**Problem:** In the original `_trigger_purchase_ebm` implementation, exceptions from
`action_confirm_ebm_purchase` (e.g. invalid TIN, missing item class) were caught and swallowed,
but the flow continued to `_enqueue_purchase_stock_io`. This could result in a stockIO(02) being
sent to VSDC without the prior `savePurchases` — which the RRA spec explicitly forbids.

**Decision:**
1. `UserError` from `action_confirm_ebm_purchase` is re-raised — the bill post fails with a
   visible error message. The user must fix the TIN or item class before the bill can be confirmed.
2. Non-`UserError` exceptions (infrastructure failures) cause `_trigger_purchase_ebm` to return
   early — no stockIO is fired if the purchase queue item was not even created.
3. `savePurchases` is dispatched immediately (not left for cron) so the receipt gate can resolve
   without a 1-minute cron delay. Cron handles retries on network failure.

---

### Decision 23: Import Inbox Always Uses PO Flow

**Context:** The "Receive into Stock" wizard supported two paths for imports:
1. PO Flow (creates PO → receipt → draft bill)
2. Lean Flow (creates stock receipt directly, optional separate bill)

A toggle ("Purchase Order Flow") let the user choose.

**Decision:** Remove the toggle and the lean path. Imports always use the PO flow.

**Rationale:**
- Imports always have a customs/freight vendor → a PO and bill are always needed.
- The PO flow already auto-creates the draft bill, making the "Also Create Vendor Bill"
  checkbox redundant.
- Symmetric with the purchase inbox, which also always uses the PO flow.
- Simpler mental model: one wizard, one outcome for both purchase and import sources.

**Implementation:** `wizard/ebm_receive_wizard.py` — `action_receive()` now unconditionally
calls `_create_po_receipt()`. The `_create_lean_receipt()` path is retained in case of future
need but is no longer reachable from the UI. Import inbox `move_id` is now written back after
bill creation (mirrors purchase inbox behaviour).

---

### Decision 30: Import and Purchase Pipelines Are Non-Overlapping — `savePurchases` Must Never Be Called for Imports

**Problem:** Import bills were being routed through `savePurchases` (the domestic purchase
acknowledgment endpoint) because `_trigger_purchase_ebm()` had a single branch for both
`is_formal_purchase` and `is_formal_import`. Decision 29 tried to fix the payload fields
(`regTyCd`, `spplrInvcNo`) inside `action_confirm_ebm_purchase()` but the fundamental
problem was that `savePurchases` should not be called at all for imports.

Per the RRA EBM 2.1 spec, the two buyer-side pipelines are completely separate:

| Flow | Confirm Endpoint | Stock IO Type |
|---|---|---|
| Import (customs) | `/imports/updateImportItems` | `sarTyCd: "01"` |
| Purchase (local) | `/trnsPurchase/savePurchases` | `sarTyCd: "02"` |

The payload shapes are entirely different: `savePurchases` expects `spplrTin`, `spplrNm`,
`regTyCd`, etc. `updateImportItems` expects `taskCd`, `dclNo`, `hsCd`, `orgnNatCd`, etc.
Using `savePurchases` for an import sends a payload with the wrong schema, confuses RRA's
bookkeeping, and skips the required customs clearance confirmation.

**Decision:** Split `_trigger_purchase_ebm()` into three fully independent branches:

1. `is_formal_import`: call `import_inbox._send_import_decision_to_rra('3')` (which sends
   `updateImportItems`). Set `ebm_status = 'sent'` on the bill if RRA confirmed immediately,
   or `'queued'` if still pending. The receipt gate's `ebm_status == 'sent'` check still works
   for both paths. At stock receipt, `_auto_approve_with_rra()` is a no-op since
   `rra_confirmed = True` already. Then do `stockIO(01)`.

2. `is_formal_purchase`: unchanged — `action_confirm_ebm_purchase()` → `savePurchases` →
   write-back sets `ebm_status = 'sent'`. Then do `stockIO(02)`.

3. Informal: `stockIO(06)` only.

**Why `ebm_status` must be set manually for imports:** The queue write-back
(`_write_back_to_source`) sets `move_id.ebm_status = 'sent'` only when the queue item
has a `move_id`. Import approval queue items have only `import_inbox_id` — no `move_id`.
So we set `ebm_status` directly in `_trigger_purchase_ebm()` after the dispatch.

**Files:** `models/account_move.py` — `_trigger_purchase_ebm()` (~line 1040)

---

### Decision 29: Import Vendor Bills Must Use `declaration_no` as `spplrInvcNo` and `regTyCd: "A"`

**Problem:** Confirming a vendor bill linked to a formal import (PO → `ebm_import_inbox_id`)
called `savePurchases` with `regTyCd: "M"` and `spplrInvcNo: null` — the same payload as a
fully manual domestic purchase with no RRA link. Logs confirmed the wrong values:
`POST /vsdc/trnsPurchase/savePurchases` with `regTyCd: "M"`, `spplrInvcNo: null`.

**Root cause:** `action_confirm_ebm_purchase()` only checked `po.ebm_purchase_inbox_id` when
determining whether the purchase was "formal":

```python
purchase_inbox = po.ebm_purchase_inbox_id if po else self.env['ebm.purchase.inbox']
is_formal = bool(purchase_inbox)   # False for imports (they use ebm_import_inbox_id)
reg_ty_cd = 'A' if is_formal else 'M'
spplr_invc_no = purchase_inbox.rra_invc_no if is_formal else None
```

For imports `purchase_inbox` is always empty; the import link lives in `po.ebm_import_inbox_id`.

**Decision:** Also check `po.ebm_import_inbox_id`. If set and `purchase_inbox` is empty, the
bill is a formal import: `regTyCd = "A"` and `spplrInvcNo = import_inbox.declaration_no`.
The endpoint itself (`savePurchases`) is still correct for both domestic and import — the RRA
spec requires buyers to acknowledge every purchase via `savePurchases`, regardless of origin.
The distinction is only in the metadata fields that tell RRA which prior record this acknowledges.

**Update (Decision 30):** This decision was superseded. Further analysis showed that
`savePurchases` is NOT correct for imports — the two pipelines are entirely separate per spec.
Decision 29's premise was wrong; `action_confirm_ebm_purchase()` is never called for imports.

**Files:** `models/account_move.py` — `action_confirm_ebm_purchase()` (~line 863)

---

### Decision 26: VAT Registered Toggle Must Open a Wizard, Not Write the Boolean Directly

**Problem:** The `ebm_vat_registered` boolean field controls whether the company is VAT
registered. Toggling it directly (without the migration wizard) would skip the product
tax-type migration that makes the system consistent with VAT status. We needed the toggle
click to open the wizard instead of writing the field.

**First attempt:** `_onchange_ebm_vat_registered` raised `RedirectWarning` to open the
wizard. This was completely ineffective in Odoo 17+ OWL — the form controller only reads
`{value, warning}` from onchange responses and silently discards exceptions including
`RedirectWarning`.

**Decision:** Create a custom OWL field widget `vat_registered_toggle` that intercepts the
toggle's `onChange` callback client-side and calls `actionService.doAction(...)` to open
the migration wizard directly. The boolean field never gets written by the toggle — only
the wizard's completion writes it.

**Two critical Odoo 19 implementation lessons learned:**

1. **Field registry format:** `registry.category("fields").add(name, TheClass)` registers a
   bare class. Odoo 17+ reads `field.component` from the registry entry — on a bare class,
   `.component` is `undefined`, causing an OWL render crash. The correct format is:
   ```javascript
   registry.category("fields").add(name, { ...existingDescriptor, component: MyClass });
   ```

2. **`BooleanToggleField.onChange` API:** In Odoo 19, `BooleanToggleField` uses a `CheckBox`
   sub-component whose callback passes the new boolean value directly:
   ```javascript
   onChange(newValue) { ... }   // Odoo 19 — receives boolean
   onChange(ev) { ... }         // Odoo 17 — receives DOM event, read ev.target.checked
   ```
   Our override uses `onChange(newValue)` and opens the wizard when `newValue === true`.

**Python fallback:** `_onchange_ebm_vat_registered` now returns `{'warning': {...}}` (a
proper Odoo onchange warning) rather than `RedirectWarning`. This fires only if the field
is somehow set to `True` outside the widget (e.g., via RPC), providing a visible prompt.

**Implementation:** `static/src/js/vat_registered_toggle.js` (new), `models/res_company.py`,
`views/res_company_views.xml`.

---

### Decision 27: Inbox Records With RRA Confirmation or Linked Documents Are Undeletable

**Problem:** Standard Odoo delete allows removing any record the user has access to.
For purchase and import inbox records, deletion after RRA confirmation is unrecoverable:
- The record represents a fiscal event RRA has logged
- The `lastReqDt` cursor has moved past it — re-fetching will not return it
- Any linked PO, receipt, or bill becomes an orphaned document without its RRA source

**Decision:** Override `unlink()` on both `ebm.purchase.inbox` and `ebm.import.inbox` to
block deletion when:
- `rra_confirmed = True` (VSDC accepted the transaction)
- `status ∈ {approved, rejected}` (fiscal decision recorded)
- Any of `picking_id`, `po_id`, `move_id` is set (linked documents exist)

Pure `pending` records with no linked documents can still be deleted — nothing has happened
fiscally and the cursor concern doesn't apply if the record was never acted on.

Users who want to suppress a confirmed record without deleting it are directed to
"Mark Ignored", which sets `status = 'ignored'` and hides it from the default list filter
while preserving the audit trail.

**Implementation:** `unlink()` override in `models/ebm_purchase_inbox.py` and
`models/ebm_import_inbox.py`.

---

### Decision 28: Inbox Form Buttons Should Reflect the Automatic Approval Flow

**Problem:** The purchase inbox form had five buttons: "Receive into Stock",
"Create Vendor Bill", "Approve with RRA", "Reject with RRA", "Mark Ignored". The import
inbox was similar. Three of these were redundant given the architecture:

- **"Create Vendor Bill":** The "Receive into Stock" PO flow already auto-creates a draft
  bill. A separate button creates a second bill without the PO linkage.
- **"Approve with RRA":** Approval is sent automatically via `savePurchases` when the
  linked vendor bill is confirmed (Decision 20). A manual button that calls
  `_send_purchase_decision_to_rra` directly bypasses the bill and sends a minimal payload
  without full invoice data — this is the WRONG approval call.
- **"Approve All with RRA":** Same reason; bulk manual approval is redundant and wrong.

**Decision:** Remove all three from the UI. The remaining buttons form a complete, correct
action set:
- **"Receive into Stock"** → opens wizard → PO + draft bill created → navigate to bill
- **"Reject with RRA"** → explicit user decision to reject (no automatic flow for this)
- **"Mark Ignored"** → soft-hide records that are not actionable
- **"Create Product"** (import only) → register an unrecognised product before PO creation

**Files:** `views/ebm_purchase_inbox_views.xml`, `views/ebm_import_inbox_views.xml`

---

### Decision 25: Receipt Gate Must Validate Product Presence and Quantity Against the Bill

**Problem:** The receipt gate (Decision 21) only checked that at least one vendor bill existed
and had been acknowledged by RRA. It did not check:
- Whether every product being received was declared on that bill
- Whether the total quantity received (across all pickings) exceeded the billed quantity

This meant a user could receive 3 products when the bill only declared 1, or receive 100 units
when the bill declared 50 — both fiscal inconsistencies that would corrupt the RRA ledger.

**Decision:** After the bill existence check, add a product/quantity cross-validation loop:

1. **Build a map** of `product_id → total billed qty` from all sent bills for the PO.
2. **For each move** in the current picking, check:
   - The product exists in the map (product presence)
   - `already_received + receiving_now ≤ billed_qty + ε` (quantity cap)
3. Collect all violations; if any exist, raise a `UserError` with a line-by-line breakdown.

The `0.001` tolerance (`ε`) accounts for floating-point rounding without masking real overages.

**Scope:** Only formal purchases (`is_formal = True`) are subject to this check. Informal
purchases have no RRA-sourced bill to validate against — they only require a posted Odoo bill.
Partial deliveries are handled correctly: the `already_received` sum excludes the current
picking's state and reads `m.quantity` (Odoo 17+ done-qty field) from other validated pickings.

**Implementation:** `stock_picking._action_done` — added immediately after the
`if not sent_bill: raise UserError(...)` guard in the `is_formal` branch.

**Invariant added:** A formal incoming picking can only be validated if every product it carries
was declared on the bill AND the cumulative received quantity across all pickings does not exceed
the billed quantity.

---

### Decision 24: `regTyCd` Must Reflect Whether the Purchase Was RRA-Sourced

**Context:** The RRA spec defines two registration types for purchase submissions:
- `"A"` (Automatic) — the supplier's SDC submitted their sale to RRA first; buyer is
  acknowledging a match from `selectTrnsPurchaseSales`
- `"M"` (Manual) — buyer is reporting a purchase that RRA has no prior record of

**Original code:** Both `action_confirm_ebm_purchase` and `_send_purchase_decision_to_rra`
always sent `"M"`.

**Decision:** Determine `regTyCd` dynamically:
- In `action_confirm_ebm_purchase`: walk `bill → PO → ebm_purchase_inbox_id`. If a purchase
  inbox is found, the purchase is formal → `"A"`. Otherwise → `"M"`.
- In `_send_purchase_decision_to_rra`: always `"A"` — all inbox records are fetched from RRA
  by definition.

**Side effect:** When `regTyCd = "A"`, `spplrInvcNo` is now populated with
`purchase_inbox.rra_invc_no` (the RRA-assigned invoice number from the inbox), giving RRA
the full audit trail to link the buyer's acknowledgment to the supplier's original submission.

---

### Decision 31: Opening Stock Declaration Goes Through the Device Channel, Not the RRA Portal

**Context (July 2026, Terrassa go-live):** Shop branches (Sonatube/Gikondo/Gishushu) went live
with pre-existing inventory loaded via Odoo inventory adjustments under the Pre-EBM Backfill
flag — deliberately not reported to RRA. It turned out the RRA back-office stock report is
computed **purely from the device-reported movement ledger** (`saveStockItems`);
`saveStockMaster` snapshots do not feed it. Proven empirically: a portal stock export showed
an item at −5 the day after RRA accepted a stockMaster of 54 for it. With zero INs ever
declared and only sale-OUTs flowing, every branch showed negative stock on the portal.

**The rejected option — RRA portal Stock Adjustment form:** three dealbreakers.
1. It is one-item-at-a-time with a mandatory supporting-document upload and two
   legal-confirmation checkboxes — non-scriptable in good faith, impractical for 400+ items
   per branch.
2. Its own wording ("I commit to connect my EBM2 device to the internet to **receive** the
   adjusted stock") shows portal adjustments sync **downward** to the VSDC device. This module
   has no inbound-adjustment handler, so RRA would consider adjustments delivered that the
   device never applied — manufacturing a new inconsistency.
3. Browser automation against a government back office is fragile (session auth, CSRF,
   undocumented endpoints) and indistinguishable from abuse.

**The chosen option — device channel:** `saveStockItems` with `sarTyCd 06` (Adjustment In) /
`16` (Adjustment Out) through the normal `ebm.queue`, one per product per branch, with a
confirming `saveStockMaster` each. Same direction the system is designed for (device reports
up), already proven to land in the portal ledger (our sale-OUTs and replays appear there), and
every submission gets the queue's retry/dead-letter/audit trail — which doubles as the
supporting documentation if RRA ever asks.

**Quantity formula:** `adjustment = odoo_onhand − rra_ledger_balance` (NOT plain on-hand — the
ledger is already below zero from reported sales, so declaring only on-hand would leave it
short by everything already sold). The gap is stable while both sides report cleanly, but the
input should always be a fresh portal export.

**Implementation:** one-off `scripts/opening_stock_declaration.py` (dry-run default,
idempotent by queue ref `OpeningStock:<itemCd>`, staleness check via company-scoped SQL —
the ORM's `qty_available` is unreliable under odoo shell's superuser, which bypasses the
record rules scoping `stock.quant` per company).

**Trap discovered on first execution (must be honored by the future wizard):**
`ebm.stock.line` rows are not passive bookkeeping — unconfirmed lines are applied to the
shadow (`shadow += qty`) by the unlinked-stock_io success handler AND by the
`_recover_unconfirmed_stock_lines` cron sweep. An opening-stock declaration's quantities are
already in the shadow (it was seeded from on-hand), so its mirror lines MUST be created with
`vsdc_confirmed=True` or the shadow inflates by exactly the declared amount and the inflated
value is pushed to RRA's stockMaster store. This happened live on 2026-07-26 (176 products,
+2,402 units at Sonatube) and was repaired by force-confirming the lines, realigning
`ebm.product.company` to on-hand, and re-sending corrective stockMasters.

**Planned (recorded, not built):** promote the script to a wizard — CSV/Excel upload →
preview per branch → confirm → enqueue — because every new client going live on EBM with
pre-existing inventory needs this exact exercise. Deferred for time; the script is the
reference implementation.

---

### Decision 32: Item Registration Moved to a Per-Company Shadow (Mirrors the `ebm_rsd_qty` Pattern)

**Context (July 2026):** while chasing why RRA's stock reports showed items as permanently
"missing" at some branches despite accepted movements (see the opening-stock work, Decision 31),
found the underlying cause was `product.template.ebm_registered` — a single global boolean for a
thing (`saveItems`) that is actually `bhfId`-scoped. Registering a shared product (most have
`company_id = False`) at any one branch silently marked it registered everywhere.

**How this was actually confirmed, not assumed:** the first piece of evidence looked like a
contradiction, not confirmation. `Sw Bushvine Syrah` (registered at Sonatube only, per `ebm_log`)
was genuinely absent from Gikondo's report — supporting the theory. But `Cielo Prosecco Brut
Rose`, in the *identical* situation by the same log-based test, showed correctly at Gikondo from
day one — apparently refuting it. The resolution: cross-check against an independently-known gap
— 118 products already carry an `ebm_item_cd` with `ebm_registered = False`, proving item codes
were assigned through an earlier bulk import that predates `ebm_log` entirely. Cielo was very
likely registered (or seeded) through that unlogged path, meaning the contradiction was a gap in
*our own bookkeeping*, not evidence against per-branch scoping. Confirmed directly via RRA was
attempted (`GET /items/selectItems`, which is itself `bhfId`-scoped) but blocked by a `[899]`
client error on this VSDC setup — unresolved, flagged as a follow-up. The final basis for
proceeding was structural: `bhfId` is required on **both** `saveItems` (write) and `selectItems`
(read) — a read call has no reason to be branch-scoped unless the underlying resource is
partitioned by branch — combined with the fact that defaulting an uncertain product to
"unregistered" is safe regardless of which theory is right (RRA's `006`/`902` "already
registered" response is already handled as a no-op success), while defaulting to "registered"
when it's actually not is not safe — it fails silently and permanently.

**Fix:** `ebm.product.company` (the existing per-company stock shadow) gains `ebm_registered` +
`ebm_registered_price`; `_is_registered(product_tmpl, company)` is the one method any gate should
call. `product.template.ebm_registered`/`ebm_item_cd` remain as a write-only "registered
somewhere" legacy mirror — read by UI/wizards only (`product_views.xml`,
`ebm_closing_stock_report_wizard.py`, `ebm_tax_type_change_wizard.py`,
`ebm_vat_migration_wizard.py`), never by a submission gate. Backfilled from `ebm_log`
(`item_register:`/`item_sync:`, success only) rather than trusting the global flag — same
conservative-default reasoning as above.

**Found and fixed while repointing the reads:** the vendor-bill posting gate
(`account_move.py` ~line 677) was live-broken by this bug — a bill for a product registered at a
*different* company would post cleanly, and the comment already sitting on that code describes
exactly what happens next: `_enqueue_purchase_stock_io` silently drops the unregistered line,
RRA never learns of the stock-in, and the PO receipt's auto-validation waits forever on a stockIO
confirmation that will never arrive. Three more gates had the same global-flag bug: the two
auto-register-on-sale/invoice call sites, and the purchase stockIO builder's per-line skip check.

**Also fixed in the same pass:** the auto-register-on-sale call in both `pos_order.py` and
`account_move.py` was missing `.sudo()` — it ran as the calling user, and the base POS/cashier
access level only has read on `product.template`. Every attempt hit an `AccessError`, silently
caught and logged as a warning, while the sale proceeded anyway. This is the actual source of the
long-standing "Auto-register failed ... not allowed to modify 'Product'" log warnings — not
missing product data, a missing `.sudo()`.

**Deferred (recorded, not built):** the UI/wizard sites listed above still read the legacy global
mirror, so a product's EBM badge or a wizard's candidate list can be imprecise across companies.
Not a submission-correctness issue (nothing there sends to RRA), so left for a future UI pass.
Also deferred: debugging the `[899]` error on `selectItems`, which would give a true, direct
ground truth read of RRA's per-branch item master instead of relying on local history.

---

## SECTION 2.5: OPEN QUESTIONS FOR RRA CLARIFICATION

The following architectural decisions cannot be finalized without explicit RRA guidance. They affect purchasing policy, inventory management, and compliance:

1. **Informal Purchasing:** Can a restaurant business buy from non-EBM suppliers (street vendors, informal traders) without reporting those purchases to RRA? If yes, how do we handle stock divergence when physical > RRA ledger?

2. **Mixed-Source Inventory:** Can a product have stock from both RRA-registered suppliers and informal sources? How do we track origin?

3. **Stock Divergence Tolerance:** Is a persistent divergence (physical > RRA ledger) acceptable, or is it flagged as suspicious?

4. **Purchase Endpoint Purpose:** ✅ **Answered by RRA** — `savePurchases` IS used by buyers to submit purchases to VSDC. For formal (inbox) purchases it serves as acknowledgment; for informal purchases the buyer initiates. Implemented in v3.1.4.

5. **Local Inventory:** Can we have products that never get reported to VSDC (purely internal)?

6. **Refunds for Informal Stock:** If we return/waste informally-sourced goods, must we report that to RRA?

7. **stockIO Redundancy on Purchase/Import:** ✅ **Answered by RRA** — `saveStockItems` IS required after `savePurchases`/`updateImportItems`. The three calls represent distinct events: legal acknowledgment (bill), physical receipt (stockIO), balance update (stockMaster). Implemented in v3.1.4.

See **[docs/RRA_CLARIFICATION_QUESTIONS.md](docs/RRA_CLARIFICATION_QUESTIONS.md)** for the full list and recommended policies pending RRA answers.

---

## SECTION 3: PROBLEMS ENCOUNTERED AND HOW THEY WERE RESOLVED

### Problem: Phone Numbers in the TIN Field Dead-Lettered Stock IOs While Sales Succeeded

**When:** July 23–25, 2026 (production, Sonatube). Discovered via negative stock on the RRA
back office.

**Symptom:** Sales went through and were signed by RRA, but the paired synthetic stock IOs
died with `[910] 'custTin': Must be a valid TIN. rejected value: '0788777025'` — a customer
phone number. 9 items dead-lettered this way; 4 more died in a ~45-min RRA 503 outage on
July 24 because the retry budget (5 attempts, ~31 min of backoff) is shorter than the outage.

**Root cause:** builder asymmetry. The `saveSales` payload builders sanitize `custTin`
(9-digit check + phone-derived top-level fallback), but the five synthetic stock IO builders
only stripped the `999999999` placeholder — the raw `res_partner.vat` went straight to VSDC.
Nothing stopped cashiers from saving a phone number as the TIN in the first place.

**Fix (v3.1.28):** the same 9-digit guard at all five stock IO sites; a `vat` format
constraint on `res.partner`; the 6 poisoned partners corrected (value moved to `phone`); the
13 dead items requeued with sanitized payloads — all accepted by RRA.

**Trap for the replay:** requeuing old dead stock IOs double-decrements the shadow for any
product whose per-company shadow snapshot (v3.1.27 cutover) was taken *after* the original
sale — the snapshot already excluded the sold units. Realigned the 9 affected
`ebm.product.company` rows to company-scoped on-hand and re-sent stockMaster. If dead stock
IOs are ever replayed again, check snapshot dates vs sale dates first.

**Still open:** retry policy should fail fast on `910`-class validation errors and retry
transient `896`/503 indefinitely with capped backoff, with alerting on dead items — silent
death is what let this run for two days.

---

### Problem: `this.pos.orm is undefined` in POS Dialog Methods

**When:** First version of `openRefundReasonDialog` and `openReceiptTypeDialog` used
`this.pos.orm.write(...)`.

**Error:** `TypeError: can't access property 'write', this.pos.orm is undefined`

**Root cause:** These methods are called from button click handlers in OWL templates. When called
as standalone event handlers (not inside a component lifecycle hook), `this.pos` may not have the
`orm` service injected. The reliable accessor for ORM in all OWL contexts is
`this.env.services.orm`.

**Fix:** Changed to `this.env.services.orm.write(...)` in both standalone dialog methods.
`afterOrderValidation` and `validateOrder` continue to use `this.pos.orm` since they are
lifecycle methods of the component.

---

### Problem: Stock Master for Refunds Was Never Sent

**When:** After adding synthetic refund IO, the stock IO was being sent (`sarTyCd='03'`) but no
`saveStockMaster` followed.

**Root cause:** `_enqueue_stock_master_for_pos` filtered `lambda l: l.qty > 0`. Refund lines
have `qty < 0` — they were excluded.

**Fix:** Changed to `l.qty != 0`.

**Lesson:** Any filter on POS order lines that is meant to catch "storable products" must use
`l.qty != 0`, not `l.qty > 0`, to work for both sales and refunds.

---

### Problem: Wrong VSDC Endpoint for Per-TIN Lookup

**When:** Initial implementation of per-TIN lookup created a path
`'/customers/selectCustomerByTin'` and used field `custNo` in the payload.

**Error (found in spec):** This endpoint doesn't exist. The spec §3.3.2.3 uses the same path as
the bulk sync (`/customers/selectCustomer`) — differentiated by sending `custmTin` instead of
`lastReqDt`.

**Fix:** Removed bogus path, updated `get_customer_by_tin` to use `custmTin` field on the correct
path. The bulk fallback uses `lastReqDt` on the same path.

**Lesson:** Always read the spec before coding against an undocumented assumption. Endpoints in
EBM 2.1 are sometimes overloaded (same URL, different behaviour based on payload).

---

### Problem: `rsdQty` Never Decrements in StockMaster

**When:** After synthetic stock IO was working correctly, we noticed the VSDC stock ledger showed
the same remaining quantity no matter how many sales were processed.

**Root cause:** `rsdQty` was being read from `product.qty_available` (from `stock.quant`). Since
the fiscal event fires before physical delivery, `stock.quant` was unchanged. See Decision 4 for
the full analysis and fix.

**Key insight:** The VSDC maintains its own independent stock ledger. `rsdQty` is not a report of
what Odoo has — it is what you are **telling VSDC to record** as the new balance. You must maintain
your own parallel counter of what you have told VSDC, not read from the physical warehouse.

---

### Problem: Refund Reason Dialog Invisible on First Attempt

**When:** Testing B2B refunds in POS. The dialog would not appear when tapping Validate for the
first refund attempt. After the failure, returning to the payment screen showed a "Select Refund
Reason" button that when clicked showed the dialog — but the user had to go through a failed
attempt first.

**Root cause:** `afterOrderValidation` calls `super.afterOrderValidation()` first, which triggers
receipt screen navigation, UI unblock, and printing. By the time our dialog add was called, the
POS had already transitioned to the receipt screen and the dialog was either invisible or rendered
in the wrong layer.

**Fix:** Moved to `validateOrder` before any commit. See Decision 7 for full details.

**Lesson:** In Odoo POS OWL architecture, any user-interactive gate (dialog, prompt) that needs
to abort a transaction must happen in `validateOrder` (before `super.validateOrder()` commits),
never in `afterOrderValidation` (after commit and navigation).

---

### Problem: Vendor Bills Submitted to VSDC as Customer Sales

**When:** Every time a vendor bill was confirmed (`action_post`), it was silently submitted to
RRA's `saveSales` endpoint — reported as if the company had sold goods, not purchased them.

**Root cause:** Two bugs compounding:

1. In `action_post`, `move._enqueue_to_ebm()` was not gated by move_type. It sat at the same
   indentation level as the `if move.move_type in ('out_invoice', 'out_refund')` validation
   blocks above it, so it ran for ALL invoice types including `in_invoice`. The `elif` block
   for `action_confirm_ebm_purchase()` below was structural dead code — unreachable because
   `_enqueue_to_ebm()` always fired first.

2. Inside `_enqueue_to_ebm`, `in_invoice` fell through to `operation = 'sale_invoice'` because
   the condition only checked for the two refund types:
   ```python
   operation = 'refund' if self.move_type in ('out_refund', 'in_refund') else 'sale_invoice'
   ```

**Why it was hard to notice:** The bill was posted successfully (Odoo state = posted). The VSDC
call also "succeeded" (from VSDC's perspective it was a valid sale payload). The error only
became visible when comparing RRA's ledger against actual transactions — RRA would show a sale
that never happened and miss a purchase that did.

**Fix:**
- `action_post`: wrapped enqueue/dispatch in `if move.move_type in ('out_invoice', 'out_refund'):`
- `_enqueue_to_ebm`: added hard guard — raises `UserError` immediately if called for
  `in_invoice`/`in_refund`, so no future code path can accidentally route a bill through the
  sales endpoint.
- `operation` assignment: simplified — only `out_refund` maps to `'refund'`; the `in_refund`
  case is now unreachable due to the guard.

**Key lesson:** Control flow bugs at the same indentation level are invisible to grep/search.
Structural dead code (`elif` blocks that can never be reached) should trigger code review.
Always gate VSDC submission paths with an explicit move_type check at every entry point, not
just at the call site.

---

### Problem: POS Purchase Code Dialog Skipped on Order Retry

**When:** A B2B order failed at the Odoo payment level (card declined, network error, or order
held and resumed). The purchase code dialog had already fired and set `order.ebm_purchase_code`
in memory. On retry, `!order.ebm_purchase_code` was `false` so the dialog was silently skipped.
The stale or wrong code was submitted without the cashier knowing.

**Root cause:** The dialog guard `!order.ebm_purchase_code` treated "code present" as "code
confirmed." But the code is written to the in-memory order object the moment the cashier
confirms the dialog — before `super.validateOrder()` commits the order. If the commit fails,
the order stays on the payment screen with the code already set.

**Fix:** Changed guard to `!order.ebm_purchase_code || order.ebm_status !== 'sent'`. Dialog now
shows whenever the order hasn't been VSDC-confirmed, regardless of in-memory code state.
Pre-fills the input with the existing code so correct codes require one confirm click; wrong
codes can be corrected in place. Red warning banner shown when pre-filling.

---

### Problem: POS Payment Screen Froze for 2–5 Seconds per Transaction

**When:** High-volume POS. After every payment validation, the "Amount Paid / Some processes
still running" screen hung for the full VSDC round-trip before the cashier could start the
next order.

**Root cause:** `afterOrderValidation` was `await`-ing `process_ebm_sync`. The POS keeps the
payment loading state open until `afterOrderValidation` resolves. The VSDC bridge is local but
still an HTTP call — 2–5 seconds per transaction.

**Fix:** Moved VSDC sync to `_syncEbmBackground()` — fire-and-forget using `.then()/.catch()`.
`afterOrderValidation` now only `await`s the two quick ORM field writes (< 200ms total).
Screen unblocks immediately. Failures queue for cron retry. [881] errors still show as sticky
notifications (async, arrives within seconds).

**Trade-off accepted:** If the cashier prints before the background sync completes (~1–2s),
the receipt is provisional. This is the correct trade-off for a busy till — blocking 30 people
for VSDC is far worse than an occasional provisional printout.

---

### Problem: Receipt Number in Two Pieces on POS Receipt

**When:** POS receipt showed "RECEIPT NUMBER" on one line and the actual number on the next line,
misaligned. Also email address wrapped: "Email:" appeared on one line, the email on the next.

**Root cause (receipt number):** The label and value were in separate `<div>` elements in the XML
template, not in a flex row.

**Root cause (email):** No `word-break` property — the browser was breaking the line between the
"Email:" label and the address.

**Fix:**
- RECEIPT NUMBER: merged into a single `d-flex justify-content-between` row.
- Email: added `word-break: break-all` to the email container div.
- SDC Information section: added `width: 100%` to flex containers and `text-align: right` to
  value spans.

---

### Problem: `float / Decimal` TypeError Silently Killed All Stock IO Paths

**When:** Confirming any invoice or vendor bill. The EBM queue showed "Sent" for the invoice,
but no stockIO or stockMaster followed.

**Error (in logs, swallowed silently):**
```
WARNING EBM: synthetic stock IO failed for INV/2026/xxxxx:
    unsupported operand type(s) for /: 'float' and 'decimal.Decimal'
```

**Root cause:** `_q()` returns a Python `float` (not a `Decimal`). Three enqueue methods all
computed `sply_r = _q(Decimal(...) * Decimal(...))` and then used:
```python
prc_r = _q(sply_r / Decimal(str(qty)))   # float / Decimal → TypeError
```
Python 3 raises `TypeError` for mixed `float / Decimal` arithmetic.

**Why it was invisible:** The crash occurred inside a `try/except Exception` block in
`_write_back_to_source`. The warning was logged but the sale/purchase was already marked "Sent".
Nothing in the UI indicated a secondary failure.

**Affected methods (all three stock IO paths):**
- `_enqueue_synthetic_stock_io` — sales invoices
- `_enqueue_synthetic_stock_refund_io` — credit notes
- `_enqueue_purchase_stock_io` — vendor bill confirmations

**Fix:** Keep a `sply_d` as a `Decimal` throughout all intermediate arithmetic. Convert to
`float` (via `_q()`) only when writing into the payload dict for JSON serialisation.

**Key lesson:** `_q()` is a serialisation helper, not a computation primitive. Never mix its
output back into `Decimal` arithmetic. If an expression touches both `_q()` and `Decimal`,
the `Decimal` must be wrapped in `Decimal(str(...))` or the computation must be done entirely
in `Decimal` before the `_q()` call.

---

### Problem: `InFailedSqlTransaction` on Bill Confirmation — Bill Name Was `False`

**When:** Confirming a vendor bill from the UI. The page showed `RPC_ERROR: Odoo Server Error`
and the bill remained in draft.

**Root error (buried in logs):**
```
ERROR: null value in column "ref" of relation "ebm_queue" violates not-null constraint
```

**Root cause:** In Odoo 17+, `action_post` assigns the bill's sequence number (name field)
via a **deferred ORM write** — the DB column is not updated until `env.cr.flush()` runs.
Our `_trigger_purchase_ebm` was called before the flush. Inside `action_confirm_ebm_purchase`:
```python
queue_item = enqueue(operation='purchase', ref=self.name, ...)
```
`self.name` was `''` (empty string → `False` in Odoo ORM) → `ref = NULL` → NOT NULL constraint.

The NULL INSERT aborted the PostgreSQL transaction. All subsequent statements — including
Odoo's own flush of the state/name writes — failed with
`InFailedSqlTransaction: current transaction is aborted`. The bill stayed in draft.

**Fix:**
1. `flush_model(['name', 'state'])` immediately after `super().action_post()` forces the
   sequence to be written to the DB before any EBM code reads `self.name`.
2. `move.state == 'posted'` guard ensures we never attempt VSDC submission for a bill that
   Odoo didn't actually post.
3. `ref=self.name or str(self.id)` fallback so the NOT NULL constraint is never hit even if
   the flush fails.

**Key lesson:** Never rely on `self.name` (or any sequence field) inside `action_post` overrides
without an explicit `flush_model` first. Odoo 17+ defers sequence writes; the ORM cache and
the DB are out of sync until the flush happens.

---

### Problem: Purchase Inbox Never Moved to "Approved" After Bill Confirmation

**When:** After confirming a vendor bill linked to a purchase inbox entry. The savePurchases
VSDC call succeeded (queue item → "Sent"), but the inbox record stayed at `status = "pending"`.

**Root cause:** `_write_back_to_source` has a chain of `if/elif` blocks:
1. `if self.move_id:` — handles invoice write-back
2. `elif self.purchase_inbox_id:` — handles direct inbox approval write-back

Queue items created by `action_confirm_ebm_purchase` carry `move_id` (the bill) but NOT
`purchase_inbox_id`. So the write-back entered branch 1, wrote `ebm_status='sent'` to the
bill, and never reached branch 2.

**Fix:** Inside the `if self.move_id:` → `elif self.operation == 'purchase':` block, walk
`bill → PO → ebm_purchase_inbox_id` and write the inbox update:
```python
po = self.move_id._get_purchase_order()
inbox = po.ebm_purchase_inbox_id if po else None
if inbox and not inbox.rra_confirmed:
    inbox.sudo().write({'rra_confirmed': True, 'status': 'approved'})
```

**Key lesson:** When a queue item links to a document (bill) that is itself linked to a
second document (inbox), the second document's write-back must be done explicitly inside the
first document's write-back branch. It does not happen automatically.

---

### Problem: Receipt Gate Passed Even When Bill Declared Fewer Products or Smaller Quantities

**When:** Validating a stock receipt for a formal (inbox-linked) purchase where the vendor bill
covered fewer products or fewer units than were actually being received.

**Symptom:** No error was raised. The receipt validated, Odoo's physical stock increased, and the
divergence between the RRA ledger (what the bill declared) and the physical world (what was
received) was never caught.

**Root cause:** The receipt gate in `stock_picking._action_done` only checked for the existence
of a sent bill:
```python
if not sent_bill:
    raise UserError(...)
# No further checks — product/qty validation was absent
```
A bill with 1 line could gate a 5-product receipt; a bill for 50 units could gate a 100-unit
receipt. The gate was a binary "bill sent / not sent" check with no content validation.

**Fix:** See Decision 25. Added a product presence check and a cumulative quantity cap check
after the bill existence guard.

**Key lesson:** A gate that only checks "a document exists" is half a gate. For fiscal
compliance, the gate must also check "the document's content matches what you're trying to do."

---

### Problem: `RedirectWarning` in `onchange` Silently Ignored by Odoo 17+ OWL

**When:** Clicking the "VAT Registered" boolean toggle in company settings. The toggle
snapped back to OFF with no feedback — no wizard opened, no error shown.

**Root cause:** The Python `_onchange_ebm_vat_registered` raised `RedirectWarning` with an
action dict to redirect to the migration wizard. In Odoo 17+ OWL, the form controller
deserialises onchange responses as `{value: {...}, warning: {...}}` — it does NOT execute
actions or redirects from onchange results. The exception was caught server-side, serialised,
and the OWL client silently discarded it because it didn't match the expected shape.

**Fix:** See Decision 26. The Python fallback now returns `{'warning': {...}}`. The actual
wizard-opening behaviour is handled by the `vat_registered_toggle` JS widget.

**Key lesson:** `onchange` in Odoo 17+ can show warnings (`{'warning': {...}}`) and update
field values (`{'value': {...}}`). It cannot open dialogs, execute server actions, or
redirect to other views. Any UX that requires opening a dialog from a field interaction
must be implemented in a client-side OWL component.

---

### Problem: OWL Field Registry Requires Descriptor Object, Not Bare Class

**When:** After registering the `vat_registered_toggle` widget with
`registry.add("vat_registered_toggle", VatRegisteredToggle)`, opening any form view that
contained the field crashed with:

```
OwlError: An error occured in the owl lifecycle
  Caused by: TypeError: can't access property "name",
  ctx.cell.props.fieldInfo.field.component is undefined
```

**Root cause:** In Odoo 17+, the fields registry stores **descriptor objects**:
```javascript
{ component: TheClass, supportedTypes: [...], displayName: ..., ... }
```
When a bare class is registered, `field.component` is `undefined` — the OWL form template
tries to instantiate `undefined` as a component and crashes.

**Secondary symptom:** The crash happened during group rendering, leaving the DOM in a
half-rendered state. All fields after the broken widget in the group had their labels and
values swapped — a visual layout corruption caused by the render error, not a CSS bug.

**Fix:** Register as a descriptor object, spread from the existing `boolean_toggle` entry:
```javascript
const booleanToggleDescriptor = registry.category("fields").get("boolean_toggle");
registry.category("fields").add("vat_registered_toggle", {
    ...booleanToggleDescriptor,
    component: VatRegisteredToggle,
});
```
Getting the descriptor from the registry (rather than importing from a path) also avoids
hardcoding an import path that can shift between Odoo versions.

**Key lesson:** Any custom field widget in Odoo 17+ must be registered as a descriptor
object (`{component: Class, ...}`), never as a bare class. Always verify by checking an
existing similar widget registration for the expected shape.

---

### Problem: `BooleanToggleField.onChange` Receives Boolean, Not DOM Event, in Odoo 19

**When:** After fixing the descriptor format, clicking the VAT toggle now triggered a
new crash:

```
TypeError: can't access property "checked", ev.target is undefined
```

**Root cause:** In Odoo 19, `BooleanToggleField` uses a `CheckBox` sub-component internally.
The `CheckBox` component abstracts the checkbox DOM element and calls `onChange(newValue)`
with the new boolean directly — not with a DOM Event. Our override used:
```javascript
onChange(ev) {
    if (ev.target.checked) { ... }   // ev = true/false — ev.target is undefined
```

In Odoo 17, the pattern was different: `t-on-change="onChange"` on a raw `<input>` passed
the DOM Event, so `ev.target.checked` was correct. The internal component abstraction was
introduced in a later version.

**Fix:** Changed the override signature to accept the boolean value:
```javascript
async onChange(newValue) {
    if (newValue) {
        // open wizard
    } else {
        await super.onChange(newValue);  // ON→OFF (testing mode)
    }
}
```

**Key lesson:** When subclassing a field component across Odoo versions, never assume the
`onChange` event handler signature matches the DOM. Check whether the field uses an internal
sub-component (`CheckBox`, `Select`, etc.) that normalises the event before calling
`onChange`. Consult the source for the specific Odoo version being deployed on.

---

### Problem: `rcptTyCd: "S"` on Purchase Inbox Approve/Reject Payloads

**When:** Approving or rejecting a purchase from the inbox. RRA received a purchase payload
with `rcptTyCd: "S"` — a code that belongs to the Sales Receipt Type table (§4.9).

**Root cause:** `_send_purchase_decision_to_rra` was copying `rcptTyCd` from the raw stored
RRA response: `raw.get('rcptTyCd', 'P') or 'P'`. The raw response contains the **supplier's**
data — they recorded their transaction as a Sale (`"S"`). Our code was echoing the seller's
type code back in a purchase payload where only `"P"` (Purchase) or `"R"` (Refund after
Purchase) are valid.

**Fix:** Hardcoded to `"P"`. The seller's receipt type is never relevant for a purchase
submission.

**Key lesson:** Never copy fields from an RRA response verbatim into an outgoing submission
without checking whether the semantics apply to your role (buyer vs. seller). The same JSON
field name may use different code tables depending on direction.

---

### Problem: `orgInvcNo` Set to Unrelated Number on Purchase Submissions

**When:** Sending `savePurchases` payloads. RRA received `orgInvcNo: 65` (or similar) for
normal purchase approvals.

**Root cause:** `action_confirm_ebm_purchase` computed `orgInvcNo` from `self.ref`:
```python
'orgInvcNo': int(self.ref) if self.ref and self.ref.isdigit() else 0,
```
`self.ref` on `account.move` is the "Payment Reference" / "Source Document" field — a freeform
string set by Odoo from the PO name or vendor invoice number. When it happened to be numeric,
it was interpreted as the EBM original invoice number.

**Per spec:** `orgInvcNo` is only meaningful for cancellations and refunds — the original
invoice being reversed. For all `pchsSttsCd: "02"` (Approve) submissions it must be `0`.

**Fix:** Hardcoded to `0`. The `self.ref` field has nothing to do with EBM invoice sequencing.

---

### Problem: Tax Type D (and A, C) Submitted with `taxRt: 18` and Non-Zero `taxAmt`

**When:** Confirming a vendor bill where one or more products has `ebm_tax_ty_cd = 'D'`
(non-VAT/exempt) but the Odoo tax attached to the product line has a rate of 18%.

**Symptom:** VSDC rejected (or silently accepted but misbehaved on) payloads like:
```
taxTyCd: "D"
taxRtD:  18.0      ← must be 0 per spec
taxAmtD: 12,279,661.02  ← must be 0
taxblAmt: 68,220,338.98 ← Odoo back-calculated this from 80.5M ÷ 1.18
```
The math was: the tax was configured as price-inclusive 18%, so Odoo's `price_subtotal`
was already the back-calculated VAT-exclusive amount.

**Root cause:** `action_confirm_ebm_purchase()` used `line.price_subtotal` as `taxblAmt`
and read the Odoo tax rate for ALL tax types — not just Type B. Two sub-bugs:

1. `taxbl_r = _q(line.price_subtotal)`: for D-type with an 18% inclusive tax, Odoo
   back-calculates `price_subtotal = price_total / 1.18`, which is the VAT-exclusive base.
   This understates `taxblAmt` for D-type (should be the full price, tax=0).

2. Breakdown accumulation applied `real_rate` unconditionally to any tax type — so a
   D-type product with an Odoo 18% tax produced `taxRtD = 18`.

**Fix (for A/C/D types):**
- `taxblAmt = price_total` (the full price; there is no tax to separate out)
- `taxAmt = 0` (forced, regardless of Odoo tax amount)
- `totAmt = price_total` (internally consistent: `taxblAmt + taxAmt = totAmt`)
- `taxRt` stays at `Decimal('0')` (never updated — only Type B reads `real_rate`)

The `splyAmt`/`dcAmt` discount back-calculation already uses `taxbl_r` as its base,
so it now correctly derives the pre-discount gross from `price_total` for non-B items.

**Why `price_total` and not `price_subtotal` for D-type?**
For correctly configured D-type products (no Odoo tax): `price_total == price_subtotal`,
so it makes no difference. For misconfigured D-type products with an 18% inclusive Odoo
tax, `price_total` is what was entered (the actual invoice amount), while `price_subtotal`
is a back-calculated artifact. The invoice amount is the correct taxable base.

**Files:** `models/account_move.py` — `action_confirm_ebm_purchase()` item loop

---

### Problem: `action_fetch_from_rra` Crashed When Called from List View

**When:** Clicking the "Fetch from RRA" button on the Purchase Inbox or Import Inbox list view
with a record highlighted/selected.

**Symptom:**
```
TypeError: EbmPurchaseInbox.action_fetch_from_rra() takes 1 positional argument but 2 were given
```

**Root cause:** Odoo passes the selected record IDs as a second positional argument when a button
action is triggered from a list view toolbar. The method signature was `def action_fetch_from_rra(self):`,
which only accepts `self`.

**Fix:** Changed to `def action_fetch_from_rra(self, *args):` on both inbox models. The extra
argument is silently absorbed — the method already operates on the model level (`@api.model`
or equivalent) and ignores it.

**Files:** `models/ebm_purchase_inbox.py`, `models/ebm_import_inbox.py`

---

### Problem: Purchase/Import Payloads Double-Taxed Every Line

**When:** Confirming any vendor bill (formal or informal) or import approval.

**Symptom:** `taxAmt` in `savePurchases` and `saveStockItems` was roughly `18%` of the
full *inclusive* price, not 18% of the *exclusive* base. For a product priced at 230,000 RWF
inclusive:
```
Correct:   prc = 194,915  taxAmt = 35,085   totAmt = 229,999
Actual:    prc = 230,000  taxAmt = 41,400   totAmt = 230,000
```
The inclusive price was used directly as `prc`, and then `taxAmt = prc × 0.18` was added on
top — taxing the embedded tax again.

**Root cause:** `ebm_registered_price = list_price` is the tax-inclusive retail price. Sales
receipts correctly use the inclusive convention. Purchase receipts use the exclusive convention
but the same `ebm_registered_price` was used without stripping the tax first.

**Fix:** See Decision 40.

**Files:** `models/account_move.py`

---

### Problem: `rsdQty` Was Double the Purchased Quantity

**When:** Confirming any vendor bill (formal or informal) that included storable products.

**Symptom:** `saveStockMaster` sent `rsdQty` equal to twice the purchased quantity. Bill for
5 units → `rsdQty: 10`.

**Root cause:** Two code paths both incremented `ebm_rsd_qty`:
1. `_enqueue_purchase_stock_io` incremented it immediately at enqueue time.
2. `_update_ebm_shadow_qty()` incremented it again after VSDC confirmed the `stock_io`.

Since `_try_dispatch_now` fires synchronously within the same transaction, step 2 ran on the
already-incremented value, producing 2× the correct quantity.

**Fix:** See Decision 42.

**Files:** `models/account_move.py`, `models/ebm_queue.py`

---

### Problem: `rsdQty` Was Zero for Informal Purchases on Uninitialized Products

**When:** Confirming an informal vendor bill (`sarTyCd=06`) for a product with no prior
`ebm_rsd_qty` history (`ebm_rsd_initialized = False`).

**Symptom:** `saveStockMaster` sent `rsdQty: 0.0`. Bill for 4 units with 0 prior on-hand
stock → expected `rsdQty: 4.0`, actual `rsdQty: 0.0`.

**Root cause:** The seed formula in `_update_ebm_shadow_qty()`:
```python
base = product.qty_available - sl.qty
new_rsd = base + sl.qty   # = qty_available
```
assumes `qty_available` already reflects the purchased goods (receipt validated). For formal
purchases, the receipt picking is validated before the bill is posted, so `qty_available`
includes the new stock and the formula works. For informal purchases, there is no receipt
picking — `qty_available` is the pre-purchase level — so:
```
qty_available = 0, sl.qty = 4 → base = -4 → new_rsd = 0
```

**Fix:** See Decision 43.

**Files:** `models/ebm_queue.py`

---

### Problem: Two Consecutive POS Sales Got the Same `invcNo`

**When:** Making one POS sale immediately after another, with nothing else (a backend invoice, a
training/proforma sale) advancing the shared invcNo pool in between.

**Symptom:** RRA accepted the first sale and rejected the second with
`EBM error [924]: Invoice number already exists.` Confirmed live: POS queue item 1074 sent
`invcNo=360` and RRA accepted it; backend invoice `INV/2026/00179` then independently computed
`invcNo=360` too (collision) nine minutes later and was rejected, requiring a manual resend.

**Root cause:** `pos_order.py`'s invoice-number counter fallback read/wrote
`last_sale_rcpt_no` instead of `last_sale_invc_no`. `last_sale_rcpt_no` is the VSDC-*assigned*
receipt number (populated from the VSDC response, see `res_company.py:_get_vsdc_status`/sync) and
is explicitly excluded from the `GREATEST()` pool `_next_ebm_counter` reads from. So every normal
POS sale call computed `GREATEST(last_sale_invc_no, ...) + 1` from inputs that POS itself never
advanced — the same number, every time, until some *other* operation (a backend invoice, a
training sale) happened to bump the real pool.

**Fix:** Changed the fallback to `last_sale_invc_no`, matching `account_move.py`'s identical
branch. Verified via a rolled-back shell transaction (no data touched): with the old field name,
two consecutive calls returned the same number; with the fix, they return unique, incrementing
numbers.

**Files:** `models/pos_order.py`

---

### Problem: RRA Code 924 Had No Distinct Handling

**When:** Any sale (POS or backend) whose `invcNo` collides with one RRA already has on file —
in practice, almost always caused by the counter bug above, but possible after any manual
counter manipulation too.

**Symptom:** The rejection fell into the generic retry path, retried the same doomed payload up
to `MAX_RETRIES` times, then went `dead` with a raw error string and no indication of what to do
about it. `'924'` did not exist in `EBM_RESPONSE_CODES` at all.

**Fix:** See Decision 45.

**Files:** `vsdc_client.py`, `models/ebm_queue.py`, `models/pos_order.py`

---

### Problem: Sales Invoice Confirmation Didn't Wait for a Terminal RRA Verdict

**When:** Confirming any B2C sales invoice (the B2B path already got this treatment earlier in
the same session for purchase-code rejections).

**Symptom:** The invoice posted in Odoo regardless of whether RRA accepted it. A terminal
rejection (bad purchase code, duplicate invoice number) was only discoverable later by checking
`ebm_last_error` — no synchronous feedback, no rollback, no re-prompt.

**Fix:** See Decision 46.

**Files:** `models/account_move.py`

---

### Problem: A Crash Between RRA Confirming and the Local Commit Could Lose Either Side

**When:** Theoretical/structural, not yet observed as an incident — surfaced by reasoning about
what happens if the Odoo process dies between the POS sale's RRA call succeeding and the stock
movement's RRA call being attempted, all inside one shared transaction.

**Symptom (if it occurred):** Neither the sale's nor the stock movement's "sent" status would be
committed locally, even though RRA might already have one or both — a retry would resend
already-accepted calls and risk a fresh duplicate-record rejection.

**Fix:** See Decision 47.

**Files:** `models/pos_order.py`, `models/ebm_queue.py`

---

### Problem: Dead Queue Items Were Invisible Unless Someone Checked the Dashboard

**When:** Any queue item exhausting `MAX_RETRIES`, or hitting a terminal rejection (881-884,
924).

**Symptom:** The cron's own docstring claimed "alert sent" on `dead`, but no such alert existed
anywhere in `ebm_queue.py` or `ebm_log.py` — confirmed by grep, not assumption. A permanently
failed submission (RRA never got it) was only visible via a dashboard COUNT query.

**Fix:** See Decision 48.

**Files:** `models/ebm_queue.py`, `models/res_company.py`, `models/res_config_settings.py`

---

### Problem: POS Pickings Skipped the EBM Delivery Gate Backend Invoices Already Have

**When:** Validating any POS-linked outgoing picking.

**Symptom:** None observed — this was found by auditing the gate for symmetry, not by a failure.
`stock_picking.py`'s `_action_done()` already requires `ebm_status == 'sent'` before validating a
backend outgoing delivery; POS-linked pickings were explicitly exempted with no equivalent check.

**Fix:** See Decision 49.

**Files:** `models/stock_picking.py`

---

### Problem: `ebm_rsd_qty` Doubled on Imports — a Second, Different Doubling Bug

**When:** Confirming an import (`updateImportItems` → `saveStockItems`), specifically on the
first-time shadow-qty initialization for a product never imported/purchased before.

**Symptom:** `saveStockMaster` reported exactly double the actual received quantity (28000
units received → `rsdQty: 56000` sent). This looks identical to the `rsdQty` doubling fixed in
v3.1.18 (Decision 42) but is a *different* bug — that one was an eager double-write; this one is
a read-timing race in the seed formula's fallback branch, only reachable through a real import,
not the test data that validated the earlier fix.

**Root cause:** `_write_back_to_source`'s `import_inbox_id` branch defensively validates the
receipt picking the moment `updateImportItems` confirms ("in case stock_io already confirmed
first") — which, in the normal flow (import_item before stock_io, per spec), runs *before* the
separate `stock_io` queue item's own `_update_ebm_shadow_qty()` seed read. The seed formula's
`else` branch assumed "receipt hasn't happened yet, qty_available is the pre-move balance" and
used `qty_available` directly without backing the quantity out — double-counting it once the
picking is already validated by the time the seed reads it.

**First attempted fix (didn't work):** checked `sl.picking_id.state == 'done'` to detect this
case. `_enqueue_purchase_stock_io` creates the `ebm.stock.line` *without* a `picking_id` (only
`ref`/`product_id`/`qty`/`sar_ty_cd`/`move_id` are set at creation), then calls
`queue_item._try_dispatch_now()` two lines later in the *same transaction* — `picking_id` is only
backfilled afterward by a separate recovery pass. So at the exact moment the seed code ran,
`sl.picking_id` was still empty, and the check silently fell through to the old buggy branch.
Verified this empirically by simulating the true original state (`picking_id` forced empty) in a
rolled-back replay — it reproduced the doubled value even with the "fixed" code in place.

**Actual fix:** See Decision 50.

**Files:** `models/ebm_queue.py`

---

## SECTION 4: WIRED BUT NOT YET ACTIVE

### Per-TIN RRA Lookup

**Location:** `vsdc_client.get_customer_by_tin()` and `res.partner.check_tin_with_rra()`  
**Status:** Coded, tested, falling back to bulk scan  
**To activate:** In `check_tin_with_rra`, replace the `# --- fallback ---` block with the
per-TIN call. Comment block in the code explains exactly what to swap.  
**Trigger:** Confirm with RRA that the `custmTin` mode of `/customers/selectCustomer` is live.

---

### Server-Side Refund Reason Race Correction

**Location:** `pos_order.process_ebm_sync`, lines ~790–808  
**Status:** Still present as a safety net  
**What it does:** If the order arrives at `process_ebm_sync` without a refund reason
(`ebm_refund_reason` is falsy on the server), it re-enqueues the EBM submission after the reason
is set. This was the workaround before the dialog was moved to `validateOrder`.  
**Current relevance:** Should never trigger in normal operation post-3.1.0. Can be removed in a
future cleanup once 3.1.0 has been stable for several weeks.

---

## SECTION 5: ARCHITECTURAL INVARIANTS (Never Break These)

1. **Every VSDC call goes through `ebm.queue`** — never call `client.*` directly from a model
   method that could run in a user-facing transaction.

2. **`_try_dispatch_now` is wrapped in a savepoint** — a VSDC failure must never roll back the
   parent invoice/order.

3. **`_update_ebm_shadow_qty` runs inside the advisory lock** — never call it outside the queue
   processing path. Race conditions in shadow qty updates corrupt the RRA ledger.

4. **Outgoing sales pickings are always suppressed from EBM** (`ebm_status = 'not_required'`) —
   the stock IO was already reported at invoice time. Removing this suppression causes
   double-counting.

5. **`ebm_first_sent_ref` is write-once** — never reset it. It is the duplicate-send guard.

6. **Refund IOs use absolute quantities with a type code** — never send negative quantities to
   VSDC. The direction is encoded in `sarTyCd` (`'11'` = out, `'03'` = in/return).

7. **User-interactive gates (dialogs) go in `validateOrder` before `super.validateOrder()`** —
   never in `afterOrderValidation`. `afterOrderValidation` is post-commit and post-navigation;
   no blocking UI should live there.

8. **`ebm_rsd_qty` is updated by `_update_ebm_shadow_qty` only** — never write it directly from
   enqueue methods. The shadow must only advance after VSDC confirmation, inside the lock.

9. **No physical movement without a prior fiscal document sent to RRA** — the delivery gate
   (outgoing) and receipt gate (incoming) enforce this in both directions. The gates share the
   same bypass flag (`ebm_allow_delivery_without_invoice`). Never disable the gate except through
   the company setting.

10. **`savePurchases` must precede `stockIO` for formal purchases** — `_trigger_purchase_ebm`
    returns early (without calling `_enqueue_purchase_stock_io`) if `action_confirm_ebm_purchase`
    fails. Never call `_enqueue_purchase_stock_io` with `sarTyCd '02'` or `'01'` unless the
    savePurchases queue item was successfully created.

11. **`_q()` is for serialisation only, never for computation** — `_q()` returns a `float`.
    Using its result in `Decimal` arithmetic raises `TypeError`. Keep all intermediate
    calculations in `Decimal`; only call `_q()` when writing into the payload dict.

12. **Never read `self.name` in `action_post` overrides without `flush_model` first** — Odoo 17+
    defers sequence writes. `self.name` (and any computed stored field) returns the pre-flush
    stale value until `flush_model(['name', 'state'])` is called after `super().action_post()`.

13. **`orgInvcNo` is always `0` for `pchsSttsCd: "02"` purchases** — it is only non-zero for
    cancellations/refunds referencing a prior submission. Never populate it from `self.ref`.

14. **`rcptTyCd` in purchase submissions must be from the Purchase Receipt Type table** — valid
    values are only `"P"` and `"R"`. Never copy this field from an RRA fetch response, which
    carries the supplier's `rcptTyCd` from the Sales Receipt Type table.

15. **Terminal RRA rejections roll back; transient failures never do.** A deterministic,
    user-fixable rejection (881-884 purchase code, 924 duplicate invoice number) is the only
    thing allowed to raise from `_dispatch_item(raise_user_errors=True)` and unwind a confirm
    action. Anything else (VSDC offline, server error, unknown response) must be caught, marked
    failed, and left for the cron — never let a connectivity blip block a legitimate sale. When
    adding a new error code to this terminal set, update `_mark_failed` (immediate `dead`, not a
    wasted retry) and the `_dispatch_item` raise branch together — never just one.

16. **A document's own counter-assigned invoice/receipt number field is never reused as a
    different counter's storage.** `last_sale_rcpt_no` is VSDC-*assigned* (comes back in the
    response) and is deliberately excluded from `_next_ebm_counter`'s `GREATEST()` pool. Writing
    a CIS-generated number into it (instead of `last_sale_invc_no`) silently breaks the pool for
    every caller that shares it — this caused the 924 collision in Decision 45/46.

17. **A remote call and the local write that depends on its result commit independently when
    they're for different RRA endpoints.** The sale's own RRA call and its triggered
    stock_io/stock_master RRA calls must not share one outer transaction — each commits the
    moment its own call succeeds (see Decision 47). Within one endpoint's own retry chain
    (stock_io → stock_master), nested savepoints remain fine; it's bundling *different* remote
    calls into one uncommitted unit that's the risk.

18. **A queue item going `dead` must call `_notify_dead()`.** Never add a new "mark dead" branch
    to `_mark_failed` without it — a permanently failed submission is a compliance divergence
    between Odoo and RRA, not just a row to leave for someone to notice on the dashboard.

19. **Never assume `ebm.stock.line.picking_id` is populated at the moment a queue item
    dispatches.** It's set by `_enqueue_purchase_stock_io` without a `picking_id`, and only
    backfilled by a later recovery pass — dispatch can (and for fresh imports, does) happen
    before that backfill runs. To resolve the receipt picking reliably, go through
    `sl.move_id._get_purchase_order().picking_ids` instead of trusting the field directly (see
    Decision 50).

20. **A CSS override of a core Odoo style must match or exceed the core selector's
    specificity, not just add `!important`.** When two rules both have `!important`, the more
    specific selector wins regardless of source order or how many `!important`s are stacked.
    Before overriding a core style, find the actual selector core uses (inspect the real
    render target — POS receipts print through an offscreen `render_service.js` container, not
    the live screen DOM) and write a selector at least as specific (see Decision 51).

---

## SECTION 6: FILE MAP (Where to Find Things)

```
rra_ebm_connector/
├── models/
│   ├── ebm_queue.py          ← Queue engine, advisory lock, _write_back_to_source,
│   │                            _update_ebm_shadow_qty, get_dashboard_data
│   ├── ebm_stock_line.py     ← Per-product synthetic movement tracker, delta fields
│   ├── account_move.py       ← Invoice EBM lifecycle, _enqueue_synthetic_stock_io/refund_io,
│   │                            _trigger_purchase_ebm, _enqueue_purchase_stock_io,
│   │                            action_confirm_ebm_purchase (savePurchases)
│   ├── pos_order.py          ← POS EBM lifecycle, _enqueue_synthetic_stock_io/refund_io,
│   │                            process_ebm_sync (called from POS JS after payment)
│   ├── purchase_order.py     ← PO hub: ebm_purchase_inbox_id, ebm_import_inbox_id fields
│   ├── product_template.py   ← ebm_rsd_qty shadow field, item registration, stock init
│   ├── stock_picking.py      ← _action_done hook, outgoing suppression, receipt gate,
│   │                            delivery gate, picking link
│   ├── res_partner.py        ← check_tin_with_rra global utility
│   ├── res_company.py        ← Company EBM settings, VSDC client factory, heartbeat
│   └── sale_order.py         ← SO reconciliation fields, ebm_stock_line smart button
├── vsdc_client.py            ← VSDC REST client, endpoint paths, get_customer_by_tin
├── static/src/js/
│   ├── pos_ebm.js            ← OWL patch on OrderPaymentValidation.prototype:
│   │                            validateOrder (refund reason + purchase code gates),
│   │                            afterOrderValidation (persistence, VSDC signing),
│   │                            openRefundReasonDialog, openReceiptTypeDialog,
│   │                            PosStore patch (VSDC heartbeat polling)
│   └── ebm_dashboard.js      ← Dashboard OWL component, stock divergence navigation
├── static/src/xml/
│   ├── pos_receipt.xml       ← POS receipt template (SDC section, QR, tax breakdown)
│   └── ebm_dashboard.xml     ← Dashboard template (KPI cards, company table, stock sections)
└── views/
    ├── ebm_stock_line_views.xml      ← List/form for ebm.stock.line
    ├── pos_order_views.xml           ← POS order form: EBM Stock button + tab
    └── purchase_order_views.xml      ← PO form: EBM/RRA tab (hidden when no inbox linked)
```

---

### Decision 31: EBM Shadow Stock Wizard Is Local-Only — No VSDC Ping

**Context:** The physical stock count and `ebm_rsd_qty` (the shadow qty Odoo tracks as what RRA
believes we have) can drift over time due to rounding, delayed syncs, or informal adjustments.
A wizard was built to let operators reconcile the two.

**Problem:** Initial implementation sent the adjustment through the VSDC queue as a `stockIO`,
which told RRA about a correction it didn't need to know about. The wizard was for Odoo's internal
ledger only.

**Decision:** The wizard applies directly to `ebm_rsd_qty` on `product.template` with no queue
entry and no VSDC call whatsoever. This is purely an Odoo-side reconciliation tool. If a real
stock discrepancy needs to be reported to RRA, the operator uses the standard Odoo Inventory
Adjustment (which routes through `stock.move` → `stockIO` → RRA).

**Implementation:**
- `wizard/ebm_stock_adjustment_wizard.py` — `_apply_local_adjustment()` writes directly to
  `ebm_rsd_qty` and `ebm_rsd_initialized`. No queue creation, no `_enqueue_*` call.
- View label: "Apply Local Adjustment". Alert text: "Local reconciliation only — no data is
  sent to RRA."

---

### Decision 32: Shadow Adjustment Is Blocked When Pending Moves Exist

**Context:** The gap between physical stock and `ebm_rsd_qty` is often explained by in-flight
stock moves (confirmed transfers not yet validated). Adjusting the shadow while those moves
are pending would corrupt `ebm_rsd_qty` — when the moves validate later, the shadow would be
updated again, double-counting the gap.

**Decision:** Before allowing a shadow adjustment for a product, count its unvalidated stock moves
(`state in confirmed/assigned/waiting/partially_available`). If any exist:
- The line is auto-unchecked in the wizard.
- The `adjustment_qty` and `include` fields are locked (read-only).
- Attempting to confirm via `action_confirm()` raises `UserError` listing the blocked products.

The operator must validate or cancel those moves first, then reopen the wizard.

**Implementation:** `wizard/ebm_stock_adjustment_wizard.py` — `default_get()` counts pending
moves per product and sets `pending_move_count`. `action_confirm()` hard-blocks any line with
`pending_move_count > 0`. View uses `decoration-warning` on those rows.

---

### Decision 33: Unmatched Stock Line Count Excludes Standalone Adjustments

**Context:** The dashboard "Unmatched EBM Stock Movements" count showed standalone shadow
adjustments (type `'06'`/`'16'`, no `move_id`) as unmatched — they had `has_physical_move=False`
and no `pos_order_id`, so they matched the original filter. But a shadow-only adjustment by
definition has no physical move to ever match, so it would stale forever.

**Decision:** The unmatched rule is:
```
vsdc_confirmed=True AND has_physical_move=False AND pos_order_id=False
AND (sar_ty_cd NOT IN ['06','12','13','16'] OR move_id IS NOT NULL)
```

The `OR move_id IS NOT NULL` clause preserves informal purchases (`sar_ty_cd='06'` with a
linked bill) as unmatched, because those DO have a physical receipt expected. Pure standalone
adjustments (`sar_ty_cd IN ['06','16']` and `move_id=False`) are excluded.

**Files:** `models/ebm_queue.py` (`get_dashboard_data`) and
`static/src/js/ebm_dashboard.js` (`openUnmatchedStockLines` domain).

---

### Decision 34: Normal Inventory Adjustment Must Update Shadow Stock After VSDC Confirmation

**Context:** When an operator uses Odoo's standard Inventory Adjustment (not the shadow wizard),
it creates a `stock.move` which is intercepted and sent to VSDC as a `stockIO` (type `'06'`
adj-in or `'16'` adj-out). The VSDC write-back (`_write_back_to_source`) set `ebm_status='sent'`
and enqueued `stockMaster`, but never updated `ebm_rsd_qty`. So the physical stock changed,
the VSDC ledger changed, but Odoo's shadow copy stayed stale.

**Decision:** After confirming a `stock_move_id`-based `stockIO` in `_write_back_to_source`,
call `_update_shadow_qty_for_adjustment()` which reads `sar_ty_cd` and `qty` from the queue's
payload and applies the signed delta to `ebm_rsd_qty` under the advisory lock.

**Implementation:** `models/ebm_queue.py` — `_update_shadow_qty_for_adjustment()` and the call
site in `_write_back_to_source`, `stock_move_id` branch.

---

### Decision 35: Purchase Tax Convention Is Inclusive, Not Exclusive

**Context:** An earlier analysis suggested the purchase `stockIO` was using tax-exclusive
calculations while sales used inclusive. This was flagged as a potential bug.

**Decision:** No change needed. Verification against actual RRA purchase inbox data from multiple
suppliers confirmed that all purchases on this company's RRA account use inclusive convention:
`totAmt = taxblAmt` (the price already includes VAT) and `taxAmt = taxblAmt × 18/118`. The
code at `account_move.py` lines 1076-1077 already implements this:
```python
tax_amt = (taxbl_amt * ebm_rate_d / Decimal('118')).quantize(...)
tot_amt = taxbl_amt
```
This is correct for an inclusive-pricing company (`ebm_price_type = 'inclusive'`).

---

### Decision 36: Non-Service EBM Product Type Requires Inventory Tracking (Storable)

**Context:** A product with EBM type "Finished Product" or "Raw Material" but Odoo type
"Consumable" (`type='consu'`) passes the `is_storable` check as `False`, causing `_enqueue_purchase_stock_io` and `_enqueue_synthetic_stock_io` to silently skip it — no stockIO,
no stockMaster, no shadow update.

**Decision:** Any product whose EBM type is not Service (code `'3'`) must have `type='product'`
(storable) in Odoo. This is enforced at three levels:

1. **`@api.onchange('ebm_item_ty_id')`** — sets `type='product'` immediately in the form
   when a physical EBM type is chosen, with a warning toast.
2. **`@api.onchange('type')`** — reverts `type` back to `'product'` if the user tries to
   change it while a physical EBM type is set, with a blocking warning.
3. **`@api.constrains('type', 'ebm_item_ty_id')`** — ORM-level constraint that raises
   `ValidationError` on any `write()`/`create()` that violates the rule, regardless of
   caller (UI, script, or RPC).
4. **`_coerce_type_from_ebm_item_ty()`** in `write()`/`create()` — silently auto-corrects
   `type` to `'product'` when `ebm_item_ty_id` is set programmatically and `type` is not
   explicitly provided.

The inverse (Service EBM type → allow non-storable) is also enforced: setting EBM type to
Service allows `type='service'`.

**Files:** `models/product_template.py`

---

### Decision 37: `savePurchases` Supplier Data Must Come From the RRA Inbox, Not the Odoo Partner

**Context:** `savePurchases` requires `spplrTin` and `spplrNm` — the seller's TIN and name.
These were read from `self.partner_id.vat` and `self.partner_id.name` on the vendor bill.
This is fragile: the Odoo partner might not exist, might have an incorrect TIN, or might be
a generic placeholder created just to satisfy the PO requirement.

**Decision:** When a `purchase_inbox` is linked to the bill (via `po.ebm_purchase_inbox_id`),
use `purchase_inbox.spplr_tin` and `purchase_inbox.spplr_nm` as the authoritative supplier
identity. These values came directly from the seller's own VSDC submission to RRA and are
exactly what RRA has on record. Fall back to `partner_id.vat`/`partner_id.name` only for
informal/manual purchases with no inbox link.

**Files:** `models/account_move.py` — `action_confirm_ebm_purchase()`, payload construction
(lines ~980-982).

---

### Decision 38: Receive Wizard Vendor Is Optional — Auto-Resolved From Inbox

**Context:** The "Receive & Match" wizard required the operator to select an Odoo vendor before
creating the PO. If the supplier's TIN didn't match any Odoo contact (common for new or
foreign suppliers), the wizard blocked with a `UserError`.

**Decision:** Vendor selection is optional. `_resolve_vendor()` implements a priority chain:
1. Wizard `partner_id` if explicitly selected.
2. Odoo contact found by matching `purchase_inbox.spplr_tin` against `res.partner.vat`.
3. Auto-create a minimal supplier contact from `spplr_nm`/`spplr_tin` so the PO can proceed.

The PO and bill still receive a real `partner_id` (Odoo requires one), but the `savePurchases`
payload always uses the inbox's `spplr_tin`/`spplr_nm` (Decision 37), so the auto-created
contact is only a structural requirement, not the source of truth for RRA.

**Files:** `wizard/ebm_receive_wizard.py` — `_resolve_vendor()`, `_create_po_receipt()`

---

### Decision 39: A4 Receipt Fixes — TIN Display and POS Print Width

**Context:** Three bugs were found in receipt output:

1. **`Client TIN: null`** — when a customer has no valid TIN, the template rendered the
   Python/JS `None`/`null` string literally instead of hiding the line.

2. **`&nbsp;` as literal text** — in the A4 QWeb template, `&amp;nbsp;` in XML becomes
   `&nbsp;` in the text node, which QWeb then escapes again to `&amp;nbsp;` in HTML output,
   rendering as literal `&nbsp;` text on the PDF.

3. **POS A4 constrained to thermal width** — the POS A4 receipt sets `.pos-receipt { width:
   210mm }` in CSS, but without `@media print { @page { size: A4; } }`, the browser's print
   dialog uses its own page size. The 210mm content overflowed the narrow page and was clipped.

**Fixes:**
- Both backend (`report_ebm_receipt.xml`) and POS (`pos_receipt.xml`) A4 templates: hide the
  Client TIN line entirely with `t-if`/`t-if` when no valid TIN rather than printing `'null'`.
- Backend template: replace `&amp;nbsp;&amp;nbsp;` with `&#160;&#160;` (numeric character
  reference resolves to the actual U+00A0 character, bypasses the double-escaping).
- POS template: added `@media print { @page { size: A4 portrait; margin: 10mm; } }` inside
  the `<style>` block when `getEbmPaperSize() == 'A4'`, and overrides `.pos-receipt` font to
  Arial for the formal A4 layout.

**Files:** `views/report_ebm_receipt.xml`, `static/src/xml/pos_receipt.xml`

---

### Decision 40: Purchase and Import Payloads Use Tax-Exclusive Prices

**Problem:** `ebm_registered_price` (from `product.list_price`) is the retail price **inclusive
of tax**. Sales receipts use an inclusive convention: `prc` already contains the tax and
`taxAmt = prc × rate / (100 + rate)`. Purchase and import receipts use an **exclusive**
convention: `prc` is the net base and `taxAmt = prc × rate / 100`. Using the inclusive price
directly in purchase payloads embedded the tax in `prc` and then also added it as `taxAmt` —
effectively taxing the tax.

**Decision:** Convert `prc_incl` to `prc_excl` before building any purchase or import payload:
```python
prc_d = prc_incl / (1 + rate / 100)
```
Both `action_confirm_ebm_purchase` (savePurchases) and `_enqueue_purchase_stock_io`
(saveStockItems) apply this conversion.

**Why not store a separate exclusive price?** `ebm_registered_price` is the canonical B2C price
entered once by the operator. Deriving the exclusive price at build time keeps the product form
simple — the conversion is deterministic and reversible.

**Files:** `models/account_move.py`

---

### Decision 41: Informal Purchases Are `saveStockItems(06)` Only — No `savePurchases`

**Problem:** An informal vendor bill (no RRA purchase inbox linked) triggers stock movement
reporting to VSDC. Early development mistakenly added `savePurchases` to the informal path.

**Decision:** Informal purchases call `_enqueue_purchase_stock_io('06')` and nothing else. No
`savePurchases`, no `updateImportItems`.

**Why:** Informal suppliers are not EBM-registered businesses. RRA has no purchase-side record
to correlate against — `savePurchases` would reference a supplier TIN that exists nowhere in
RRA's system. The spec reserves `sarTyCd=06` specifically for purchases from non-registered
suppliers where only the inventory movement needs to be reported.

**Contrast with formal purchases:** Formal (RRA inbox-linked) bills call `savePurchases` first,
then `saveStockItems(02)`. The inbox provides the `spplrTin` and `orgInvcNo` that tie the two
VSDC calls together.

**Files:** `models/account_move.py` (`_trigger_purchase_ebm`)

---

### Decision 42: `rsdQty` Shadow Stock Updated Once — After VSDC Confirms

**Problem (discovered 2026-06-22):** After a purchase bill was posted, `rsdQty` in
`saveStockMaster` was double the purchased quantity. Root cause: two independent code paths
both incremented `ebm_rsd_qty`:
1. `_enqueue_purchase_stock_io` updated it eagerly at enqueue time.
2. `_update_ebm_shadow_qty()` updated it again when VSDC confirmed the `stock_io`.

**Decision:** Remove the eager update entirely. `ebm_rsd_qty` is **only** written by
`_update_ebm_shadow_qty()` after VSDC confirms. The `ebm.stock.line` records created at enqueue
time carry the correct `qty`; they are the authoritative source for the delayed update.

**Why the eager update existed:** It was originally added so that `saveStockMaster` (fired
immediately after `saveStockItems`) would see the freshly updated qty. But `_write_back_to_source`
already calls `_update_ebm_shadow_qty()` first, then `_enqueue_stock_master_for_invoice()`. The
eager update was redundant and harmful.

**Files:** `models/account_move.py`, `models/ebm_queue.py`

---

### Decision 43: Informal Purchase Seed Uses `qty_available` Directly, Not `qty_available - sl.qty`

**Problem (discovered 2026-06-22):** After fixing the doubling, informal purchases reported
`rsdQty: 0.0`. The seed formula for an uninitialized product was:
```python
base = product.qty_available - sl.qty
new_rsd = base + sl.qty   # = qty_available
```
This formula is correct for **formal** purchases and sales where the physical movement has
already completed and `qty_available` reflects the post-movement state. It breaks for
**informal** purchases (06) because there is no receipt picking — `qty_available` is the
pre-purchase level:
```
qty_available = 0, sl.qty = 4
base = 0 - 4 = -4
new_rsd = -4 + 4 = 0   ← wrong
```

**Decision:** Branch on `sar_ty_cd` in the uninitialized seed path:
- `sar_ty_cd == '06'`: `base = qty_available` (goods not yet in Odoo — use current stock as-is)
- All others: `base = qty_available - sl.qty` (goods already moved — back out the qty to get pre-movement base)

**General invariant:** For the initialized case (`ebm_rsd_initialized = True`), the formula is
always `base = ebm_rsd_qty` regardless of `sar_ty_cd`. The branch only matters when seeding
from scratch.

**Files:** `models/ebm_queue.py` (`_update_ebm_shadow_qty`)

---

### Decision 44: Reset Fetch Date Wizard Is Shell-Only

**Problem:** The "Reset EBM Fetch Date" wizard appeared in the company settings page. Operators
were confused by the UTC timestamps and occasionally triggered resets accidentally. The wizards
displayed stored UTC datetimes without converting to local time, which looked wrong compared to
the Rwanda local time sent in actual API requests.

**Decision:** Remove all four Reset buttons from the Company settings UI. The wizard models and
views remain in the codebase for Odoo shell access. If a fetch cursor genuinely needs manual
adjustment it requires developer access by design.

**Why shell-only:** The fetch cursors are debugging / disaster-recovery tools. Exposing them in
the UI creates a footgun. The dashboard already shows the cursor values read-only for monitoring.

**Files:** `views/res_company_views.xml`

---

### Decision 45: RRA Code 924 (Duplicate Invoice Number) Is Terminal, Like 881-884

**Context:** A 924 rejection ("Invoice number already exists") means the CIS-side counter is out
of sync with RRA — retrying the identical payload will fail identically forever. Before this,
924 wasn't even a recognized code; it fell into the generic transient-retry path.

**Decision:** Added `'924'` to `EBM_RESPONSE_CODES` and a new `extract_duplicate_invoice_error()`
in `vsdc_client.py`, mirroring `extract_purchase_code_error()` exactly (same `[924]`
bracket-matching regex). `_mark_failed` marks it `dead` immediately (no wasted retry cycles).

**Revised (same day):** `_dispatch_item(raise_user_errors=True)` initially raised a `UserError`
for 924, same as the 881-884 branch. That was wrong for this specific code: by the time a sales
invoice's dispatch runs, `super().action_post()` has already executed, so a raised exception rolls
back the *entire* posting — the move never reaches `posted`+`ebm_status='error'`, which is exactly
the state the existing `action_release_ebm_invoice_no()` button requires to render. The error
message told the user to click a button that could never appear. Purchase-code rejections (881-884)
don't have this problem — there, rolling back is the *intended* outcome (re-open the purchase-code
wizard with nothing committed). 924 needed a different shape: `_dispatch_item` no longer raises
for it at all; callers check the result instead. `account_move.action_post()` returns a new
`ebm.invoice.number.conflict.wizard` (button: "Take Next Invoice Number" — releases the stale
number via the same mechanism as `action_release_ebm_invoice_no` and resubmits immediately). POS's
`write()` block has no backend-wizard equivalent to pop up mid-payment, so it self-heals instead:
release the number, retry the dispatch once, transparently, and only raise if the retry also fails.

**Why not just let it retry with backoff like everything else:** A backoff retry only helps for
genuinely transient conditions (VSDC restarting, a network blip). A duplicate-invoice-number
rejection is deterministic — the payload is frozen with the stale `invcNo` baked in, so every
retry replays the exact same doomed request. Burning through `MAX_RETRIES` on it only delays
surfacing a problem that needs a human (or, for POS, one automatic retry) to release the number.

**Files:** `vsdc_client.py`, `models/ebm_queue.py`, `models/pos_order.py`, `models/account_move.py`,
`wizard/ebm_invoice_number_conflict_wizard.py`

---

### Decision 46: All Backend Sales Invoices Dispatch Synchronously on Confirm, Not Just B2B

**Context:** Earlier in this session, B2B invoices (which carry a customer-supplied purchase
code only RRA can validate) were made to dispatch synchronously and roll back `action_post()` on
a terminal purchase-code rejection — invalid code in, dialog re-opens, nothing posted. B2C
invoices still used the older `_schedule_postcommit_dispatch` path: confirm immediately, dispatch
to RRA after commit, never roll back regardless of why RRA rejected it.

**Problem with leaving B2C as-is:** A real production incident (Decision 45's collision) hit a
non-B2B invoice. It posted in Odoo, RRA rejected the stock_io/sale call, and the only trace was
`ebm_last_error` — discoverable only by deliberately checking the invoice.

**Decision:** Removed the B2B/B2C branch entirely. Every `out_invoice`/`out_refund` now calls
`queue_item._dispatch_item(raise_user_errors=True)` synchronously. No new logic was needed in
`_dispatch_item` itself — it already only raises for 881-884/924 (deterministic, user-fixable)
and silently falls through to the cron for everything else (VSDC offline, server error). The
existing `_check_vsdc_reachable()` pre-flight health check, run before `super().action_post()`,
already blocks on pure unreachability; this only adds the second layer — catching rejections that
happen *after* VSDC answers but the submission itself is invalid.

**Trade-off accepted:** every invoice confirmation now waits for the full `save_sale` round-trip,
not just the health check, before the Confirm button returns. There's no way to keep the
rollback-on-terminal-rejection guarantee without this — it was accepted deliberately, not missed.

**Files:** `models/account_move.py`

---

### Decision 47: Stock Movement Dispatch Must Commit Independently From Its Parent Sale

**Context:** `_write_back_to_source` (called right after a sale's RRA call succeeds) used to
call `pos_order._enqueue_synthetic_stock_io()`/`_enqueue_synthetic_stock_refund_io()` inline —
same cursor, same outer transaction as the sale's own dispatch. The stock call was only
`self.env.cr.savepoint()`-wrapped (protects against one SQL error poisoning the other), not
commit-isolated. Nothing actually persists to disk until the *outer* transaction's final commit.

**Problem:** A crash between RRA confirming a call (sale or stock) and that outer commit would
lose the local record of *both*, even though RRA might already have accepted one or both — a
retry afterward would resend already-accepted calls, risking a fresh duplicate-record rejection
from RRA (the same failure class as Decision 45, self-inflicted by transaction bundling).

**Decision:** Added `pos.order._enqueue_synthetic_stock_postcommit()`, which registers a callback
via `self.env.cr.postcommit.add(...)` that opens a **new cursor**
(`self.env.registry.cursor()`) when it runs, re-browses the order, and calls the same
`_enqueue_synthetic_stock_io()`/`_enqueue_synthetic_stock_refund_io()` methods there — same
pattern `account_move.py`'s `_schedule_postcommit_dispatch` already uses. `_write_back_to_source`
now calls this scheduler instead of the methods directly. The sale's transaction commits on its
own; the stock movement's dispatch (still using its existing internal `_try_dispatch_now`
savepoints for stock_io→stock_master chaining) runs immediately after, in a transaction of its
own.

**Scope:** Only the POS sale→stock trigger point moved. `stock_master` stays nested inside
`stock_io`'s transaction via savepoints (not also split into its own cursor) — the existing
try/except discipline around that chain was verified intact; revisit only if it actually breaks.
The equivalent backend-invoice chain (`account_move.py`'s `_enqueue_synthetic_stock_io` call
inside `_write_back_to_source`) was **not** touched — it's a separate decision if needed.

**Files:** `models/pos_order.py`, `models/ebm_queue.py`

---

### Decision 48: Dead Queue Items Push a Notification, Not Just a Dashboard Count

**Context:** The cron's own docstring claimed "after MAX_RETRIES → status='dead' → alert sent."
Grepping `ebm_queue.py` and `ebm_log.py` for `mail.activity`/`message_post`/`mail.mail` found
nothing — the claim was aspirational, not implemented. A dead item (a permanent compliance
divergence between Odoo and RRA) was only visible by pulling up the dashboard and noticing the
count.

**Decision:** `ebm.queue` now inherits `mail.thread`/`mail.activity.mixin` (neither
`res.company` nor `stock.move` support these by default, which is why the target is the queue
record itself, not always the linked document). A new `_notify_dead(reason)` helper — called from
every "mark dead" branch in `_mark_failed` (881-884, the new 924 branch, and the MAX_RETRIES
branch) — always posts to the queue record's chatter, additionally posts to the linked document
(`move_id`/`pos_order_id`/`picking_id`) when one exists, and schedules a
`mail.mail_activity_data_todo` activity on `company.ebm_alert_user_id` if one is configured. New
optional field `res.company.ebm_alert_user_id`, exposed in Settings.

**Why post on the queue record instead of only the document:** `res.company` and `stock.move`
don't inherit the mail mixins, so a generic "post on whichever document is linked, or the
company" fallback would silently no-op for `stock_master` items (which have no document link by
design — see the comment in `_enqueue_stock_master_for_pos`/`_enqueue_stock_master_for_invoice`
about avoiding unique-index conflicts) and would always fail for stock-adjustment items linked
only to a `stock.move`. The queue record is guaranteed to work for every operation type and
already carries the retry history and payload for context.

**Files:** `models/ebm_queue.py`, `models/res_company.py`, `models/res_config_settings.py`,
`views/res_config_settings_views.xml`

---

### Decision 49: POS Outgoing Pickings Go Through the Same EBM Gate as Backend Deliveries

**Context:** `stock_picking.py`'s `_action_done()` already blocks validating a backend outgoing
delivery until its invoice is RRA-confirmed (`ebm_status == 'sent'`). POS-linked pickings were
explicitly exempted with the comment "EBM is handled directly by the POS order sync" — true for
the *sale*, but nothing actually checked the *picking* against it.

**Decision:** Added a sibling gate: for an outgoing picking with `pos_order_id` set (and
`ebm_allow_delivery_without_invoice` off), require `pos_order_id.ebm_status == 'sent'` before
validating, mirroring the existing SO/invoice gate's `UserError` shape.

**Why this is safe to add without disrupting working code:** Traced the actual call order in
core Odoo: `pos.order._process_saved_order()` calls `action_pos_order_paid()` (which triggers this
addon's blocking `write()` check on `'paid'`) *before* `_create_order_picking()` (which validates
the picking immediately via `_action_done()`). So by the time a POS picking ever reaches this new
check in the live flow, `ebm_status == 'sent'` is already guaranteed. Confirmed against real
data, not just the code path: every `done` POS picking in production already has
`ebm_status='sent'` on its order. This is a structural parity fix protecting a future or manual
code path, not a fix for an observed failure.

**Files:** `models/stock_picking.py`

---

### Decision 50: Resolve the Receipt Picking via the Move's Purchase Order, Not `ebm.stock.line.picking_id`

**Context:** The seed formula in `_update_ebm_shadow_qty()` (Decision 43) needs to know
whether the receipt picking has *already* been validated at the moment it reads
`qty_available`, to decide whether to back the quantity out of the base. The first attempt
checked `sl.picking_id.state == 'done'`. This passed every replay run against existing
production data, because by the time anyone re-tested, the backfill pass had already
populated `picking_id` on those rows. It still doubled `rsdQty` on the next *new* import
(PORODO Kit), because `_enqueue_purchase_stock_io` creates the `ebm.stock.line` with only
`ref`/`product_id`/`qty`/`sar_ty_cd`/`move_id` set — no `picking_id` — and dispatches it via
`_try_dispatch_now()` two lines later in the *same* transaction. `picking_id` is only filled
in afterward by a separate recovery pass. So at the exact instant the seed code needs the
answer, `sl.picking_id` is reliably empty for every fresh import, and the check silently fell
through to the wrong branch every time.

**Decision:** Added `_stock_line_receipt_done(sl)` (static helper on `ebm.queue`): if
`sl.picking_id` is set, use its `state` as before (cheap path, still correct once backfilled).
If it's empty, resolve the picking through `sl.move_id._get_purchase_order().picking_ids`
(incoming type) instead — the PO link exists from the moment the stock line is created, so
this path doesn't depend on a backfill that hasn't run yet.

**Verification:** Reproduced the bug first — forced `picking_id` empty in a rolled-back shell
replay against the real PORODO Kit data and confirmed the old code still doubled (56000
instead of 28000). Applied the fix in the same rolled-back session and confirmed it produced
28000. Then verified live in production after a restart: a fresh import of the same product
landed `ebm_rsd_qty = 28000`, `rsdQty: 28000` accepted by RRA.

**General lesson:** Don't trust a field name like `picking_id` to mean "populated as of this
line's creation" just because it's set elsewhere in the model — check the actual write order
within the same enqueue method, not just whether the field exists on the model.

**Files:** `models/ebm_queue.py` (`_update_ebm_shadow_qty`, `_stock_line_receipt_done`)

---

### Decision 51: POS Receipt Visual Parity — A4 Print Width and Font Family

**Context:** Two cosmetic gaps between the POS receipt and the backend invoice/receipt,
the first of which had survived several prior fix attempts:

1. **A4 print width clipped to thermal size.** The POS A4 template already set
   `.pos-receipt { width: 210mm }` (Decision 39) and printed through a working `@page` rule,
   but rendered at thermal width anyway. Traced the actual print DOM (not the live
   `.pos-content` screen, which is a red herring): `printer_service.js` renders into an
   offscreen `render_service.js` container (`.render-container-parent` / `.render-container`),
   and core Odoo's own `point_of_sale/.../receipt_screen.scss` sets
   `.render-container .pos-receipt { width: 266px !important; }` — a 2-class selector. The
   addon's override was `.pos-receipt { width: 210mm !important; }` — 1 class. CSS resolves
   `!important` ties by specificity, not stylesheet load order, so core's rule always won
   regardless of the value or how many `!important`s were piled on the addon's side. This is
   why prior sessions aimed at the same bug failed — they kept changing the *value*, never the
   *selector specificity*.
2. **Font mismatch.** POS receipts rendered in `'Courier New', Courier, monospace`; the
   backend invoice/receipt uses Arial. No technical reason for the difference — just drift.

**Decision:**
- Added `html .render-container .pos-receipt { width: 190mm !important; max-width: none
  !important; font-size: 13px !important; }` inside the existing A4-only `@media print` block
  — matching core's selector depth (2 classes plus a tag) so the addon's rule wins the
  specificity comparison outright instead of relying on source order.
- Changed `.pos-receipt`'s base `font-family` from the monospace stack to `Arial, sans-serif`,
  matching the backend invoice.

**Files:** `static/src/xml/pos_receipt.xml`

---

*Last updated: 2026-06-26 — v3.1.20*
