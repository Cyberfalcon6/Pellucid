# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import UserError


class EbmInitWizard(models.TransientModel):
    _name = 'ebm.init.wizard'
    _description = 'EBM Initialization Wizard'

    company_id = fields.Many2one(
        'res.company', string='Company',
        default=lambda self: self.env.company, required=True,
    )
    tin = fields.Char(string='TIN', required=True,
                      help='Your Taxpayer Identification Number from RRA.')
    branch_id = fields.Char(string='Branch ID', default='00', required=True,
                            help='00 for head office.')
    device_serial = fields.Char(string='Device Serial Number', required=True,
                                help='VSDC serial number assigned by RRA.')
    vsdc_url = fields.Char(string='VSDC URL', default='http://localhost:8080', required=True,
                           help='URL of your locally deployed VSDC WAR.')
    environment = fields.Selection(
        selection=[('production', 'Production'), ('sandbox', 'Sandbox / Test')],
        string='Environment',
        default='sandbox',
        required=True,
    )
    mrc_no = fields.Char(
        string='MRC No ',
        help='Machine Reference Code (exactly 11 characters). Leave blank to receive it from RRA during initialization. '
             'Set this only if RRA has pre-assigned an MRC for your device (format: STR00000060).',
    )

    @api.constrains('mrc_no')
    def _check_mrc_no(self):
        """Validate MRC No is exactly 11 characters if provided."""
        for record in self:
            if record.mrc_no:
                mrc_clean = record.mrc_no.strip()
                if len(mrc_clean) != 11:
                    raise UserError(
                        f'MRC No must be exactly 11 characters. '
                        f'You entered {len(mrc_clean)} characters: "{mrc_clean}"\n\n'
                        f'Format example: STR00000060'
                    )
    sync_products = fields.Boolean(
        string='Sync Products from EBM',
        default=False,
        help='After init, pull any products already registered on this EBM account.',
    )
    result_message = fields.Text(string='Result', readonly=True)
    state = fields.Selection(
        selection=[('draft', 'Draft'), ('done', 'Done')],
        default='draft',
    )

    def action_initialize(self):
        self.ensure_one()
        company = self.company_id
        try:
            company.ebm_do_initialize(
                tin=self.tin,
                branch_id=self.branch_id,
                device_serial=self.device_serial,
                vsdc_url=self.vsdc_url,
                environment=self.environment,
                mrc_no=self.mrc_no or None,
            )
        except UserError as e:
            self.result_message = str(e)
            self.state = 'done'
            return {
                'type': 'ir.actions.act_window',
                'res_model': self._name,
                'res_id': self.id,
                'view_mode': 'form',
                'target': 'new',
            }

        self.result_message = (
            f'✅ EBM initialized successfully for company "{company.name}".\n'
            f'TIN: {self.tin} | Branch: {self.branch_id} | Environment: {self.environment}'
        )
        self.state = 'done'

        if self.sync_products:
            try:
                company.action_sync_codes()
            except Exception as e:
                self.result_message += f'\n⚠️ Code sync warning: {e}'

        return {
            'type': 'ir.actions.act_window',
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'new',
        }
