# -*- coding: utf-8 -*-
import logging
from odoo import api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class EbmSalesTypeWizard(models.TransientModel):
    _name = 'ebm.sales.type.wizard'
    _description = 'Choose EBM Receipt Type Before Sending'

    move_id = fields.Many2one('account.move', string='Invoice', required=True)
    ebm_sales_ty_cd = fields.Selection([
        ('N', 'Normal'),
        ('P', 'Proforma'),
        ('T', 'Training'),
    ], string='EBM Receipt Type', required=True, default='N')

    @api.model
    def default_get(self, fields):
        res = super().default_get(fields)
        if self.env.context.get('default_move_id'):
            res['move_id'] = self.env.context['default_move_id']
        if self.env.context.get('default_ebm_sales_ty_cd'):
            res['ebm_sales_ty_cd'] = self.env.context['default_ebm_sales_ty_cd']
        return res

    def action_send_to_vsdc(self):
        self.ensure_one()
        move = self.move_id
        if not move:
            raise UserError('No invoice selected.')
        if move.state != 'posted':
            raise UserError('The invoice must be posted before it can be submitted to VSDC.')
        if not move.company_id.ebm_initialized:
            raise UserError('EBM is not initialized for this company.')

        move.sudo().write({'ebm_sales_ty_cd': self.ebm_sales_ty_cd})
        queue_item = move._enqueue_to_ebm(force=True)
        if queue_item:
            try:
                queue_item.write({'status': 'processing'})
                queue_item._dispatch_item()
            except Exception as e:
                _logger.warning('EBM send prompt: dispatch failed for %s: %s', move.name, e)

        return {'type': 'ir.actions.act_window_close'}
