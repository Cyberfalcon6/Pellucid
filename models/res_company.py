# -*- coding: utf-8 -*-
import logging
from odoo import api, fields, models
from odoo.exceptions import UserError
from ..vsdc_client import VSDCClient, EBMConnectionError, EBMAPIError

_logger = logging.getLogger(__name__)


class ResCompany(models.Model):
    _inherit = 'res.company'

    # ─── EBM Connection Settings ─────────────────────────────────────────────

    ebm_enabled = fields.Boolean(
        string='EBM Enabled',
        default=False,
        help='Enable RRA EBM 2.1 integration for this company.',
    )
    ebm_tin = fields.Char(
        string='TIN',
        help='Taxpayer Identification Number registered with RRA.',
    )
    ebm_branch_id = fields.Char(
        string='Branch ID',
        default='00',
        help='Branch/office ID (00 for head office).',
    )
    ebm_device_serial = fields.Char(
        string='Device Serial Number',
        help='VSDC serial number assigned by RRA.',
    )
    ebm_vsdc_url = fields.Char(
        string='VSDC URL',
        default='http://localhost:8080',
        help='Base URL of your locally deployed VSDC WAR (e.g. http://localhost:8080).',
    )
    ebm_environment = fields.Selection(
        selection=[
            ('production', 'Production'),
            ('sandbox', 'Sandbox / Test'),
        ],
        string='Environment',
        default='sandbox',
    )
    ebm_initialized = fields.Boolean(
        string='EBM Initialized',
        default=False,
        readonly=True,
    )
    ebm_last_sync_dt = fields.Char(
        string='Last Code Sync',
        readonly=True,
        help='Last datetime codes were pulled from EBM server.',
    )

    # ─── Computed display ────────────────────────────────────────────────────

    ebm_status = fields.Selection(
        selection=[
            ('not_configured', 'Not Configured'),
            ('configured', 'Configured - Not Initialized'),
            ('active', 'Active'),
        ],
        string='EBM Status',
        compute='_compute_ebm_status',
    )

    @api.depends('ebm_enabled', 'ebm_initialized', 'ebm_tin', 'ebm_vsdc_url')
    def _compute_ebm_status(self):
        for rec in self:
            if not rec.ebm_enabled or not rec.ebm_tin or not rec.ebm_vsdc_url:
                rec.ebm_status = 'not_configured'
            elif not rec.ebm_initialized:
                rec.ebm_status = 'configured'
            else:
                rec.ebm_status = 'active'

    # ─── VSDC client factory ─────────────────────────────────────────────────

    def _get_vsdc_client(self):
        self.ensure_one()
        if not self.ebm_tin:
            raise UserError('EBM TIN is not set on this company.')
        if not self.ebm_vsdc_url:
            raise UserError('VSDC URL is not set on this company.')
        return VSDCClient(
            vsdc_url=self.ebm_vsdc_url,
            tin=self.ebm_tin,
            branch_id=self.ebm_branch_id or '00',
            device_serial=self.ebm_device_serial or '',
            timeout=30,
        )

    # ─── Initialization ──────────────────────────────────────────────────────

    def action_ebm_initialize(self):
        """Launch the EBM initialization wizard."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': 'Connect to RRA / EBM',
            'res_model': 'ebm.init.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_company_id': self.id},
        }

    def ebm_do_initialize(self, tin, branch_id, device_serial, vsdc_url, environment):
        """Called by wizard to perform the actual handshake."""
        self.ensure_one()
        self.write({
            'ebm_tin': tin,
            'ebm_branch_id': branch_id,
            'ebm_device_serial': device_serial,
            'ebm_vsdc_url': vsdc_url,
            'ebm_environment': environment,
            'ebm_enabled': True,
            'ebm_initialized': False,
        })
        client = self._get_vsdc_client()
        try:
            result = client.initialize()
        except (EBMConnectionError, EBMAPIError) as e:
            self.env['ebm.log'].sudo().create_log(
                company=self,
                operation='initialization',
                status='error',
                message=str(e),
            )
            raise UserError(str(e))

        self.write({'ebm_initialized': True})
        self.env['ebm.log'].sudo().create_log(
            company=self,
            operation='initialization',
            status='success',
            message='EBM initialized successfully.',
            response=str(result),
        )
        return result

    # ─── Sync standard codes ─────────────────────────────────────────────────

    def action_sync_codes(self):
        self.ensure_one()
        if not self.ebm_initialized:
            raise UserError('Please initialize EBM first.')
        client = self._get_vsdc_client()
        try:
            codes = client.get_codes(self.ebm_last_sync_dt)
            item_classes = client.get_item_classes(self.ebm_last_sync_dt)
        except (EBMConnectionError, EBMAPIError) as e:
            raise UserError(str(e))
        from ..vsdc_client import VSDCClient as _C
        self.ebm_last_sync_dt = _C.now_dt()
        return {'codes': codes, 'item_classes': item_classes}
