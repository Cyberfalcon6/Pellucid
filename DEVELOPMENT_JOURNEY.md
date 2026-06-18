# Pellucid EBM Connector — Development Journey

---

## SECTION 1: MODULE IDENTITY (Read This First)

> **This section exists so that any developer or AI assistant dropped into a new session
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
- **Current version**: 3.1.5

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
1. `_enqueue_synthetic_stock_io` creates `ebm.stock.line` records at enqueue time (one per
   storable product line) with `vsdc_confirmed=False`.
2. When VSDC confirms the `stock_io` queue item, `_update_ebm_shadow_qty()` runs **inside the
   advisory lock** (serialised). For each stock line:
   ```python
   base = tmpl.ebm_rsd_qty if tmpl.ebm_rsd_qty >= 0 else product.qty_available  # seed on first run
   new_rsd = base + sl.qty   # qty is signed: negative = outgoing, positive = incoming
   tmpl.ebm_rsd_qty = new_rsd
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

*Last updated: 2026-06-17 — v3.1.4*
