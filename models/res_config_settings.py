# -*- coding: utf-8 -*-
from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    ebm_enabled = fields.Boolean(
        related='company_id.ebm_enabled',
        readonly=False,
        string='Enable EBM Integration',
    )
    ebm_auto_submit_sales = fields.Boolean(related='company_id.ebm_auto_submit_sales', readonly=False)
    ebm_auto_submit_purchases = fields.Boolean(related='company_id.ebm_auto_submit_purchases', readonly=False)
    ebm_auto_submit_stock = fields.Boolean(related='company_id.ebm_auto_submit_stock', readonly=False)
    ebm_enforce_purchase_code = fields.Boolean(related='company_id.ebm_enforce_purchase_code', readonly=False)
    ebm_tin = fields.Char(
        related='company_id.ebm_tin',
        readonly=False,
        string='TIN',
    )
    ebm_branch_id = fields.Char(
        related='company_id.ebm_branch_id',
        readonly=False,
        string='Branch ID',
    )
    ebm_device_serial = fields.Char(
        related='company_id.ebm_device_serial',
        readonly=False,
        string='Device Serial Number',
    )
    ebm_vsdc_url = fields.Char(
        related='company_id.ebm_vsdc_url',
        readonly=False,
        string='VSDC URL',
    )
    ebm_environment = fields.Selection(
        related='company_id.ebm_environment',
        readonly=False,
        string='EBM Environment',
    )
    ebm_initialized = fields.Boolean(
        related='company_id.ebm_initialized',
        readonly=True,
        string='EBM Initialized',
    )

    def action_ebm_check_status(self):
        self.ensure_one()
        if self.company_id:
            return self.company_id.action_ebm_manual_initialize()
