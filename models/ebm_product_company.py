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
    ebm_registered = fields.Boolean(
        default=False,
        help='Whether saveItems has been confirmed accepted by RRA for this '
             'product at this specific company/branch (bhfId). Registration '
             'is per-branch — a product registered at one company is not '
             'automatically registered at another.',
    )
    ebm_registered_price = fields.Float(
        string='RRA Registered Price', digits='Product Price', default=0.0,
    )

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

    @api.model
    def _is_registered(self, product_tmpl, company):
        """True only if THIS company has a confirmed RRA registration for this
        product. Never infer from another company or from the legacy
        product.template.ebm_registered mirror — that field can be True from
        a different branch's registration and would silently skip this one."""
        rec = self.sudo().search([
            ('product_tmpl_id', '=', product_tmpl.id),
            ('company_id', '=', company.id),
        ], limit=1)
        return bool(rec and rec.ebm_registered)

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
