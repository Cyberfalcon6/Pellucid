import sys
order = env['pos.order'].browse(112)
orig_invc_no = 0
orig_orders = order.lines.mapped('refunded_orderline_id.order_id')
if orig_orders:
    orig_invc_no = orig_orders[0].ebm_invoice_no or 0
print("Orig orders:", orig_orders)
print("Orig invc no:", orig_invc_no)
