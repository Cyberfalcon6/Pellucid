# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    # ─── EBM: one product = one line ─────────────────────────────────────────
    # RRA EBM receipts must never repeat a product. The sales order is the entry
    # point of the sales flow, so it is guarded at the moment the line is typed:
    # the onchange fires instantly in the form (clears the picked product and
    # warns), and the constraint makes the rule unbypassable on save (imports,
    # API writes, list-view edits that skip the onchange).

    @api.onchange('product_id')
    def _onchange_ebm_duplicate_product(self):
        if not self.product_id or self.display_type:
            return
        company = self.order_id.company_id or self.company_id
        if not company.ebm_enabled:
            return
        duplicate = self.order_id.order_line.filtered(
            lambda l: l != self and not l.display_type and l.product_id == self.product_id
        )
        if duplicate:
            name = self.product_id.display_name
            self.product_id = False
            return {'warning': {
                'title': 'Product already on this order',
                'message': (
                    f'"{name}" is already on another line. EBM receipts must show '
                    'one line per product — increase the quantity on the existing '
                    'line instead of adding a new one.'
                ),
            }}

    @api.constrains('product_id', 'order_id')
    def _check_ebm_duplicate_product(self):
        for line in self:
            if not line.product_id or line.display_type:
                continue
            if not line.order_id.company_id.ebm_enabled:
                continue
            duplicate = line.order_id.order_line.filtered(
                lambda l: l != line and not l.display_type and l.product_id == line.product_id
            )
            if duplicate:
                raise ValidationError(
                    f'"{line.product_id.display_name}" appears on more than one line of '
                    f'{line.order_id.name}. EBM receipts must show one line per product — '
                    'increase the quantity on the existing line instead.'
                )

    ebm_qty_reported = fields.Float(
        string='EBM Qty Reported',
        digits='Product Unit of Measure',
        default=0.0,
        copy=False,
        help='Quantity reported to RRA via synthetic stock IO at invoice confirmation.',
    )
    ebm_report_date = fields.Datetime(string='EBM Report Date', copy=False, readonly=True)
    ebm_qty_to_deliver = fields.Float(
        string='Reported Not Delivered',
        digits='Product Unit of Measure',
        compute='_compute_ebm_qty_to_deliver',
        store=True,
        help='Quantity reported to RRA but not yet physically delivered in Odoo '
             '(ebm_qty_reported − qty_delivered).',
    )

    @api.depends('ebm_qty_reported', 'qty_delivered')
    def _compute_ebm_qty_to_deliver(self):
        for line in self:
            line.ebm_qty_to_deliver = max(0.0, line.ebm_qty_reported - line.qty_delivered)


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    ebm_stock_reconciliation = fields.Selection([
        ('not_required', 'Not Required'),
        ('pending', 'Pending Delivery'),
        ('partial', 'Partially Delivered'),
        ('reconciled', 'Reconciled'),
    ], string='EBM Stock Status',
       compute='_compute_ebm_stock_reconciliation',
       store=True,
    )
    ebm_stock_line_ids = fields.One2many('ebm.stock.line', 'sale_id', string='EBM Stock Movements', readonly=True)
    ebm_stock_line_count = fields.Integer(compute='_compute_ebm_stock_line_count')

    def _compute_ebm_stock_line_count(self):
        for order in self:
            order.ebm_stock_line_count = len(order.ebm_stock_line_ids)

    def action_view_ebm_stock_lines(self):
        return {
            'type': 'ir.actions.act_window',
            'name': 'EBM Stock Movements',
            'res_model': 'ebm.stock.line',
            'view_mode': 'list,form',
            'domain': [('sale_id', '=', self.id)],
        }

    @api.depends(
        'order_line.ebm_qty_reported',
        'order_line.qty_delivered',
        'order_line.product_id',
        'order_line.product_id.type',
    )
    def _compute_ebm_stock_reconciliation(self):
        for order in self:
            reported = order.order_line.filtered(
                lambda l: l.product_id and l.product_id.is_storable and l.ebm_qty_reported > 0
            )
            if not reported:
                order.ebm_stock_reconciliation = 'not_required'
                continue
            if all(l.qty_delivered >= l.ebm_qty_reported for l in reported):
                order.ebm_stock_reconciliation = 'reconciled'
            elif any(l.qty_delivered > 0 for l in reported):
                order.ebm_stock_reconciliation = 'partial'
            else:
                order.ebm_stock_reconciliation = 'pending'

    def action_confirm(self):
        for order in self:
            company = order.company_id
            if not company.ebm_enabled or company.ebm_vat_registered:
                continue
            non_d_lines = [
                line.product_id.display_name
                for line in order.order_line
                if line.product_id and not line.display_type
                and line.product_id.ebm_effective_tax_ty_cd != 'D'
            ]
            if non_d_lines:
                raise UserError(
                    "Your company is not VAT registered. Only Type D (Non-Taxable) products can be sold.\n\n"
                    "The following products have a non-D tax type:\n"
                    + "\n".join(f"  • {name}" for name in non_d_lines)
                )
        return super().action_confirm()
