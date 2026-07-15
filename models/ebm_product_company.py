# -*- coding: utf-8 -*-
from odoo import api, fields, models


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

    @api.model
    def _get_stock(self, product_tmpl, company):
        """Return (ebm_rsd_qty, ebm_rsd_initialized) for this product+company.

        (0.0, False) when no junction row exists — i.e. this company has never
        had a VSDC-confirmed stock movement for this product.
        """
        rec = self.sudo().search([
            ('product_tmpl_id', '=', product_tmpl.id),
            ('company_id', '=', company.id),
        ], limit=1)
        return (rec.ebm_rsd_qty, rec.ebm_rsd_initialized) if rec else (0.0, False)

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
