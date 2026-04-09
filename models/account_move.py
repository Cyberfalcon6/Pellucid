# -*- coding: utf-8 -*-
import logging
from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools import html2plaintext
from ..vsdc_client import VSDCClient

_logger = logging.getLogger(__name__)

# Mapping of internal key → RRA payment type code
PAYMENT_METHODS = {
    'cash': '01', 'bank': '02',
    'credit_card': '03', 'mobile_money': '04', 'other': '05',
}

# Human-readable selection for the UI (Fix C-3)
EBM_PAYMENT_SELECTION = [
    ('cash', 'Cash'),
    ('bank', 'Bank Transfer'),
    ('credit_card', 'Credit Card'),
    ('mobile_money', 'Mobile Money'),
    ('other', 'Other'),
]

# RRA tax type → default rate mapping (used as fallback)
EBM_TAX_RATES = {'A': 0, 'B': 18, 'C': 0, 'D': 0}

REFUND_REASON_CODES = [
    ('1', '1 – Wrong Sales'), ('2', '2 – Goods Returned'),
    ('3', '3 – Order Cancellation'), ('4', '4 – Adjustment'),
]


class AccountMove(models.Model):
    _inherit = 'account.move'

    ebm_status = fields.Selection(
        selection=[
            ('not_required', 'Not Required'), ('pending', 'Pending'),
            ('queued', 'Queued'), ('sent', 'Sent to EBM'), ('error', 'Error'),
        ],
        string='EBM Status', default='pending', copy=False, tracking=True,
    )
    ebm_rcpt_no        = fields.Char(string='EBM Receipt No.',  readonly=True, copy=False)
    ebm_intrl_data     = fields.Char(string='EBM Internal Data',readonly=True, copy=False)
    ebm_rcpt_sign      = fields.Char(string='EBM Signature',    readonly=True, copy=False)
    ebm_vsdc_rcpt_date = fields.Char(string='VSDC Receipt Date',readonly=True, copy=False)
    ebm_refund_reason  = fields.Selection(selection=REFUND_REASON_CODES, string='EBM Refund Reason')
    ebm_payment_method = fields.Selection(
        selection=EBM_PAYMENT_SELECTION, string='EBM Payment Method', default='cash',
    )
    ebm_queue_id = fields.Many2one('ebm.queue', string='EBM Queue Entry', readonly=True, copy=False)

    def action_post(self):
        res = super().action_post()
        for move in self:
            company = move.company_id
            if company.ebm_enabled and company.ebm_initialized:
                if move.move_type in ('out_invoice', 'out_refund'):
                    move._enqueue_to_ebm()
        return res

    def action_send_to_ebm(self):
        for move in self:
            if not move.company_id.ebm_initialized:
                raise UserError('EBM is not initialized for this company.')
            move._enqueue_to_ebm(force=True)

    def _enqueue_to_ebm(self, force=False):
        self.ensure_one()
        if not force and self.ebm_status in ('queued', 'sent'):
            return
        company = self.company_id

        # Validate that all products have EBM classification codes before queuing.
        # Empty itemClsCd causes the VSDC bridge to crash with a garbled response.
        missing_cls = []
        for line in self.invoice_line_ids.filtered(
                lambda l: l.product_id and l.display_type == 'product'):
            product = line.product_id.product_tmpl_id
            if not product.ebm_item_cls_id:
                missing_cls.append(product.name)
            elif not product.ebm_registered:
                try:
                    product._register_single_item(company)
                except Exception as e:
                    _logger.warning('Auto-register failed for %s: %s', product.name, e)

        if missing_cls:
            raise UserError(
                'The following products are missing their EBM Item Class Code (ebm_item_cls_cd). '
                'Please set it on each product before submitting to EBM:\n\n'
                + '\n'.join(f'  • {name}' for name in missing_cls)
            )

        payload = self._build_sale_payload()
        operation = 'refund' if self.move_type in ('out_refund', 'in_refund') else 'sale_invoice'

        # Fix H-10: Cancel old queue entries instead of deleting (preserve audit trail)
        old = self.env['ebm.queue'].sudo().search([
            ('move_id', '=', self.id), ('status', 'in', ['dead', 'retry', 'pending'])
        ])
        if old:
            old.write({'status': 'cancelled'})

        queue_item = self.env['ebm.queue'].sudo().enqueue(
            operation=operation, ref=self.name,
            payload=payload, move=self, company=company,
        )
        self.write({'ebm_status': 'queued', 'ebm_queue_id': queue_item.id})

    @staticmethod
    def _compute_line_tax_amt(line, taxable_amt):
        """Compute tax amount from actual tax objects on the invoice line."""
        if line.tax_ids:
            return sum(t.amount / 100.0 * taxable_amt for t in line.tax_ids)
        return 0.0

    def _build_sale_payload(self):
        is_refund = self.move_type in ('out_refund', 'in_refund')
        item_list = []
        tax_totals = {'A': 0.0, 'B': 0.0, 'C': 0.0, 'D': 0.0}
        taxable_totals = {'A': 0.0, 'B': 0.0, 'C': 0.0, 'D': 0.0}

        for seq, line in enumerate(self.invoice_line_ids.filtered(
                lambda l: l.product_id and l.display_type == 'product'), start=1):
            tmpl = line.product_id.product_tmpl_id
            tax_ty = tmpl.ebm_tax_ty_cd or 'B'
            taxable_amt = line.price_subtotal
            tax_amt = self._compute_line_tax_amt(line, taxable_amt)
            tax_totals[tax_ty] += tax_amt
            taxable_totals[tax_ty] += taxable_amt

            # Fix H-5: Compute discount from the invoice line
            gross_amt = line.price_unit * line.quantity
            dc_amt = gross_amt - taxable_amt
            dc_rt = line.discount if hasattr(line, 'discount') else 0

            item_list.append({
                'itemSeq': seq,
                'itemCd': tmpl.ebm_item_cd or '',
                'itemClsCd': tmpl.ebm_item_cls_cd or '',
                'itemNm': line.product_id.name,
                # Fix H-11: Use ebm_bcd first, then product barcode
                'bcd': tmpl.ebm_bcd or line.product_id.barcode or '',
                'pkgUnitCd': tmpl.ebm_pkg_unit_cd or 'NT',
                'pkg': 1,
                'qtyUnitCd': tmpl.ebm_qty_unit_cd or 'U',
                'qty': line.quantity, 'prc': line.price_unit,
                'splyAmt': taxable_amt,
                'dcRt': dc_rt,
                'dcAmt': dc_amt,
                'taxblAmt': taxable_amt, 'taxTyCd': tax_ty,
                'taxAmt': tax_amt, 'totAmt': taxable_amt + tax_amt,
                'itemExprDt': '',
            })

        # Fix H-9: For refunds, use reversed_entry_id as orgInvcNo
        org_invc_no = ''
        if is_refund and self.reversed_entry_id:
            org_invc_no = self.reversed_entry_id.name or ''
        elif self.ref:
            org_invc_no = self.ref

        # Fix H-6: Strip HTML from narration field
        remark = html2plaintext(self.narration or '') if self.narration else ''

        payload = {
            'invcNo': self.name,
            'orgInvcNo': org_invc_no,
            'cfmDt': VSDCClient.now_dt(),
            'salesDt': VSDCClient.format_date(self.invoice_date or self.date),
            'stockRlsDt': VSDCClient.format_date(self.invoice_date or self.date),
            'rcptTyCd': 'R' if is_refund else 'S',
            'salesTyCd': 'C' if is_refund else 'N',
            'pmtTyCd': PAYMENT_METHODS.get(self.ebm_payment_method or 'cash', '01'),
            'custTin': self.partner_id.vat or '',
            'custNm': self.partner_id.name or '',
            'custBhfId': '00', 'prchrAcptcYn': 'N',
            'totItemCnt': len(item_list),
            'taxblAmtA': taxable_totals['A'], 'taxRtA': EBM_TAX_RATES['A'], 'taxAmtA': tax_totals['A'],
            'taxblAmtB': taxable_totals['B'], 'taxRtB': EBM_TAX_RATES['B'], 'taxAmtB': tax_totals['B'],
            'taxblAmtC': taxable_totals['C'], 'taxRtC': EBM_TAX_RATES['C'], 'taxAmtC': tax_totals['C'],
            'taxblAmtD': taxable_totals['D'], 'taxRtD': EBM_TAX_RATES['D'], 'taxAmtD': tax_totals['D'],
            'totTaxblAmt': sum(taxable_totals.values()),
            'totTaxAmt': sum(tax_totals.values()),
            'totAmt': self.amount_total,
            'remark': remark,
            'regrId': self.env.user.login, 'regrNm': self.env.user.name,
            'modrId': self.env.user.login, 'modrNm': self.env.user.name,
            'itemList': item_list,
        }
        if is_refund and self.ebm_refund_reason:
            payload['rfdRsnCd'] = self.ebm_refund_reason
        return payload

    def action_confirm_ebm_purchase(self):
        self.ensure_one()
        if not self.company_id.ebm_initialized:
            raise UserError('EBM is not initialized.')
        item_list = []
        for seq, line in enumerate(self.invoice_line_ids.filtered(
                lambda l: l.product_id and l.display_type == 'product'), start=1):
            tmpl = line.product_id.product_tmpl_id
            tax_ty = tmpl.ebm_tax_ty_cd or 'B'
            taxable_amt = line.price_subtotal
            tax_amt = self._compute_line_tax_amt(line, taxable_amt)
            item_list.append({
                'itemSeq': seq, 'itemCd': tmpl.ebm_item_cd or '',
                'itemClsCd': tmpl.ebm_item_cls_cd or '',
                'itemNm': line.product_id.name,
                'bcd': tmpl.ebm_bcd or line.product_id.barcode or '',
                'pkgUnitCd': tmpl.ebm_pkg_unit_cd or 'NT', 'pkg': 1,
                'qtyUnitCd': tmpl.ebm_qty_unit_cd or 'U',
                'qty': line.quantity, 'prc': line.price_unit, 'splyAmt': taxable_amt,
                'dcRt': line.discount if hasattr(line, 'discount') else 0,
                'dcAmt': (line.price_unit * line.quantity) - taxable_amt,
                'taxblAmt': taxable_amt,
                'taxTyCd': tax_ty, 'taxAmt': tax_amt, 'totAmt': taxable_amt + tax_amt,
            })

        remark = html2plaintext(self.narration or '') if self.narration else ''

        payload = {
            'invcNo': self.name, 'orgInvcNo': self.ref or '',
            'spplrTin': self.partner_id.vat or '', 'spplrNm': self.partner_id.name or '',
            'spplrBhfId': '00', 'regTyCd': 'M', 'pchsTyCd': 'N', 'rcptTyCd': 'P',
            'pmtTyCd': PAYMENT_METHODS.get(self.ebm_payment_method or 'cash', '01'),
            'cfmDt': VSDCClient.now_dt(),
            'pchsDt': VSDCClient.format_date(self.invoice_date or self.date),
            'totItemCnt': len(item_list),
            'totTaxblAmt': self.amount_untaxed, 'totTaxAmt': self.amount_tax,
            'totAmt': self.amount_total, 'remark': remark,
            'regrId': self.env.user.login, 'regrNm': self.env.user.name,
            'modrId': self.env.user.login, 'modrNm': self.env.user.name,
            'itemList': item_list,
        }

        # Fix H-10: Cancel old queue entries instead of deleting
        old = self.env['ebm.queue'].sudo().search([
            ('move_id', '=', self.id), ('status', 'in', ['dead', 'retry', 'pending'])
        ])
        if old:
            old.write({'status': 'cancelled'})

        queue_item = self.env['ebm.queue'].sudo().enqueue(
            operation='purchase', ref=self.name,
            payload=payload, move=self, company=self.company_id,
        )
        self.write({'ebm_status': 'queued', 'ebm_queue_id': queue_item.id})
