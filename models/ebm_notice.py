# -*- coding: utf-8 -*-
import hashlib
import json
import logging
from datetime import datetime
from odoo import api, fields, models
from odoo.exceptions import UserError
from .ebm_purchase_inbox import _dt_to_rra

_logger = logging.getLogger(__name__)


class EbmNotice(models.Model):
    _name = 'ebm.notice'
    _description = 'EBM VSDC Notice'
    _order = 'notice_dt desc, id desc'

    company_id = fields.Many2one('res.company', string='Company', required=True, default=lambda self: self.env.company)
    notice_id = fields.Char(string='Notice ID', index=True)
    notice_dt = fields.Datetime(string='Notice Date', index=True)
    notice_type = fields.Char(string='Notice Type')
    summary = fields.Char(string='Title')
    message = fields.Text(string='Content')
    detail_url = fields.Char(string='Detail URL', readonly=True)
    registrar_name = fields.Char(string='Issued By', readonly=True)
    payload_hash = fields.Char(string='Payload Hash', index=True, copy=False)
    payload_json = fields.Text(string='Raw Payload JSON', readonly=True)
    last_req_dt = fields.Datetime(string='Fetched At', readonly=True)

    @api.model
    def create_from_vsdc(self, company, notice_data):
        if not isinstance(notice_data, dict):
            raise UserError('Invalid notice payload from VSDC.')

        payload_json = json.dumps(notice_data, sort_keys=True, default=str)
        payload_hash = hashlib.sha1(payload_json.encode('utf-8')).hexdigest()

        existing = self.search([('company_id', '=', company.id), ('payload_hash', '=', payload_hash)], limit=1)
        if existing:
            return existing

        # noticeNo / noticeId / id
        notice_id = str(notice_data.get('noticeNo') or notice_data.get('noticeId') or notice_data.get('id') or '')

        # regDt is yyyyMMddHHmmss — parse it first, fall back to other date fields
        notice_dt = False
        reg_dt_str = notice_data.get('regDt') or ''
        if reg_dt_str and len(reg_dt_str) >= 14:
            try:
                notice_dt = datetime.strptime(reg_dt_str[:14], '%Y%m%d%H%M%S')
            except ValueError:
                pass
        if not notice_dt:
            raw_dt = notice_data.get('noticeDt') or notice_data.get('noticeDate') or notice_data.get('createdAt')
            if raw_dt and isinstance(raw_dt, str):
                try:
                    notice_dt = fields.Datetime.to_datetime(raw_dt)
                except Exception:
                    pass

        summary = (notice_data.get('title') or notice_data.get('summary')
                   or notice_data.get('noticeMsg') or notice_id or 'VSDC Notice')
        message = (notice_data.get('cont') or notice_data.get('noticeMsg')
                   or notice_data.get('message') or notice_data.get('detail') or '')
        detail_url = notice_data.get('dtlUrl') or notice_data.get('detailUrl') or ''
        registrar_name = notice_data.get('regrNm') or notice_data.get('registrarName') or ''

        return self.create({
            'company_id': company.id,
            'notice_id': notice_id,
            'notice_dt': notice_dt,
            'notice_type': notice_data.get('noticeType') or notice_data.get('type') or '',
            'summary': summary,
            'message': message,
            'detail_url': detail_url,
            'registrar_name': registrar_name,
            'payload_hash': payload_hash,
            'payload_json': payload_json,
            'last_req_dt': fields.Datetime.now(),
        })


    @api.model
    def action_fetch_notices(self):
        """Fetch notices for the current company — called from the notices list view."""
        return self.env.company.action_fetch_ebm_notices()


class ResCompany(models.Model):
    _inherit = 'res.company'

    def action_fetch_ebm_notices(self):
        self.ensure_one()
        if not self.ebm_enabled:
            raise UserError('EBM is not enabled for this company.')
        if not self.ebm_initialized:
            raise UserError('EBM is not initialized for this company.')

        client = self._get_vsdc_client()
        last_req_dt_value = _dt_to_rra(self.ebm_last_notice_req_dt)
        result = client.get_notices(last_req_dt=last_req_dt_value)
        if isinstance(result, dict):
            notices = result.get('data') or result
        else:
            notices = result
        if notices is None:
            notices = []
        if not isinstance(notices, (list, tuple)):
            notices = [notices]

        # Expand noticeList wrapper if the VSDC returns { "noticeList": [...] }
        expanded = []
        for item in notices:
            if isinstance(item, dict) and 'noticeList' in item:
                expanded.extend(item.get('noticeList') or [])
            else:
                expanded.append(item)

        created = 0
        for notice_data in expanded:
            if not isinstance(notice_data, dict):
                continue
            notice = self.env['ebm.notice'].sudo().create_from_vsdc(self, notice_data)
            if notice:
                created += 1

        # Only advance the cursor when RRA actually returned notices.
        if expanded:
            self.sudo().write({'ebm_last_notice_req_dt': fields.Datetime.now()})

        action = self.env.ref('rra_ebm_connector.action_ebm_notices').read()[0]
        action['domain'] = [('company_id', '=', self.id)]
        action['context'] = {'default_company_id': self.id}
        return action
