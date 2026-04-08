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

