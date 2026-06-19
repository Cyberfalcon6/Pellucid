# -*- coding: utf-8 -*-
{
    'name': 'Pellucid EBM Connector',
    'version': '3.1.16',
    'category': 'Accounting/Rwanda',
    'summary': 'Rwanda Revenue Authority EBM 2.1 - Multi-company VSDC Integration',
    'description': """
    v3.0.3 Changes:
    - Fixed Error 910: Walk-in (B2C) empty TIN conditionally omitted from payload
    - Enforced 6-character padding for purchase codes (prcOrdCd)
    - Dynamic POS Receipt Footer linked to POS Settings
    - Real-time Stock Sync: Moved intercept to _action_done
    - Fixed EBM PLU Report date window zero-record bug
    - POS Receipt: Handled refund negative tax layouts natively
    - Cleaned up hardcoded compliance metadata from public reports
    """,
    'author': 'iConsult Ltd',
    'depends': ['base', 'account', 'stock', 'sale_stock', 'point_of_sale', 'purchase', 'web'],
    'data': [
        'security/ir.model.access.csv',
        'security/ebm_security.xml',
        'data/ebm_tax_data.xml',
        'data/ebm_uom_data.xml',
        'data/ebm_cron.xml',
        'data/ebm_sequence.xml',
        'views/res_config_settings_views.xml',
        'views/res_company_views.xml',
        'views/report_ebm_receipt.xml',
        'views/account_move_views.xml',
        'views/sale_order_views.xml',
        'views/product_views.xml',
        'views/res_partner_views.xml',
        'views/stock_picking_views.xml',
        'views/stock_scrap_views.xml',
        'views/report_ebm_journal.xml',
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
        'wizard/ebm_vat_migration_wizard_views.xml',
        'views/report_ebm_plu.xml',
        'views/report_ebm_closing_stock.xml',
        'wizard/ebm_closing_stock_report_wizard_views.xml',
        'views/pos_config_views.xml',
        'views/purchase_order_views.xml',
        'wizard/ebm_receive_wizard_views.xml',
        'wizard/ebm_reset_req_dt_wizard_views.xml',
        'wizard/ebm_stock_adjustment_wizard_views.xml',
        # 'views/pos_payment_method_views.xml',  # DISABLED - causing module load issues
        'views/ebm_menu_views.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'rra_ebm_connector/static/src/css/ebm_dashboard.css',
            'rra_ebm_connector/static/src/js/ebm_dashboard.js',
            'rra_ebm_connector/static/src/xml/ebm_dashboard.xml',
            'rra_ebm_connector/static/src/js/vat_registered_toggle.js',
        ],
        'point_of_sale._assets_pos': [
            'rra_ebm_connector/static/src/css/pos_ebm.css',
            'rra_ebm_connector/static/src/js/pos_ebm.js',
            'rra_ebm_connector/static/src/xml/pos_receipt.xml',
            'rra_ebm_connector/static/src/xml/pos_navbar.xml',
            'rra_ebm_connector/static/src/xml/ebm_purchase_code_dialog.xml',
        ],
    },
    'application': True,
    'license': 'LGPL-3',
    'installable': True,
    'auto_install': False,
    'post_init_hook': 'post_migrate',
    'post_migrate': 'post_migrate',
}

