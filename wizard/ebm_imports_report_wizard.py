# -*- coding: utf-8 -*-
from datetime import datetime
from odoo import models, fields


class EbmImportsReportWizard(models.TransientModel):
    _name = 'ebm.imports.report.wizard'
    _description = 'EBM Imports Report Wizard'

    date_from = fields.Date(string='Start Date', required=True, default=fields.Date.context_today)
    date_to = fields.Date(string='End Date', required=True, default=fields.Date.context_today)
    company_id = fields.Many2one('res.company', string='Company', required=True, default=lambda self: self.env.company)

    def action_print(self):
        """Lists every import inbox record RRA sent us in the period, regardless of
        approval status — what counts here is what RRA sent, not what we've processed."""
        self.ensure_one()
        date_from_dt = datetime.combine(self.date_from, datetime.min.time())
        date_to_dt = datetime.combine(self.date_to, datetime.max.time())

        records = self.env['ebm.import.inbox'].search([
            ('company_id', '=', self.company_id.id),
            ('last_req_dt', '>=', date_from_dt),
            ('last_req_dt', '<=', date_to_dt),
        ], order='last_req_dt asc, id asc')

        imports_list = [{
            'request_date': rec.last_req_dt.strftime('%Y-%m-%d') if rec.last_req_dt else '',
            'declaration_no': rec.declaration_no or '',
            'item_nm': rec.item_nm or '',
            'qty': rec.qty,
            'qty_unit_cd': rec.qty_unit_cd or '',
            'spplr_nm': rec.spplr_nm or '',
            'agnt_nm': rec.agnt_nm or '',
            'invc_fcur_amt': rec.invc_fcur_amt,
            'invc_fcur_cd': rec.invc_fcur_cd or '',
        } for rec in records]

        data = {
            'date_from': self.date_from.strftime('%Y-%m-%d'),
            'date_to': self.date_to.strftime('%Y-%m-%d'),
            'imports_list': imports_list,
        }
        return self.env.ref('rra_ebm_connector.action_report_ebm_imports').report_action(self, data=data)


class ReportEbmImports(models.AbstractModel):
    _name = 'report.rra_ebm_connector.report_ebm_imports_template'
    _description = 'EBM Imports Report Parser'

    def _get_report_values(self, docids, data=None):
        docs = self.env['ebm.imports.report.wizard'].browse(docids)
        return {
            'doc_ids': docids,
            'doc_model': 'ebm.imports.report.wizard',
            'docs': docs,
            'date_from': data.get('date_from', ''),
            'date_to': data.get('date_to', ''),
            'imports_list': data.get('imports_list', []),
        }
