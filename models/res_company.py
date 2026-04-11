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
    ebm_price_type = fields.Selection(
        selection=[
            ('inclusive', 'Tax Inclusive (Recommended for EBM 2.1)'),
            ('exclusive', 'Tax Exclusive'),
        ],
        string='EBM Price Computation',
        default='inclusive',
        help='Determine how prices and discounts are calculated for the EBM payload.'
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
    ebm_codes_sync_state = fields.Selection(
        selection=[
            ('idle', 'Idle'),
            ('syncing', 'Syncing…'),
            ('error', 'Last Sync Failed'),
        ],
        string='Codes Sync State',
        default='idle',
        readonly=True,
        help='Async state of the Sync Standard Codes from RRA operation.',
    )
    ebm_codes_sync_error = fields.Char(
        string='Sync Error',
        readonly=True,
        help='Reason the last code sync failed. Cleared on next successful sync.',
    )
    ebm_sdc_id = fields.Char(string='SDC ID', readonly=True)
    ebm_mrc_no = fields.Char(string='MRC No', readonly=True)
    ebm_intrl_key = fields.Char(string='Internal Key', readonly=True)
    ebm_training_mode = fields.Boolean(
        string='EBM Training Mode',
        help='If enabled, all new sales will be submitted with status Training (salesTyCd: T).',
    )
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

    def _get_vsdc_client(self, timeout=30):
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
            timeout=timeout,
        )

    # ─── Branch Sync Actions ─────────────────────────────────────────────────

    def action_sync_branch_users(self):
        """Sync Odoo users with EBM access to RRA Branch Users directory."""
        self.ensure_one()
        client = self._get_vsdc_client()
        
        # Find users with accounting access in this company
        users = self.env['res.users'].search([
            ('company_ids', 'in', self.id),
            ('groups_id', 'in', self.env.ref('account.group_account_user').id)
        ])
        
        user_list = []
        for u in users:
            user_list.append({
                'userId': (u.login or '')[:20],
                'userNm': (u.name or '')[:20],
                'adrs': (u.partner_id.contact_address or '')[:100],
                'telNo': (u.partner_id.phone or '')[:20],
                'useYn': 'Y',
            })
            
        if not user_list:
            raise UserError("No users found to sync.")

        try:
            client.save_branch_users({'userList': user_list})
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': 'EBM Branch Sync',
                    'message': f'Successfully synced {len(user_list)} user(s) to RRA.',
                    'type': 'success',
                }
            }
        except Exception as e:
            raise UserError(f"Branch User sync failed: {e}")

    def action_sync_branch_customers(self):
        """Sync Odoo companies/customers to RRA Branch Customers directory."""
        self.ensure_one()
        client = self._get_vsdc_client()
        
        # Sync significant customers (those with a VAT/TIN)
        partners = self.env['res.partner'].search([
            ('vat', '!=', False),
            ('is_company', '=', True)
        ], limit=100) # Spec may have limits on payload size
        
        cust_list = []
        for p in partners:
            cust_list.append({
                'custNo': str(p.id),
                'custNm': (p.name or '')[:100],
                'custTin': (p.vat or '')[:20],
                'adrs': (p.contact_address or '')[:100],
                'telNo': (p.phone or '')[:20],
                'useYn': 'Y',
            })

        if not cust_list:
            raise UserError("No customers with TIN found to sync.")

        try:
            client.save_branch_customers({'custList': cust_list})
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': 'EBM Branch Sync',
                    'message': f'Successfully synced {len(cust_list)} customer(s) to RRA.',
                    'type': 'success',
                }
            }
        except Exception as e:
            raise UserError(f"Branch Customer sync failed: {e}")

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



    # ─── Sync standard codes (async via cron) ─────────────────────────────────

    def action_sync_codes(self):
        """Schedule an async RRA code sync and return immediately.

        The button marks ebm_codes_sync_state = 'syncing' and wakes the
        dedicated cron job.  The actual VSDC API calls run in the cron
        worker (no HTTP worker timeout applies there).
        """
        self.ensure_one()
        if self.ebm_codes_sync_state == 'syncing':
            raise UserError('A code sync is already in progress. Please wait for it to finish.')

        self.sudo().write({'ebm_codes_sync_state': 'syncing'})

        # Wake the cron reliably by dropping its nextcall to now.
        # The cron runner picks this up on its next minute loop.
        cron = self.env.ref(
            'rra_ebm_connector.ir_cron_ebm_sync_codes', raise_if_not_found=False
        )
        if cron:
            cron.sudo().write({'nextcall': fields.Datetime.now()})
            # Also attempt soft trigger just in case
            try:
                cron.sudo()._trigger()
            except Exception:
                pass

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Sync Scheduled',
                'message': 'Code sync queued. Refresh this page in a moment to see the result.',
                'type': 'info',
                'sticky': False,
            },
        }

    def _cron_sync_codes(self):
        """Executed by the cron job: sync RRA standard codes for all companies
        that have ebm_codes_sync_state = 'syncing'.

        Runs in the cron worker process — no HTTP request, no 30 s timeout.
        """
        companies = self.sudo().search([
            ('ebm_codes_sync_state', '=', 'syncing'),
            ('ebm_enabled', '=', True),
            ('ebm_initialized', '=', True),
        ])

        for company in companies:
            try:
                # Use a long timeout — cron has no HTTP worker deadline.
                # RRA's /itemClass endpoint can take >30s on a cold VSDC.
                client = company._get_vsdc_client(timeout=300)

                codes_result = client.get_codes(company.ebm_last_sync_dt)
                cls_result = client.get_item_classes(company.ebm_last_sync_dt)

                # Raise on any API-level error codes (001 means no new updates found)
                for res, label in [(codes_result, 'Codes'), (cls_result, 'Item Classes')]:
                    rc = str(res.get('resultCd', '000'))
                    if rc not in ('000', '001'):
                        msg = res.get('resultMsg') or f'Unknown EBM error {rc}'
                        raise EBMAPIError(f'RRA Sync Error ({label}): {msg} (Code: {rc})')

                # Upsert standard code data (Payment, Units, etc.)
                all_codes_list = (codes_result.get('data') or {}).get('clsList', [])
                total_new_codes = 0
                for cls_group in all_codes_list:
                    cls_cd = cls_group.get('cdCls')
                    dtl_list = cls_group.get('dtlList', [])
                    if cls_cd and dtl_list:
                        total_new_codes += self.env['ebm.code'].sync_from_vsdc(cls_cd, dtl_list)

                # Upsert item class codes
                item_cls_list = (cls_result.get('data') or {}).get('itemClsList', [])
                new_item_cls = 0
                if item_cls_list:
                    new_item_cls = self.env['ebm.item.class'].sync_from_vsdc(item_cls_list)

                now_dt = VSDCClient.now_dt()
                msg = f"Sync complete. {total_new_codes} standard codes and {new_item_cls} item classes updated."


                company.sudo().write({
                    'ebm_codes_sync_state': 'idle',
                    'ebm_codes_sync_error': False,
                    'ebm_last_sync_dt': now_dt,
                })

                if 'ebm.log' in self.env:
                    self.env['ebm.log'].sudo().create_log(
                        company=company,
                        operation='codes_sync',
                        status='success',
                        message=f'Codes sync complete. {msg}',
                    )

                _logger.info(
                    'EBM codes sync OK for company %s: %s', company.name, msg
                )

            except (EBMConnectionError, EBMAPIError) as e:
                err_msg = str(e)
                company.sudo().write({
                    'ebm_codes_sync_state': 'error',
                    'ebm_codes_sync_error': err_msg,
                })
                if 'ebm.log' in self.env:
                    self.env['ebm.log'].sudo().create_log(
                        company=company,
                        operation='codes_sync',
                        status='error',
                        message=err_msg,
                    )
                _logger.error(
                    'EBM codes sync FAILED for company %s: %s', company.name, e
                )
            except Exception as e:
                err_msg = f'Unexpected error: {e}'
                company.sudo().write({
                    'ebm_codes_sync_state': 'error',
                    'ebm_codes_sync_error': err_msg,
                })
                if 'ebm.log' in self.env:
                    self.env['ebm.log'].sudo().create_log(
                        company=company,
                        operation='codes_sync',
                        status='error',
                        message=err_msg,
                    )
                _logger.exception(
                    'Unexpected error during EBM codes sync for company %s', company.name
                )
