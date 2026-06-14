# Pellucid EBM Connector Documentation

## Overview

`rra_ebm_connector` is an Odoo 19 addon that integrates Rwanda Revenue Authority (RRA) EBM 2.1 with Odoo accounting, inventory, and POS workflows. It supports multi-company VSDC connectivity, queue-based EBM submission, compliance validations, receipt templating, and monitoring.

## Purpose

The module is built to:
- Submit sales invoices, purchase bills, stock transfers, stock scraps, and POS orders to a local VSDC bridge.
- Maintain audit-safe EBM queue records and retry failed submissions.
- Provide configurable default receipt types and optional user prompt before auto-submit.
- Enforce B2B purchase code requirements and stock availability rules before document confirmation.
- Submit synthetic Stock IO and Stock Master to RRA at the fiscal event (invoice/POS confirmation),
  not at physical delivery, to match EBM 2.1 spec.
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
- VSDC health checks and heartbeat support.
- VSDC client factory via `ResCompany._get_vsdc_client()`.

### Queue-Based EBM Submission
- All EBM-bound documents are enqueued in `ebm.queue` with safe concurrency control.
- `ebm.queue` is implemented with PostgreSQL partial unique indexes and advisory locks
  (`pg_try_advisory_xact_lock`).
- Submissions attempt **immediate dispatch** (`_try_dispatch_now`) in a savepoint; the cron job
  is a fallback, not the primary path.
- Queue states include `pending`, `processing`, `sent`, `retry`, `dead`, and `cancelled`.
- Purchase-code rejection errors (RRA codes 881–884) are **terminal**: the queue item is marked
  `dead` immediately with no retry, and a `UserError` is raised to the user at the point of sale.
- Audit persistence is preserved by cancelling old queue entries instead of deleting them.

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

### Stock Availability Validation
- Sales invoices and POS receipts validate product availability before posting/confirmation.
- The module raises a blocking `UserError` if required quantity exceeds available stock for storable products.
- This ensures RRA compliance before any receipt is issued.

### B2B Purchase Code Enforcement
- The module can require a valid Purchase Code for business customers, controlled by `ebm_enforce_purchase_code`.
- On POS, the gate lives in `OrderPaymentValidation.validateOrder` — the universal hook that fires
  on both normal and restaurant fast-pay flows. Uses `order.getPartner()` (Odoo 19 camelCase API).
- If a B2B transaction is confirmed without a purchase code, a dialog (`EbmPurchaseCodeDialog`)
  prompts for it before the order is committed.
- When RRA rejects a purchase code with an 88x error, the bad code is automatically cleared from
  the frontend (`order.ebm_purchase_code = null`) and synced to the server so the next payment
  attempt shows an empty dialog field rather than the rejected code.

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
- Adds an EBM menu structure in `views/ebm_menu_views.xml`.
- Dashboard assets and client actions in `views/ebm_dashboard_views.xml` and `static/src/js/ebm_dashboard.js`.
- Config settings available under general settings and company settings.
- POS interface integration via `static/src/js/pos_ebm.js` and receipt template.

### Security and Access
- Access control rules are defined in `security/ir.model.access.csv`.
- Additional record rules exist in `security/ebm_security.xml`.
- Sensitive operations such as retrying dead queue items or resending invoices require appropriate account manager groups.

## Module Structure

### Key Python Files
- `__manifest__.py`
  - Module metadata, dependencies, assets, and XML data files.
- `models/account_move.py`
  - EBM invoice data, queue enqueue behavior, auto-submit, stock checks, and receipt type handling.
- `models/pos_order.py`
  - POS EBM fields, auto-enqueue, availability checks, and receipt signing.
- `models/res_company.py`
  - Company-level EBM settings, VSDC client factory, heartbeat, initialization, and branch sync actions.
- `models/res_config_settings.py`
  - Related settings fields for the global config wizard.
- `models/ebm_notice.py`
  - Persistent storage and import of VSDC notices.
- `models/ebm_queue.py`
  - Core queue, locking, retry, and processing engine.
- `vsdc_client.py`
  - VSDC API client and integration layer.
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
- `static/src/xml/pos_receipt.xml`
  - Custom POS receipt format for EBM signing and printing.
- `static/src/js/pos_ebm.js`
  - POS-side integration logic.
- `static/src/js/ebm_dashboard.js`
  - Dashboard client-side metrics and polling.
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

## Troubleshooting

### Common issues
- `EBM is not initialized`:
  - Check company EBM configuration and VSDC initialization.
- `Invalid notice payload from VSDC`:
  - The notice endpoint returned malformed JSON; inspect raw payload in `ebm.notice` records.
- `Insufficient stock`:
  - Verify product `qty_available` and inventory rules before posting.

### Monitoring
- Use the EBM dashboard to inspect queue statuses and recent logs.
- Use the `VSDC Notices` menu to review persistent notices from the bridge.
- Use the `Closing Stock Report` to audit item quantities at a date.

## Notes

This module is designed with RRA EBM 2.1 compliance in mind. It balances Odoo workflow integration with strict EBM requirements by enforcing pre-confirmation validations, preserving queue history, and minimizing race conditions during submission.
