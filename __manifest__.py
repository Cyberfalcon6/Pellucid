# -*- coding: utf-8 -*-
{
    'name': 'Pellucid EBM Connector',
    'version': '3.2.2',
    'category': 'Accounting/Rwanda',
    'summary': 'Rwanda Revenue Authority EBM 2.1 - Multi-company VSDC Integration',
    'description': """
    v3.2.2 Changes:
    - Posting a bill/invoice or a POS sale no longer fails with "You are not allowed to modify
      'Company' records" for users without Settings rights: the pre-issue VSDC check records
      its result on the company with sudo (throttled to status changes or every 5 minutes).

    v3.2.1 Changes:
    - Database errors are no longer swallowed by broad except blocks around EBM numbering:
      a sale that hit a serialization conflict (POS sale vs. VSDC heartbeat) now gets Odoo's
      automatic retry instead of failing with "current transaction is aborted".
    - VSDC heartbeat only writes the company row when the status changes or every 5 minutes.
    - Taxpayer name: filled from RRA (selectCustomer on our own TIN) when initialization
      returns none (RRA 902), at initialization and in the daily code sync. Receipts, payloads
      and EBM reports use it; if empty, the parent company's, then the top company's name -
      never a branch's own name.

    v3.2.0 Changes:
    - Odoo 20 port. Payload builders, counters and the certified CIS version
      (3.0.0) are unchanged; see ODOO20_PORT.md for what moved and why.

    v3.1.27 Changes:
    - EBM shadow stock is now truly per-company: every read of the shadow ledger
      (stock_master rsdQty payloads, dispatch-time live re-read, Qty (RRA) display,
      adjustment/PLU/closing-stock wizards) goes through ebm.product.company for
      the document's company instead of the shared product.template fields. The
      legacy template fields are still dual-written as a rollback mirror but are
      no longer read anywhere.
    - Fixed the dispatch-time rsdQty re-read never matching shared products
      (company_id=False templates were excluded by the domain, silently falling
      back to the stale frozen payload value on retries)
    - Fixed the local reconcile wizard writing only the legacy template field and
      not the per-company row
    - qty_available fallbacks (pre-seed) now evaluate in the document company's
      context so seeding uses that company's own warehouses
    - EBM init wizard TIN now auto-fills the company's general Tax ID (vat)
    - CIS version fixed to the certified 3.0.0: field default and payload
      fallbacks said 3.0.3, so newly created companies printed an uncertified
      version on receipts; migration corrects existing 3.0.3 rows

    v3.1.20 Changes:
    - Fixed shadow-qty (ebm_rsd_qty) doubling on imports/purchases: the receipt
      picking can already be validated before the stock_io seed reads qty_available
      (imports defensively validate early), and the synthetic ebm.stock.line's own
      picking_id isn't backfilled yet at that exact moment — now resolved via the
      move's purchase order directly instead of the not-yet-populated field
    - POS receipt now uses the same Arial font as the backend invoice/receipt
      (was Courier New monospace) for visual consistency
    - Fixed the POS A4 receipt layout that several prior sessions failed to fix:
      core Odoo's own print stylesheet hardcodes a 266px receipt width with higher
      CSS specificity than this addon's override, so no width value set here could
      ever take effect regardless of !important
    - Nudged up font sizes across the X/Z, PLU, Imports, Purchases, and Sales reports

    v3.1.19 Changes:
    - Fixed POS invoice-number counter writing to the wrong field (last_sale_rcpt_no
      instead of last_sale_invc_no), which caused duplicate invcNo collisions with
      RRA ("Invoice number already exists", code 924)
    - RRA code 924 (duplicate invoice number) now treated as terminal: marked dead
      immediately, surfaced as a clear UserError, never silently retried
    - All backend sales invoices (not just B2B) now dispatch to RRA synchronously,
      rolling back the confirmation on a terminal rejection (881-884, 924) while
      still letting transient VSDC outages defer to the cron as before
    - POS sale dispatch and its stock_io/stock_master follow-up now commit in two
      independent transactions, so a crash between RRA confirming and the local
      commit can't lose the record of one while keeping the other
    - New dead-letter alert: a queue item that permanently fails posts to its
      document's chatter and (if an EBM Alert Responsible user is configured)
      schedules them a To-Do activity, instead of only showing up in a dashboard count
    - POS outgoing pickings now go through the same EBM-confirmed gate as backend
      deliveries (parity fix; confirmed no-op for the live flow)
    """,
    'author': 'iConsult Ltd',
    'depends': ['base', 'account', 'stock', 'sale_stock', 'point_of_sale', 'pos_stock', 'purchase', 'web'],
    'data': [
        'security/ir.access.csv',
        'data/ebm_tax_data.xml',
        'data/ebm_uom_data.xml',
        'data/ebm_cron.xml',
        'data/ebm_sequence.xml',
        'views/res_config_settings_views.xml',
        'views/res_company_views.xml',
        'views/report_ebm_receipt.xml',
        'receipt/pos_ebm_receipt.xml',
        'views/report_ebm_journal.xml',
        'views/account_move_views.xml',
        'views/sale_order_views.xml',
        'views/product_views.xml',
        'views/res_partner_views.xml',
        'views/stock_picking_views.xml',
        'views/stock_scrap_views.xml',
        'views/ebm_log_views.xml',
        'views/ebm_queue_views.xml',
        'views/ebm_stock_line_views.xml',
        'views/pos_order_views.xml',
        'views/ebm_item_class_views.xml',
        'views/ebm_notice_views.xml',
        'views/ebm_dashboard_views.xml',
        'views/ebm_purchase_inbox_views.xml',
        'views/ebm_import_inbox_views.xml',
        'views/ebm_inbox_hub_views.xml',
        'views/ebm_vsdc_item_views.xml',
        'views/ebm_code_views.xml',
        'views/ebm_rra_customer_views.xml',
        'views/ebm_branch_views.xml',
        'wizard/ebm_init_wizard_views.xml',
        'wizard/ebm_sync_codes_wizard_views.xml',
        'wizard/ebm_sales_type_wizard_views.xml',
        'views/ebm_daily_report_views.xml',
        'views/report_ebm_daily.xml',
        'wizard/ebm_plu_report_wizard_views.xml',
        'wizard/ebm_purchase_code_wizard_views.xml',
        'wizard/ebm_invoice_number_conflict_wizard_views.xml',
        'wizard/ebm_vat_migration_wizard_views.xml',
        'wizard/ebm_tax_type_change_wizard_views.xml',
        'views/report_ebm_plu.xml',
        'views/report_ebm_closing_stock.xml',
        'wizard/ebm_closing_stock_report_wizard_views.xml',
        'wizard/ebm_imports_report_wizard_views.xml',
        'views/report_ebm_imports.xml',
        'wizard/ebm_purchases_report_wizard_views.xml',
        'views/report_ebm_purchases.xml',
        'wizard/ebm_sales_report_wizard_views.xml',
        'views/report_ebm_sales.xml',
        'views/pos_config_views.xml',
        'views/purchase_order_views.xml',
        'wizard/ebm_receive_wizard_views.xml',
        'wizard/ebm_match_purchase_wizard_views.xml',
        'wizard/ebm_reset_req_dt_wizard_views.xml',
        'wizard/ebm_stock_adjustment_wizard_views.xml',
        # 'views/pos_payment_method_views.xml',  # DISABLED - causing module load issues
        'views/ebm_menu_views.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'pellucid/static/src/css/ebm_dashboard.css',
            'pellucid/static/src/js/ebm_dashboard.js',
            'pellucid/static/src/xml/ebm_dashboard.xml',
            'pellucid/static/src/js/vat_registered_toggle.js',
        ],
        'point_of_sale._assets_pos': [
            'pellucid/static/src/css/pos_ebm.css',
            'pellucid/static/src/js/ebm_receipt_data.js',
            'pellucid/static/src/js/pos_ebm.js',
            'pellucid/static/src/xml/pos_payment_screen.xml',
            'pellucid/static/src/xml/pos_navbar.xml',
            'pellucid/static/src/xml/ebm_purchase_code_dialog.xml',
        ],
    },
    'application': True,
    'license': 'LGPL-3',
    'installable': True,
    'auto_install': False,
    'post_init_hook': 'post_migrate',
    'post_migrate': 'post_migrate',
}

