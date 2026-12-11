# -*- coding: utf-8 -*-
from . import ebm_item_class
from . import res_company
from . import res_config_settings
from . import res_partner
from . import ebm_log
from . import ebm_daily_report
from . import ebm_queue
from . import account_move
from . import sale_order
# ebm_code must be registered before product_template: the latter's
# ebm_orign_nat_id field defaults to an ebm.code row, and that default gets
# backfilled into existing product rows during this module's table-creation
# pass -- which needs the ebm_code table to already exist.
from . import ebm_code
from . import product_template
from . import stock_picking
from . import stock_scrap
from . import pos_config
from . import pos_order
from . import pos_order_receipt
from . import ir_ui_view
from . import purchase_order
from . import pos_session
from . import pos_payment_method
from . import stock_move
from . import ebm_purchase_inbox
from . import ebm_stock_line
from . import ebm_import_inbox
from . import ebm_notice
from . import ebm_vsdc_item
from . import ebm_rra_customer
from . import ebm_branch
from . import ebm_product_company
