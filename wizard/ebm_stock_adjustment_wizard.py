# -*- coding: utf-8 -*-
import time as _time
from decimal import Decimal, ROUND_HALF_UP
import logging

from odoo import api, fields, models
from odoo.exceptions import UserError
from ..vsdc_client import VSDCClient

_logger = logging.getLogger(__name__)
_CENTS = Decimal('0.01')
EBM_TAX_RATES = {'A': 0.0, 'B': 18.0, 'C': 0.0, 'D': 0.0}


def _q(v):
    return float(Decimal(str(v)).quantize(_CENTS, rounding=ROUND_HALF_UP))


class EbmStockAdjustmentWizard(models.TransientModel):
    _name = 'ebm.stock.adjustment.wizard'
    _description = 'EBM Stock Adjustment — Reconcile Physical vs RRA Shadow'

    reason = fields.Char(
        string='Reason',
        required=True,
        help='Sent to RRA as the remark on the adjustment stockIO.',
    )
    line_ids = fields.One2many('ebm.stock.adjustment.line', 'wizard_id', string='Products')
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        template_ids = self.env.context.get('active_ids', [])
        if not template_ids:
            return res
        lines = []
        for tmpl in self.env['product.template'].browse(template_ids):
            if not tmpl.is_storable:
                continue
            if not tmpl.ebm_rsd_initialized:
                continue  # not yet seeded via VSDC — use "Push Initial EBM Stock" first
            physical_qty = tmpl.qty_available
            ebm_qty = tmpl.ebm_rsd_qty
            delta = _q(physical_qty - ebm_qty)
            lines.append((0, 0, {
                'product_tmpl_id': tmpl.id,
                'physical_qty': physical_qty,
                'ebm_shadow_qty': ebm_qty,
                'delta': delta,
                'adjustment_qty': abs(delta),
                'include': abs(delta) > 0.001,
            }))
        res['line_ids'] = lines
        return res

    def action_confirm(self):
        company = self.company_id or self.env.company
        if not (company.ebm_enabled and company.ebm_initialized):
            raise UserError('EBM is not configured for this company.')
        to_process = self.line_ids.filtered(lambda l: l.include and l.adjustment_qty > 0.001)
        if not to_process:
            raise UserError(
                'No lines selected for adjustment. '
                'Tick "Include" and set a non-zero quantity on at least one line.'
            )
        for line in to_process:
            line._enqueue_adjustment(self.reason, company)
        return {'type': 'ir.actions.act_window_close'}


class EbmStockAdjustmentLine(models.TransientModel):
    _name = 'ebm.stock.adjustment.line'
    _description = 'EBM Stock Adjustment Line'

    wizard_id = fields.Many2one('ebm.stock.adjustment.wizard', required=True, ondelete='cascade')
    product_tmpl_id = fields.Many2one('product.template', string='Product', readonly=True)
    physical_qty = fields.Float('Physical Qty', readonly=True, digits='Product Unit of Measure')
    ebm_shadow_qty = fields.Float(
        'EBM Shadow (RRA)', readonly=True, digits='Product Unit of Measure',
        help='Quantity RRA currently has on record for this product.',
    )
    delta = fields.Float(
        'Gap', readonly=True, digits='Product Unit of Measure',
        help='Physical minus EBM shadow. Positive = we have more than RRA knows; '
             'negative = RRA thinks we have more than we do.',
    )
    direction = fields.Selection(
        [('in', 'IN ▲'), ('out', 'OUT ▼')],
        string='Direction',
        compute='_compute_direction',
        help='IN (sarTyCd 02): increases RRA shadow to match higher physical stock.\n'
             'OUT (sarTyCd 13): decreases RRA shadow to match lower physical stock.',
    )
    adjustment_qty = fields.Float(
        'Adj. Qty', digits='Product Unit of Measure',
        help='Quantity to report. Defaults to the full gap; reduce for a partial adjustment.',
    )
    include = fields.Boolean('Include', default=True)

    @api.depends('delta')
    def _compute_direction(self):
        for rec in self:
            if rec.delta > 0.001:
                rec.direction = 'in'
            elif rec.delta < -0.001:
                rec.direction = 'out'
            else:
                rec.direction = False

    def _enqueue_adjustment(self, reason, company):
        """Build and enqueue a stockIO adjustment for this line."""
        self.ensure_one()
        tmpl = self.product_tmpl_id
        product = tmpl.product_variant_ids[:1]
        if not product:
            _logger.warning('EBM stock adjustment: no variant for %s — skipping', tmpl.name)
            return

        qty = _q(self.adjustment_qty)
        # delta > 0 → physical > EBM → increase EBM shadow → adjust_in ('02')
        # delta < 0 → physical < EBM → decrease EBM shadow → adjust_out ('13')
        sar_ty_cd = '02' if self.delta > 0 else '13'
        signed_qty = qty if self.delta > 0 else -qty  # signed for shadow qty update

        tax_ty = 'D' if not company.ebm_vat_registered else (tmpl.ebm_effective_tax_ty_cd or 'B')
        tax_rt = EBM_TAX_RATES.get(tax_ty, 0.0)
        tax_rt_d = Decimal(str(tax_rt))

        unit_cost_d = Decimal(str(product.standard_price or 0.0))
        qty_d = Decimal(str(qty))
        sply_d = unit_cost_d * qty_d

        if company.ebm_price_type == 'inclusive':
            tax_r = _q(sply_d * tax_rt_d / (Decimal('100') + tax_rt_d)) if tax_rt else 0.0
            tot_r = _q(sply_d)
            taxbl_r = _q(Decimal(str(tot_r)) - Decimal(str(tax_r)))
        else:
            taxbl_r = _q(sply_d)
            tax_r = _q(Decimal(str(taxbl_r)) * tax_rt_d / Decimal('100'))
            tot_r = _q(Decimal(str(taxbl_r)) + Decimal(str(tax_r)))

        sply_r = _q(sply_d)
        prc_r = _q(unit_cost_d)
        item_cd = (tmpl.ebm_item_cd or tmpl.default_code or f'PRD{tmpl.id}')[:20]
        ref = f'StockAdj:{item_cd}'

        payload = {
            'sarNo': int(_time.time()) + tmpl.id,
            'orgSarNo': 0,
            'regTyCd': 'M',
            'custNm': 'Stock Adjustment',
            'custBhfId': '00',
            'sarTyCd': sar_ty_cd,
            'ocrnDt': VSDCClient.format_date(fields.Date.today()),
            'totItemCnt': 1,
            'totTaxblAmt': taxbl_r,
            'totTaxAmt': tax_r,
            'totAmt': tot_r,
            'remark': (reason or '')[:100],
            'regrId': (self.env.user.login or 'system')[:20],
            'regrNm': (self.env.user.name or 'System')[:20],
            'modrId': (self.env.user.login or 'system')[:20],
            'modrNm': (self.env.user.name or 'System')[:20],
            'itemList': [{
                'itemSeq': 1,
                'itemCd': item_cd,
                'itemClsCd': tmpl.ebm_item_cls_cd or '5000000000',
                'itemNm': tmpl.name[:50],
                'bcd': (tmpl.ebm_bcd or product.barcode or '')[:20],
                'pkgUnitCd': tmpl.ebm_pkg_unit_cd or 'NT',
                'pkg': 1,
                'qtyUnitCd': tmpl.ebm_qty_unit_cd or 'U',
                'qty': qty,
                'prc': prc_r,
                'splyAmt': sply_r,
                'totDcAmt': 0.0,
                'taxblAmt': taxbl_r,
                'taxTyCd': tax_ty,
                'taxAmt': tax_r,
                'totAmt': tot_r,
            }],
        }

        queue_item = self.env['ebm.queue'].sudo().enqueue(
            operation='stock_io',
            ref=ref,
            payload=payload,
            company=company,
        )
        # Stock line links the queue item to the product so _update_ebm_shadow_qty() can run
        self.env['ebm.stock.line'].sudo().create({
            'ref': ref,
            'product_id': product.id,
            'qty': signed_qty,
            'sar_ty_cd': sar_ty_cd,
            'company_id': company.id,
            'ebm_queue_id': queue_item.id,
        })
        queue_item._try_dispatch_now()
