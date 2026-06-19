# -*- coding: utf-8 -*-
from odoo import api, fields, models


class EbmStockLine(models.Model):
    _name = 'ebm.stock.line'
    _description = 'EBM Synthetic Stock Movement'
    _order = 'date desc, id desc'
    _rec_name = 'ref'

    ref = fields.Char(string='Reference', readonly=True)
    date = fields.Datetime(string='Date', default=fields.Datetime.now, readonly=True)
    company_id = fields.Many2one('res.company', default=lambda s: s.env.company, index=True, readonly=True)

    product_id = fields.Many2one('product.product', string='Product', required=True, index=True, ondelete='restrict', readonly=True)
    qty = fields.Float(string='Qty (signed)', digits='Product Unit of Measure', readonly=True,
                       help='Negative = outgoing (sale), positive = incoming (purchase/return).')
    rsd_qty = fields.Float(string='Remaining Qty (EBM)', digits='Product Unit of Measure', readonly=True,
                           help='Computed at VSDC confirmation time and written to product.ebm_rsd_qty.')
    sar_ty_cd = fields.Char(string='Type Code', readonly=True)
    sar_ty_label = fields.Char(string='Movement Type', compute='_compute_sar_ty_label', store=False)

    move_id = fields.Many2one('account.move', string='Invoice/Credit Note', index=True, ondelete='set null', readonly=True)
    pos_order_id = fields.Many2one('pos.order', string='POS Order', index=True, ondelete='set null', readonly=True)
    sale_id = fields.Many2one('sale.order', string='Sales Order', index=True, ondelete='set null', readonly=True)

    picking_id = fields.Many2one('stock.picking', string='Physical Delivery/Receipt', index=True, ondelete='set null')
    has_physical_move = fields.Boolean(string='Picking Done', compute='_compute_picking_fields', store=True)
    picking_state = fields.Selection([
        ('none',    'No Picking'),
        ('pending', 'Pending'),
        ('done',    'Done'),
    ], string='Picking Status', compute='_compute_picking_fields', store=True)
    physical_qty = fields.Float(
        string='Physical Qty',
        digits='Product Unit of Measure',
        compute='_compute_picking_fields',
        store=True,
        help='Qty done on the physical picking (0 if picking not yet validated).',
    )
    undelivered_qty = fields.Float(
        string='Delta (EBM − Physical)',
        digits='Product Unit of Measure',
        compute='_compute_picking_fields',
        store=True,
        help='Positive = more reported to RRA than physically delivered. '
             '0 = fully matched. Negative = physically delivered more than reported (unusual).',
    )

    ebm_queue_id = fields.Many2one('ebm.queue', string='Queue Item', index=True, ondelete='set null', readonly=True)
    vsdc_confirmed = fields.Boolean(string='VSDC Confirmed', default=False, readonly=True, index=True)

    @api.depends(
        'picking_id', 'picking_id.state',
        'picking_id.move_ids', 'picking_id.move_ids.product_id',
        'picking_id.move_ids.quantity', 'picking_id.move_ids.product_uom_qty',
        'product_id', 'qty',
    )
    def _compute_picking_fields(self):
        for rec in self:
            if not rec.picking_id:
                rec.has_physical_move = False
                rec.picking_state    = 'none'
                rec.physical_qty     = 0.0
                rec.undelivered_qty  = abs(rec.qty)
                continue

            state = rec.picking_id.state
            rec.has_physical_move = (state == 'done')
            rec.picking_state = 'done' if state == 'done' else 'pending'

            # Sum quantity for this product on the picking
            product_moves = rec.picking_id.move_ids.filtered(
                lambda m: m.product_id == rec.product_id
            )
            if state == 'done':
                # `quantity` on a done move = quantity_done in Odoo 17+
                phys = sum(product_moves.mapped('quantity'))
            else:
                # Picking exists but not validated — show what's demanded
                phys = sum(product_moves.mapped('product_uom_qty'))

            rec.physical_qty    = phys
            rec.undelivered_qty = abs(rec.qty) - phys

    def _compute_sar_ty_label(self):
        labels = {
            '01': 'Import (Incoming)',
            '02': 'Adj. In / Purchase (Incoming)',
            '03': 'Return (Incoming)',
            '11': 'Sale (Outgoing)',
            '12': 'Internal Transfer',
            '13': 'Adj. Out (Decrease)',
        }
        for rec in self:
            rec.sar_ty_label = labels.get(rec.sar_ty_cd or '', rec.sar_ty_cd or '—')
