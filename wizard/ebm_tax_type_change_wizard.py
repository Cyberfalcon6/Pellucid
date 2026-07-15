# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import UserError


class EbmTaxTypeChangeWizard(models.TransientModel):
    _name = 'ebm.tax.type.change.wizard'
    _description = 'EBM One-Time Tax Type Change'

    product_id = fields.Many2one('product.template', string='Product', required=True, readonly=True)
    current_tax_ty_id = fields.Many2one(
        'ebm.code', string='Current Tax Type',
        related='product_id.ebm_tax_ty_id', readonly=True,
    )
    new_tax_ty_id = fields.Many2one(
        'ebm.code', string='New Tax Type', required=True,
        domain="[('code_class', '=', '04'), ('code', 'in', ['A', 'B', 'C'])]",
        help='A=Exempt, B=Standard 18%, C=Zero Rated. D is not selectable — '
             'the company is VAT registered after migration.',
    )

    def action_confirm(self):
        self.ensure_one()
        product = self.product_id
        company = self.env.company

        if not product.ebm_tax_type_change_allowed:
            raise UserError(
                f'Product "{product.name}" has already used its one-time tax '
                'type change (or never had one). The tax type is now permanent.'
            )
        if not company.ebm_vat_registered:
            raise UserError(
                'This company is not VAT registered. Tax types other than D '
                'are not allowed.'
            )
        if self.new_tax_ty_id == product.ebm_tax_ty_id:
            raise UserError(
                f'"{self.new_tax_ty_id.name}" is already the current tax type. '
                'Selecting the same type would waste the one-time change, so '
                'nothing was done.'
            )

        # Plain write (no bypass context): the product.template write() guard
        # validates the voucher and consumes it atomically with the change.
        product.write({'ebm_tax_ty_id': self.new_tax_ty_id.id})

        # Keep RRA's item master in sync: if the item is already registered,
        # re-send it so RRA gets the new taxTyCd. Failure rolls back the whole
        # transaction, so the voucher is not lost on a failed sync.
        if product.ebm_registered:
            product._register_single_item(company)

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Tax Type Changed',
                'message': (
                    f'"{product.name}" is now tax type '
                    f'"{self.new_tax_ty_id.name}". This was the one permitted '
                    'change — the tax type is now permanently locked.'
                    + (' RRA item registration was updated.'
                       if product.ebm_registered else '')
                ),
                'type': 'success',
                'sticky': False,
            }
        }
