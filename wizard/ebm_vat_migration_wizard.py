# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import UserError


class EbmVatMigrationWizard(models.TransientModel):
    _name = 'ebm.vat.migration.wizard'
    _description = 'EBM VAT Registration Migration'

    company_id = fields.Many2one('res.company', required=True)
    product_line_ids = fields.One2many('ebm.vat.migration.line', 'wizard_id', string='Products')

    @api.model
    def default_get(self, fields_list):
        """Populate the product lines when the dialog OPENS.

        Must be default_get, not create(): a wizard opened with target='new' shows
        defaults immediately but does not call create() until it is confirmed — so
        populating in create() left the list empty on screen. Under a non-VAT
        company every registered product is reported as Type D, so we list them all
        and pre-fill any stored A/B/C (else B) as the new type."""
        res = super().default_get(fields_list)
        # Only Type-D (or untyped, effectively-D) registered products. Products
        # explicitly typed A/B/C are deliberately excluded — under a non-VAT company
        # they're already blocked from sale by the guard until VAT registration, and
        # they keep their existing type, so they don't need re-typing here.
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
        lines = []
        for product in products:
            lines.append((0, 0, {
                'product_id': product.id,
                'current_tax_type': product.ebm_tax_ty_id.code or 'D',
                'new_tax_type': 'B',
            }))
        res['product_line_ids'] = lines
        return res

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
                line.product_id.with_context(allow_ebm_tax_type_change=True).write({
                    'ebm_tax_ty_id': tax_rec.id,
                    # Migrated products get exactly one post-migration tax type
                    # change; products typed anywhere else never receive this.
                    'ebm_tax_type_change_allowed': True,
                })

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
