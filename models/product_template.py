# -*- coding: utf-8 -*-
import logging
from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError
from ..vsdc_client import EBMConnectionError, EBMAPIError

_logger = logging.getLogger(__name__)

# RRA Tax Type codes
TAX_TYPE_CODES = [
    ('A', 'A - VAT Exempt (0%)'),
    ('B', 'B - Standard VAT (18%)'),
    ('C', 'C - Zero-rated / Export (0%)'),
    ('D', 'D - Non-Taxable (0%)'),
]

# RRA Product Type codes
PRODUCT_TYPE_CODES = [
    ('1', '1 - Raw Material'),
    ('2', '2 - Finished Product'),
    ('3', '3 - Service'),
]

class ProductTemplate(models.Model):
    _inherit = 'product.template'

    # ─── EBM Fields ──────────────────────────────────────────────────────────

    ebm_company_initialized = fields.Boolean(
        compute='_compute_ebm_company_initialized', store=False,
    )

    ebm_vat_registered = fields.Boolean(
        compute='_compute_ebm_vat_registered', store=False,
    )

    @api.depends_context('company')
    def _compute_ebm_company_initialized(self):
        company = self.env.company
        initialized = company.ebm_enabled and company.ebm_initialized
        for rec in self:
            rec.ebm_company_initialized = initialized

    @api.depends_context('company')
    def _compute_ebm_vat_registered(self):
        vat_registered = self.env.company.ebm_vat_registered
        for rec in self:
            rec.ebm_vat_registered = vat_registered

    ebm_item_cls_id = fields.Many2one(
        comodel_name='ebm.item.class',
        string='EBM Item Class',
        domain="[('is_leaf','=',True)]",
        help='Select the RRA item classification code. Sync codes first if list is empty.',
    )
    # Backward-compat computed field so existing code reading .ebm_item_cls_cd still works
    ebm_item_cls_cd = fields.Char(
        string='EBM Item Class Code (raw)',
        compute='_compute_ebm_item_cls_cd',
        store=False,
        help='Code read from the linked EBM Item Class record.',
    )
    ebm_item_ty_id = fields.Many2one(
        'ebm.code', string='EBM Product Type',
        domain=[('code_class', '=', '24')],
    )
    ebm_item_ty_cd = fields.Char(
        string='EBM Product Type Code',
        compute='_compute_ebm_item_ty_cd',
        store=False,
    )
    ebm_tax_ty_id = fields.Many2one(
        'ebm.code', string='EBM Tax Type',
        domain="[('code_class', '=', '04')]",
        help='A=Exempt, B=Standard 18%, C=Zero, D=Non-Taxable',
    )
    ebm_tax_ty_cd = fields.Char(
        string='EBM Tax Type Code',
        compute='_compute_ebm_tax_ty_cd',
        store=False,
    )
    ebm_tax_type_change_allowed = fields.Boolean(
        string='One-Time Tax Type Change Available',
        default=False,
        copy=False,
        help='Granted only by the VAT registration migration: allows a single '
             'tax type change after migration, consumed on use. Products typed '
             'outside the migration never receive it.',
    )
    ebm_effective_tax_ty_cd = fields.Char(
        string='Effective EBM Tax Type',
        compute='_compute_ebm_effective_tax_ty_cd',
        store=False,
        help='Resolved tax type: explicit value if set, else B for VAT-registered companies or D for non-VAT.',
    )
    ebm_pkg_unit_id = fields.Many2one(
        'ebm.code', string='EBM Package Unit',
        domain=[('code_class', '=', '17')],
        help='e.g. BX (box), PK (pack), NT (unit).',
    )
    ebm_pkg_unit_cd = fields.Char(
        string='EBM Package Unit Code',
        compute='_compute_ebm_pkg_unit_cd',
        store=False,
    )
    ebm_qty_unit_id = fields.Many2one(
        'ebm.code', string='EBM Quantity Unit',
        domain=[('code_class', '=', '10')],
        help='e.g. U (unit), KG (kilogram), L (litre).',
    )
    ebm_qty_unit_cd = fields.Char(
        string='EBM Quantity Unit Code',
        compute='_compute_ebm_qty_unit_cd',
        store=False,
    )
    ebm_orign_nat_id = fields.Many2one(
        'ebm.code',
        string='Country of Origin',
        domain=[('code_class', '=', '05')],
        default=lambda self: self._default_ebm_orign_nat_id(),
    )
    ebm_orign_nat_cd = fields.Char(
        string='Country of Origin Code',
        compute='_compute_ebm_orign_nat_cd',
        store=True,
    )

    @api.depends('ebm_orign_nat_id')
    def _compute_ebm_orign_nat_cd(self):
        for rec in self:
            rec.ebm_orign_nat_cd = rec.ebm_orign_nat_id.code or 'RW'

    @api.model
    def _default_ebm_orign_nat_id(self):
        """Default the country of origin to Rwanda's ebm.code row, if any exists yet.

        Wrapped defensively: this default also gets evaluated once, outside any
        request, to backfill the column on existing products when it's first
        added -- and at that point ebm.code's own table may not exist yet
        (module load order), or its RRA code list may not be synced yet (the
        sync wizard populates it after install). Either way this should degrade
        to "no default" rather than abort the whole module load/save.
        """
        try:
            with self.env.cr.savepoint():
                return self.env['ebm.code'].search(
                    [('code_class', '=', '05'), ('code', '=', 'RW')], limit=1
                )
        except Exception:
            _logger.warning(
                "EBM: could not resolve default country of origin (ebm.code not "
                "ready yet); leaving ebm_orign_nat_id unset.", exc_info=True
            )
            return self.env['ebm.code']

    ebm_item_cd = fields.Char(
        string='EBM Item Code',
        readonly=True,
        copy=False,
        help='Assigned by EBM after registration. Read-only once set.',
    )
    ebm_registered = fields.Boolean(
        string='Registered with EBM',
        default=False,
        readonly=True,
        copy=False,
    )
    ebm_registered_price = fields.Float(
        string='RRA Registered Price',
        digits='Product Price',
        default=0.0,
        readonly=True,
        copy=False,
        help='Sales price sent to RRA at registration time. '
             'If current sales price differs, re-register or update the item.',
    )
    ebm_bcd = fields.Char(
        string='Barcode (EBM)',
        help='Product barcode to report to EBM.',
    )
    ebm_stock_master_sent = fields.Boolean(
        string='EBM Stock Initialized',
        default=False,
        readonly=True,
        copy=False,
        help='Indicates if the initial absolute stock count has been pushed to RRA Stock Master.',
    )
    ebm_rsd_qty = fields.Float(
        string='EBM Remaining Qty',
        digits='Product Unit of Measure',
        default=-1.0,
        help='Quantity as last confirmed to RRA. Meaningless until ebm_rsd_initialized is True.',
    )
    ebm_rsd_initialized = fields.Boolean(
        string='EBM Qty Initialized',
        default=False,
        copy=False,
        help='True once the first VSDC-confirmed stockIO has seeded ebm_rsd_qty. '
             'Until then, ebm_rsd_qty holds the -1 sentinel and must not be reported.',
    )
    ebm_rsd_qty_display = fields.Char(
        string='Qty (RRA)',
        compute='_compute_ebm_rsd_qty_display',
        help='Human-readable EBM remaining qty for the current company. '
             'Shows — until this company\'s first VSDC-confirmed stockIO.',
    )

    # ─── Compute helpers ─────────────────────────────────────────────────────

    @api.depends_context('company')
    def _compute_ebm_rsd_qty_display(self):
        rows = self.env['ebm.product.company'].sudo().search([
            ('product_tmpl_id', 'in', self.ids),
            ('company_id', '=', self.env.company.id),
        ])
        by_tmpl = {r.product_tmpl_id.id: r for r in rows}
        for rec in self:
            row = by_tmpl.get(rec.id)
            if row and row.ebm_rsd_initialized:
                rec.ebm_rsd_qty_display = f'{row.ebm_rsd_qty:,.2f}'
            else:
                rec.ebm_rsd_qty_display = '—'


    @api.depends('ebm_item_cls_id', 'ebm_item_cls_id.code')
    def _compute_ebm_item_cls_cd(self):
        for rec in self:
            rec.ebm_item_cls_cd = rec.ebm_item_cls_id.code if rec.ebm_item_cls_id else ''

    @api.depends('ebm_item_ty_id', 'ebm_item_ty_id.code')
    def _compute_ebm_item_ty_cd(self):
        for rec in self:
            rec.ebm_item_ty_cd = rec.ebm_item_ty_id.code if rec.ebm_item_ty_id else ''

    @api.depends('ebm_tax_ty_id', 'ebm_tax_ty_id.code')
    def _compute_ebm_tax_ty_cd(self):
        for rec in self:
            rec.ebm_tax_ty_cd = rec.ebm_tax_ty_id.code if rec.ebm_tax_ty_id else ''

    @api.depends('ebm_tax_ty_id', 'ebm_tax_ty_id.code')
    @api.depends_context('company')
    def _compute_ebm_effective_tax_ty_cd(self):
        vat_registered = self.env.company.ebm_vat_registered
        for rec in self:
            # Keep the stored code as-is (A/B/C stay A/B/C even while the company is
            # non-VAT — they simply can't be sold until VAT registration). Only an
            # untyped product falls back: D while non-VAT, B once VAT registered.
            if rec.ebm_tax_ty_cd:
                rec.ebm_effective_tax_ty_cd = rec.ebm_tax_ty_cd
            else:
                rec.ebm_effective_tax_ty_cd = 'B' if vat_registered else 'D'

    @api.depends('ebm_pkg_unit_id', 'ebm_pkg_unit_id.code')
    def _compute_ebm_pkg_unit_cd(self):
        for rec in self:
            rec.ebm_pkg_unit_cd = rec.ebm_pkg_unit_id.code if rec.ebm_pkg_unit_id else ''

    @api.depends('ebm_qty_unit_id', 'ebm_qty_unit_id.code')
    def _compute_ebm_qty_unit_cd(self):
        for rec in self:
            rec.ebm_qty_unit_cd = rec.ebm_qty_unit_id.code if rec.ebm_qty_unit_id else ''

    # ─── Auto-generate item code ─────────────────────────────────────────────

    def _auto_assign_ebm_item_cd(self):
        """
        Generate and store ebm_item_cd from the chosen EBM attributes.
        Called automatically on create/write so the code exists before
        the user ever clicks 'Register with EBM'.

        Format (per RRA VSDC API spec):
            {orgnNatCd}{itemTyCd}{pkgUnitCd}{qtyUnitCd}{seq:0>7}
        Example: RW2NTU0000001
        """
        for rec in self:
            if rec.ebm_item_cd:
                continue  # already assigned — never regenerate
            type_cd = (rec.ebm_item_ty_cd or '').strip()
            pkg_cd  = (rec.ebm_pkg_unit_cd or '').strip()
            qty_cd  = (rec.ebm_qty_unit_cd or '').strip()
            if not (type_cd and pkg_cd and qty_cd):
                continue  # not enough info yet — skip silently
            origin = (rec.ebm_orign_nat_cd or 'RW').strip()
            seq = rec.env['ir.sequence'].next_by_code('ebm.item.code')
            if not seq:
                _logger.warning('EBM item code sequence (ebm.item.code) not found — skipping auto-assign for "%s"', rec.name)
                continue
            rec.ebm_item_cd = f"{origin}{type_cd}{pkg_cd}{qty_cd}{seq}"[:20]

    @api.model
    def _load_pos_data_fields(self, config):
        fields = super()._load_pos_data_fields(config)
        fields.append('ebm_tax_ty_cd')
        fields.append('ebm_effective_tax_ty_cd')
        fields.append('ebm_item_cd')  # RRA item code — shown on the A4 POS invoice layout
        return fields

    def _coerce_type_from_ebm_item_ty(self, vals):
        """If ebm_item_ty_id is being set and Odoo product type is not explicitly
        provided, auto-set type/is_storable for physical goods (1,2) or 'service' (3)."""
        if 'ebm_item_ty_id' not in vals or 'type' in vals:
            return vals
        ty_id = vals['ebm_item_ty_id']
        if not ty_id:
            return vals
        ty_cd = self.env['ebm.code'].browse(ty_id).code
        if ty_cd in ('1', '2'):
            return dict(vals, type='consu', is_storable=True)
        if ty_cd == '3':
            return dict(vals, type='service')
        return vals

    @api.model_create_multi
    def create(self, vals_list):
        vals_list = [self._coerce_type_from_ebm_item_ty(v) for v in vals_list]
        records = super().create(vals_list)
        records._auto_assign_ebm_item_cd()
        return records

    def write(self, vals):
        voucher_consumers = self.env['product.template']
        if 'ebm_tax_ty_id' in vals and not self.env.context.get('allow_ebm_tax_type_change'):
            for rec in self:
                if not rec.ebm_tax_ty_id or rec.ebm_tax_ty_id.id == vals['ebm_tax_ty_id']:
                    continue  # first assignment or no-op: never blocked, never consumes
                # Clearing is not a "change" the voucher covers — it would let the
                # type be re-assigned freely afterwards via the first-set path.
                if rec.ebm_tax_type_change_allowed and vals['ebm_tax_ty_id']:
                    voucher_consumers |= rec
                else:
                    raise ValidationError(
                        f'EBM Tax Type for "{rec.name}" is already set to '
                        f'"{rec.ebm_tax_ty_id.name}" and cannot be changed.\n\n'
                        'You will have to recreate this item.'
                    )
        vals = self._coerce_type_from_ebm_item_ty(vals)
        res = super().write(vals)
        if voucher_consumers:
            voucher_consumers.write({'ebm_tax_type_change_allowed': False})
        trigger = {'ebm_item_ty_id', 'ebm_pkg_unit_id', 'ebm_qty_unit_id', 'ebm_orign_nat_cd'}
        if trigger & set(vals.keys()):
            self._auto_assign_ebm_item_cd()
        return res

    # ─── Restrict tax type for non-VAT companies ──────────────────────────────

    @api.constrains('is_storable', 'ebm_item_ty_id')
    def _check_storable_when_physical_ebm_type(self):
        for rec in self:
            ty_cd = rec.ebm_item_ty_id.code if rec.ebm_item_ty_id else ''
            if ty_cd and ty_cd != '3' and not rec.is_storable:
                raise ValidationError(
                    f'Product "{rec.name}": EBM type "{rec.ebm_item_ty_id.name}" '
                    f'requires inventory tracking. Enable "Track Inventory", '
                    f'or change the EBM type to Service.'
                )

    @api.onchange('type', 'is_storable')
    def _onchange_type_ebm_guard(self):
        """Block removing inventory tracking when the EBM type is a physical good."""
        ty_cd = self.ebm_item_ty_id.code if self.ebm_item_ty_id else ''
        if ty_cd and ty_cd != '3' and (self.type == 'service' or not self.is_storable):
            self.type = 'consu'
            self.is_storable = True
            return {
                'warning': {
                    'title': 'Inventory Tracking Required',
                    'message': (
                        f'EBM type "{self.ebm_item_ty_id.name}" requires inventory tracking. '
                        f'Change the EBM type to Service first if this product does not carry stock.'
                    ),
                }
            }

    @api.onchange('ebm_item_ty_id')
    def _onchange_ebm_item_ty_id(self):
        """Non-service EBM types must have inventory tracking on."""
        ty_cd = self.ebm_item_ty_id.code if self.ebm_item_ty_id else ''
        if not ty_cd:
            return
        if ty_cd != '3':  # Raw Material or Finished Product → must be storable
            if not self.is_storable:
                self.type = 'consu'
                self.is_storable = True
                return {
                    'warning': {
                        'title': 'Inventory Tracking Enabled',
                        'message': (
                            'Inventory tracking has been enabled '
                            'because only Service products can have it disabled. '
                            'Stock movements will now be reported to RRA.'
                        ),
                    }
                }
        else:  # Service
            if self.is_storable:
                self.type = 'service'

    @api.onchange('ebm_tax_ty_id')
    def _onchange_ebm_tax_ty_id(self):
        """Restrict tax type to D only when company is non-VAT registered."""
        company = self.env.company
        if not company.ebm_vat_registered:
            # Get the 'D' tax type code
            tax_d = self.env['ebm.code'].search([('code_class', '=', '04'), ('code', '=', 'D')], limit=1)
            if self.ebm_tax_ty_id and self.ebm_tax_ty_id != tax_d:
                # Force it to D if user tries to select something else
                self.ebm_tax_ty_id = tax_d
                return {
                    'warning': {
                        'title': 'Non-VAT Company',
                        'message': 'This company is not VAT registered. Only tax type D (Non-Taxable) is allowed.',
                    }
                }

    def _get_ebm_tax_ty_domain(self):
        """Get the domain for tax type field based on VAT registration status."""
        domain = [('code_class', '=', '04')]
        if not self.env.company.ebm_vat_registered:
            # Only allow tax type D for non-VAT companies
            domain.append(('code', '=', 'D'))
        return domain

    # ─── One-time post-migration tax type change ──────────────────────────────

    def action_open_tax_type_change_wizard(self):
        self.ensure_one()
        if not self.ebm_tax_type_change_allowed:
            raise UserError(
                f'Product "{self.name}" has no one-time tax type change available. '
                'The tax type can only be changed once after the VAT registration '
                'migration, and only for products that went through it.'
            )
        return {
            'type': 'ir.actions.act_window',
            'name': 'Change EBM Tax Type (One-Time)',
            'res_model': 'ebm.tax.type.change.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_product_id': self.id},
        }

    # ─── Register item with EBM ───────────────────────────────────────────────

    def action_register_ebm_item(self):
        company = self.env.company
        if not company.ebm_initialized:
            raise UserError('EBM is not initialized for this company. Go to Company settings first.')
        already_count = 0
        success_count = 0

        for product in self:
            res = product._register_single_item(company)
            if res and res.get('already_registered'):
                already_count += 1
            else:
                success_count += 1

        msg = []
        if success_count:
            msg.append(f"Successfully registered {success_count} item(s) to RRA.")
        if already_count:
            msg.append(f"{already_count} item(s) were already registered in RRA.")

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'EBM Registration',
                'message': '\n'.join(msg),
                'type': 'success' if success_count else 'info',
                'sticky': False,
            }
        }

    def _register_single_item(self, company):
        """Send this product to EBM /items/saveItems."""
        cls_code = self.ebm_item_cls_id.code if self.ebm_item_cls_id else ''
        if not cls_code:
            raise UserError(f'Product "{self.name}" has no EBM Item Class set. '
                            'Please select one from the EBM tab.')
        if not self.ebm_item_ty_cd:
            raise UserError(f'Product "{self.name}" has no EBM Product Type set.')
        if not self.list_price or self.list_price <= 0:
            raise UserError(f'Product "{self.name}" has an invalid price. '
                            'Please set a selling price greater than 0 before registering to EBM.')

        # ── Pre-flight: Detect generic parent codes rejected by RRA ──────────
        # RRA's server returns HTTP 500 (→ error 896) when a level-4 (8-digit)
        # class code is submitted but more specific level-5 (10-digit) children
        # exist. Catch this early and guide the user to the correct sub-code.
        if self.ebm_item_cls_id and self.ebm_item_cls_id.level == 4:
            child_codes = self.env['ebm.item.class'].search([
                ('code', 'like', cls_code + '%'),
                ('level', '=', 5),
                ('is_leaf', '=', True),
            ], limit=10)
            if child_codes:
                child_list = '\n'.join(
                    f'  \u2022 [{c.code}] {c.name}' for c in child_codes
                )
                raise UserError(
                    f'[896] Product "{self.name}": The selected EBM Item Class '
                    f'[{cls_code}] "{self.ebm_item_cls_id.name}" is a generic '
                    f'parent category.\n\n'
                    f'Please select one of these more specific sub-codes from '
                    f'the EBM tab:\n{child_list}'
                )

        client = company._get_vsdc_client()
        
        # itemCd construction: Origin + Type + Pkg + Qty + Sequence
        # Example: RW2NTBA0000012
        if not self.ebm_item_cd:
            # 1. Ensure all components are present (strip whitespace to avoid bad concatenation)
            pkg_cd = (self.ebm_pkg_unit_cd or '').strip()
            qty_cd = (self.ebm_qty_unit_cd or '').strip()
            type_cd = (self.ebm_item_ty_cd or '').strip()
            origin = (self.ebm_orign_nat_cd or 'RW').strip()

            if not type_cd:
                raise UserError(f'Product "{self.name}" has no EBM Product Type set.')
            if not pkg_cd:
                raise UserError(f'Product "{self.name}" has no EBM Package Unit set.')
            if not qty_cd:
                raise UserError(f'Product "{self.name}" has no EBM Quantity Unit set.')

            # 2. Fetch sequential number (7 digits, zero-padded)
            # Raise immediately if the sequence is missing — do NOT fall back to '0000000'
            # because that would give every product the same itemCd and cause a duplicate
            # collision at RRA (error 896 / 006).
            seq = self.env['ir.sequence'].next_by_code('ebm.item.code')
            if not seq:
                raise UserError(
                    'The EBM Item Code sequence (ebm.item.code) is not found in this database. '
                    'Please upgrade the Pellucid module or create the sequence manually '
                    'under Settings → Sequences.'
                )

            # 3. Concatenate (max 20 chars)
            constructed_cd = f"{origin}{type_cd}{pkg_cd}{qty_cd}{seq}"
            item_cd_val = constructed_cd[:20]

            # 4. Guard against local duplicates before hitting the API
            existing = self.env['product.template'].search([
                ('ebm_item_cd', '=', item_cd_val),
                ('id', '!=', self.id),
            ], limit=1)
            if existing:
                raise UserError(
                    f'Generated EBM Item Code "{item_cd_val}" is already assigned to '
                    f'"{existing.name}". This should not happen normally — please contact support.'
                )
        else:
            item_cd_val = self.ebm_item_cd

        # RRA limits regrId and modrId to 20 characters
        user_id_str = (self.env.user.login or 'system')[:20]
        user_name_str = (self.env.user.name or 'System')[:20]

        bcd_val = (self.ebm_bcd or self.barcode or '').strip()[:20]
        item_data = {
            'itemCd': item_cd_val[:20],
            'itemClsCd': cls_code,
            'itemTyCd': self.ebm_item_ty_cd or '1',
            'itemNm': self.name[:200] if self.name else '',
            'orgnNatCd': self.ebm_orign_nat_cd or 'RW',
            'pkgUnitCd': self.ebm_pkg_unit_cd or 'NT',
            'qtyUnitCd': self.ebm_qty_unit_cd or 'U',
            'taxTyCd': self.ebm_effective_tax_ty_cd,
            'dftPrc': round(self.list_price or 0.0, 2),
            'isrcAplcbYn': 'N',  # Insurance Applicable Y/N
            'useYn': 'Y',
            'regrNm': user_name_str,
            'regrId': user_id_str,
            'modrNm': user_name_str,
            'modrId': user_id_str,
        }
        # Only include optional fields when they have a real value.
        # Sending bcd='' or addInfo='' can cause some VSDC bridge versions to crash (error 896).
        if bcd_val:
            item_data['bcd'] = bcd_val
        try:
            _logger.info(f"Sending item to EBM: {item_data}")
            result = client.save_item(item_data)

        except (EBMConnectionError, EBMAPIError) as e:
            err_str = str(e)
            if '[006]' in err_str or '[902]' in err_str:
                _logger.info(f"Item '{self.name}' already registered in RRA (006/902). Interpreting as success.")
                result = {'data': None, 'already_registered': True}
            else:
                msg = f"EBM Error: {e}"
                self.env['ebm.log'].sudo().create_log(
                    company=company,
                    operation=f'item_register:{self.name}',
                    status='error',
                    message=msg,
                    response=f"Payload sent: {item_data}"
                )
                raise UserError(f'EBM item registration failed for "{self.name}": {e}')

        # Persist the item code.
        # NOTE: The RRA saveItems API always returns "data": null on success —
        # it never echoes back itemCd. We must use item_cd_val (the code we
        # constructed and sent) as the authoritative value.
        returned_code = (result.get('data') or {}).get('itemCd') or item_cd_val
        reg_vals = {
            'ebm_item_cd': returned_code,
            'ebm_registered': True,
            'ebm_registered_price': self.list_price,
        }
        # When registering under a non-VAT company, the item is reported to RRA as
        # Type D — so stamp the stored tax type explicitly (instead of relying on
        # the effective-D fallback). This is what lets the VAT-registration
        # migration wizard later find these registered Type-D products.
        if not company.ebm_vat_registered and not self.ebm_tax_ty_id:
            tax_d = self.env['ebm.code'].search(
                [('code_class', '=', '04'), ('code', '=', 'D')], limit=1)
            if tax_d:
                reg_vals['ebm_tax_ty_id'] = tax_d.id
        # Source of truth: per-company shadow, since registration is per-branch
        # (bhfId-scoped at RRA). The template-level 'ebm_registered'/'ebm_item_cd'
        # writes below are a legacy "registered somewhere" convenience mirror —
        # UI badges and cross-company filters read it, but no gating logic should.
        self.env['ebm.product.company'].sudo()._upsert(self, company, {
            'ebm_registered': True,
            'ebm_registered_price': self.list_price,
        })
        self.write(reg_vals)
        self.env['ebm.log'].sudo().create_log(
            company=company,
            operation=f'item_register:{self.name}',
            status='success',
            message=f'Item "{self.name}" registered with EBM code {returned_code}.',
            response=str(result),
        )
        return result

    # ─── Sync Registration Status from RRA ───────────────────────────────────

    def action_sync_ebm_registration_status(self):
        """Per-product button: check RRA to see if this product is registered.

        Calls GET /items/selectItems and reconciles the response against this
        product (and any other unregistered products in the same company).
        Returns a user-facing notification.
        """
        company = self.env.company
        if not company.ebm_initialized:
            raise UserError('EBM is not initialized for this company.')

        synced, already = self._do_sync_ebm_registration(company)

        msg = f'{synced} product(s) marked as registered.'
        if already:
            msg += f' ({already} were already up to date.)'

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'EBM Registration Sync',
                'message': msg,
                'type': 'success' if synced else 'info',
                'sticky': False,
            },
        }

    @api.model
    def action_bulk_sync_ebm_registration_status(self):
        """Server action / menu entry: sync ALL products for the current company."""
        company = self.env.company
        if not company.ebm_initialized:
            raise UserError('EBM is not initialized for this company.')

        all_products = self.search([])
        synced, already = all_products._do_sync_ebm_registration(company)

        msg = f'{synced} product(s) marked as registered.'
        if already:
            msg += f' ({already} were already up to date.)'

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'EBM Registration Sync',
                'message': msg,
                'type': 'success' if synced else 'info',
                'sticky': False,
            },
        }

    def _do_sync_ebm_registration(self, company):
        """Fetch all items from RRA and reconcile against local products.

        Matches by itemCd first (most reliable).  For products that have no
        local itemCd yet, falls back to matching itemClsCd + normalised itemNm.

        Returns (synced_count, already_count).
        """
        try:
            client = company._get_vsdc_client(timeout=60)
            result = client.get_items()
        except Exception as e:
            raise UserError(f'Could not fetch items from RRA: {e}')

        rc = str(result.get('resultCd', ''))
        if rc == '001':
            # No items registered yet at RRA
            return 0, 0
        if rc != '000':
            raise UserError(
                f'RRA returned error [{rc}]: {result.get("resultMsg", "Unknown")}'
            )

        rra_items = (result.get('data') or {}).get('itemList') or []
        if not rra_items:
            return 0, 0

        # Build lookup maps from the RRA response
        # Primary key: itemCd (unique, authoritative)
        rra_by_cd = {
            item['itemCd']: item
            for item in rra_items
            if item.get('itemCd')
        }

        synced = 0
        already = 0

        for product in self:
            rra_item = None

            # 1. Match by itemCd if we already have one stored locally
            if product.ebm_item_cd and product.ebm_item_cd in rra_by_cd:
                rra_item = rra_by_cd[product.ebm_item_cd]

            # 2. Fallback: search by itemCd across ALL rra items
            #    (handles case where code was assigned but never saved locally)
            if not rra_item:
                local_cd = product.ebm_item_cd or ''
                if local_cd:
                    rra_item = rra_by_cd.get(local_cd)

            # 3. Last resort: match by classification code + name
            if not rra_item and product.ebm_item_cls_id:
                cls_cd = product.ebm_item_cls_id.code or ''
                prod_name = (product.name or '').strip().lower()
                for item in rra_items:
                    if (
                        item.get('itemClsCd') == cls_cd
                        and (item.get('itemNm') or '').strip().lower() == prod_name
                    ):
                        rra_item = item
                        break

            if not rra_item:
                continue  # Not found at RRA — skip this product

            new_cd = rra_item.get('itemCd') or product.ebm_item_cd
            EbmProductCompany = self.env['ebm.product.company'].sudo()

            if EbmProductCompany._is_registered(product, company) and product.ebm_item_cd == new_cd:
                already += 1
                continue

            EbmProductCompany._upsert(product, company, {
                'ebm_registered': True,
                'ebm_registered_price': product.list_price,
            })
            product.write({
                'ebm_item_cd': new_cd,
                'ebm_registered': True,
            })
            self.env['ebm.log'].sudo().create_log(
                company=company,
                operation=f'item_sync:{product.name}',
                status='success',
                message=(
                    f'Registration status synced from RRA. '
                    f'Item Code: {new_cd}'
                ),
            )
            synced += 1

        return synced, already

    # ─── Initialize Stock Master ──────────────────────────────────────────────

    def action_push_initial_ebm_stock(self):
        """
        Pushes the current real-time stock quantity to the RRA Stock Master ledger.
        This ignores pending adjustments and forces the absolute count.
        """
        company = self.env.company
        if not company.ebm_initialized:
            raise UserError('EBM is not initialized for this company. Go to Company settings first.')
        
        client = company._get_vsdc_client()
        user_id_str = (self.env.user.login or 'system')[:20]
        user_name_str = (self.env.user.name or 'System')[:20]
        
        for product in self:
            if not product.ebm_item_cd:
                raise UserError(f'Cannot push stock for "{product.name}": It lacks an EBM Item Code. Please register it first.')
            
            # Use total available quantity across all variants of this template
            qty_on_hand = product.qty_available
            
            item_cd = str(product.ebm_item_cd)[:20]
            try:
                client.save_stock_master(
                    item_cd=item_cd, 
                    rsd_qty=qty_on_hand,
                    user_id=user_id_str,
                    user_name=user_name_str
                )
                product.write({'ebm_stock_master_sent': True})
                self.env['ebm.product.company'].sudo()._upsert(
                    product, company, {'ebm_stock_master_sent': True},
                )
                self.env['ebm.log'].sudo().create_log(
                    company=company,
                    operation=f'stock_master_init:{product.name}',
                    status='success',
                    message=f'Pushed initial stock of {qty_on_hand} to RRA Stock Master.',
                )
            except Exception as e:
                self.env['ebm.log'].sudo().create_log(
                    company=company,
                    operation=f'stock_master_init:{product.name}',
                    status='error',
                    message=str(e),
                )
                raise UserError(f'Failed to initialize EBM Stock Master for "{product.name}": {e}')

    # ─── Item Composition ───────────────────────────────────────────────────

    def action_sync_composition_to_ebm(self):
        """
        Calculates the composition mapping from the Odoo Bill of Materials (BoM)
        and submits it to RRA (/items/saveItemsComposition).
        """
        self.ensure_one()
        if not self.ebm_item_cd:
            raise UserError('Register this item with EBM first.')
        
        # Check for Odoo BoM (mrp.bom)
        bom = self.env['mrp.bom'].search([
            '|', 
            ('product_tmpl_id', '=', self.id),
            ('product_id.product_tmpl_id', '=', self.id)
        ], limit=1)
        
        if not bom:
            raise UserError(f'No Bill of Materials (BoM) found for "{self.name}".')

        company = self.env.company
        client = company._get_vsdc_client()
        
        comp_list = []
        for line in bom.bom_line_ids:
            if not line.product_id.ebm_item_cd:
                raise UserError(f'Component "{line.product_id.name}" is not registered with EBM. All components must have EBM codes.')
            
            comp_list.append({
                'itemCd': self.ebm_item_cd,
                'cpstItemCd': line.product_id.ebm_item_cd,
                'cpstQty': line.product_qty,
            })

        if not comp_list:
            raise UserError('The BoM has no components.')

        payload = {
            'itemCd': self.ebm_item_cd,
            'cpstItemList': comp_list,
            'regrId': self.env.user.login[:20],
            'regrNm': self.env.user.name[:20],
            'modrId': self.env.user.login[:20],
            'modrNm': self.env.user.name[:20],
        }
        try:
            client.save_item_composition(payload)
            self.env['ebm.log'].sudo().create_log(
                company=company,
                operation=f'item_composition:{self.name}',
                status='success',
                message=f'Composition for "{self.name}" synced to EBM ({len(comp_list)} components).',
            )
        except Exception as e:
            raise UserError(f"Composition sync failed: {e}")
    def action_saveStockMaster(self):
        self.ensure_one()
        

class ProductProduct(models.Model):
    _inherit = 'product.product'

    def action_register_ebm_item(self):
        return self.product_tmpl_id.action_register_ebm_item()

    def action_push_initial_ebm_stock(self):
        return self.product_tmpl_id.action_push_initial_ebm_stock()

    def action_sync_composition_to_ebm(self):
        return self.product_tmpl_id.action_sync_composition_to_ebm()

    def action_sync_ebm_registration_status(self):
        return self.product_tmpl_id.action_sync_ebm_registration_status()