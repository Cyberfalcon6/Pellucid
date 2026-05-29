# -*- coding: utf-8 -*-
import logging
from odoo import api, fields, models
from odoo.exceptions import UserError
from ..vsdc_client import EBMConnectionError, EBMAPIError

_logger = logging.getLogger(__name__)


class ResPartner(models.Model):
    _inherit = 'res.partner'

    ebm_tin_valid = fields.Selection(
        selection=[
            ('not_checked', 'Not Checked'),
            ('valid', 'Valid'),
            ('invalid', 'Invalid'),
        ],
        string='EBM TIN Status',
        default='not_checked',
        readonly=True,
    )
    ebm_tax_ty_cd = fields.Selection(
        selection=[
            ('A', 'A - Tax Exempt'),
            ('B', 'B - 18% VAT (Standard)'),
            ('C', 'C - Zero Rated'),
            ('D', 'D - Special Exempt'),
        ],
        string='EBM Default Tax Type',
        default='B',
        help='Default EBM tax type applied when invoicing this customer. '
             'Used to pre-populate invoice lines.',
    )
    ebm_tax_exempt = fields.Boolean(
        string='Tax Exempt Customer',
        default=False,
        help='If enabled, this customer is treated as tax-exempt (Type A) '
             'by default on EBM submissions.',
    )
    ebm_exemption_reason = fields.Char(
        string='Exemption Reason',
        help='Reason for tax exemption (e.g. diplomatic, government, NGO).',
    )

    def action_validate_tin_ebm(self):
        """Look up partner TIN(s) in the RRA customer list.

        Calls /customers/selectCustomer, finds the matching record, updates
        the TIN validity status, and shows the name as registered with RRA.
        This is the primary way the CIS consumes the Customer API.
        """
        self.ensure_one()
        company = self.env.company
        if not company.ebm_initialized:
            raise UserError('EBM is not initialized for this company.')
        if not self.vat:
            raise UserError('Please set a TIN on this contact first.')
        client = company._get_vsdc_client()
        try:
            result = client.get_tin_list()
        except (EBMConnectionError, EBMAPIError) as e:
            raise UserError(f'Could not fetch customer list from RRA: {e}')

        tin_records = []
        
        if result and result.get('data'):
            tin_records = result['data'].get('tinList', [])

        tin = (self.vat or '').strip()
        match = next((t for t in tin_records if (t.get('tin') or '').strip() == tin), None)

        if match:
            self.ebm_tin_valid = 'valid'
            rra_name = match.get('taxprNm') or match.get('custNm') or match.get('name') or ''
            msg = f'TIN {tin} is registered with RRA.'
            if rra_name:
                msg += f'\nRegistered name: {rra_name}'
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': 'RRA Customer Found',
                    'message': msg,
                    'type': 'success',
                    'sticky': False,
                }
            }
        else:
            self.ebm_tin_valid = 'invalid'
            return {  
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': 'TIN Not Found',
                    'message': f'TIN {tin} is not found in the RRA customer database.',
                    'type': 'danger',
                    'sticky': False,
                }
            }

