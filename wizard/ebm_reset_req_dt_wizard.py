# -*- coding: utf-8 -*-
import pytz
from odoo import api, fields, models
from odoo.exceptions import UserError

_RW_TZ = pytz.timezone('Africa/Kigali')

CATEGORY_LABELS = {
    'imports':   'Import Items',
    'purchases': 'Purchase Inbox',
    'notices':   'Notices',
    'codes':     'Standard Codes & Item Classes',
}


class EbmResetReqDtWizard(models.TransientModel):
    _name = 'ebm.reset.req.dt.wizard'
    _description = 'Reset EBM Last Fetch Date'

    company_id = fields.Many2one(
        'res.company', string='Company',
        default=lambda self: self.env.company, required=True,
    )
    category = fields.Selection([
        ('imports',   'Import Items'),
        ('purchases', 'Purchase Inbox'),
        ('notices',   'Notices'),
        ('codes',     'Standard Codes & Item Classes'),
    ], string='Category', required=True, default='imports',
       help='Which inbox / data set to reset the fetch date for.')

    new_req_dt = fields.Datetime(
        string='Reset Fetch Date To', required=True,
        help='The next fetch will retrieve records modified AFTER this point in time.',
    )
    current_val = fields.Char(
        string='Current Value', compute='_compute_current_val', store=False,
    )

    @api.depends('category', 'company_id')
    def _compute_current_val(self):
        for rec in self:
            co = rec.company_id
            if not co:
                rec.current_val = '—'
                continue
            if rec.category == 'imports':
                rec.current_val = str(co.ebm_last_import_req_dt) if co.ebm_last_import_req_dt else 'Not set (will fetch from epoch)'
            elif rec.category == 'purchases':
                rec.current_val = str(co.ebm_last_purchase_req_dt) if co.ebm_last_purchase_req_dt else 'Not set (will fetch from epoch)'
            elif rec.category == 'notices':
                rec.current_val = str(co.ebm_last_notice_req_dt) if co.ebm_last_notice_req_dt else 'Not set (will fetch from epoch)'
            elif rec.category == 'codes':
                rec.current_val = co.ebm_last_sync_dt or 'Not set (will fetch from epoch)'
            else:
                rec.current_val = '—'

    def action_reset(self):
        self.ensure_one()
        if not self.new_req_dt:
            raise UserError('Please select a date.')

        co = self.company_id.sudo()
        label = CATEGORY_LABELS.get(self.category, self.category)

        if self.category == 'imports':
            co.write({'ebm_last_import_req_dt': self.new_req_dt})
        elif self.category == 'purchases':
            co.write({'ebm_last_purchase_req_dt': self.new_req_dt})
        elif self.category == 'notices':
            co.write({'ebm_last_notice_req_dt': self.new_req_dt})
        elif self.category == 'codes':
            # ebm_last_sync_dt is a Char in YYYYMMDDHHMMSS (Kigali local time).
            dt_local = pytz.utc.localize(self.new_req_dt).astimezone(_RW_TZ)
            co.write({'ebm_last_sync_dt': dt_local.strftime('%Y%m%d%H%M%S')})

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Fetch Date Reset',
                'message': (
                    f'{label} fetch date has been reset to {self.new_req_dt}. '
                    'The next fetch will retrieve records from that point onward.'
                ),
                'type': 'success',
                'sticky': False,
            },
        }

    def action_reset_and_fetch(self):
        """Reset the date then immediately trigger a fetch for the chosen category."""
        self.ensure_one()
        self.action_reset()

        if self.category == 'imports':
            return self.env['ebm.import.inbox'].with_company(self.company_id).action_fetch_from_rra()
        elif self.category == 'purchases':
            return self.env['ebm.purchase.inbox'].with_company(self.company_id).action_fetch_from_rra()
        elif self.category == 'notices':
            return self.company_id.action_fetch_ebm_notices()
        elif self.category == 'codes':
            return self.company_id.action_sync_codes()

        return {'type': 'ir.actions.act_window_close'}


class ResCompanyResetReqDt(models.Model):
    """Adds the wizard-opening actions to res.company.

    Kept in the wizard file (not res_company.py) so that all wizard-related
    company buttons are registered in one place — same pattern as
    ResCompanyImportFetch in ebm_import_inbox.py.
    """
    _inherit = 'res.company'

    def _open_reset_req_dt_wizard(self, category):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': 'Reset EBM Fetch Date',
            'res_model': 'ebm.reset.req.dt.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_company_id': self.id, 'default_category': category},
        }

    def action_reset_import_req_dt(self):
        return self._open_reset_req_dt_wizard('imports')

    def action_reset_purchase_req_dt(self):
        return self._open_reset_req_dt_wizard('purchases')

    def action_reset_notice_req_dt(self):
        return self._open_reset_req_dt_wizard('notices')

    def action_reset_codes_req_dt(self):
        return self._open_reset_req_dt_wizard('codes')
