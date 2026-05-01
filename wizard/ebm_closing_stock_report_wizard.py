# -*- coding: utf-8 -*-
import datetime
from odoo import api, fields, models

class EbmClosingStockReportLine(models.TransientModel):
    _name = 'ebm.stock.closing.report.line'
    _description = 'EBM Closing Stock Report Line'

    report_id = fields.Many2one(
        'ebm.stock.closing.report', string='Report', required=True,
        ondelete='cascade', index=True,
    )
    product_id = fields.Many2one(
        'product.product', string='Product', readonly=True,
    )
    item_cd = fields.Char(string='EBM Item Code', readonly=True)
    current_qty = fields.Float(string='Current Quantity', readonly=True)
    qty_at_date = fields.Float(string='Quantity at Report Date', readonly=True)


class EbmClosingStockReport(models.TransientModel):
    _name = 'ebm.stock.closing.report'
    _description = 'EBM Closing Stock Report'

    report_date = fields.Date(
        string='Report Date', required=True,
        default=fields.Date.context_today,
    )
    company_id = fields.Many2one(
        'res.company', string='Company', required=True,
        default=lambda self: self.env.company,
    )
    line_ids = fields.One2many(
        'ebm.stock.closing.report.line', 'report_id', string='Stock Lines',
    )

    def action_compute(self):
        self.ensure_one()
        date_to_dt = datetime.datetime.combine(self.report_date, datetime.time.max)

        # Include products that are either company-specific or shared (company_id=False).
        # Filtering company_id = X alone excludes all shared products, returning nothing.
        product_domain = [
            ('product_tmpl_id.ebm_item_cd', 'not in', [False, '']),
            ('type', '=', 'product'),  # storable only — services have no stock
            '|',
            ('product_tmpl_id.company_id', '=', self.company_id.id),
            ('product_tmpl_id.company_id', '=', False),
        ]
        products = self.env['product.product'].with_context(
            force_company=self.company_id.id
        ).search(product_domain)

        future_moves = self.env['stock.move'].search([
            ('state', '=', 'done'),
            ('date', '>', date_to_dt),
            ('product_id', 'in', products.ids),
        ])

        future_net = {product.id: 0.0 for product in products}
        for move in future_moves:
            qty_done = getattr(move, 'quantity', False) or getattr(move, 'quantity_done', 0.0)
            src_usage = move.location_id.usage
            dest_usage = move.location_dest_id.usage
            if dest_usage == 'internal' and src_usage != 'internal':
                future_net[move.product_id.id] += qty_done
            elif src_usage == 'internal' and dest_usage != 'internal':
                future_net[move.product_id.id] -= qty_done

        line_values = []
        for product in products:
            current_qty = float(product.qty_available or 0.0)
            closing_qty = round(current_qty - future_net.get(product.id, 0.0), 2)
            line_values.append((0, 0, {
                'product_id': product.id,
                'item_cd': product.product_tmpl_id.ebm_item_cd or '',
                'current_qty': current_qty,
                'qty_at_date': closing_qty,
            }))

        self.line_ids = [(5, 0, 0)] + line_values

        return {
            'name': 'Closing Stock Report',
            'type': 'ir.actions.act_window',
            'res_model': 'ebm.stock.closing.report',
            'res_id': self.id,
            'view_mode': 'form',
            'views': [(self.env.ref('rra_ebm_connector.view_ebm_closing_stock_report_form').id, 'form')],
            'target': 'new',
        }

    def action_print(self):
        self.ensure_one()
        if not self.line_ids:
            self.action_compute()
        return self.env.ref('rra_ebm_connector.action_report_ebm_closing_stock').report_action(self)


class ReportEbmClosingStock(models.AbstractModel):
    _name = 'report.rra_ebm_connector.report_ebm_closing_stock_template'
    _description = 'EBM Closing Stock Report Template'

    @api.model
    def _get_report_values(self, docids, data=None):
        docs = self.env['ebm.stock.closing.report'].browse(docids)
        return {
            'doc_ids': docids,
            'doc_model': 'ebm.stock.closing.report',
            'docs': docs,
        }
