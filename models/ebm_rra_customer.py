# -*- coding: utf-8 -*-
import logging
from odoo import api, fields, models
from odoo.exceptions import UserError
from ..vsdc_client import EBMConnectionError, EBMAPIError

_logger = logging.getLogger(__name__)


class EbmRraCustomer(models.Model):
    _name = 'ebm.rra.customer'
    _description = 'RRA Registered Customer'
    _order = 'tin'
    _rec_name = 'taxpr_nm'

    company_id = fields.Many2one(
        'res.company', string='Company', required=True,
        default=lambda self: self.env.company,
    )
    tin = fields.Char(string='TIN', required=True, index=True)
    taxpr_nm = fields.Char(string='Registered Name')
    bhf_id = fields.Char(string='Branch ID')
    adrs = fields.Char(string='Address')
    use_yn = fields.Char(string='Active')
    last_fetched = fields.Datetime(string='Last Fetched', readonly=True)

    # Link to Odoo partner if one exists with the same TIN
    partner_id = fields.Many2one(
        'res.partner', string='Odoo Contact', compute='_compute_partner_id', store=True,
    )

    @api.depends('tin')
    def _compute_partner_id(self):
        for rec in self:
            if rec.tin:
                partner = self.env['res.partner'].search(
                    [('vat', '=', rec.tin)], limit=1
                )
                rec.partner_id = partner
            else:
                rec.partner_id = False

    @api.model
    def action_fetch_from_rra(self):
        """Fetch all registered customers from RRA /customers/selectCustomer
        and upsert them into this model for the current company."""
        company = self.env.company
        if not company.ebm_initialized:
            raise UserError('EBM is not initialized for this company.')
        client = company._get_vsdc_client()
        try:
            result = client.get_tin_list()
        except (EBMConnectionError, EBMAPIError) as e:
            raise UserError(f'Could not fetch customers from RRA: {e}')

        tin_records = []
        if result and result.get('data'):
            tin_records = result['data'].get('tinList', [])

        if not tin_records:
            raise UserError('RRA returned an empty customer list.')

        now = fields.Datetime.now()
        created = updated = 0

        for entry in tin_records:
            tin = (entry.get('tin') or '').strip()
            if not tin:
                continue
            existing = self.search([('tin', '=', tin), ('company_id', '=', company.id)], limit=1)
            vals = {
                'tin': tin,
                'taxpr_nm': entry.get('taxprNm') or entry.get('custNm') or entry.get('name') or '',
                'bhf_id': entry.get('bhfId') or '',
                'adrs': entry.get('adrs') or '',
                'use_yn': entry.get('useYn') or 'Y',
                'last_fetched': now,
                'company_id': company.id,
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
                'title': 'RRA Customers Fetched',
                'message': f'{created} new, {updated} updated from RRA customer list.',
                'type': 'success',
                'sticky': False,
            }
        }
