# -*- coding: utf-8 -*-
import logging
from odoo import models, fields, api
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class EbmVsdcItem(models.Model):
    _name = 'ebm.vsdc.item'
    _description = 'VSDC Registered Item'
    _order = 'item_cd'
    _rec_name = 'item_nm'

    item_cd        = fields.Char(string='Item Code',        readonly=True, index=True)
    item_nm        = fields.Char(string='Item Name',        readonly=True)
    item_cls_cd    = fields.Char(string='Item Class Code',  readonly=True)
    item_ty_cd     = fields.Char(string='Item Type',        readonly=True)
    orgn_nat_cd    = fields.Char(string='Origin Nation',    readonly=True)
    pkg_unit_cd    = fields.Char(string='Pkg Unit',         readonly=True)
    qty_unit_cd    = fields.Char(string='Qty Unit',         readonly=True)
    tax_ty_cd      = fields.Char(string='Tax Type',         readonly=True)
    bcd            = fields.Char(string='Barcode',          readonly=True)
    btch_no        = fields.Char(string='Batch No.',        readonly=True)
    use_yn         = fields.Char(string='Active (VSDC)',    readonly=True)
    rsd_qty        = fields.Float(string='Stock (VSDC)',    readonly=True)
    add_info       = fields.Char(string='Additional Info',  readonly=True)
    reg_bhf_id     = fields.Char(string='Branch',          readonly=True)

    odoo_product_id = fields.Many2one(
        'product.template', string='Matched Odoo Product',
        compute='_compute_odoo_product', store=False,
    )

    company_id = fields.Many2one(
        'res.company', required=True,
        default=lambda self: self.env.company, readonly=True,
    )

    _sql_constraints = [
        ('uniq_item_cd_company', 'unique(item_cd, company_id)', 'Item code must be unique per company.'),
    ]

    @api.depends('item_cd', 'bcd')
    def _compute_odoo_product(self):
        for rec in self:
            product = self.env['product.template'].search([
                '|',
                ('ebm_item_cd', '=', rec.item_cd),
                ('barcode', '=', rec.bcd),
            ], limit=1)
            rec.odoo_product_id = product.id if product else False

    @api.model
    def action_fetch_from_vsdc(self):
        company = self.env.company
        if not company.ebm_enabled or not company.ebm_initialized:
            raise UserError('EBM is not initialized for this company.')

        from ..vsdc_client import VSDCClient, EBMConnectionError, EBMAPIError
        client = company._get_vsdc_client()

        try:
            result = client.get_items()
        except (EBMConnectionError, EBMAPIError) as e:
            raise UserError(f'VSDC connection error: {e}')

        rc = str(result.get('resultCd', ''))
        if rc not in ('000', '001'):
            raise UserError(f"VSDC error [{rc}]: {result.get('resultMsg', 'Unknown')}")

        item_list = (result.get('data') or {}).get('itemList', [])
        created = updated = 0

        for item in item_list:
            code = item.get('itemCd')
            if not code:
                continue
            vals = {
                'item_cd':     code,
                'item_nm':     item.get('itemNm'),
                'item_cls_cd': item.get('itemClsCd'),
                'item_ty_cd':  item.get('itemTyCd'),
                'orgn_nat_cd': item.get('orgnNatCd'),
                'pkg_unit_cd': item.get('pkgUnitCd'),
                'qty_unit_cd': item.get('qtyUnitCd'),
                'tax_ty_cd':   item.get('taxTyCd'),
                'bcd':         item.get('bcd'),
                'btch_no':     item.get('btchNo'),
                'use_yn':      item.get('useYn'),
                'rsd_qty':     item.get('rsdQty') or 0.0,
                'add_info':    item.get('addInfo'),
                'reg_bhf_id':  item.get('regBhfId'),
                'company_id':  company.id,
            }
            existing = self.search([('item_cd', '=', code), ('company_id', '=', company.id)], limit=1)
            if existing:
                existing.write(vals)
                updated += 1
            else:
                self.create(vals)
                created += 1

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'VSDC Items Synced',
                'message': f'{created} new, {updated} updated from VSDC.',
                'type': 'success',
                'sticky': False,
            },
        }
