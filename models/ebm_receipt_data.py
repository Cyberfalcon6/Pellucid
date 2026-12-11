# -*- coding: utf-8 -*-
"""EBM receipt content, as a plain dict of ready-to-print strings.

MIRROR of static/src/js/ebm_receipt_data.js: both feed the same template
(receipt/pos_ebm_receipt.xml) and must give identical output for identical input.
tests/receipt_parity/run.sh compares the two. Change them together.

No Odoo import here on purpose, so it can run under plain Python.
"""
import math
import re
from decimal import Decimal, ROUND_HALF_UP


def _num_str(value):
    """String(value) as JavaScript prints it: 10.0 -> '10', 2.5 -> '2.5'."""
    value = value or 0
    return str(int(value)) if float(value).is_integer() else repr(float(value))


def _to_fixed(value, digits):
    """Number.prototype.toFixed: exact binary value, ties away from zero."""
    value = float(value)
    if value == 0:
        value = 0.0
    return str(Decimal(value).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP))


def _thousands(integer):
    return re.sub(r'\B(?=(\d{3})+(?!\d))', ',', integer)


def format_ebm_string(value):
    if not value or value == 'PENDING':
        return value
    clean = value.replace('-', '')
    return '-'.join(clean[i:i + 4] for i in range(0, len(clean), 4))


def format_ebm_amount(amount):
    integer, dec = _to_fixed(amount or 0.0, 2).split('.')
    return _thousands(integer) + '.' + dec


def format_ebm_whole(amount):
    return _thousands(str(math.floor(float(amount or 0.0) + 0.5)))


def get_applied_payments(payments, order_total):
    is_refund = order_total < 0
    remaining = abs(order_total)
    res = []
    for p in payments:
        if not (p['amount'] < 0 if is_refund else p['amount'] > 0):
            continue
        applied = min(abs(p['amount']), remaining)
        remaining = max(0, remaining - applied)
        if applied > 0:
            res.append({'name': p['name'].split('-')[-1].strip().upper(), 'amount': applied})
    return res


def build_ebm_receipt(src):
    co, cu = src['company'], src['customer']
    training_mode, sales_ty = src['training_mode'], src['sales_ty']
    is_training = bool(training_mode or sales_ty == 'T')
    is_proforma = sales_ty == 'P'
    is_refund = src['amount_total'] < 0
    is_copy = not training_mode and src['state'] != 'draft' and src['nb_print'] > 0

    label = ''
    if (training_mode and not is_proforma) or sales_ty == 'T':
        label = 'TRAINING MODE'
    elif is_proforma:
        label = 'PROFORMA'
    elif is_copy:
        label = 'COPY'
    sale_ty = 'N'
    if is_copy:
        sale_ty = 'C'
    elif sales_ty == 'T' or is_proforma:
        sale_ty = sales_ty
    elif training_mode:
        sale_ty = 'T'

    vat = (cu.get('vat') or '').strip()
    has_tin = len(vat) == 9 and vat != '999999999'

    lines = []
    for l in src['lines']:
        gross = l['price_unit'] * l['qty']
        net = l['price_subtotal_incl']
        has_discount = (l['discount'] or 0) > 0
        a4_gross = -abs(gross) if is_refund else gross
        a4_net = -abs(net) if is_refund else net
        lines.append({
            'name': l['name'],
            'item_cd': l['item_cd'],
            'tax_ty': l['tax_ty'],
            'qty': _to_fixed(abs(l['qty'] or 0), 1),
            'price': format_ebm_amount(l['price_unit']),
            'total': format_ebm_amount(a4_gross),
            'has_discount': has_discount,
            'discount': _num_str(l['discount']),
            'discount_total': format_ebm_amount(net),
            'a4_qty': _num_str(abs(l['qty'] or 0)),
            'a4_price': format_ebm_whole(abs(l['price_unit'])),
            'a4_total': format_ebm_whole(a4_gross if has_discount else a4_net),
            'a4_discount_total': format_ebm_whole(a4_net),
        })

    t = src['totals']
    total = sum((t[k] or 0) for k in ('taxbl_a', 'taxbl_b', 'taxbl_c', 'taxbl_d'))
    total_tax = sum((t[k] or 0) for k in ('tax_a', 'tax_b', 'tax_c', 'tax_d'))
    tax_rows, a4_rows = [], []
    # See the JS mirror: the A4 refund sign is kept exactly as on Odoo 19.
    a4_sign = -1 if is_refund else 1

    def row(name, amount):
        tax_rows.append({'name': name, 'amount': format_ebm_amount(amount or 0)})

    def a4_row(name, amount):
        a4_rows.append({'name': name, 'amount': format_ebm_amount(a4_sign * (amount or 0))})

    if t['taxbl_a'] != 0:
        row('TOTAL A-EX', t['taxbl_a'])
        a4_row('Total A-Ex', t['taxbl_a'])
    if t['taxbl_b'] != 0:
        row('TOTAL B-18%', t['taxbl_b'])
        row('TOTAL TAX B', t['tax_b'])
        a4_row('Total B-18.00%', t['taxbl_b'])
    if t['tax_b'] != 0:
        a4_row('TOTAL TAX B:', t['tax_b'])
    if t['taxbl_c'] != 0:
        row('TOTAL C', t['taxbl_c'])
        a4_row('Total C', t['taxbl_c'])
    if t['taxbl_d'] != 0:
        row('TOTAL D', t['taxbl_d'])
        a4_row('Total D', t['taxbl_d'])

    applied = get_applied_payments(src['payments'], src['amount_total'])
    method_names = list(dict.fromkeys(e['name'] for e in applied))
    pad = max(0, 13 - len(lines) - len([l for l in lines if l['has_discount']]))

    street, city = co.get('street') or '', co.get('city') or ''
    return {
        'paper': src['paper'],
        'is_a4': src['paper'] == 'A4',
        'logo': src['logo'],
        'checkmark': src['checkmark'],
        'label': label,
        'name': co.get('name') or '',
        'address': street + (', ' if street and city else '') + city,
        'phone': co.get('phone') or '',
        'email': co.get('email') or '',
        'tin': co.get('vat') or '',
        'mrc': co.get('mrc') or '',
        'cis': co.get('cis') or '',
        'bottom_msg': co.get('bottom_msg') or '',
        'is_refund': is_refund,
        'orig_rcpt_no': src['orig_rcpt_no'] or '',
        'client_name': cu.get('name') or 'Walk-in Customer',
        'client_tin': vat if has_tin else '',
        'client_phone': cu.get('phone') or '',
        'lines': lines,
        'item_count': str(len(lines)),
        'total': format_ebm_amount(total),
        'tax_rows': tax_rows,
        'total_tax': format_ebm_amount(total_tax) if total_tax != 0 else '',
        'payments': [{
            'name': e['name'],
            'amount': format_ebm_amount(-abs(e['amount']) if is_refund else e['amount']),
        } for e in applied],
        'signed': bool(src['rcpt_no']),
        'rcpt_no': src['rcpt_no'] or 'PENDING',
        'sdc_id': src['sdc_id'] or co.get('sdc_id') or '',
        'show_signature': sale_ty not in ('T', 'P'),
        'intrl_data': format_ebm_string(src['intrl_data']) or 'PENDING',
        'rcpt_sign': format_ebm_string(src['rcpt_sign']) or 'PENDING',
        'qr': src['qr'] or '',
        'qr_a4': src['qr_a4'] or '',
        'invoice_no': str(src['invoice_no'] or src['order_name']),
        'order_name': src['order_name'],
        'date': src['date'],
        'date_a4': src['date'].replace('/', '-'),
        'time': src['time'],
        'a4_training': is_training,
        'a4_copy': is_copy and (is_refund or (not is_training and not is_proforma)),
        'a4_proforma': is_proforma and not is_refund and not is_training,
        'a4_not_official': is_proforma or is_training or is_copy,
        'a4_show_signature': not is_training and not is_proforma,
        'a4_total': format_ebm_amount(a4_sign * total),
        'a4_rows': a4_rows,
        'a4_total_tax': format_ebm_amount(a4_sign * total_tax),
        'a4_payment_methods': ', '.join(method_names) or 'CASH',
        'a4_pad': list(range(pad)),
    }
