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
    current_qty = fields.Float(string='Current EBM Qty', readonly=True,
                               help='Current EBM remaining stock (shadow ledger balance reported to RRA).')
    qty_at_date = fields.Float(string='EBM Qty at Report Date', readonly=True,
                               help='EBM remaining stock as of end-of-day on the report date.')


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
        # NOTE (Odoo 19): the legacy ('type', '=', 'product') selector no longer matches —
        # storable products now carry type='consu' + is_storable=True. Using the old domain
        # returned zero products, which is why the report printed empty.
        product_domain = [
            ('is_storable', '=', True),  # storable only — services/consumables have no EBM stock
            ('product_tmpl_id.ebm_registered', '=', True),  # only items registered with EBM
            '|',
            ('product_tmpl_id.company_id', '=', self.company_id.id),
            ('product_tmpl_id.company_id', '=', False),
        ]
        products = self.env['product.product'].with_context(
            force_company=self.company_id.id
        ).search(product_domain)

        # Remaining stock on RRA reports must reflect the EBM *shadow* ledger
        # (ebm.product.company, per company), NOT Odoo's physical on-hand qty. The shadow qty is
        # the balance as last confirmed to the VSDC. Historical "qty at date" is
        # reconstructed from the confirmed ebm.stock.line trail (rsd_qty = balance
        # AFTER each movement).
        all_lines = self.env['ebm.stock.line'].search([
            ('product_id', 'in', products.ids),
            ('vsdc_confirmed', '=', True),
            ('company_id', '=', self.company_id.id),
        ], order='product_id, date asc, id asc')
        lines_by_product = {}
        for sl in all_lines:
            lines_by_product.setdefault(sl.product_id.id, []).append(sl)

        line_values = []
        for product in products:
            tmpl = product.product_tmpl_id
            # Current EBM (shadow) balance for the report's company — fall back to
            # physical only when never seeded.
            rsd, initialized = self.env['ebm.product.company']._get_stock(tmpl, self.company_id)
            current_qty = float(rsd) if initialized \
                else float(product.with_company(self.company_id).qty_available or 0.0)

            # EBM balance as of end-of-day on the report date.
            product_lines = lines_by_product.get(product.id, [])
            before = [sl for sl in product_lines if sl.date and sl.date <= date_to_dt]
            if before:
                qty_at_date = before[-1].rsd_qty            # balance after last movement on/before date
            elif product_lines:
                first = product_lines[0]
                qty_at_date = first.rsd_qty - first.qty     # opening balance before the first movement
            else:
                qty_at_date = current_qty                   # no EBM movements → unchanged

            line_values.append((0, 0, {
                'product_id': product.id,
                'item_cd': tmpl.ebm_item_cd or '',
                'current_qty': round(current_qty, 2),
                'qty_at_date': round(qty_at_date, 2),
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