# -*- coding: utf-8 -*-
"""Server-side rendering of the EBM receipt (emailed / downloaded tickets).

On Odoo 19 the browser rendered every ticket, so they all got the EBM layout. Odoo 20
renders emailed and downloaded tickets on the server; without this they would go out
as plain Odoo tickets with no SDC data.
"""
import json
from urllib.parse import unquote

import pytz

from odoo import fields, models
from odoo.tools import file_open
from odoo.tools.image import image_data_uri

from .ebm_receipt_data import build_ebm_receipt


class PosOrder(models.Model):
    _inherit = 'pos.order'

    def _ebm_receipt_image(self, name):
        with file_open(f'pellucid/static/description/{name}', 'rb') as f:
            return image_data_uri(f.read())

    def _ebm_receipt_qr(self, size):
        if not self.ebm_qr_url:
            return ''
        # ebm_qr_url is URL-encoded ('%23') for /report/barcode; decode it here.
        png = self.env['ir.actions.report'].barcode(
            'QR', unquote(self.ebm_qr_url), width=size, height=size)
        return image_data_uri(png)

    def _get_ebm_receipt_source(self):
        """Normalized input of build_ebm_receipt; mirrors PosOrder.getEbmReceiptSource (JS)."""
        self.ensure_one()
        try:
            snap = json.loads(self.ebm_receipt_snapshot or '{}')
        except ValueError:
            snap = {}
        live = self._build_ebm_receipt_snapshot()
        snap_lines = snap.get('lines') or {}
        lines = []
        for line in self.lines:
            sl = snap_lines.get(str(line.id)) or live['lines'][str(line.id)]
            lines.append({
                'name': sl['name'], 'item_cd': sl['item_cd'], 'tax_ty': sl['tax_ty'],
                'qty': line.qty,
                'price_unit': line.price_unit,
                'discount': line.discount,
                'price_subtotal_incl': line.price_subtotal_incl,
            })
        src_dt = self.date_order or self.create_date or fields.Datetime.now()
        local_dt = pytz.utc.localize(src_dt).astimezone(pytz.timezone('Africa/Kigali'))
        return {
            'paper': self.config_id.ebm_receipt_paper_size or '80mm',
            'logo': self._ebm_receipt_image('rra_logo.png'),
            'checkmark': self._ebm_receipt_image('rra_checkmark.png'),
            'training_mode': self.company_id.ebm_training_mode,
            'sales_ty': self.ebm_sales_ty_cd or 'N',
            'state': self.state,
            'nb_print': self.nb_print,
            'amount_total': self.amount_total,
            'company': snap.get('company') or live['company'],
            'customer': snap.get('customer') or live['customer'],
            'lines': lines,
            'totals': {
                f'{kind}_{ty}': self[f'ebm_{field}_amt_{ty}']
                for kind, field in (('taxbl', 'taxbl'), ('tax', 'tax')) for ty in 'abcd'
            },
            'payments': [
                {'name': p.payment_method_id.name or '', 'amount': p.amount}
                for p in self.payment_ids if not p.is_change
            ],
            'orig_rcpt_no': self.ebm_orig_rcpt_no,
            'rcpt_no': self.ebm_rcpt_no,
            'sdc_id': self.ebm_sdc_id,
            'intrl_data': self.ebm_intrl_data,
            'rcpt_sign': self.ebm_rcpt_sign,
            'qr': self._ebm_receipt_qr(140),
            'qr_a4': self._ebm_receipt_qr(120),
            'invoice_no': self.ebm_invoice_no,
            'order_name': self.name or '',
            'date': local_dt.strftime('%d/%m/%Y'),
            'time': local_dt.strftime('%H:%M:%S'),
        }

    def order_receipt_generate_html(self, basic_receipt=False):
        self.ensure_one()
        if not self.company_id.ebm_enabled:
            return super().order_receipt_generate_html(basic_receipt)
        # sudo: cashiers/portal visitors cannot read EBM company settings.
        ebm = build_ebm_receipt(self.sudo()._get_ebm_receipt_source())
        ebm['is_image'] = True
        return self.env['ir.qweb']._render('pellucid.pos_ebm_receipt', {'ebm': ebm})

    def order_receipt_generate_image(self, basic_receipt=False, width=500, height=0):
        if self.company_id.ebm_enabled and self.config_id.ebm_receipt_paper_size == 'A4':
            width = 794  # 210mm at 96dpi
        return super().order_receipt_generate_image(basic_receipt, width, height)

    def _get_mail_attachments(self, name, ticket, basic_ticket):
        # An EBM sale has one official document: never attach a 'basic' variant.
        if self.company_id.ebm_enabled:
            basic_ticket = None
        return super()._get_mail_attachments(name, ticket, basic_ticket)

    def process_saved_payments(self, order, existing_order):
        # Odoo lets an unprinted paid order be edited and re-synced. A receipt signed
        # by RRA cannot be modified (CIS checklist 28) — only a refund can reverse it.
        if existing_order.company_id.ebm_enabled and existing_order.ebm_rcpt_sign:
            existing_order._generate_order_invoice()
            return None
        return super().process_saved_payments(order, existing_order)
