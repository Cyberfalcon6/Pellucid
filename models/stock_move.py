# -*- coding: utf-8 -*-
import logging
from odoo import models, fields, api
from ..vsdc_client import VSDCClient

_logger = logging.getLogger(__name__)

EBM_TAX_RATES = {'A': 0.0, 'B': 18.0, 'C': 0.0, 'D': 0.0}

class StockMove(models.Model):
    _inherit = 'stock.move'

    ebm_status = fields.Selection(
        selection=[
            ('not_required', 'Not Required'),
            ('pending', 'Pending'),
            ('queued', 'Queued'),
            ('sent', 'Sent to EBM'),
            ('error', 'Error'),
        ],
        string='EBM Status',
        default='not_required',
        copy=False,
    )
    ebm_sar_no = fields.Char(string='EBM SAR No.', readonly=True, copy=False)

    def _action_done(self, cancel_backorder=False):
        res = super(StockMove, self)._action_done(cancel_backorder=cancel_backorder)
        for move in self:
            company = move.company_id
            if not company.ebm_enabled or not company.ebm_initialized:
                continue
                
            # Odoo 20: a scrap IS a stock.move. It has its own report (stock_scrap.py)
            # and must never also be sent as a '16' adjustment.
            if move.is_scrap:
                if move.state == 'done' and company.ebm_auto_submit_stock:
                    try:
                        move._enqueue_scrap_to_ebm()
                    except Exception as e:
                        _logger.warning('EBM scrap enqueue failed for %s: %s', move.reference, e)
                continue

            # Only intercept standalone inventory adjustments (no picking)
            if move.picking_id:
                continue

            # In Odoo 15+, inventory adjustments from stock.quant often have is_inventory=True
            # or they move between inventory and internal locations without a picking.
            is_inv = getattr(move, 'is_inventory', False)
            usage_loss = 'inventory' in (move.location_id.usage, move.location_dest_id.usage)
            
            if not is_inv and not usage_loss:
                continue

            move._enqueue_adjustment_to_ebm()
            
        return res

    def _enqueue_adjustment_to_ebm(self):
        self.ensure_one()
        company = self.company_id
        
        # Determine Adjustment Direction Code
        if self.location_id.usage == 'inventory' and self.location_dest_id.usage == 'internal':
            sar_type = '06'  # Incoming - Adjustment
        elif self.location_id.usage == 'internal' and self.location_dest_id.usage == 'inventory':
            sar_type = '16'  # Outgoing - Adjustment
        else:
            return  # Unknown adjustment flow
            
        # Odoo 19 uses 'quantity' instead of 'quantity_done' in some contexts, safely fallback
        qty_done = getattr(self, 'quantity', False) or getattr(self, 'quantity_done', 0.0)
        if not qty_done:
            return
            
        product = self.product_id
        tax_ty = 'D' if not company.ebm_vat_registered else (product.product_tmpl_id.ebm_tax_ty_cd or 'B')
        tax_rt = EBM_TAX_RATES.get(tax_ty, 0.0)

        unit_cost = product.standard_price
        tot_cost = unit_cost * qty_done
        tax_amt = tot_cost * (tax_rt / 100.0)

        if self.company_id.ebm_price_type == 'inclusive':
            # Math MUST balance: taxblAmt + taxAmt = totAmt
            tot_r = round(tot_cost + tax_amt, 2)
            tax_r = round(tot_r * (tax_rt / (100.0 + tax_rt)), 2)
            taxbl_r = round(tot_r - tax_r, 2)
            sply_r = taxbl_r
            prc_r = round(tot_r / qty_done, 2) if qty_done else 0.0
        else:
            taxbl_r = round(tot_cost, 2)
            tax_r = round(taxbl_r * (tax_rt / 100.0), 2)
            tot_r = round(taxbl_r + tax_r, 2)
            sply_r = taxbl_r
            prc_r = round(tot_r / qty_done, 2) if qty_done else 0.0

        item_cd = str(product.ebm_item_cd)[:20] if product.ebm_item_cd else product.default_code or f"PRD{product.id}"
        
        item_list = [{
            'itemSeq': 1,
            'itemCd': item_cd,
            'itemClsCd': product.ebm_item_cls_cd or '5000000000',  # fallback: Other
            'itemNm': product.name,
            'bcd': product.ebm_bcd or product.barcode or '',
            'pkgUnitCd': product.ebm_pkg_unit_cd or 'NT',
            'pkg': 1,
            'qtyUnitCd': product.ebm_qty_unit_cd or 'U',
            'qty': qty_done,
            'prc': prc_r,
            'splyAmt': sply_r,
            'totDcAmt': 0.0,
            'taxblAmt': taxbl_r,
            'taxTyCd': tax_ty,
            'taxAmt': tax_r,
            'totAmt': tot_r,
        }]

        dt = self.date
        ocrn_dt = dt.strftime('%Y%m%d') if dt else VSDCClient.format_date(fields.Datetime.now())
        
        # User details limits
        user_id_str = (self.env.user.login or 'system')[:20]
        user_name_str = (self.env.user.name or 'System')[:20]

        payload = {
            'sarNo': self.id,
            'orgSarNo': 0,
            'regTyCd': 'M',
            'custTin': None,
            'custNm': None,
            'custBhfId': '00',
            'sarTyCd': sar_type,
            'ocrnDt': ocrn_dt,
            'totItemCnt': 1,
            'totTaxblAmt': round(taxbl_r, 2),
            'totTaxAmt': round(tax_r, 2),
            'totAmt': round(tot_r, 2),
            'remark': self.reference or self.name or '',
            'regrNm': user_name_str,
            'regrId': user_id_str,
            'modrNm': user_name_str,
            'modrId': user_id_str,
            'itemList': item_list,
        }

        self.ebm_status = 'queued'
        ref = f"ADJ-{self.id}"
        queue_item = self.env['ebm.queue'].sudo().enqueue(
            operation='stock_io',
            ref=ref,
            payload=payload,
            stock_move=self,
            company=company,
        )
        # Dispatch immediately; cron remains the fallback on failure
        queue_item._try_dispatch_now()
