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
        res = super().default_get(fields_list)
        company = self.env.company

        products = self.env['product.template'].search([
            ('ebm_tax_ty_cd', 'in', ['D', False, '']),
            ('ebm_registered', '=', True),
        ])

        lines = []
        for product in products:
            lines.append((0, 0, {
                'product_id': product.id,
                'current_tax_type': product.ebm_tax_ty_cd or 'D',
                'new_tax_type': 'B',
            }))

        res['product_line_ids'] = lines
        res['company_id'] = company.id
        return res

    def action_confirm(self):
        self.ensure_one()

        for line in self.product_line_ids:
            if not line.new_tax_type:
                raise UserError(
                    f'Product "{line.product_id.name}" does not have a tax type selected. '
                    'Please select a tax type for all products before proceeding.'
                )

        for line in self.product_line_ids:
            line.product_id.ebm_tax_ty_cd = line.new_tax_type

        self.company_id.ebm_vat_registered = True

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'VAT Registration Completed',
                'message': f'Company "{self.company_id.name}" is now VAT registered. '
                          f'{len(self.product_line_ids)} product(s) tax types have been updated.',
                'type': 'success',
                'sticky': False,
            }
        }


class EbmVatMigrationLine(models.TransientModel):
    _name = 'ebm.vat.migration.line'
    _description = 'EBM VAT Migration Line'

    wizard_id = fields.Many2one('ebm.vat.migration.wizard', required=True, ondelete='cascade')
    product_id = fields.Many2one('product.template', required=True, string='Product', readonly=True)
    current_tax_type = fields.Char(string='Current Tax Type', readonly=True)
    new_tax_type = fields.Selection([
        ('A', 'A - Exempt (0%)'),
        ('B', 'B - Standard Rate (18% VAT)'),
        ('C', 'C - Zero Rated (0%)'),
        ('D', 'D - Non-Taxable (0% - no VAT)'),
    ], string='New Tax Type', required=True)

    @api.onchange('new_tax_type')
    def _onchange_new_tax_type(self):
        if self.new_tax_type == 'D' and self.wizard_id.company_id.ebm_vat_registered:
            self.new_tax_type = 'B'
            return {
                'warning': {
                    'title': 'Tax Type D Not Allowed',
                    'message': 'Type D (Non-Taxable) is only for non-VAT companies. '
                              'Setting to B (Standard 18% VAT) instead.',
                }
            }
