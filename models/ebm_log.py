# -*- coding: utf-8 -*-
import json as _json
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
    
    # Electronic Journal (EJ) data
    payload_json = fields.Text(string='Payload JSON', help='The raw sale payload used to generate the EJ.')
    receipt_type = fields.Char(string='Receipt Type', help='E.g. NS, NR, CS, CR, TS, TR, PS')

    def get_formatted_vsdc_date(self):
        """Format the VSDC receipt date (raw 'YYYYMMDDHHMMSS') as 'dd/MM/yyyy HH:mm:ss'.

        The VSDC returns vsdcRcptPbctDate as a 14-digit string (RRA spec example:
        '20211027162114'). Returns the raw value unchanged if it isn't that shape.
        """
        self.ensure_one()
        raw = (self.ebm_vsdc_rcpt_pbct_date or '').strip()
        if len(raw) == 14 and raw.isdigit():
            return f"{raw[6:8]}/{raw[4:6]}/{raw[0:4]} {raw[8:10]}:{raw[10:12]}:{raw[12:14]}"
        return raw or ''

    def get_payload_data(self):
        """Return the parsed payload dict for use in QWeb EJ templates.
        If the log record itself doesn't have the payload (e.g. older logs),
        tries to recover it from the related ebm.queue.
        """
        self.ensure_one()
        payload = {}
        target_json = self.payload_json

        # Fallback to recovery from queue if current log is missing payload
        if not target_json:
            domain = []
            if self.move_id:
                domain = [('move_id', '=', self.move_id.id)]
            elif self.pos_order_id:
                domain = [('pos_order_id', '=', self.pos_order_id.id)]
            elif self.picking_id:
                domain = [('picking_id', '=', self.picking_id.id)]
            elif self.stock_move_id:
                domain = [('stock_move_id', '=', self.stock_move_id.id)]

            if domain:
                # Find the 'sent' queue item for this source doc
                queue = self.env['ebm.queue'].sudo().search(domain + [('status', '=', 'sent')], limit=1)
                if queue and queue.payload_json:
                    target_json = queue.payload_json

        try:
            payload = _json.loads(target_json or '{}')
        except Exception:
            payload = {}
        return payload

    @api.model
    def create_log(self, company, operation, status, message='',
                   response='', move=None, picking=None, pos_order=None,
                   stock_move=None, rcpt_data=None, payload_json=None, receipt_type=None):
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
        if payload_json:
            vals['payload_json'] = payload_json
        if receipt_type:
            vals['receipt_type'] = receipt_type
        return self.create(vals)
