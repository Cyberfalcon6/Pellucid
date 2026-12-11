# -*- coding: utf-8 -*-
import logging
import psycopg2
from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError
from ..vsdc_client import VSDCClient, EBMConnectionError, EBMAPIError
from ..tools import reraise_db_error

_logger = logging.getLogger(__name__)


class ResCompany(models.Model):
    _inherit = 'res.company'

    # ─── EBM Connection Settings ─────────────────────────────────────────────

    ebm_enabled = fields.Boolean(
        string='EBM Enabled',
        default=False,
        help='Enable RRA EBM 2.1 integration for this company.',
    )
    ebm_auto_submit_sales = fields.Boolean(
        string='Auto-Submit Sales',
        default=True,
        help='Automatically submit Customer Invoices to RRA EBM when confirmed.',
    )
    ebm_auto_submit_purchases = fields.Boolean(
        string='Auto-Submit Purchases',
        default=True,
        help='Automatically submit incoming vendor bills to EBM upon confirmation.',
    )
    ebm_enforce_purchase_code = fields.Boolean(
        string='Enforce Purchase Code (B2B)',
        default=True,
        help='Require a valid EBM Purchase Code when confirming an invoice or POS order for a business customer.',
    )
    ebm_use_po_flow = fields.Boolean(
        string='Use Purchase Order Flow for RRA Receipts',
        default=False,
        help='When enabled, receiving RRA purchases/imports creates a Purchase Order + Receipt instead of a direct incoming shipment.',
    )
    ebm_auto_confirm_purchases = fields.Boolean(
        string='Auto-Confirm Purchases with RRA on Bill',
        default=True,
        help='When enabled, creating a vendor bill or receiving stock from an RRA purchase '
             'automatically calls savePurchases to approve it with RRA.',
    )
    ebm_auto_confirm_imports = fields.Boolean(
        string='Auto-Confirm Imports with RRA on Bill/Receipt',
        default=True,
        help='When enabled, creating a vendor bill or receiving stock from an RRA import '
             'automatically calls updateImportItems to approve it with RRA (requires a mapped product).',
    )
    ebm_auto_submit_stock = fields.Boolean(
        string='Auto-Submit Stock Moves',
        default=True,
        help='Automatically submit Inventory Transfers/Deliveries to RRA EBM when validated.',
    )
    ebm_allow_delivery_without_invoice = fields.Boolean(
        string='Allow Delivery Without Confirmed Invoice',
        default=False,
        help='When enabled, an outgoing delivery can be validated even if its sales order/invoice '
             'has not yet been confirmed to RRA. Leave off to require the invoice (which reports '
             'the stock to RRA) before the goods physically leave.',
    )
    ebm_alert_user_id = fields.Many2one(
        'res.users', string='EBM Alert Responsible',
        help='Gets a To-Do activity whenever an EBM submission permanently fails '
             '(exhausted retries, a rejected purchase code, or a duplicate invoice '
             'number). Leave empty to only post a message on the affected document.',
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
    ebm_lock_date = fields.Datetime(
        string='EBM Go-Live',
        readonly=True, copy=False,
        help='Exact moment this company first went live on EBM, stamped automatically at '
             'initialization and never changed afterward. Invoices/bills dated before this '
             'moment must be marked "Pre-EBM Backfill" to post, and can never be sent to RRA — '
             'they were already reported through whatever system was used before EBM.',
    )
    ebm_last_sync_dt = fields.Char(
        string='Last Code Sync',
        readonly=True,
        help='Last datetime codes were pulled from EBM server.',
    )
    ebm_last_purchase_req_dt = fields.Datetime(
        string='Last Purchase Fetch',
        readonly=True,
        help='Last time purchases were fetched from RRA.',
    )
    ebm_last_import_req_dt = fields.Datetime(
        string='Last Import Fetch',
        readonly=True,
        help='Last time import items were fetched from RRA.',
    )
    ebm_last_notice_req_dt = fields.Datetime(
        string='Last Notice Fetch',
        readonly=True,
        help='Last time notices were fetched from RRA.',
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
    ebm_mrc_no = fields.Char(string='MRC No', size=11)
    ebm_vsdc_tin_confirmed = fields.Char(
        string='VSDC Confirmed TIN',
        readonly=True,
        help='TIN as confirmed by VSDC during initialization. Used to detect misconfiguration at runtime.',
    )
    ebm_intrl_key = fields.Char(string='Internal Key', readonly=True)
    ebm_sign_key = fields.Char(string='Signature Key', readonly=True)
    ebm_cmc_key = fields.Char(string='Communication Key', readonly=True)
    ebm_dvc_id = fields.Char(string='Device ID', readonly=True)

    # ─── Taxpayer / Branch info (from init response) ─────────────────────────
    ebm_taxpr_nm = fields.Char(string='Taxpayer Name', readonly=True)
    ebm_bsns_actv = fields.Char(string='Business Activity', readonly=True)
    ebm_bhf_nm = fields.Char(string='Branch Name', readonly=True)
    ebm_bhf_open_dt = fields.Char(string='Branch Opening Date', readonly=True)
    ebm_prvnc_nm = fields.Char(string='Province', readonly=True)
    ebm_dstrt_nm = fields.Char(string='District', readonly=True)
    ebm_sctr_nm = fields.Char(string='Sector', readonly=True)
    ebm_loc_desc = fields.Char(string='Location', readonly=True)
    ebm_hq_yn = fields.Char(string='Headquarters', readonly=True)
    ebm_mgr_nm = fields.Char(string='Manager Name', readonly=True)
    ebm_mgr_tel_no = fields.Char(string='Manager Tel', readonly=True)
    ebm_mgr_email = fields.Char(string='Manager Email', readonly=True)

    ebm_vat_registered = fields.Boolean(
        string='VAT Registered',
        default=True,
        help='If disabled, all invoice lines are sent to RRA with Tax Type D (non-VAT registered seller).',
    )
    ebm_allow_vat_toggle_for_testing = fields.Boolean(
        string='Allow VAT Toggle (Testing Only)',
        default=False,
        help='When enabled, allows switching between VAT and non-VAT status for testing. '
             'DISABLE this before going to production to enforce permanent VAT registration.',
    )
    ebm_training_mode = fields.Boolean(
        string='EBM Training Mode',
        help='If enabled, all new sales will be submitted with status Training (salesTyCd: T).',
    )
    ebm_default_sales_ty_cd = fields.Selection([
        ('N', 'Normal'),
        ('P', 'Proforma'),
        ('T', 'Training'),
    ], string='Default EBM Receipt Type', default='N', help='Default receipt type used for new sales invoices before any manual override.')
    ebm_ask_sales_ty_before_submit = fields.Boolean(
        string='Ask EBM Receipt Type Before Auto-Submit',
        default=False,
        help='Prompt the user for the EBM receipt type before automatically submitting a sales invoice to VSDC.',
    )
    ebm_receipt_bottom_msg = fields.Text(
        string='Receipt Bottom Message',
        default='THANK YOU!\nCOME BACK AGAIN',
        help='Printed at the bottom of the fiscal receipt/invoice, below the SDC information. '
             'One line per line of text. Does not affect what is reported to RRA.',
    )

    # ─── Stock & Receipt Defaults ────────────────────────────────────────────

    ebm_default_incoming_warehouse_id = fields.Many2one(
        'stock.warehouse',
        string='Default Warehouse for Receipts',
        domain="[('company_id', '=', id)]",
        help='Warehouse used when auto-receiving from RRA purchase/import inbox (lean flow). '
             'If not set, the first available warehouse is used.',
    )
    ebm_default_outgoing_warehouse_id = fields.Many2one(
        'stock.warehouse',
        string='Default Warehouse for Deliveries',
        domain="[('company_id', '=', id)]",
        help='Default warehouse for EBM outgoing deliveries (future use).',
    )
    ebm_auto_validate_receipt = fields.Boolean(
        string='Auto-validate receipt after RRA confirmation',
        default=True,
        help='When enabled, the stock receipt is automatically validated once RRA '
             'confirms the stock_io. Disable to require manual validation '
             '(user chooses warehouse each time).',
    )
    ebm_auto_validate_delivery = fields.Boolean(
        string='Auto-validate delivery after RRA confirmation',
        default=True,
        help='When enabled, the outgoing delivery is automatically validated once RRA '
             'confirms the sale invoice. Disable to require manual validation.',
    )
    ebm_auto_return_delivery = fields.Boolean(
        string='Auto-create return delivery on credit note',
        default=True,
        help='When enabled, a stock return is automatically created and validated when RRA '
             'confirms a credit note. Since every delivery matches the invoice quantity '
             '(RRA requirement), the return always covers the full original delivery.',
    )

    # ─── Sequence Counters (seeded from initialization response) ─────────────

    last_sale_invc_no = fields.Integer(string='Last Sale Invoice No', default=0)
    last_sale_rcpt_no = fields.Integer(string='Last Sale Receipt No', default=0)
    last_pchs_invc_no = fields.Integer(string='Last Purchase Invoice No', default=0)
    last_train_invc_no = fields.Integer(string='Last Training Invoice No', default=0)
    last_profrm_invc_no = fields.Integer(string='Last Proforma Invoice No', default=0)
    last_copy_invc_no = fields.Integer(string='Last Copy Invoice No', default=0)
    last_sar_no = fields.Integer(string='Last Stock Adjustment No', default=0)

    _EBM_COUNTER_FIELDS = frozenset({
        'last_sale_invc_no', 'last_sale_rcpt_no', 'last_pchs_invc_no',
        'last_train_invc_no', 'last_profrm_invc_no', 'last_copy_invc_no',
        'last_sar_no',
    })

    def write(self, vals):
        if 'ebm_vat_registered' in vals and not vals['ebm_vat_registered']:
            for rec in self:
                if not rec.ebm_allow_vat_toggle_for_testing and rec.ebm_vat_registered:
                    raise ValidationError(
                        'Once registered as VAT registered, you cannot revert to non-VAT registered. '
                        'This is a permanent status change for RRA compliance.\n\n'
                        'If you need to test VAT/non-VAT scenarios, enable '
                        '"Allow VAT Toggle (Testing Only)" in the company settings.'
                    )
        if not self.env.context.get('_bypass_ebm_counter_validation'):
            counter_changes = {k: v for k, v in vals.items() if k in self._EBM_COUNTER_FIELDS}
            if counter_changes:
                for company in self:
                    for field, new_val in counter_changes.items():
                        current = getattr(company, field, 0) or 0
                        if int(new_val) < current:
                            raise UserError(
                                f'EBM counter "{field}" cannot go backward '
                                f'(current: {current}, attempted: {new_val}). '
                                f'Invoice numbers must always move forward to avoid duplicates on VSDC.'
                            )
        return super().write(vals)

    ebm_cis_version = fields.Char(
        string='CIS Software Version',
        default='3.0.0',
        help='Software version identifier printed on every receipt (Art. 7.7 of CIS spec).',
    )
    ebm_opening_deposit = fields.Float(
        string='Opening Cash Deposit (RWF)',
        default=0.0,
        help='Daily opening cash balance required on X/Z reports (§18.1.12 / §19.1.12). '
             'For POS users this is drawn from the POS session; for non-POS this is set manually.',
    )
    ebm_pos_receipt_width = fields.Selection(
        selection=[
            ('80mm', '80mm (Thermal Printer)'),
            ('58mm', '58mm (Mobile Thermal)'),
            ('100mm', '100mm (Wide Thermal)'),
            ('a4', 'A4 (Full Page)'),
            ('custom', 'Custom (CSS)'),
        ],
        string='POS Receipt Paper Width',
        default='80mm',
        help='Physical width of POS receipt paper. Used for CSS formatting and print preview. '
             'Thermal printers typically use 58mm or 80mm.',
    )
    ebm_pos_receipt_custom_width = fields.Char(
        string='Custom Receipt Width (CSS)',
        default='80mm',
        help='CSS width value (e.g. "70mm", "280px") when "Custom" is selected above.',
    )
    
    ebm_vsdc_status = fields.Selection(
        selection=[
            ('online', 'Online'),
            ('offline', 'Offline'),
            ('unknown', 'Unknown'),
        ],
        string='VSDC Bridge Status',
        default='unknown',
        readonly=True,
    )
    ebm_vsdc_last_ping = fields.Datetime(
        string='Last Heartbeat',
        readonly=True,
    )

    # ─── POS Data Loading ────────────────────────────────────────────────────

    @api.model
    def _load_pos_data_fields(self, config):
        fields = super()._load_pos_data_fields(config)
        fields.extend([
            'ebm_enabled', 'ebm_initialized', 'ebm_tin', 'ebm_branch_id',
            'ebm_sdc_id', 'ebm_mrc_no', 'ebm_cis_version', 'ebm_vsdc_status',
            'ebm_training_mode', 'ebm_enforce_purchase_code', 'ebm_vat_registered',
            'ebm_taxpr_nm', 'ebm_receipt_bottom_msg',
        ])
        return fields

    # ─── Heartbeat Logic ─────────────────────────────────────────────────────

    def action_vsdc_heartbeat(self):
        """Trigger a health check for the VSDC bridge and return the resulting
        status string ('online'/'offline'/False).

        Returning the status lets callers (e.g. the POS) use this single
        authoritative result directly instead of reading the field back — and
        means client-side transport errors are never confused with a VSDC outage.
        _get_vsdc_client() is inside the try so a missing URL/TIN marks offline
        gracefully rather than raising out of the RPC.

        The status write uses a dedicated cursor so it always starts from the
        current committed snapshot. This eliminates the REPEATABLE READ serialization
        conflicts that occur when the cron's transaction sees a stale res_company
        snapshot while another worker has already committed a write to the same row.
        """
        self = self.sudo()
        self.ensure_one()
        if not self.ebm_enabled:
            return False

        try:
            client = self._get_vsdc_client(timeout=10)
            res = client.check_health()
            status = 'online' if res.get('resultCd') == '000' else 'offline'
        except Exception:
            status = 'offline'

        # Write in a fresh cursor so the UPDATE never conflicts with the cron's
        # existing snapshot of res_company. The cursor auto-commits on exit.
        # Only write when something changed (status flipped, or the stored ping is over
        # 5 minutes old): every committed UPDATE of this row makes any transaction already
        # running against it fail with a serialization error on its own UPDATE of the row -
        # e.g. a POS sale bumping the EBM invoice counter while the POS polls this heartbeat.
        with self.env.registry.cursor() as cr:
            cr.execute(
                """
                UPDATE res_company
                   SET ebm_vsdc_status = %s,
                       ebm_vsdc_last_ping = NOW(),
                       write_date = NOW(),
                       write_uid = %s
                 WHERE id = %s
                   AND (ebm_vsdc_status IS DISTINCT FROM %s
                        OR ebm_vsdc_last_ping IS NULL
                        OR ebm_vsdc_last_ping < NOW() - INTERVAL '5 minutes')
                """,
                [status, self.env.uid, self.id, status],
            )
        self.invalidate_recordset(['ebm_vsdc_status', 'ebm_vsdc_last_ping'])
        return status

    def _ebm_note_vsdc_status(self, status):
        """Record the VSDC status seen by a pre-issue check (invoice/bill post, POS).

        sudo: any user who may post a document must be able to record this, not only
        users allowed to edit company settings. Same transaction as the caller (not a
        separate cursor: a committed UPDATE of this row in between would make the caller's
        own later UPDATE of it, e.g. the EBM invoice counter, fail with a serialization
        error). Throttled like the heartbeat: only when the status changed or the stored
        ping is over 5 minutes old, so busy tills don't rewrite the company row each sale.
        """
        self.ensure_one()
        company = self.sudo()
        now = fields.Datetime.now()
        last = company.ebm_vsdc_last_ping
        if company.ebm_vsdc_status != status or not last or (now - last).total_seconds() > 300:
            company.write({'ebm_vsdc_status': status, 'ebm_vsdc_last_ping': now})

    # ─── Taxpayer name ───────────────────────────────────────────────────────

    def _ebm_taxpayer_name(self):
        """Name for EBM receipts, RRA payloads (taxprNm, trdeNm, topMsg) and EBM reports.

        The taxpayer name RRA returned for this TIN (ebm_taxpr_nm), else the nearest
        parent company's (branches share the TIN), else the top company's name. Never a
        branch's own name ("TWC Kigali"): that is an internal label, not the legal entity.
        """
        self.ensure_one()
        node = self.sudo()
        while node:
            if (node.ebm_taxpr_nm or '').strip():
                return node.ebm_taxpr_nm.strip()
            if not node.parent_id:
                return node.name or ''
            node = node.parent_id
        return ''

    def _ebm_fill_taxpayer_name(self):
        """Fill ebm_taxpr_nm from RRA when initialization did not return it.

        A repeat initialization (RRA 902, "device already installed") returns no taxpayer
        details, so the name stayed empty and receipts fell back to the Odoo company name.
        selectCustomer on our own TIN returns RRA's registered taxpayer name. Never raises:
        a failed lookup leaves the field empty and is retried by the daily code sync.
        """
        for company in self.sudo():
            if (company.ebm_taxpr_nm or '').strip() or not company.ebm_tin:
                continue
            try:
                res = company._get_vsdc_client(timeout=30).get_customer_by_tin(company.ebm_tin)
                rows = (res.get('data') or {}).get('custList') or []
                name = next((r.get('taxprNm').strip() for r in rows
                             if r.get('custTin', company.ebm_tin) == company.ebm_tin and (r.get('taxprNm') or '').strip()), '')
            except Exception as e:
                reraise_db_error(e)
                _logger.warning('EBM: taxpayer name lookup failed for %s: %s', company.name, e)
                continue
            if name:
                company.ebm_taxpr_nm = name
                _logger.info('EBM: taxpayer name for %s set from RRA: %s', company.name, name)

    def _cron_vsdc_heartbeat(self):
        """Cron job to check VSDC status for all active companies."""
        companies = self.search([('ebm_enabled', '=', True), ('ebm_initialized', '=', True)])
        for company in companies:
            try:
                company.action_vsdc_heartbeat()
            except Exception as e:
                _logger.warning('EBM heartbeat failed for company %s: %s', company.name, e)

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

    @api.constrains('ebm_mrc_no')
    def _check_ebm_mrc_no(self):
        for rec in self:
            if rec.ebm_mrc_no and len(rec.ebm_mrc_no.strip()) != 11:
                raise ValidationError(
                    f"MRC No must be exactly 11 characters.\n"
                    f"You entered {len(rec.ebm_mrc_no.strip())} characters: '{rec.ebm_mrc_no.strip()}'\n"
                    f"Format example: STR00000060"
                )

    @api.onchange('ebm_vat_registered')
    def _onchange_ebm_vat_registered(self):
        # The vat_registered_toggle JS widget intercepts the click before it
        # reaches the record, so this path is only hit if the field is set
        # programmatically (e.g. via RPC or a test). Reset it and show a warning.
        if self.ebm_vat_registered and not self._origin.ebm_vat_registered:
            self.ebm_vat_registered = False
            return {
                'warning': {
                    'title': 'VAT Registration Required',
                    'message': (
                        'Use the "Register for VAT" button to open the migration wizard '
                        'and complete VAT registration.'
                    ),
                }
            }

    def action_open_vat_migration_wizard(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': 'VAT Registration Migration',
            'res_model': 'ebm.vat.migration.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_company_id': self.id},
        }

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

    def _get_vsdc_client(self, timeout=60):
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

    # ─── Sequence Counter ────────────────────────────────────────────────────

    def _next_ebm_counter(self, field_name):
        """Assign the next counter value for the given field.

        Two distinct counter types with different semantics:

        invcNo counters (last_sale_invc_no, last_pchs_invc_no, etc.):
          CIS-owned sequences. VSDC validates each invcNo for uniqueness across
          ALL invoice types, so all five counters share a GREATEST() pool — the
          next value is always max(all) + 1, preventing any cross-type collision.
          last_sale_rcpt_no is excluded: it is VSDC-assigned (comes back in the
          response), not CIS-generated, so it must never influence our pool.

        sarNo counter (last_sar_no):
          CIS-owned but independent. RRA does not validate sarNo for duplicates,
          so it is just a simple auto-increment — no GREATEST() needed and mixing
          it into the invcNo pool would punch unnecessary holes in invoice sequences.
        """
        self.ensure_one()

        if field_name == 'last_sar_no':
            self.env.cr.execute(
                'UPDATE res_company SET last_sar_no = last_sar_no + 1 WHERE id = %s RETURNING last_sar_no',
                [self.id],
            )
            row = self.env.cr.fetchone()
            self.invalidate_recordset(['last_sar_no'])
            return row[0] if row else 1

        # invcNo pool: only CIS-owned invoice-type counters
        invc_counters = (
            'last_sale_invc_no', 'last_train_invc_no',
            'last_profrm_invc_no', 'last_copy_invc_no', 'last_pchs_invc_no',
        )
        greatest = 'GREATEST(' + ', '.join(invc_counters) + ')'
        self.env.cr.execute(
            f'UPDATE res_company SET {field_name} = {greatest} + 1 WHERE id = %s RETURNING {field_name}',
            [self.id],
        )
        row = self.env.cr.fetchone()
        self.invalidate_recordset(list(invc_counters))
        return row[0] if row else 1

    def _ebm_sibling_company(self, partner):
        """Return the sibling res.company sharing this company's RRA TIN if
        `partner` is that company's own partner record — i.e. an Odoo
        inter-company sale/purchase whose "customer"/"vendor" is really
        another branch of the same taxpayer, not a genuine third party.

        Used to route same-TIN, cross-branch stock movements to RRA as
        sarTyCd 04/13 (Stock Movement) instead of forcing them through the
        full sale+invoice fiscal-sale gate, which exists for genuine
        commercial sales to external customers (RRA Spec: a sale document
        must be filed before its stock leaves) — a rule that doesn't apply
        when both sides share one TIN, since no real sale occurred.

        Returns an empty recordset (falsy) when not applicable, so callers
        can use it directly as a boolean guard.
        """
        self.ensure_one()
        if not partner or not self.ebm_tin:
            return self.env['res.company']
        return self.env['res.company'].sudo().search([
            ('partner_id', '=', partner.id),
            ('id', '!=', self.id),
            ('ebm_tin', '=', self.ebm_tin),
            ('ebm_initialized', '=', True),
        ], limit=1)

    # ─── Branch Sync Actions ─────────────────────────────────────────────────

    def action_sync_branch_users(self):
        """Sync Odoo users with EBM access to RRA Branch Users directory.

        The VSDC /branches/saveBrancheUsers endpoint (like all Branch endpoints)
        accepts one record per POST call with fields at the top level — NOT a
        list wrapper.  We iterate and call once per user.
        """
        self.ensure_one()
        client = self._get_vsdc_client()
        
        # Find internal users of this company.
        # NOTE: 'groups_id' is NOT a valid searchable domain field in Odoo 17+;
        #       we filter on 'share' (portal/public = True) at SQL level and then
        #       apply a Python-level has_group check to restrict to accounting users.
        users = self.env['res.users'].search([
            ('company_ids', 'in', self.id),
            ('share', '=', False),  # internal users only
        ]).filtered(lambda u: u.has_group('account.group_account_user'))
        
        if not users:
            raise UserError("No users found to sync.")

        synced = 0
        errors = []
        
        user_id = (self.env.user.login or 'system')[:20]
        user_nm = (self.env.user.name or 'System')[:20]
        
        for u in users:
            user_payload = {
                'userId': (u.login or '')[:20],
                'userNm': (u.name or '')[:20],
                'adrs': (u.partner_id.contact_address or '')[:100],
                'telNo': (u.partner_id.phone or '')[:20],
                'useYn': 'Y',
                'regrId': user_id,
                'regrNm': user_nm,
                'modrId': user_id,
                'modrNm': user_nm,
            }
            try:
                client.save_branch_user(user_payload)
                synced += 1
            except Exception as e:
                errors.append(f"{u.name}: {e}")

        if errors:
            raise UserError(
                f"Branch User sync: {synced} succeeded, {len(errors)} failed.\n"
                + "\n".join(errors)
            )
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'EBM Branch Sync',
                'message': f'Successfully synced {synced} user(s) to RRA.',
                'type': 'success',
            }
        }

    def action_sync_branch_customers(self):
        """Sync Odoo companies/customers to RRA Branch Customers directory.

        The VSDC /branches/saveBrancheCustomers endpoint expects one customer
        per POST call with all fields at the top level of the JSON body (same
        pattern as /items/saveItems).  Wrapping in a 'custList' array causes
        the bridge to read every field as null (EBM error 910).
        """
        self.ensure_one()
        client = self._get_vsdc_client()
        
        # Sync significant customers (those with a VAT/TIN)
        partners = self.env['res.partner'].search([
            ('vat', '!=', False),
            ('is_company', '=', True)
        ], limit=100)  # Avoid oversized single request
        
        if not partners:
            raise UserError("No customers with TIN found to sync.")

        user_id = (self.env.user.login or 'system')[:20]
        user_nm = (self.env.user.name or 'System')[:20]
        
        synced = 0
        errors = []
        for p in partners:
            raw_tin = (p.vat or '').strip()
            
            # VSDC only accepts valid 9-digit numeric Rwandan TINs.
            # Skip synchronization for customers with foreign or malformed TINs
            # because the bridge requires custTin and will reject them.
            if len(raw_tin) != 9 or not raw_tin.isdigit():
                errors.append(f"{p.name} (TIN {raw_tin}): Skipped - TIN must be exactly 9 numeric digits.")
                continue

            # custNo: VSDC requires exactly 9 characters.  Zero-pad the
            # partner ID and truncate to 9 digits (safe up to id = 999999999).
            cust_no = str(p.id).zfill(9)[:9]

            cust_payload = {
                'custNo': cust_no,
                'custNm': (p.name or '')[:100],
                'custTin': raw_tin,
                'adrs': (p.contact_address or '')[:100],
                'telNo': (p.phone or '')[:20],
                'useYn': 'Y',
                'regrId': user_id,
                'regrNm': user_nm,
                'modrId': user_id,
                'modrNm': user_nm,
            }
            try:
                client.save_branch_customer(cust_payload)
                synced += 1
            except Exception as e:
                errors.append(f"{p.name} (TIN {p.vat}): {e}")

        if errors:
            raise UserError(
                f"Branch Customer sync: {synced} succeeded, {len(errors)} failed.\n"
                + "\n".join(errors)
            )
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'EBM Branch Sync',
                'message': f'Successfully synced {synced} customer(s) to RRA.',
                'type': 'success',
            }
        }

    # ─── Initialization ──────────────────────────────────────────────────────

    def action_ebm_initialize(self):
        """Launch the EBM initialization wizard pre-filled from existing company config."""
        self.ensure_one()
        ctx = {
            'default_company_id':    self.id,
            'default_tin':           self.ebm_tin or '',
            'default_branch_id':     self.ebm_branch_id or '00',
            'default_device_serial': self.ebm_device_serial or '',
            'default_vsdc_url':      self.ebm_vsdc_url or 'http://localhost:8080',
            'default_environment':   self.ebm_environment or 'sandbox',
            'default_mrc_no':        self.ebm_mrc_no or '',
        }
        return {
            'type': 'ir.actions.act_window',
            'name': 'Connect to RRA / EBM',
            'res_model': 'ebm.init.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': ctx,
        }

    def _parse_init_response(self, result):
        """Extract and normalise the flat info dict from an /initializer/selectInitInfo response.

        The spec wraps all fields under result['data']['info'], but some bridge
        versions return them flat under result['data'].  We support both.
        """
        raw = result.get('data') or {}
        info = raw.get('info') or raw
        return info

    def _apply_init_data(self, info):
        """Write all fields from a parsed init-response dict onto this company.

        Counters: only update if the VSDC returned a value > the current one,
        so a re-init never accidentally rewinds a counter.
        """
        self.ensure_one()

        def _counter(vsdc_val, current):
            v = vsdc_val if vsdc_val is not None else 0
            return max(int(v), int(current))

        self.with_context(_bypass_ebm_counter_validation=True).write({
            # ── Device / crypto ─────────────────────────────────────────────
            'ebm_sdc_id':              info.get('sdcId') or self.ebm_sdc_id,
            'ebm_mrc_no':              info.get('mrcNo') or self.ebm_mrc_no,
            'ebm_dvc_id':              info.get('dvcId') or self.ebm_dvc_id,
            'ebm_vsdc_tin_confirmed':  info.get('tin'),  # Store TIN as confirmed by VSDC
            'ebm_intrl_key':           info.get('intrlKey') or self.ebm_intrl_key,
            'ebm_sign_key':            info.get('signKey') or self.ebm_sign_key,
            'ebm_cmc_key':             info.get('cmcKey') or self.ebm_cmc_key,
            # ── Taxpayer info ────────────────────────────────────────────────
            'ebm_taxpr_nm':    info.get('taxprNm') or self.ebm_taxpr_nm,
            'ebm_bsns_actv':   info.get('bsnsActv') or self.ebm_bsns_actv,
            # ── Branch info ──────────────────────────────────────────────────
            'ebm_bhf_nm':      info.get('bhfNm') or self.ebm_bhf_nm,
            'ebm_bhf_open_dt': info.get('bhfOpenDt') or self.ebm_bhf_open_dt,
            'ebm_prvnc_nm':    info.get('prvncNm') or self.ebm_prvnc_nm,
            'ebm_dstrt_nm':    info.get('dstrtNm') or self.ebm_dstrt_nm,
            'ebm_sctr_nm':     info.get('sctrNm') or self.ebm_sctr_nm,
            'ebm_loc_desc':    info.get('locDesc') or self.ebm_loc_desc,
            'ebm_hq_yn':       info.get('hqYn') or self.ebm_hq_yn,
            'ebm_mgr_nm':      info.get('mgrNm') or self.ebm_mgr_nm,
            'ebm_mgr_tel_no':  info.get('mgrTelNo') or self.ebm_mgr_tel_no,
            'ebm_mgr_email':   info.get('mgrEmail') or self.ebm_mgr_email,
            # ── Sequence counters ────────────────────────────────────────────
            'last_sale_invc_no':   _counter(info.get('lastSaleInvcNo'),   self.last_sale_invc_no),
            'last_sale_rcpt_no':   _counter(info.get('lastSaleRcptNo'),   self.last_sale_rcpt_no),
            'last_pchs_invc_no':   _counter(info.get('lastPchsInvcNo'),   self.last_pchs_invc_no),
            'last_train_invc_no':  _counter(info.get('lastTrainInvcNo'),  self.last_train_invc_no),
            'last_profrm_invc_no': _counter(info.get('lastProfrmInvcNo'), self.last_profrm_invc_no),
            'last_copy_invc_no':   _counter(info.get('lastCopyInvcNo'),   self.last_copy_invc_no),
        })

    def _ebm_stamp_lock_date(self):
        """Stamp ebm_lock_date once, at the exact moment EBM first goes live.

        Write-once: re-running initialization (e.g. RRA error 902, "already
        initialized") must never push this forward, or historical documents
        already marked Pre-EBM Backfill against the original date could end up
        on the wrong side of the line.
        """
        for company in self:
            if not company.ebm_lock_date:
                company.ebm_lock_date = fields.Datetime.now()

    def ebm_do_initialize(self, tin, branch_id, device_serial, vsdc_url, environment, mrc_no=None):
        """Called by wizard to perform the actual handshake."""
        self.ensure_one()
        init_vals = {
            'ebm_tin': tin,
            'ebm_branch_id': branch_id,
            'ebm_device_serial': device_serial,
            'ebm_vsdc_url': vsdc_url,
            'ebm_environment': environment,
            'ebm_enabled': True,
            'ebm_initialized': False,
        }
        if mrc_no:
            init_vals['ebm_mrc_no'] = mrc_no
        self.write(init_vals)
        # Mirror the TIN onto the company's general Tax ID (partner vat) so
        # receipts/reports that read co.vat show the RRA TIN without re-entry.
        if tin and self.vat != tin:
            self.vat = tin
        client = self._get_vsdc_client()
        try:
            result = client.initialize()
        except (EBMConnectionError, EBMAPIError) as e:
            # client.initialize() raises (via the shared _check_result helper)
            # for ANY resultCd != '000', which pre-empts the '902' handling
            # below before it ever sees a result object. '[902]' means "this
            # TIN/branch/device is already registered" -- not a real failure --
            # so re-synthesize a result dict here and fall through to the
            # existing success handling instead of surfacing an error.
            if '[902]' in str(e):
                result = {'resultCd': '902', 'resultMsg': str(e), 'data': None}
            else:
                self.env['ebm.log'].sudo().create_log(
                    company=self,
                    operation='initialization',
                    status='error',
                    message=str(e),
                )
                raise UserError(str(e))

        # Check result code — if device already initialized, treat as success
        result_cd = str(result.get('resultCd', ''))
        if result_cd == '902':
            # Error 902 = "Device already initialized" = SUCCESS condition
            # This is expected if the device was already registered with RRA.
            # Set initialized status to True and log as success (not error).
            # Note: RRA does not resend signing keys on a repeat 902 -- if
            # `data` is empty here, this device/TIN has no keys anywhere
            # (nothing to apply), and the fix is an RRA-side device reset or
            # a different device serial, not a code path here.
            self.write({'ebm_initialized': True})
            self._ebm_stamp_lock_date()
            self._ebm_fill_taxpayer_name()   # a 902 returns no taxpayer details
            message = 'Device is already initialized on RRA (error 902). Configuration preserved.'
            if not result.get('data'):
                message += (
                    ' RRA returned no keys for this device/TIN -- if signing later '
                    'fails, ask RRA to reset this device or use a different device serial.'
                )
            self.env['ebm.log'].sudo().create_log(
                company=self,
                operation='initialization',
                status='success',
                message=message,
                response=str(result),
            )
            return result

        if result_cd not in ('000', '001'):
            raise UserError(f'RRA error [{result_cd}]: {result.get("resultMsg", "Unknown error")}')

        info = self._parse_init_response(result)
        self._apply_init_data(info)
        self.write({'ebm_initialized': True})
        self._ebm_stamp_lock_date()
        self._ebm_fill_taxpayer_name()   # only does something if RRA left taxprNm empty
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
            info = self._parse_init_response(result)
            self._apply_init_data(info)
            self.write({'ebm_initialized': True})
            self._ebm_stamp_lock_date()

            # log full result for auditing (crucial if keys are ever lost)
            if 'ebm.log' in self.env:
                self.env['ebm.log'].sudo().create_log(
                    company=self,
                    operation='initialization',
                    status='success' if result.get('resultCd') == '000' else 'error',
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

    def action_force_mark_initialized(self):
        """Force-mark this company as EBM initialized without calling VSDC.

        Use only when the device is confirmed registered on RRA but Odoo's
        ebm_initialized flag was not saved (e.g. due to a rolled-back transaction).
        """
        self.ensure_one()
        self.write({'ebm_initialized': True})
        self._ebm_stamp_lock_date()
        self.env['ebm.log'].sudo().create_log(
            company=self,
            operation='initialization',
            status='success',
            message='Manually force-marked as initialized by user.',
        )
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'EBM Marked Initialized',
                'message': f'{self.name} is now marked as initialized.',
                'type': 'success',
                'sticky': False,
            }
        }

    # ─── EBM Invoice Counter Reset ───────────────────────────────────────────

    def action_reset_ebm_counter(self):
        """Reset the EBM invoice sequence to 1.

        Used before a certification audit to ensure numbering starts from 1
        as required by §7.3 of the CIS spec.  Existing historical records are
        NOT affected — only future invoice numbers will start from 1.
        """
        self.ensure_one()
        self.with_context(_bypass_ebm_counter_validation=True).write({
            'last_sale_invc_no': 0,
            'last_sale_rcpt_no': 0,
            'last_pchs_invc_no': 0,
            'last_train_invc_no': 0,
            'last_profrm_invc_no': 0,
            'last_copy_invc_no': 0,
            'last_sar_no': 0,
        })
        # Also reset legacy ir.sequence records for backward compatibility
        for seq_code in ('ebm.invoice.no', 'ebm.invoice.sale.no', 'ebm.invoice.refund.no'):
            seq = self.env['ir.sequence'].sudo().search([('code', '=', seq_code)], limit=1)
            if seq:
                seq.sudo().write({'number_next_actual': 1})
        self.env['ebm.log'].sudo().create_log(
            company=self,
            operation='counter_reset',
            status='success',
            message='EBM invoice counter reset to 1 for certification.',
        )
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Counter Reset',
                'message': 'EBM invoice counter reset to 1. The next receipt will be numbered 1.',
                'type': 'warning',
                'sticky': True,
            },
        }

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
            'pellucid.ir_cron_ebm_sync_codes', raise_if_not_found=False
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
                    cls_cd = (cls_group.get('cdCls') or '').strip()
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


                company._ebm_fill_taxpayer_name()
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
