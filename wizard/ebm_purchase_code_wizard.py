# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import UserError

class EbmPurchaseCodeWizard(models.TransientModel):
    _name = 'ebm.purchase.code.wizard'
    _description = 'EBM Purchase Code Required'

    move_id = fields.Many2one('account.move', required=True)
    ebm_purchase_code = fields.Char(string='RRA Purchase Code', required=True)

    def action_confirm(self):
        self.ensure_one()
        if not self.ebm_purchase_code:
            raise UserError('The Purchase Code is required for B2B transactions.')
        
        self.move_id.ebm_purchase_code = self.ebm_purchase_code
        # Resume the posting process
        return self.move_id.action_post()
