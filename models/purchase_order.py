# -*- coding: utf-8 -*-
from odoo import models, fields


class PurchaseOrder(models.Model):
    _inherit = 'purchase.order'

    ebm_purchase_inbox_id = fields.Many2one(
        'ebm.purchase.inbox',
        string='RRA Purchase Source',
        readonly=True, copy=False,
        help='Set when this PO was created from an RRA purchase inbox item.'
    )
    ebm_import_inbox_id = fields.Many2one(
        'ebm.import.inbox',
        string='RRA Import Source',
        readonly=True, copy=False,
        help='Set when this PO was created from an RRA import inbox item.'
    )
