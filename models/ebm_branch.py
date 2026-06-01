# -*- coding: utf-8 -*-
import logging
from odoo import api, fields, models
from odoo.exceptions import UserError
from ..vsdc_client import EBMConnectionError, EBMAPIError

_logger = logging.getLogger(__name__)


class EbmBranch(models.Model):
    _name = 'ebm.branch'
    _description = 'RRA Branch'
    _order = 'company_id, bhf_id'
    _rec_name = 'bhf_nm'

    company_id = fields.Many2one(
        'res.company', string='Company', required=True,
        default=lambda self: self.env.company, readonly=True,
    )
    bhf_id    = fields.Char(string='Branch ID',     required=True, index=True)
    bhf_nm    = fields.Char(string='Branch Name')
    bhf_stts_cd = fields.Char(string='Status Code')
    hq_yn     = fields.Char(string='Head Office')
    prv_nc_cd = fields.Char(string='Province Code')
    dstrt_cd  = fields.Char(string='District Code')
    sctr_cd   = fields.Char(string='Sector Code')
    loc_desc  = fields.Char(string='Location')
    mgr_nm    = fields.Char(string='Manager Name')
    mgr_tel_no = fields.Char(string='Manager Phone')
    mgr_email = fields.Char(string='Manager Email')
    last_fetched = fields.Datetime(string='Last Fetched', readonly=True)

    @api.model
    def action_fetch_from_rra(self):
        """Fetch all branches for this TIN from RRA /branches/selectBranches."""
        company = self.env.company
        if not company.ebm_initialized:
            raise UserError('EBM is not initialized for this company.')
        client = company._get_vsdc_client()
        try:
            result = client.get_branch_list()
        except (EBMConnectionError, EBMAPIError) as e:
            raise UserError(f'Could not fetch branches from RRA: {e}')

        rc = str((result or {}).get('resultCd', ''))
        if rc not in ('000', '001'):
            raise UserError(f'RRA error [{rc}]: {result.get("resultMsg", "Unknown error")}')

        branch_list = ((result.get('data') or {}).get('bhfList') or [])
        now = fields.Datetime.now()
        created = updated = 0

        for entry in branch_list:
            bhf_id = (entry.get('bhfId') or '').strip()
            if not bhf_id:
                continue
            existing = self.search([
                ('company_id', '=', company.id),
                ('bhf_id', '=', bhf_id),
            ], limit=1)
            vals = {
                'company_id': company.id,
                'bhf_id':     bhf_id,
                'bhf_nm':     entry.get('bhfNm') or '',
                'bhf_stts_cd': entry.get('bhfSttsCd') or '',
                'hq_yn':      entry.get('hqYn') or 'N',
                'prv_nc_cd':  entry.get('prvncCd') or '',
                'dstrt_cd':   entry.get('dstrtCd') or '',
                'sctr_cd':    entry.get('sctrCd') or '',
                'loc_desc':   entry.get('locDesc') or '',
                'mgr_nm':     entry.get('mgrNm') or '',
                'mgr_tel_no': entry.get('mgrTelNo') or '',
                'mgr_email':  entry.get('mgrEmail') or '',
                'last_fetched': now,
            }
            if existing:
                existing.write(vals)
                updated += 1
            else:
                self.create(vals)
                created += 1

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'RRA Branches Fetched',
                'message': f'{created} new, {updated} updated from RRA.',
                'type': 'success' if (created + updated) else 'warning',
                'sticky': False,
            },
        }


class ResCompanyBranch(models.Model):
    _inherit = 'res.company'

    ebm_branch_ids = fields.One2many(
        'ebm.branch', 'company_id', string='RRA Branches',
    )

    def action_fetch_branch_list(self):
        """Fetch branches from RRA — callable from the company EBM tab."""
        self.ensure_one()
        return self.env['ebm.branch'].with_company(self).action_fetch_from_rra()
