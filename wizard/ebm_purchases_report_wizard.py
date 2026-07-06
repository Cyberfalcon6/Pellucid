# -*- coding: utf-8 -*-
import json
from datetime import datetime
from odoo import models, fields


class EbmPurchasesReportWizard(models.TransientModel):
    _name = 'ebm.purchases.report.wizard'
    _description = 'EBM Purchases Report Wizard'

    filter_by_date = fields.Boolean(string='Restrict to a date range')
    date_from = fields.Date(string='Start Date')
    date_to = fields.Date(string='End Date')
    company_id = fields.Many2one('res.company', string='Company', required=True, default=lambda self: self.env.company)

    def action_print(self):
        """Lists every purchase inbox record RRA sent us, regardless of approval
        status — what counts here is what RRA sent, not what we've processed.
        By default this covers all records; the date range is an optional narrowing."""
        self.ensure_one()
        domain = [('company_id', '=', self.company_id.id)]
        if self.filter_by_date and self.date_from:
            domain.append(('last_req_dt', '>=', datetime.combine(self.date_from, datetime.min.time())))
        if self.filter_by_date and self.date_to:
            domain.append(('last_req_dt', '<=', datetime.combine(self.date_to, datetime.max.time())))

        records = self.env['ebm.purchase.inbox'].search(domain, order='last_req_dt asc, id asc')

        purchases_list = []
        for rec in records:
            try:
                items = json.loads(rec.item_list_json or '[]')
            except Exception:
                items = []
            item_lines = [
                f"{it.get('itemNm', '')}=>{it.get('itemCd', '')}=>{it.get('qty', 0):g}{it.get('qtyUnitCd', '')}"
                for it in items
            ]
            purchases_list.append({
                'spplr_tin': rec.spplr_tin or '',
                'spplr_nm': rec.spplr_nm or '',
                'rra_invc_no': rec.rra_invc_no or '',
                'request_date': rec.last_req_dt.strftime('%Y-%m-%d') if rec.last_req_dt else '',
                'tot_amt': rec.tot_amt,
                'items': item_lines,
                'tot_item_cnt': rec.tot_item_cnt,
            })

        data = {
            'date_from': self.date_from.strftime('%Y-%m-%d') if (self.filter_by_date and self.date_from) else 'All',
            'date_to': self.date_to.strftime('%Y-%m-%d') if (self.filter_by_date and self.date_to) else 'All',
            'purchases_list': purchases_list,
        }
        return self.env.ref('rra_ebm_connector.action_report_ebm_purchases').report_action(self, data=data)


class ReportEbmPurchases(models.AbstractModel):
    _name = 'report.rra_ebm_connector.report_ebm_purchases_template'
    _description = 'EBM Purchases Report Parser'

    def _get_report_values(self, docids, data=None):
        docs = self.env['ebm.purchases.report.wizard'].browse(docids)
        return {
            'doc_ids': docids,
            'doc_model': 'ebm.purchases.report.wizard',
            'docs': docs,
            'date_from': data.get('date_from', ''),
            'date_to': data.get('date_to', ''),
            'purchases_list': data.get('purchases_list', []),
        }
