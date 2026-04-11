# -*- coding: utf-8 -*-
from odoo import api, fields, models


class EbmLog(models.Model):
    _name = 'ebm.log'
    _description = 'EBM Transaction Log'
    _order = 'create_date desc'
    _rec_name = 'operation'

    company_id = fields.Many2one('res.company', string='Company', required=True,
                                 default=lambda self: self.env.company)
    operation = fields.Char(string='Operation', required=True)
    status = fields.Selection(
        selection=[('success', 'Success'), ('error', 'Error'), ('pending', 'Pending')],
        string='Status',
        required=True,
        default='pending',
    )
    message = fields.Text(string='Message')
    response = fields.Text(string='Raw Response')
    move_id = fields.Many2one('account.move', string='Invoice / Bill')
    picking_id = fields.Many2one('stock.picking', string='Stock Picking')
    pos_order_id = fields.Many2one('pos.order', string='POS Order')
    stock_move_id = fields.Many2one('stock.move', string='Stock Move (Adj)')

    # EBM receipt data (returned from VSDC on sales)
    ebm_rcpt_no = fields.Char(string='Receipt No.')
    ebm_intrl_data = fields.Char(string='Internal Data')
    ebm_rcpt_sign = fields.Char(string='Receipt Signature')
    ebm_vsdc_rcpt_pbct_date = fields.Char(string='VSDC Receipt Date')

    @api.model
    def create_log(self, company, operation, status, message='',
                   response='', move=None, picking=None, pos_order=None,
                   stock_move=None, rcpt_data=None):
        vals = {
            'company_id': company.id,
            'operation': operation,
            'status': status,
            'message': message,
            'response': response,
        }
        if move:
            vals['move_id'] = move.id
        if picking:
            vals['picking_id'] = picking.id
        if pos_order:
            vals['pos_order_id'] = pos_order.id
        if stock_move:
            vals['stock_move_id'] = stock_move.id
        if rcpt_data:
            vals.update({
                'ebm_rcpt_no': rcpt_data.get('rcptNo'),
                'ebm_intrl_data': rcpt_data.get('intrlData'),
                'ebm_rcpt_sign': rcpt_data.get('rcptSign'),
                'ebm_vsdc_rcpt_pbct_date': rcpt_data.get('vsdcRcptPbctDate'),
            })
        return self.create(vals)
