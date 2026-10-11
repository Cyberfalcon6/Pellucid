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
    ebm_allow_delivery_without_invoice = fields.Boolean(related='company_id.ebm_allow_delivery_without_invoice', readonly=False)
    ebm_alert_user_id = fields.Many2one(
        related='company_id.ebm_alert_user_id',
        readonly=False,
        string='EBM Alert Responsible',
    )
    ebm_enforce_purchase_code = fields.Boolean(related='company_id.ebm_enforce_purchase_code', readonly=False)
    ebm_use_po_flow = fields.Boolean(related='company_id.ebm_use_po_flow', readonly=False)
    ebm_auto_confirm_purchases = fields.Boolean(related='company_id.ebm_auto_confirm_purchases', readonly=False)
    ebm_auto_confirm_imports = fields.Boolean(related='company_id.ebm_auto_confirm_imports', readonly=False)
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
    ebm_ask_sales_ty_before_submit = fields.Boolean(
        related='company_id.ebm_ask_sales_ty_before_submit',
        readonly=False,
        string='Ask Receipt Type Before Auto-Submit',
        help='If enabled, the system will prompt for Normal/Proforma/Training before automatically sending invoices to VSDC.',
    )
    ebm_default_sales_ty_cd = fields.Selection([
        ('N', 'Normal'),
        ('P', 'Proforma'),
        ('T', 'Training'),
    ], related='company_id.ebm_default_sales_ty_cd', readonly=False,
        string='Default EBM Receipt Type',
        help='Default receipt type assigned to newly created sales invoices.')
    ebm_receipt_bottom_msg = fields.Text(
        related='company_id.ebm_receipt_bottom_msg',
        readonly=False,
        string='Receipt Bottom Message',
        help='Printed at the bottom of the fiscal receipt/invoice, below the SDC information. '
             'One line per line of text. Does not affect what is reported to RRA.',
    )
    ebm_default_incoming_warehouse_id = fields.Many2one(
        related='company_id.ebm_default_incoming_warehouse_id',
        readonly=False,
    )
    ebm_default_outgoing_warehouse_id = fields.Many2one(
        related='company_id.ebm_default_outgoing_warehouse_id',
        readonly=False,
    )
    ebm_auto_validate_receipt = fields.Boolean(
        related='company_id.ebm_auto_validate_receipt',
        readonly=False,
    )
    ebm_auto_validate_delivery = fields.Boolean(
        related='company_id.ebm_auto_validate_delivery',
        readonly=False,
    )
    ebm_auto_return_delivery = fields.Boolean(
        related='company_id.ebm_auto_return_delivery',
        readonly=False,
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
