# -*- coding: utf-8 -*-
import json
from datetime import datetime
from odoo import models, fields

# Mirrors account_move.py PAYMENT_METHODS / EBM_PAYMENT_SELECTION, reversed for display.
PAYMENT_METHOD_LABELS = {
    '01': 'CASH', '02': 'CREDIT', '03': 'CASH/CREDIT',
    '04': 'BANK CHECK', '05': 'CARD', '06': 'MOBILE MONEY', '07': 'OTHER',
}


class EbmSalesReportWizard(models.TransientModel):
    _name = 'ebm.sales.report.wizard'
    _description = 'EBM Sales Report Wizard'

    date_from = fields.Date(string='Start Date', required=True, default=fields.Date.context_today)
    date_to = fields.Date(string='End Date', required=True, default=fields.Date.context_today)
    company_id = fields.Many2one('res.company', string='Company', required=True, default=lambda self: self.env.company)

    def action_print(self):
        """Lists every sale/refund actually confirmed sent to RRA in the period —
        same source of truth as the PLU and X/Z reports (ebm.queue, status='sent')."""
        self.ensure_one()
        date_from_dt = datetime.combine(self.date_from, datetime.min.time())
        date_to_dt = datetime.combine(self.date_to, datetime.max.time())

        queues = self.env['ebm.queue'].search([
            ('company_id', '=', self.company_id.id),
            ('status', '=', 'sent'),
            ('operation', 'in', ('sale_invoice', 'refund', 'pos_sale')),
            ('write_date', '>=', date_from_dt),
            ('write_date', '<=', date_to_dt),
        ], order='write_date asc, id asc')

        sales_list = []
        total_amount = 0.0
        total_vat = 0.0
        for q in queues:
            payload = json.loads(q.payload_json or '{}')
            if not payload:
                continue

            doc = q.move_id or q.pos_order_id
            rcpt_no = doc.ebm_rcpt_no if doc else ''

            item_lines = [
                f"{it.get('itemNm', '')} x {it.get('qty', 0):g}"
                for it in payload.get('itemList', [])
            ]
            vat = (float(payload.get('taxAmtA', 0)) + float(payload.get('taxAmtB', 0))
                   + float(payload.get('taxAmtC', 0)) + float(payload.get('taxAmtD', 0)))
            tot_amt = float(payload.get('totAmt', 0))
            rcpt_ty = payload.get('rcptTyCd', 'S')

            sales_dt_raw = payload.get('salesDt', '') or ''
            try:
                invoice_date = datetime.strptime(sales_dt_raw, '%Y%m%d').strftime('%Y-%m-%d')
            except ValueError:
                invoice_date = sales_dt_raw

            sales_list.append({
                'buyer_tin': payload.get('custTin', '') or '',
                'buyer_nm': payload.get('custNm', '') or '',
                'rcpt_no': rcpt_no or '',
                'invoice_date': invoice_date,
                'tot_amt': tot_amt,
                'items': item_lines,
                'vat': vat,
                'receipt_type': 'Refund' if rcpt_ty == 'R' else 'Sale',
                'payment_method': PAYMENT_METHOD_LABELS.get(payload.get('pmtTyCd', '01'), 'OTHER'),
            })
            total_amount += tot_amt
            total_vat += vat

        data = {
            'date_from': self.date_from.strftime('%Y-%m-%d'),
            'date_to': self.date_to.strftime('%Y-%m-%d'),
            'sales_list': sales_list,
            'total_amount': total_amount,
            'total_vat': total_vat,
        }
        return self.env.ref('rra_ebm_connector.action_report_ebm_sales').report_action(self, data=data)


class ReportEbmSales(models.AbstractModel):
    _name = 'report.rra_ebm_connector.report_ebm_sales_template'
    _description = 'EBM Sales Report Parser'

    def _get_report_values(self, docids, data=None):
        docs = self.env['ebm.sales.report.wizard'].browse(docids)
        return {
            'doc_ids': docids,
            'doc_model': 'ebm.sales.report.wizard',
            'docs': docs,
            'date_from': data.get('date_from', ''),
            'date_to': data.get('date_to', ''),
            'sales_list': data.get('sales_list', []),
            'total_amount': data.get('total_amount', 0.0),
            'total_vat': data.get('total_vat', 0.0),
        }
