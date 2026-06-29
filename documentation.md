# Pellucid EBM Connector Documentation

## Overview

`rra_ebm_connector` is an Odoo 19 addon that integrates Rwanda Revenue Authority (RRA) EBM 2.1 with Odoo accounting, inventory, and POS workflows. It supports multi-company VSDC connectivity, queue-based EBM submission, compliance validations, receipt templating, and monitoring.

**Important:** This module implements the EBM spec as documented, but some real-world scenarios (informal purchasing, mixed-source inventory) require explicit RRA guidance. See **[RRA Clarification Questions](docs/RRA_CLARIFICATION_QUESTIONS.md)** for open questions that affect purchasing policy.

## Purpose

The module is built to:
- Submit sales invoices, purchase bills, stock transfers, stock scraps, and POS orders to a local VSDC bridge.
- Maintain audit-safe EBM queue records and retry failed submissions.
- Provide configurable default receipt types and optional user prompt before auto-submit.
- Enforce B2B purchase code requirements and stock availability rules before document confirmation.
- Submit synthetic Stock IO and Stock Master to RRA at the fiscal event (invoice/POS confirmation),
  not at physical delivery, to match EBM 2.1 spec.
- Track the per-product EBM shadow quantity (`ebm_rsd_qty`) so `rsdQty` in StockMaster payloads
  decrements correctly across consecutive sales without waiting for physical deliveries.
- Record each synthetic stock movement as an `ebm.stock.line` with links to source document and
  physical picking, and expose the delta between what was reported to RRA vs what was physically
  delivered.
- Provide EBM notice tracking, dashboard metrics, and report generation.

## Dependencies

Required Odoo modules:
- `base`
- `account`
- `stock`
- `point_of_sale`
- `purchase`
- `web`

## Major Features

### EBM Connection & Initialization
- Company-level EBM configuration through `res.company` and `res.config.settings`.
- Configuration fields include:
  - `ebm_enabled`
  - `ebm_tin`
  - `ebm_vsdc_url`
  - `ebm_branch_id`
  - `ebm_device_serial`
  - `ebm_environment`
  - `ebm_price_type`
  - `ebm_training_mode`
  - `ebm_default_sales_ty_cd`
  - `ebm_ask_sales_ty_before_submit`
  - `ebm_alert_user_id` — gets a To-Do activity when a queue item permanently fails
- VSDC health checks and heartbeat support.
- VSDC client factory via `ResCompany._get_vsdc_client()`.

### Queue-Based EBM Submission
- All EBM-bound documents are enqueued in `ebm.queue` with safe concurrency control.
- `ebm.queue` is implemented with PostgreSQL partial unique indexes and advisory locks
  (`pg_try_advisory_xact_lock`).
- Submissions attempt **immediate dispatch** (`_try_dispatch_now`) in a savepoint; the cron job
  is a fallback, not the primary path.
- Queue states include `pending`, `processing`, `sent`, `retry`, `dead`, and `cancelled`.
- Purchase-code rejections (RRA codes 881–884) and duplicate-invoice-number rejections (RRA
  code 924) are **terminal**: the queue item is marked `dead` immediately with no retry, and a
  `UserError` is raised to the user when dispatched synchronously. Everything else (VSDC offline,
  server error, unknown response) is treated as transient and left for the cron to retry.
- Audit persistence is preserved by cancelling old queue entries instead of deleting them.
- `ebm.queue` inherits `mail.thread`/`mail.activity.mixin`. Any item that goes `dead` posts a
  chatter message (on the queue record and the linked document, when one exists) and, if the
  company has an **EBM Alert Responsible** user configured (`ebm_alert_user_id`), schedules them
  a To-Do activity — so a permanent failure is pushed to a human, not just visible as a dashboard
  count someone has to go look at.

### Sales Invoice / Customer Invoice Integration
- `account.move` is extended to support:
  - `ebm_status`
  - `ebm_last_error`
  - `ebm_rcpt_no`, `ebm_intrl_data`, `ebm_rcpt_sign`
  - `ebm_vsdc_rcpt_date`, `ebm_sdc_id`, `ebm_mrc_no`
  - `ebm_purchase_code`
  - `ebm_refund_reason`
  - `ebm_payment_method_id`
  - `ebm_payment_method`
  - `ebm_sales_ty_cd`
  - `ebm_queue_id`
  - `ebm_invoice_no`
  - `ebm_qr_url`
- Sales invoices can be auto-submitted to VSDC when confirmed, if enabled.
- Dispatch is always synchronous: `action_post()` waits for RRA's response before returning. A
  terminal rejection (881–884, 924) rolls back the entire confirmation — including the
  invoice-number counter, since nothing has committed yet — so the user can fix the cause (e.g.
  re-enter the purchase code) and confirm again. A transient failure (VSDC offline, server error)
  never rolls back anything; the invoice posts and the cron retries the submission.
- Optional prompt wizard for choosing receipt type before auto-submit: Normal / Proforma / Training.
- Default receipt type can be configured at the company level.
- Refunds use separate EBM refund receipt numbering and logic.

### POS Integration
- `pos.order` is extended to support EBM data fields and submission behavior.
- POS orders automatically enqueue to EBM when state transitions to `paid`, `done`, or `invoiced`.
- Full receipt signing is attempted in the same UX transaction where possible, so receipt data is available immediately.
- POS receipts are rendered through a custom XML receipt template in `static/src/xml/pos_receipt.xml`.
- **Synthetic Stock IO/Master**: fired at POS order confirmation, not at session close or delivery.
  Outgoing POS pickings are suppressed to avoid double-counting.
- **Transaction isolation:** the sale's own RRA call and the stock_io/stock_master calls it
  triggers commit in two independent transactions (`pos.order._enqueue_synthetic_stock_postcommit`),
  not one shared transaction. The sale's confirmation is durable before the stock movement's RRA
  call is even attempted.
- **Delivery gate parity:** an outgoing POS picking can only be validated once
  `pos_order.ebm_status == 'sent'`, the same rule backend deliveries already follow
  (see *Outgoing Delivery / Incoming Receipt Gate* below).
- **Visual parity with the backend invoice:** `.pos-receipt` uses Arial (was Courier New
  monospace). The A4-print override (`html .render-container .pos-receipt { width: 190mm
  !important; ... }`) matches core Odoo's own `.render-container .pos-receipt` selector depth —
  core's receipt screen stylesheet pins the receipt to 266px with the same specificity, so a
  lower-specificity override (e.g. a bare `.pos-receipt` rule) can never win regardless of
  `!important`.

### Outgoing Delivery / Incoming Receipt Gate
- `stock.picking._action_done()` blocks validating an **outgoing** delivery until its sale has a
  confirmed (`ebm_status == 'sent'`) invoice or POS order, and blocks an **incoming** receipt from
  a formal RRA purchase/import until the matching vendor bill is posted and RRA-confirmed.
- Company setting `ebm_allow_delivery_without_invoice` bypasses both directions of the gate, for
  businesses that need to decouple physical delivery from invoicing.
- For POS specifically, this gate is a no-op in the live flow by construction: `pos.order`'s
  `write()` already blocks the 'paid' transition itself until RRA confirms the sale (see
  *POS Integration*), and the picking is only created/validated afterward — so `ebm_status` is
  already `'sent'` by the time the picking reaches this check.

### Stock Availability Validation
- Sales invoices and POS receipts validate product availability before posting/confirmation.
- The module raises a blocking `UserError` if required quantity exceeds available stock for storable products.
- This ensures RRA compliance before any receipt is issued.

### Incoming Purchases & Imports (Pull-Based from RRA)

**Architecture:** RRA's EBM system is supplier-centric. Purchases flow pull-based:
1. Supplier submits their sale to RRA
2. RRA forwards to buyer's inbox (`ebm.purchase.inbox`)
3. Buyer confirms receipt in inbox → triggers stock receipt into Odoo
4. Buyer does NOT submit the purchase back to RRA (supplier already did)

**Models:**
- `ebm.purchase.inbox` — fetched from RRA via `get_purchases` endpoint; tracks supplier
  invoices sent to you. User can: confirm receipt (create GRN), convert to vendor bill, approve
  with RRA, reject.
- `ebm.import.inbox` — fetched from RRA via import endpoint; tracks customs import items.
  User can: receive into stock, create bill, approve/reject with RRA.

**Receive Wizard (`ebm.receive.wizard`):**
- When user clicks "Receive into Stock" from either inbox, a wizard guides product matching
  and receipt creation.
- Two flows: Lean (direct receipt) or PO Flow (creates purchase order first).
- Upon completion, the picking is linked to the inbox record via:
  - `stock.picking.ebm_purchase_inbox_id` (for purchases)
  - `stock.picking.ebm_import_inbox_id` (for imports)

**Non-RRA Stock (informal purchases):**
- Manual receipts created outside the wizard have no inbox link
- Stock updates in Odoo but does NOT trigger Stock IO to VSDC
- Useful for informal suppliers, street vendors, or internal adjustments
- Divergence between physical and shadow qty reflects informal sourcing (expected, auditable)

### B2B Purchase Code Enforcement
- The module can require a valid Purchase Code for business customers, controlled by `ebm_enforce_purchase_code`.
- On POS, the gate lives in `OrderPaymentValidation.validateOrder` — the universal hook that fires
  on both normal and restaurant fast-pay flows. Uses `order.getPartner()` (Odoo 19 camelCase API).
- If a B2B transaction is confirmed without a purchase code, a dialog (`EbmPurchaseCodeDialog`)
  prompts for it before the order is committed.
- **Refund auto-population:** For B2B refunds, the system looks up the original order via
  `refunded_orderline_id.order_id.ebm_purchase_code` and silently copies the code. The cashier is
  only prompted if the original order had no code.
- When RRA rejects a purchase code with an 88x error, the bad code is automatically cleared from
  the frontend (`order.ebm_purchase_code = null`) and synced to the server so the next payment
  attempt shows an empty dialog field rather than the rejected code.

### Refund Reason Collection
- POS refunds require an `EbmRefundReasonDialog` selection before the order is committed.
- The dialog runs inside `validateOrder` (before `super.validateOrder()`), so cancelling aborts
  the transaction cleanly without creating a server-side order record.
- Reason codes follow the RRA VSDC spec. Both the reason and any purchase code are persisted to
  the server via a single batched `orm.write` call in `afterOrderValidation` once the order has
  an integer server ID.

### EBM Shadow Stock (`ebm_rsd_qty` / `ebm_rsd_initialized`)
- Each storable product on `product.template` carries `ebm_rsd_qty` (Float, default `-1`) and
  `ebm_rsd_initialized` (Boolean, default `False`).
- `ebm_rsd_initialized = False` means "not yet seeded by the shadow system." The `-1` default on
  `ebm_rsd_qty` is meaningless until `ebm_rsd_initialized` flips to `True`. Using `initialized`
  rather than `qty < 0` avoids conflating the sentinel with genuine negative stock (e.g. selling
  1 unit from 0 stock would also produce `ebm_rsd_qty = -1`).
- The UI displays `—` in the Stock → Products list until initialized; real values (including
  negatives) show as formatted numbers once initialized.
- Updated only inside the PostgreSQL advisory lock, after VSDC confirms each `stock_io` queue item,
  via `_update_ebm_shadow_qty()` on `ebm.queue`. That method also sets `ebm_rsd_initialized = True`
  on first write.
- For a never-before-seeded product, the seed formula needs to know whether the receipt picking
  has *already* been validated by the time it reads `qty_available` (to decide whether to back the
  quantity out of the base). It resolves this via `_stock_line_receipt_done(sl)`: use
  `sl.picking_id.state` if set, otherwise fall back to `sl.move_id._get_purchase_order().picking_ids`
  — because `ebm.stock.line.picking_id` is created empty and only backfilled by a later recovery
  pass, so it's reliably empty for a fresh import at the exact moment the seed runs.
- `_enqueue_stock_master_for_invoice` and `_enqueue_stock_master_for_pos` check
  `ebm_rsd_initialized` to decide whether to use the shadow value or fall back to `qty_available`.
- `_enqueue_stock_master_for_picking` continues to use `product.qty_available` — correct, because
  that path fires after actual stock movement.
- `ebm_rsd_qty_display` is a computed `Char` field (`—` or formatted float) used in list views.

### Stock Movement Submission — Gated by RRA Source

**Policy:** Only stock movements that originate from RRA (purchase inbox, import inbox) are
submitted to VSDC. Non-RRA stock movements (informal purchases, internal adjustments) update
Odoo's physical inventory without triggering VSDC submissions.

**Gating mechanism:** `stock.picking` has two RRA source links:
- `ebm_purchase_inbox_id` — set when receiving from purchase inbox
- `ebm_import_inbox_id` — set when receiving from import inbox

In `_action_done`, before enqueuing Stock IO:
```python
if picking.ebm_purchase_inbox_id or picking.ebm_import_inbox_id:
    picking._enqueue_stock_to_ebm_and_dispatch()
```

**Dispatch behavior:** Stock IO now fires immediately on GRN validation, not waiting for cron:
1. Enqueue to `ebm.queue`
2. Call `_try_dispatch_now()` in a savepoint (synchronous VSDC call)
3. If successful → VSDC gets the movement instantly
4. If failed → queue item reverts to pending, cron retries

**Result:** Only RRA-authorized stock is reported back to RRA; informal sourcing is tracked
locally without creating false VSDC submissions.

### Synthetic Stock Movement Tracking (`ebm.stock.line`)
- Each confirmed synthetic `stock_io` creates one `ebm.stock.line` per storable product line.
- Records are created at enqueue time (`vsdc_confirmed=False`) and confirmed inside the advisory
  lock after VSDC responds OK.
- Key computed fields:
  - `physical_qty` — qty done on the linked picking (demand if pending, quantity if done).
  - `undelivered_qty` — `abs(qty) − physical_qty`; 0 means fully matched with the physical world.
  - `picking_state` — `none` / `pending` / `done`.
- Physical picking is linked at enqueue time for POS orders (via `pos_order.picking_id`) and
  at picking validation time for invoice-sourced orders (hook in `stock_picking.py`).
- Accessible via smart buttons on invoices, sale orders, and POS orders.
- A dedicated list view shows color-coded rows: red = VSDC pending, orange = undelivered gap,
  green = fully matched.

### Global TIN Validity Check
- `res.partner.check_tin_with_rra(tin, company=None)` — `@api.model` utility callable from any
  context. Returns `{'valid': bool, 'name': str|None, 'error': str|None}`.
- Currently uses the bulk TIN list scan (`/customers/selectCustomer` with `lastReqDt`) as the
  implementation. The per-TIN endpoint (same path, `custmTin` field, spec §3.3.2.3) is wired and
  documented in comments; activating it requires only a small code swap once RRA enables it.
- `action_validate_tin_ebm` on the partner form delegates to this method.

### VSDC Notices
- Adds a new model `ebm.notice` for VSDC notices.
- Provides company action `action_fetch_ebm_notices()` to retrieve notices via the VSDC bridge.
- Notice records store:
  - company
  - notice ID
  - timestamp
  - type
  - summary
  - detailed message
  - raw JSON payload with fingerprint hash

### Reports
- Custom payment receipts and invoice reports via `views/report_ebm_receipt.xml`.
- Daily EBM reports via `models/ebm_daily_report.py` and `views/report_ebm_daily.xml`.
- PLU report generation via `wizard/ebm_plu_report_wizard.py` and `views/report_ebm_plu.xml`.
- Closing stock report via `wizard/ebm_closing_stock_report_wizard.py` and `views/report_ebm_closing_stock.xml`.

### UI and Navigation

Menu structure (`views/ebm_menu_views.xml`):

| Top-level | Sub-items |
|---|---|
| Dashboard | — |
| Purchases | Purchase Inbox · Fetch Purchases from RRA · Import Inbox · Fetch Imports from RRA |
| Sales | Customers (RRA) · Invoices & Sales · Refunds |
| Stock | Products · VSDC Items |
| Operations | Submission Queue · VSDC Notices · Transaction Logs |
| Reports | X Report · Z Report · PLU Report · Closing Stock Report |
| Configuration | Companies / Branches · Branches · Sync RRA Codes · Item Class Codes · RRA Standard Codes · Settings |

**Sales → Invoices & Sales** and **Sales → Refunds** are filtered views of `ebm.queue`:
- Invoices & Sales: `operation in ['sale_invoice', 'pos_sale', 'proforma']`
- Refunds: `operation = 'refund'`

**Stock → Products** is a standalone list (not an inheritance) restricted to
`ebm_registered = True` products. Columns: Product, Ref., Qty (Physical), Qty (RRA), Tax Type,
Item Class, EBM Code, Master Sent. Rows tinted yellow until `ebm_rsd_initialized`.

Other assets:
- Dashboard: `views/ebm_dashboard_views.xml` and `static/src/js/ebm_dashboard.js`.
- Config settings: general settings and company settings.
- POS interface: `static/src/js/pos_ebm.js` and receipt template.

### Security and Access
- Access control rules are defined in `security/ir.model.access.csv`.
- Additional record rules exist in `security/ebm_security.xml`.
- Sensitive operations such as retrying dead queue items or resending invoices require appropriate account manager groups.

## Module Structure

### Key Python Files
- `__manifest__.py`
  - Module metadata, dependencies, assets, and XML data files.
- `models/account_move.py`
  - EBM invoice data, queue enqueue behavior, auto-submit, stock checks, receipt type handling,
    and `ebm_stock_line_ids` / `action_view_ebm_stock_lines`.
- `models/pos_order.py`
  - POS EBM fields, auto-enqueue, availability checks, receipt signing, and
    `ebm_stock_line_ids` / `action_view_ebm_stock_lines`.
- `models/ebm_stock_line.py`
  - `ebm.stock.line` model: per-product synthetic stock movement records with delta tracking
    (`physical_qty`, `undelivered_qty`, `picking_state`).
- `models/res_company.py`
  - Company-level EBM settings, VSDC client factory, heartbeat, initialization, and branch sync actions.
- `models/res_config_settings.py`
  - Related settings fields for the global config wizard.
- `models/ebm_notice.py`
  - Persistent storage and import of VSDC notices.
- `models/ebm_queue.py`
  - Core queue, locking, retry, and processing engine. Also hosts `_update_ebm_shadow_qty()`,
    `_enqueue_stock_master_for_invoice/pos/picking`, and `get_dashboard_data`.
- `models/res_partner.py`
  - `check_tin_with_rra(tin)` global utility for TIN validity against RRA.
- `models/product_template.py`
  - `ebm_rsd_qty` shadow quantity field on `product.template`.
- `vsdc_client.py`
  - VSDC API client and integration layer, including `get_customer_by_tin` (spec §3.3.2.3).
- `controllers/main.py`
  - JSON-RPC endpoints for dashboard stats, status checks, invoice resend, and retry actions.

### Supporting Models and Wizards
- `models/ebm_code.py`
  - Standard EBM code and classification management.
- `models/ebm_item_class.py`
  - Item class assignments used for EBM payloads.
- `models/ebm_log.py`
  - Logging of EBM operations, errors, and results.
- `models/ebm_daily_report.py`
  - Daily report generation and PDF action.
- `models/ebm_purchase_inbox.py`
  - Purchase inbox handling for supplier bills and their EBM records.
- `models/ebm_import_inbox.py`
  - Import inbox support for external EBM payloads.
- `models/stock_move.py`, `models/stock_picking.py`, `models/stock_scrap.py`
  - Inventory document EBM status tracking and queue behavior.
- `wizard/ebm_init_wizard.py`
  - Company initialization and first-time setup for VSDC.
- `wizard/ebm_sync_codes_wizard.py`
  - Sync standard EBM codes from the VSDC bridge.
- `wizard/ebm_plu_report_wizard.py`
  - PLU report generation.
- `wizard/ebm_purchase_code_wizard.py`
  - Prompt for RRA purchase code when required.
- `wizard/ebm_sales_type_wizard.py`
  - Prompt for receipt type before auto-submitting a posted invoice.
- `wizard/ebm_closing_stock_report_wizard.py`
  - Generate closing stock audit reports for items with EBM codes.

### XML Views and UI Files
- `views/res_company_views.xml`
  - Company-level EBM settings and actions.
- `views/res_config_settings_views.xml`
  - Global settings UI for EBM configuration.
- `views/report_ebm_receipt.xml`
  - Receipt and invoice report templates, including A4 and POS-style output.
- `views/ebm_menu_views.xml`
  - Main EBM navigation menu entries.
- `views/ebm_notice_views.xml`
  - List/form views for VSDC notices.
- `views/ebm_dashboard_views.xml`
  - Dashboard client action definitions.
- `views/ebm_stock_line_views.xml`
  - List/form views for `ebm.stock.line`; color-coded by VSDC confirmation and delivery status.
- `views/pos_order_views.xml`
  - Inherits the POS order form to add the "EBM Stock" smart button and "EBM Stock Movements" tab.
- `static/src/xml/pos_receipt.xml`
  - Custom POS receipt format. SDC section labels left-aligned / values right-aligned; RECEIPT
    NUMBER on one row; email uses `word-break: break-all`.
- `static/src/js/pos_ebm.js`
  - POS-side integration. `validateOrder` handles both refund reason and purchase code (including
    auto-population for B2B refunds) before the order is committed.
- `static/src/js/ebm_dashboard.js`
  - Dashboard metrics and polling. Includes `openUnmatchedStockLines` and `openDivergedProduct`
    navigation actions for the new stock tracking widgets.
- `static/src/xml/ebm_purchase_code_dialog.xml`
  - Purchase code entry dialog for POS and invoice flows.

## Compliance and Validation Notes

### Stock Availability Rules
- Sales invoices and POS orders are blocked if storable product quantities exceed current available stock.
- Validation occurs before posting/confirming the document.
- This is enforced in:
  - `AccountMove._check_ebm_stock_availability()`
  - `PosOrder._check_ebm_stock_availability()`

### Purchase Code Validation
- B2B customer transactions can be blocked until a valid RRA purchase code is entered.
- The logic checks whether the partner is a company or has a valid TIN.

### Receipt Type Workflow
- A default EBM receipt type can be configured per company.
- If `ebm_ask_sales_ty_before_submit` is enabled, users are prompted to choose between Normal, Proforma, or Training when a sales invoice is auto-submitted.
- The prompt is implemented through `ebm.sales.type.wizard`.

### Queue Reliability
- The queue uses advisory locks and partial unique indexes to avoid duplicate submissions.
- Failed submissions are retried automatically, and final failures become `dead` items.
- The dashboard and controller endpoints expose retry and resend actions.

## Installation / Upgrade Notes

### Primary steps
1. Place the addon in the Odoo `addons` path.
2. Update the Apps list and install `rra_ebm_connector`.
3. Configure EBM settings per company using `Settings > General Settings` and the company configuration form.
4. Initialize the company with the EBM wizard if required.
5. Confirm VSDC connectivity and code sync.

### Post-installation
- The addon uses `post_init_hook = 'post_migrate'` to perform any necessary migration tasks.
- `data/ebm_sequence.xml` defines separate EBM invoice and refund receipt sequence counters.
- A scheduled cron job processes the queue and heartbeats the VSDC bridge.

## Extension Points

### Add new EBM payload types
- Extend `ebm.queue` operations and enqueue logic in the relevant model.
- Add new queue operation values and document the payload contract.

### Customize receipts
- Modify `static/src/xml/pos_receipt.xml` for POS print layout.
- Modify `views/report_ebm_receipt.xml` for PDF/A4 invoice layouts.

### Add more EBM code sync actions
- Extend `ResCompany._get_vsdc_client()` and the code sync wizards.

## File Reference Summary

### Main entry points
- `__manifest__.py` — module metadata, XML assets, and report registrations.
- `vsdc_client.py` — VSDC REST client, error handling, and payload transport.
- `models/ebm_queue.py` — EBM queue implementation and scheduler entry points.
- `models/res_company.py` — company settings, heartbeat, initialization, and VSDC client factory.
- `models/account_move.py` — invoice EBM lifecycle, queue enqueue, and compliance checks.
- `models/pos_order.py` — POS order EBM lifecycle, queue enqueue, and receipt signing.
- `models/ebm_notice.py` — VSDC notice import and record storage.

### New features added in v3.0.9–3.0.10
- VSDC notice viewer and fetch action.
- Default receipt type and ask-before-submit prompt.
- Stock availability enforcement at invoice/post and POS confirm.
- Separate EBM receipt sequences for sales and refunds.
- Immediate dispatch (`_try_dispatch_now`) with cron as fallback.
- Synthetic Stock IO + Stock Master at fiscal event; delivery pickings suppressed.
- SO reconciliation fields (`ebm_qty_reported`, `ebm_qty_to_deliver`, `ebm_stock_reconciliation`).
- Purchase code 88x errors surfaced immediately; auto-clear on POS rejection.
- Inbox auto-approval when purchase/import is received.
- Zero-price invoice gate before wizards.
- Electronic journal compliance (formatted date, TIN, SDC ID).
- Test suite foundation (`EBMTestCommon`, smoke tests).

### New features added in v3.1.0
- **EBM shadow stock** (`ebm_rsd_qty`): `rsdQty` in StockMaster now decrements correctly across
  consecutive sales without waiting for physical deliveries.
- **`ebm.stock.line`**: per-product record of every synthetic stock IO with delta tracking
  (`physical_qty`, `undelivered_qty`, `picking_state`). Linked to source documents and pickings.
- **Dashboard stock widgets**: "Unmatched Stock Moves" KPI card and "Stock Divergences" table
  showing products where EBM qty ≠ Odoo stock.quant qty.
- **Smart buttons**: "EBM Stock" on invoices, sale orders, and POS orders.
- **POS order EBM Stock Movements tab**: inline list with delta visibility per order.
- **Refund reason dialog timing fix**: dialog now appears at `validateOrder` time (before commit),
  not in `afterOrderValidation` (after receipt navigation).
- **B2B refund purchase code auto-population**: silently copies code from original sale order.
- **Synthetic stock refund IO** (`sarTyCd='03'`): fires on credit notes and POS refunds.
- **Global TIN check** (`res.partner.check_tin_with_rra`): ready for per-TIN RRA endpoint.
- **POS receipt layout**: SDC labels/values aligned; RECEIPT NUMBER on one line; email word-break.

### New features added in v3.1.19
- **POS invoice-number counter fix**: stopped writing to `last_sale_rcpt_no` (VSDC-assigned,
  excluded from the counter pool) instead of `last_sale_invc_no` — root cause of duplicate
  `invcNo` collisions between consecutive POS sales.
- **RRA code 924 (duplicate invoice number) is now terminal**: marked `dead` immediately, clear
  `UserError` pointing at the existing "Release EBM Invoice Number" recovery action, instead of
  burning through retries on a payload that will fail identically every time.
- **All backend sales invoices dispatch synchronously**: the rollback-on-terminal-rejection
  treatment previously limited to B2B purchase codes now applies to every sales invoice.
- **POS sale and stock movement dispatch decoupled**: now two independently-committing
  transactions instead of one, closing a window where a crash could lose the local record of a
  remote success.
- **Dead-letter notifications**: a permanently failed queue item now posts to its document's
  chatter and (optionally) schedules a To-Do for a configured **EBM Alert Responsible** user.
- **POS picking delivery gate parity**: POS-linked outgoing pickings now respect the same
  EBM-confirmed gate backend deliveries already had.

### New features added in v3.1.20
- **Import/purchase shadow-qty doubling fix (second root cause)**: the first-time seed in
  `_update_ebm_shadow_qty()` could double-count `ebm_rsd_qty` on a fresh import because
  `ebm.stock.line.picking_id` is empty at the moment the seed runs (only backfilled later) and the
  receipt picking can already be validated by then. Added `_stock_line_receipt_done()`, which
  resolves the picking through the move's own purchase order when `picking_id` isn't set yet.
- **POS receipt font switched to Arial**, matching the backend invoice/receipt (was Courier New
  monospace).
- **POS A4 receipt layout fixed** after several prior attempts: core Odoo's own print stylesheet
  pins `.render-container .pos-receipt` to 266px with higher CSS specificity than this addon's
  previous override, so no width value could take effect regardless of `!important`. Fixed with a
  selector matching the same specificity.
- **Report font sizes nudged up** across the X/Z, PLU, Imports, Purchases, and Sales reports.

## Troubleshooting

### Common issues
- `EBM is not initialized`:
  - Check company EBM configuration and VSDC initialization.
- `Invalid notice payload from VSDC`:
  - The notice endpoint returned malformed JSON; inspect raw payload in `ebm.notice` records.
- `Insufficient stock`:
  - Verify product `qty_available` and inventory rules before posting.
- `[924] Invoice number already exists.`:
  - The EBM invoice-number counter is out of sync with RRA (usually two documents computed the
    same `invcNo`). Use **Release EBM Invoice Number** on the affected invoice, then post/send
    again to claim a fresh number. If this recurs, check whether something is writing to a
    counter field directly instead of through `_next_ebm_counter`.

### Monitoring
- Use the EBM dashboard to inspect queue statuses and recent logs.
- Use the `VSDC Notices` menu to review persistent notices from the bridge.
- Use the `Closing Stock Report` to audit item quantities at a date.

## Notes

This module is designed with RRA EBM 2.1 compliance in mind. It balances Odoo workflow integration with strict EBM requirements by enforcing pre-confirmation validations, preserving queue history, and minimizing race conditions during submission.
