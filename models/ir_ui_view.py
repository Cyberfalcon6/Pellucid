# -*- coding: utf-8 -*-
from odoo import api, models


class IrUiView(models.Model):
    _inherit = 'ir.ui.view'

    @api.model
    def _get_xml_ids_to_load(self):
        # Ship the EBM receipt to the POS next to core's receipt templates, so the
        # browser and the server render the very same template.
        return super()._get_xml_ids_to_load() + ['pellucid.pos_ebm_receipt']
