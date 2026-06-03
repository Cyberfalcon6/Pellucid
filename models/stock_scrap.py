# -*- coding: utf-8 -*-
import logging
from odoo import api, fields, models
from odoo.exceptions import UserError
from ..vsdc_client import VSDCClient

_logger = logging.getLogger(__name__)

EBM_TAX_RATES = {'A': 0.0, 'B': 18.0, 'C': 0.0, 'D': 0.0}


class StockScrap(models.Model):
    """
    Extend stock.scrap to report scrapped goods to the EBM bridge as
    stock-adjustment-out (sarTyCd='13') once the scrap is confirmed.
    """
    _inherit = 'stock.scrap'

    ebm_company_initialized = fields.Boolean(
        related='company_id.ebm_initialized', store=False,
    )
    ebm_status = fields.Selection(
        selection=[
            ('not_required', 'Not Required'),
            ('pending', 'Pending'),
            ('queued', 'Queued'),
            ('sent', 'Sent to EBM'),
            ('error', 'Error'),
        ],
        string='EBM Status',
        default='pending',
        copy=False,
        tracking=True,
    )
    ebm_queue_id = fields.Many2one(
        'ebm.queue',
        string='EBM Queue Entry',
        readonly=True,
        copy=False,
    )

    def action_validate(self):
        """Override to report the scrap to EBM after validation."""
        res = super().action_validate()
        for scrap in self:
            company = scrap.company_id
            if company.ebm_enabled and company.ebm_initialized and company.ebm_auto_submit_stock:
                try:
                    scrap._enqueue_scrap_to_ebm()
                except Exception as e:
                    _logger.warning('EBM scrap enqueue failed for %s: %s', scrap.name, e)
        return res

    def action_send_scrap_to_ebm(self):
        """Manual trigger to send this scrap to EBM."""
        self.ensure_one()
        if not self.company_id.ebm_initialized:
            raise UserError('EBM is not initialized.')
        self._enqueue_scrap_to_ebm(force=True)

    def _enqueue_scrap_to_ebm(self, force=False):
        self.ensure_one()
        if not force and self.ebm_status in ('queued', 'sent'):
            return

        product = self.product_id.product_tmpl_id
        qty = self.scrap_qty
        if not qty:
            self.ebm_status = 'not_required'
            return

        tax_ty = product.ebm_tax_ty_cd or 'B'
        tax_rt = EBM_TAX_RATES.get(tax_ty, 0.0)
        unit_cost = self.product_id.standard_price
        tot_cost = unit_cost * qty

        if self.company_id.ebm_price_type == 'inclusive':
            tot_r = round(tot_cost + tot_cost * (tax_rt / 100.0), 2)
            tax_r = round(tot_r * (tax_rt / (100.0 + tax_rt)), 2)
            taxbl_r = round(tot_r - tax_r, 2)
            prc_r = round(tot_r / qty, 2) if qty else 0.0
        else:
            taxbl_r = round(tot_cost, 2)
            tax_r = round(taxbl_r * (tax_rt / 100.0), 2)
            tot_r = round(taxbl_r + tax_r, 2)
            prc_r = round(tot_r / qty, 2) if qty else 0.0

        item_list = [{
            'itemSeq': 1,
            'itemCd': product.ebm_item_cd or self.product_id.default_code or f'PRD{product.id}',
            'itemClsCd': product.ebm_item_cls_cd or '5000000000',  # fallback: Other
            'itemNm': self.product_id.name,
            'bcd': product.ebm_bcd or self.product_id.barcode or '',
            'pkgUnitCd': product.ebm_pkg_unit_cd or 'NT',
            'pkg': 1,
            'qtyUnitCd': product.ebm_qty_unit_cd or 'U',
            'qty': qty,
            'prc': prc_r,
            'splyAmt': taxbl_r,
            'totDcAmt': 0.0,
            'taxblAmt': taxbl_r,
            'taxTyCd': tax_ty,
            'taxAmt': tax_r,
            'totAmt': tot_r,
        }]

        scrap_date = self.date_done or fields.Datetime.now()
        payload = {
            # sarTyCd='13' = Adjust Out (write-off / scrap)
            'sarNo': self.id,
            'orgSarNo': 0,
            'regTyCd': 'M',
            'custTin': None,
            'custNm': None,
            'custBhfId': '00',
            'sarTyCd': '13',
            'ocrnDt': VSDCClient.format_date(scrap_date),
            'totItemCnt': 1,
            'totTaxblAmt': taxbl_r,
            'totTaxAmt': tax_r,
            'totAmt': tot_r,
            'remark': f'Stock scrap: {self.name}',
            'regrId': (self.env.user.login or 'system')[:20],
            'regrNm': (self.env.user.name or 'System')[:20],
            'modrId': (self.env.user.login or 'system')[:20],
            'modrNm': (self.env.user.name or 'System')[:20],
            'itemList': item_list,
        }

        # Cancel any previously failed queue entries
        old = self.env['ebm.queue'].sudo().search([
            ('ref', '=', self.name),
            ('operation', '=', 'stock_io'),
            ('status', 'in', ['dead', 'retry', 'pending']),
        ])
        if old:
            old.write({'status': 'cancelled'})

        queue_item = self.env['ebm.queue'].sudo().enqueue(
            operation='stock_io',
            ref=self.name,
            payload=payload,
            company=self.company_id,
        )
        self.write({'ebm_status': 'queued', 'ebm_queue_id': queue_item.id})
        _logger.info('EBM scrap %s queued as adjust_out (sarTyCd=13), queue id=%s',
                     self.name, queue_item.id)


class StockInventoryAdjustment(models.Model):
    """
    Extend stock.quant to report negative inventory adjustments (discrepancies)
    to the EBM bridge as stock-adjustment-out (sarTyCd='13') when applied.
    """
    _inherit = 'stock.quant'

    def action_apply_all(self):
        """Called when applying a physical inventory count."""
        res = super().action_apply_all()
        self._report_inventory_discrepancies_to_ebm()
        return res

    def action_apply_inventory(self, *args, **kwargs):
        """Called on individual quant adjustment."""
        res = super().action_apply_inventory(*args, **kwargs)
        self._report_inventory_discrepancies_to_ebm()
        return res

    def _report_inventory_discrepancies_to_ebm(self):
        """
        Report negative discrepancies (counted < on-hand = stock loss)
        as EBM adjust-out transactions (sarTyCd='13').
        """
        company = self.env.company
        if not (company.ebm_enabled and company.ebm_initialized and company.ebm_auto_submit_stock):
            return

        item_list = []
        seq = 1
        for quant in self:
            diff = quant.inventory_diff_quantity
            if not diff or diff >= 0:
                # Only report losses (negative diff = counted < on-hand)
                continue
            loss_qty = abs(diff)
            product = quant.product_id.product_tmpl_id
            tax_ty = product.ebm_tax_ty_cd or 'B'
            tax_rt = EBM_TAX_RATES.get(tax_ty, 0.0)
            unit_cost = quant.product_id.standard_price
            taxbl_r = round(unit_cost * loss_qty, 2)
            tax_r = round(taxbl_r * (tax_rt / 100.0), 2)
            tot_r = round(taxbl_r + tax_r, 2)
            prc_r = round(tot_r / loss_qty, 2) if loss_qty else 0.0

            item_list.append({
                'itemSeq': seq,
                'itemCd': product.ebm_item_cd or quant.product_id.default_code or f'PRD{product.id}',
                'itemClsCd': product.ebm_item_cls_cd or '5000000000',  # fallback: Other
                'itemNm': quant.product_id.name,
                'bcd': product.ebm_bcd or quant.product_id.barcode or '',
                'pkgUnitCd': product.ebm_pkg_unit_cd or 'NT',
                'pkg': 1,
                'qtyUnitCd': product.ebm_qty_unit_cd or 'U',
                'qty': loss_qty,
                'prc': prc_r,
                'splyAmt': taxbl_r,
                'totDcAmt': 0.0,
                'taxblAmt': taxbl_r,
                'taxTyCd': tax_ty,
                'taxAmt': tax_r,
                'totAmt': tot_r,
            })
            seq += 1

        if not item_list:
            return

        tot_taxable = sum(i['taxblAmt'] for i in item_list)
        tot_tax = sum(i['taxAmt'] for i in item_list)
        payload = {
            'sarNo': 0,
            'orgSarNo': 0,
            'regTyCd': 'M',
            'custTin': None,
            'custNm': None,
            'custBhfId': '00',
            'sarTyCd': '13',  # Adjust Out (inventory loss / discrepancy)
            'ocrnDt': VSDCClient.format_date(fields.Datetime.now()),
            'totItemCnt': len(item_list),
            'totTaxblAmt': round(tot_taxable, 2),
            'totTaxAmt': round(tot_tax, 2),
            'totAmt': round(sum(i['totAmt'] for i in item_list), 2),
            'remark': 'Inventory count discrepancy adjustment',
            'regrId': (self.env.user.login or 'system')[:20],
            'regrNm': (self.env.user.name or 'System')[:20],
            'modrId': (self.env.user.login or 'system')[:20],
            'modrNm': (self.env.user.name or 'System')[:20],
            'itemList': item_list,
        }

        try:
            self.env['ebm.queue'].sudo().enqueue(
                operation='stock_io',
                ref='INV-ADJUST',
                payload=payload,
                company=company,
            )
            _logger.info('EBM inventory discrepancy queued as adjust_out for %d items', len(item_list))
        except Exception as e:
            _logger.warning('EBM inventory adjustment enqueue failed: %s', e)
