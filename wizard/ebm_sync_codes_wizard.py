# -*- coding: utf-8 -*-
from odoo import fields, models
from odoo.exceptions import UserError


class EbmSyncCodesWizard(models.TransientModel):
    _name = 'ebm.sync.codes.wizard'
    _description = 'EBM Sync Standard Codes'

    company_id = fields.Many2one('res.company', default=lambda s: s.env.company)
    result_message = fields.Text(readonly=True)
    state = fields.Selection([('draft', 'Draft'), ('done', 'Done')], default='draft')

    def action_sync(self):
        self.ensure_one()
        try:
            result = self.company_id.action_sync_codes()
            codes = result.get('codes', {})
            classes = result.get('item_classes', {})
            self.result_message = (
                f'✅ Sync complete.\n'
                f'Codes fetched: {len((codes.get("data") or {}).get("codeList", []))}\n'
                f'Item classes fetched: {len((classes.get("data") or {}).get("itemClsList", []))}'
            )
        except UserError as e:
            self.result_message = f'❌ Sync failed: {e}'
        self.state = 'done'
        return {
            'type': 'ir.actions.act_window',
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'new',
        }
