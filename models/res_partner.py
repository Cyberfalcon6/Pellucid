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
        """Validate partner TIN against RRA TIN list."""
        company = self.env.company
        if not company.ebm_initialized:
            raise UserError('EBM is not initialized for this company.')
        client = company._get_vsdc_client()
        try:
            result = client.get_tin_list()
        except (EBMConnectionError, EBMAPIError) as e:
            raise UserError(f'Could not fetch TIN list from EBM: {e}')

        tin_list = []
        if result and result.get('data'):
            tin_list = [t.get('tin') for t in result['data'].get('tinList', [])]

        for partner in self:
            if not partner.vat:
                partner.ebm_tin_valid = 'not_checked'
                continue
            partner.ebm_tin_valid = 'valid' if partner.vat in tin_list else 'invalid'

