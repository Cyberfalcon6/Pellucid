# -*- coding: utf-8 -*-
from odoo import fields, models

# Mirrors EBM_PAYMENT_SELECTION in account_move.py — keep in sync.
EBM_PAYMENT_SELECTION = [
    ('01', '01 - CASH'),
    ('02', '02 - CREDIT'),
    ('03', '03 - CASH/CREDIT'),
    ('04', '04 - BANK CHECK'),
    ('05', '05 - DEBIT/CREDIT CARD'),
    ('06', '06 - MOBILE MONEY'),
    ('07', '07 - OTHER'),
]


class PosPaymentMethod(models.Model):
    _inherit = 'pos.payment.method'

    ebm_pmt_ty_cd = fields.Selection(
        selection=EBM_PAYMENT_SELECTION,
        string='EBM Payment Code',
        default='01',
        help='RRA EBM payment type code for this payment method (sent in pmtTyCd). '
             'Matches the codes used on the backend invoice ebm_payment_method_id field.',
    )
