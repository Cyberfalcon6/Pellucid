# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError
from ..vsdc_client import EBMConnectionError, EBMAPIError


class ResPartner(models.Model):
    _inherit = 'res.partner'

    @api.constrains('vat')
    def _check_ebm_tin_format(self):
        # RRA TINs are exactly 9 digits. Cashiers were typing customer phone
        # numbers (10 digits, leading 0) into the POS TIN field; the sale then
        # passes saveSales but every stock IO dead-letters with [910].
        for partner in self:
            vat = (partner.vat or '').strip()
            if vat and not (len(vat) == 9 and vat.isdigit()):
                raise ValidationError(
                    "TIN must be exactly 9 digits — '%s' is not a valid RRA TIN. "
                    "If this is a phone number, enter it in the Phone field instead, "
                    "and leave the TIN empty for customers without one." % vat
                )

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

    @api.model
    def check_tin_with_rra(self, tin, company=None):
        """Global TIN validity check against RRA. Callable from any model.

        Returns a dict: {'valid': bool, 'name': str|None, 'error': str|None}

        'error' is set only when the RRA call itself failed (connection, API error).
        'valid' False with error=None means the TIN was not found in RRA's database.

        TO ACTIVATE THE PER-TIN ENDPOINT once RRA fixes it (spec §3.3.2.3):
          Replace the entire "# --- fallback ---" block below with:

            result = client.get_customer_by_tin(tin)
            cust_list = (result or {}).get('data', {}).get('custList', []) or []
            match = next((c for c in cust_list if (c.get('tin') or '').strip() == tin), None)
            name = (match or {}).get('taxprNm') or None
            return {'valid': bool(match), 'name': name, 'error': None}
        """
        company = company or self.env.company
        if not company.ebm_initialized:
            return {'valid': False, 'name': None, 'error': 'EBM not initialized for this company'}

        tin = (tin or '').strip()
        if not tin:
            return {'valid': False, 'name': None, 'error': 'No TIN provided'}

        client = company._get_vsdc_client()

        # --- fallback: bulk list scan (remove once get_customer_by_tin is active) ---
        try:
            result = client.get_tin_list()
        except (EBMConnectionError, EBMAPIError) as e:
            return {'valid': False, 'name': None, 'error': str(e)}

        tin_records = (result or {}).get('data', {}).get('tinList', []) or []
        match = next((t for t in tin_records if (t.get('tin') or '').strip() == tin), None)
        # --- end fallback ---

        if match:
            name = match.get('taxprNm') or match.get('custNm') or match.get('name') or None
            return {'valid': True, 'name': name, 'error': None}
        return {'valid': False, 'name': None, 'error': None}

    def action_validate_tin_ebm(self):
        """Button action: validate this partner's TIN against RRA and update ebm_tin_valid."""
        self.ensure_one()
        if not self.vat:
            raise UserError('Please set a TIN on this contact first.')

        check = self.check_tin_with_rra(self.vat)

        if check['error']:
            raise UserError(f"Could not reach RRA: {check['error']}")

        if check['valid']:
            self.ebm_tin_valid = 'valid'
            msg = f"TIN {self.vat} is registered with RRA."
            if check['name']:
                msg += f"\nRegistered name: {check['name']}"
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {'title': 'RRA Customer Found', 'message': msg,
                           'type': 'success', 'sticky': False},
            }
        else:
            self.ebm_tin_valid = 'invalid'
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {'title': 'TIN Not Found',
                           'message': f"TIN {self.vat} is not found in the RRA customer database.",
                           'type': 'danger', 'sticky': False},
            }

