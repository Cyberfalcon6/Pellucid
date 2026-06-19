# -*- coding: utf-8 -*-
from odoo import api, fields, models


class PosConfig(models.Model):
    _inherit = 'pos.config'

    ebm_receipt_paper_size = fields.Selection(
        selection=[
            ('58mm', '58mm (Mobile Thermal)'),
            ('80mm', '80mm (Standard Thermal)'),
            ('A4',   'A4 (Full Page)'),
        ],
        string='EBM Receipt Paper Size',
        default='80mm',
        help='Default paper size for EBM receipts on this POS terminal. '
             'Cashiers can override this at any time from the POS interface.',
    )

    @api.model
    def _load_pos_data_read(self, records, config):
        # pos.config uses _load_pos_data_read (not _load_pos_data_fields) because
        # pos.config does not inherit PosLoadMixin. Follow the same pattern Odoo core
        # uses to inject extra keys (_server_version, _base_url, etc.).
        read_records = super()._load_pos_data_read(records, config)
        if read_records:
            read_records[0]['ebm_receipt_paper_size'] = config.ebm_receipt_paper_size
        return read_records
