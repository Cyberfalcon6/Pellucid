# -*- coding: utf-8 -*-
from odoo import fields, models
from odoo.exceptions import UserError


class EbmInvoiceNumberConflictWizard(models.TransientModel):
    _name = 'ebm.invoice.number.conflict.wizard'
    _description = 'EBM Invoice Number Conflict (RRA code 924)'

    move_id = fields.Many2one('account.move', required=True)
    reason = fields.Char(string='RRA Response', readonly=True)

    def action_take_next_number(self):
        self.ensure_one()
        move = self.move_id
        if move.ebm_status == 'sent':
            raise UserError('This invoice has already been sent to EBM.')
        move.write({'ebm_invoice_no': 0})
        queue_item = move._enqueue_to_ebm(force=True)
        if queue_item:
            queue_item.write({'status': 'processing'})
            queue_item._dispatch_item(raise_user_errors=True)
        return {'type': 'ir.actions.act_window_close'}
