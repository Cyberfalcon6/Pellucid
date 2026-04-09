# -*- coding: utf-8 -*-
import logging
from odoo import api, fields, models
from odoo.exceptions import UserError
from ..vsdc_client import EBMConnectionError, EBMAPIError

_logger = logging.getLogger(__name__)

# RRA Tax Type codes
TAX_TYPE_CODES = [
    ('A', 'A – VAT Exempt (0%)'),
    ('B', 'B – Standard VAT (18%)'),
    ('C', 'C – Zero-rated / Export (0%)'),
    ('D', 'D – Non-Taxable (0%)'),
]

# RRA Product Type codes
PRODUCT_TYPE_CODES = [
    ('1', '1 – Raw Material'),
    ('2', '2 – Finished Product'),
    ('3', '3 – Service'),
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
    ebm_item_ty_cd = fields.Selection(
        selection=PRODUCT_TYPE_CODES,
        string='EBM Product Type',
    )
    ebm_tax_ty_cd = fields.Selection(
        selection=TAX_TYPE_CODES,
        string='EBM Tax Type',
        default='B',
        required=True,
    )
    ebm_pkg_unit_cd = fields.Char(
        string='EBM Package Unit Code',
        help='e.g. BX (box), PK (pack), NT (unit). See RRA code list.',
        default='NT',
    )
    ebm_qty_unit_cd = fields.Char(
        string='EBM Quantity Unit Code',
        help='e.g. U (unit), KG (kilogram), L (litre). See RRA code list.',
        default='U',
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

    # ─── Compute helpers ─────────────────────────────────────────────────────

    @api.depends('ebm_item_cls_id', 'ebm_item_cls_id.code')
    def _compute_ebm_item_cls_cd(self):
        for rec in self:
            rec.ebm_item_cls_cd = rec.ebm_item_cls_id.code if rec.ebm_item_cls_id else ''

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
        item_data = {
            'itemCd': self.ebm_item_cd or '',        # empty = new item
            'itemClsCd': cls_code,
            'itemTyCd': self.ebm_item_ty_cd,
            'itemNm': self.name,
            'orgnNatCd': self.ebm_orign_nat_cd or 'RW',
            'pkgUnitCd': self.ebm_pkg_unit_cd or 'NT',
            'qtyUnitCd': self.ebm_qty_unit_cd or 'U',
            'taxTyCd': self.ebm_tax_ty_cd,
            'dftPrc': self.list_price,
            'bcd': self.ebm_bcd or self.barcode or '',
            'useYn': 'Y',
            'regrNm': self.env.user.name,
            'regrId': self.env.user.login,
            'modrNm': self.env.user.name,
            'modrId': self.env.user.login,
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
