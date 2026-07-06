# -*- coding: utf-8 -*-
from odoo import fields, models


class EbmProductCompany(models.Model):
    _name = 'ebm.product.company'
    _description = 'EBM Product Stock per Company'

    product_tmpl_id = fields.Many2one(
        'product.template', required=True, ondelete='cascade', index=True,
    )
    company_id = fields.Many2one(
        'res.company', required=True, ondelete='cascade', index=True,
    )
    ebm_rsd_qty = fields.Float(
        string='EBM Remaining Qty (RRA)', digits='Product Unit of Measure', default=0.0,
    )
    ebm_rsd_initialized = fields.Boolean(default=False)
    ebm_stock_master_sent = fields.Boolean(default=False)

    _sql_constraints = [
        ('unique_product_company', 'UNIQUE(product_tmpl_id, company_id)',
         'One EBM stock record per product per company.'),
    ]

    def _upsert(self, product_tmpl, company, vals):
        """Update the junction row for (product_tmpl, company), creating it if absent."""
        rec = self.search([
            ('product_tmpl_id', '=', product_tmpl.id),
            ('company_id', '=', company.id),
        ], limit=1)
        if rec:
            rec.write(vals)
        else:
            self.create({'product_tmpl_id': product_tmpl.id, 'company_id': company.id, **vals})
