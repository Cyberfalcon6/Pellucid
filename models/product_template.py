# -*- coding: utf-8 -*-
import logging
from odoo import api, fields, models
from odoo.exceptions import UserError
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
        domain="[('code_class','=','24')]",
    )
    ebm_item_ty_cd = fields.Char(
        string='EBM Product Type Code',
        compute='_compute_ebm_item_ty_cd',
        store=False,
    )
    ebm_tax_ty_id = fields.Many2one(
        'ebm.code', string='EBM Tax Type',
        domain="[('code_class','=','04')]",
        help='A=Exempt, B=Standard 18%, C=Zero, D=Non-Taxable',
    )
    ebm_tax_ty_cd = fields.Char(
        string='EBM Tax Type Code',
        compute='_compute_ebm_tax_ty_cd',
        store=False,
    )
    ebm_pkg_unit_id = fields.Many2one(
        'ebm.code', string='EBM Package Unit',
        domain="[('code_class','=','11')]",
        help='e.g. BX (box), PK (pack), NT (unit).',
    )
    ebm_pkg_unit_cd = fields.Char(
        string='EBM Package Unit Code',
        compute='_compute_ebm_pkg_unit_cd',
        store=False,
    )
    ebm_qty_unit_id = fields.Many2one(
        'ebm.code', string='EBM Quantity Unit',
        domain="[('code_class','=','10')]",
        help='e.g. U (unit), KG (kilogram), L (litre).',
    )
    ebm_qty_unit_cd = fields.Char(
        string='EBM Quantity Unit Code',
        compute='_compute_ebm_qty_unit_cd',
        store=False,
    )
    ebm_orign_nat_cd = fields.Char(
        string='Country of Origin Code',
        help='ISO alpha-2 country code for origin. e.g. RW, CN, US',
        default='RW',
    )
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

    # ─── Compute helpers ─────────────────────────────────────────────────────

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

    @api.depends('ebm_pkg_unit_id', 'ebm_pkg_unit_id.code')
    def _compute_ebm_pkg_unit_cd(self):
        for rec in self:
            rec.ebm_pkg_unit_cd = rec.ebm_pkg_unit_id.code if rec.ebm_pkg_unit_id else ''

    @api.depends('ebm_qty_unit_id', 'ebm_qty_unit_id.code')
    def _compute_ebm_qty_unit_cd(self):
        for rec in self:
            rec.ebm_qty_unit_cd = rec.ebm_qty_unit_id.code if rec.ebm_qty_unit_id else ''

    # ─── Register item with EBM ───────────────────────────────────────────────

    def action_register_ebm_item(self):
        company = self.env.company
        if not company.ebm_initialized:
            raise UserError('EBM is not initialized for this company. Go to Company settings first.')
        for product in self:
            product._register_single_item(company)

    def _register_single_item(self, company):
        """Send this product to EBM /items/saveItems."""
        cls_code = self.ebm_item_cls_id.code if self.ebm_item_cls_id else ''
        if not cls_code:
            raise UserError(f'Product "{self.name}" has no EBM Item Class set. '
                            'Please select one from the EBM tab.')
        if not self.ebm_item_ty_cd:
            raise UserError(f'Product "{self.name}" has no EBM Product Type set.')

        client = company._get_vsdc_client()
        # itemCd cannot be empty in EBM 2.1; we must provide one.
        # Fallback to Odoo Internal Reference (default_code) or a generated ID.
        item_cd_val = self.ebm_item_cd or self.default_code or f"PRD{self.id}"

        # RRA limits regrId and modrId to 20 characters
        user_id_str = (self.env.user.login or 'system')[:20]
        user_name_str = (self.env.user.name or 'System')[:20]

        item_data = {
            'itemCd': item_cd_val[:20],
            'itemClsCd': cls_code,
            'itemTyCd': self.ebm_item_ty_cd or '1',
            'itemNm': self.name[:200] if self.name else '',
            'orgnNatCd': self.ebm_orign_nat_cd or 'RW',
            'pkgUnitCd': self.ebm_pkg_unit_cd or 'NT',
            'qtyUnitCd': self.ebm_qty_unit_cd or 'U',
            'taxTyCd': self.ebm_tax_ty_cd or 'B',
            'dftPrc': self.list_price,
            'bcd': self.ebm_bcd or self.barcode or '',
            'isrcAplcbYn': 'N',  # Insurance Applicable Y/N is required
            'useYn': 'Y',
            'regrNm': user_name_str,
            'regrId': user_id_str,
            'modrNm': user_name_str,
            'modrId': user_id_str,
        }
        try:
            result = client.save_item(item_data)
        except (EBMConnectionError, EBMAPIError) as e:
            self.env['ebm.log'].sudo().create_log(
                company=company,
                operation=f'item_register:{self.name}',
                status='error',
                message=str(e),
            )
            raise UserError(f'EBM item registration failed for "{self.name}": {e}')

        # Persist returned item code
        returned_code = (result.get('data') or {}).get('itemCd') or self.ebm_item_cd
        self.write({
            'ebm_item_cd': returned_code,
            'ebm_registered': True,
        })
        self.env['ebm.log'].sudo().create_log(
            company=company,
            operation=f'item_register:{self.name}',
            status='success',
            message=f'Item "{self.name}" registered with EBM code {returned_code}.',
            response=str(result),
        )
        return result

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
