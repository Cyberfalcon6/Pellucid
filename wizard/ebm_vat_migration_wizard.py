# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import UserError


class EbmVatMigrationWizard(models.TransientModel):
    _name = 'ebm.vat.migration.wizard'
    _description = 'EBM VAT Registration Migration'

    company_id = fields.Many2one('res.company', required=True)
    product_line_ids = fields.One2many('ebm.vat.migration.line', 'wizard_id', string='Products')

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        for rec in records:
            rec._populate_lines()
        return records

    def _populate_lines(self):
        """Create migration lines for all registered products with non-VAT tax type."""
        non_vat_code_ids = self.env['ebm.code'].search([
            ('code_class', '=', '04'),
            ('code', 'in', ['D', '']),
        ]).ids
        products = self.env['product.template'].search([
            ('ebm_registered', '=', True),
            '|',
            ('ebm_tax_ty_id', '=', False),
            ('ebm_tax_ty_id', 'in', non_vat_code_ids),
        ])
        for product in products:
            self.env['ebm.vat.migration.line'].create({
                'wizard_id': self.id,
                'product_id': product.id,
                'current_tax_type': product.ebm_tax_ty_id.code or 'D',
                'new_tax_type': 'B',
            })

    def action_confirm(self):
        self.ensure_one()

        real_lines = self.product_line_ids.filtered('product_id')

        for line in real_lines:
            if not line.new_tax_type:
                raise UserError(
                    f'Product "{line.product_id.name}" does not have a tax type selected. '
                    'Please select a tax type for all products before proceeding.'
                )

        if real_lines:
            tax_code_map = {
                rec.code: rec
                for rec in self.env['ebm.code'].search([('code_class', '=', '04')])
            }
            for line in real_lines:
                tax_rec = tax_code_map.get(line.new_tax_type)
                if not tax_rec:
                    raise UserError(
                        f'Tax type code "{line.new_tax_type}" not found in EBM codes. '
                        'Please check your EBM code configuration.'
                    )
                line.product_id.ebm_tax_ty_id = tax_rec

        self.company_id.ebm_vat_registered = True

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'VAT Registration Completed',
                'message': f'Company "{self.company_id.name}" is now VAT registered. '
                          f'{len(real_lines)} product(s) tax types have been updated.',
                'type': 'success',
                'sticky': False,
            }
        }


class EbmVatMigrationLine(models.TransientModel):
    _name = 'ebm.vat.migration.line'
    _description = 'EBM VAT Migration Line'

    wizard_id = fields.Many2one('ebm.vat.migration.wizard', required=True, ondelete='cascade')
    product_id = fields.Many2one('product.template', string='Product', readonly=True)
    current_tax_type = fields.Char(string='Current Tax Type', readonly=True)
    new_tax_type = fields.Selection([
        ('A', 'A - Exempt (0%)'),
        ('B', 'B - Standard Rate (18% VAT)'),
        ('C', 'C - Zero Rated (0%)'),
    ], string='New Tax Type', required=True)
