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
    ebm_sdc_id = fields.Char(string='SDC ID', readonly=True)
    ebm_mrc_no = fields.Char(string='MRC No', readonly=True)
    ebm_intrl_key = fields.Char(string='Internal Key', readonly=True)
    ebm_sign_key = fields.Char(string='Signature Key', readonly=True)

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


    # ─── Manual Initialization ───────────────────────────────────────────────
    def action_ebm_manual_initialize(self):
        self.ensure_one()
        
        if self.ebm_status == 'active':
            raise UserError("This device is already initialized and active.")

        client = self._get_vsdc_client()
        
        try:
            result = client.manual_initialize(vsdc_url=self.ebm_vsdc_url)
            init_data = result.get('data') or {}
            
            self.write({
                'ebm_sdc_id': init_data.get('sdcId'),
                'ebm_mrc_no': init_data.get('mrcNo'),
                'ebm_intrl_key': init_data.get('intrlKey'),
                'ebm_sign_key': init_data.get('signKey'),
                'ebm_initialized': True,
            })
            
            # log full result for auditing (crucial if keys are ever lost)
            if 'ebm.log' in self.env:
                self.env['ebm.log'].sudo().create_log(
                    company=self,
                    operation='initialization',
                    status='success' if result.get('resultCd') == '000' else 'warning',
                    message=f"RRA [rc={result.get('resultCd')}]: {result.get('resultMsg', 'Success')}",
                    response=str(result),
                )
            
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': 'EBM Verified',
                    'message': 'Device successfully verified and synced with RRA!',
                    'type': 'success',
                    'sticky': False,
                }
            }
                
        except EBMAPIError as e:
            raise UserError(f"RRA Initialization Failed: {str(e)}")
        except Exception as e:
            raise UserError(f"Could not connect to VSDC Bridge: {str(e)}")



    # ─── Sync standard codes ─────────────────────────────────────────────────

    def action_sync_codes(self):
        self.ensure_one()
        client = self._get_vsdc_client()
        try:
            codes_result = client.get_codes(self.ebm_last_sync_dt)
            cls_result = client.get_item_classes(self.ebm_last_sync_dt)
            
            # Check for API-level errors (like 900 - No Header Info)
            for res, label in [(codes_result, 'Codes'), (cls_result, 'Item Classes')]:
                rc = str(res.get('resultCd', '000'))
                if rc != '000':
                    msg = res.get('resultMsg') or f"Unknown EBM error {rc}"
                    raise UserError(f"RRA Sync Error ({label}): {msg} (Code: {rc})")
                    
        except EBMConnectionError as e:
            raise UserError(f"Connection Failed: {str(e)}")
        except EBMAPIError as e:
            raise UserError(f"RRA API Error: {str(e)}")

        # Persist item class codes to the searchable model
        item_cls_list = (cls_result.get('data') or {}).get('itemClsList', [])
        new_count = 0
        if item_cls_list:
            new_count = self.env['ebm.item.class'].sync_from_vsdc(item_cls_list)

        from ..vsdc_client import VSDCClient as _C
        self.ebm_last_sync_dt = _C.now_dt()

        total = self.env['ebm.item.class'].sudo().search_count([])
        msg = (
            f'Sync complete. {new_count} new item class(es) added '
            f'({total} total in database).'
            if item_cls_list
            else 'Sync complete. No new item classes returned (list may already be current).'
        )
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Standard Codes Synced',
                'message': msg,
                'type': 'success',
                'sticky': False,
            },
        }
