# -*- coding: utf-8 -*-
from odoo import models
from odoo.exceptions import UserError


class SaleOrder(models.Model):
    _inherit = 'sale.order'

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
