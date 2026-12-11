# -*- coding: utf-8 -*-
"""
Shared test foundation for the RRA EBM connector.

Every test file subclasses `EBMTestCommon`, which gives it for free:
  • an EBM-enabled + initialized company (the gate all EBM logic checks),
  • a product matrix covering tax types A / B / C / D, each registered,
    item-class-coded and stocked (so the stock-availability gate passes),
  • a B2C partner (no purchase-code wizard) and a B2B partner,
  • `self.mock_vsdc()` — the keystone: patches VSDCClient so NO call ever
    reaches the Tomcat WAR. Tests run fully offline and deterministically.

Write nothing fiscal-bound without wrapping it in `with self.mock_vsdc():`.
"""
import json
from contextlib import contextmanager
from unittest.mock import patch

from odoo import fields
from odoo.tests.common import TransactionCase

from ..vsdc_client import VSDCClient


class EBMTestCommon(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        # Odoo 20 installs no chart of accounts on a bare database, so no sale journal.
        if not cls.company.chart_template:
            cls.env['account.chart.template'].try_loading(
                'generic_coa', company=cls.company, install_demo=False)

        # ── Standard codes: item class + the four tax types (ebm.code class '04') ──
        cls.item_class = cls.env['ebm.item.class'].create({
            'code': '5020230602', 'name': 'Test Item Class',
        })

        def _tax(code):
            return cls.env['ebm.code'].create({
                'code_class': '04', 'code': code, 'name': f'Tax Type {code}',
            })
        cls.tax_A, cls.tax_B, cls.tax_C, cls.tax_D = (
            _tax('A'), _tax('B'), _tax('C'), _tax('D'),
        )

        # ── Product matrix — storable, registered, item-class + tax-type set.
        #    ebm_registered=True skips the auto-register VSDC call during send. ──
        def _product(name, tax):
            tmpl = cls.env['product.template'].create({
                'name': name,
                'type': 'consu',
                'is_storable': True,
                'list_price': 1000.0,
                'standard_price': 600.0,
                'invoice_policy': 'order',
                'ebm_item_cls_id': cls.item_class.id,
                'ebm_tax_ty_id': tax.id,
                'ebm_registered': True,
            })
            # Registration is checked per company, not on the template.
            cls.env['ebm.product.company']._upsert(tmpl, cls.company, {
                'ebm_registered': True, 'ebm_registered_price': 1000.0})
            return tmpl
        cls.product_A = _product('EBM Test Product A', cls.tax_A)
        cls.product_B = _product('EBM Test Product B', cls.tax_B)
        cls.product_C = _product('EBM Test Product C', cls.tax_C)
        cls.product_D = _product('EBM Test Product D', cls.tax_D)
        cls.all_products = (cls.product_A + cls.product_B + cls.product_C + cls.product_D)

        # Stock the products WHILE EBM is still disabled, so the inventory
        # adjustment doesn't trip the stock-move EBM hook.
        cls.company.write({'ebm_enabled': False})
        for tmpl in cls.all_products:
            cls._add_stock(tmpl.product_variant_id, 1000.0)

        # ── Now flip the company into a fully-initialized EBM state ──
        cls.company.write({
            'ebm_enabled': True,
            'ebm_initialized': True,
            'ebm_tin': '999999999',
            'ebm_vsdc_url': 'http://vsdc.test/vsdc',   # never hit — mocked
            'ebm_branch_id': '00',
            'ebm_device_serial': 'TESTSDC0001',
            'ebm_mrc_no': 'WIS00000001',
            'ebm_sdc_id': 'SDC001',
            'ebm_price_type': 'inclusive',
            'ebm_vat_registered': True,
            'ebm_training_mode': False,
            'ebm_default_sales_ty_cd': 'N',
            'ebm_auto_submit_sales': True,
            'ebm_auto_submit_stock': True,
            'ebm_ask_sales_ty_before_submit': False,
        })

        # ── Partners ──
        cls.partner = cls.env['res.partner'].create({
            'name': 'Walk-in Test Customer',
        })
        cls.partner_b2b = cls.env['res.partner'].create({
            'name': 'B2B Test Customer', 'vat': '123456789',
        })

    # ─────────────────────────────────────────────────────────────────────────
    # Fixture helpers
    # ─────────────────────────────────────────────────────────────────────────

    @classmethod
    def _add_stock(cls, product, qty=1000.0):
        """Set on-hand quantity via an inventory adjustment."""
        warehouse = cls.env['stock.warehouse'].search(
            [('company_id', '=', cls.company.id)], limit=1)
        cls.env['stock.quant'].with_context(inventory_mode=True).create({
            'product_id': product.id,
            'location_id': warehouse.lot_stock_id.id,
            'inventory_quantity': qty,
        }).action_apply_inventory()

    def _make_invoice(self, lines, partner=None, **kw):
        """Build (not post) an out_invoice from a confirmed Sales Order.

        action_post refuses storable products with no Sales Order behind them.
        lines: iterable of (product_template, qty, price_unit[, discount]).
        Odoo taxes are left empty on purpose — the EBM rate comes from the
        product's tax type, so this keeps the asserted math clean.
        """
        order = self.env['sale.order'].create({
            'partner_id': (partner or self.partner).id,
            'order_line': [(0, 0, {
                'product_id': entry[0].product_variant_id.id,
                'product_uom_qty': entry[1],
                'price_unit': entry[2],
                'discount': entry[3] if len(entry) > 3 else 0.0,
                'tax_ids': [(6, 0, [])],
            }) for entry in lines],
        })
        order.action_confirm()
        invoice = order._create_invoices()
        invoice.write({'invoice_date': fields.Date.today(), **kw})
        return invoice

    def _queue(self, record, operation):
        """Return the most recent ebm.queue row for a source record + operation."""
        field = 'move_id' if record._name == 'account.move' else 'pos_order_id'
        return self.env['ebm.queue'].search(
            [(field, '=', record.id), ('operation', '=', operation)],
            order='id desc', limit=1)

    def _payload(self, record, operation):
        """Return (payload_dict, queue_row) for a source record + operation."""
        q = self._queue(record, operation)
        return (json.loads(q.payload_json or '{}') if q else {}), q

    # ─────────────────────────────────────────────────────────────────────────
    # The keystone: swap out the VSDC bridge
    # ─────────────────────────────────────────────────────────────────────────

    @contextmanager
    def mock_vsdc(self, rcpt_no=1, tot_rcpt_no=1, sar_no=1, fail_code=None):
        """Patch every VSDCClient call so nothing reaches the WAR.

        fail_code: if set (e.g. '882'), save_sale raises the matching
        EBM error so terminal-error paths can be tested.
        """
        receipt = {
            'resultCd': '000', 'resultMsg': 'It is succeed',
            'data': {
                'rcptNo': rcpt_no, 'totRcptNo': tot_rcpt_no,
                'intrlData': 'INTRLDATA000000000000000000000000',
                'rcptSign': 'RCPTSIGN00000000000000000000000000000000000000000000000000000000',
                'vsdcRcptPbctDate': '20260101120000',
                'sdcId': 'SDC001', 'mrcNo': 'WIS00000001', 'sarNo': sar_no,
            },
        }
        ok = {'resultCd': '000', 'resultMsg': 'It is succeed', 'data': {'sarNo': sar_no}}
        health = {'resultCd': '000', 'resultMsg': 'OK'}

        def _save_sale(self_client, payload):
            if fail_code:
                from ..vsdc_client import EBMAPIError, EBM_RESPONSE_CODES
                raise EBMAPIError(f"EBM error [{fail_code}]: "
                                  f"{EBM_RESPONSE_CODES.get(fail_code, 'error')}")
            return receipt

        with patch.object(VSDCClient, 'check_health', return_value=health), \
             patch.object(VSDCClient, 'save_sale', autospec=True, side_effect=_save_sale), \
             patch.object(VSDCClient, 'save_stock_io', return_value=ok), \
             patch.object(VSDCClient, 'save_stock_master', return_value=ok), \
             patch.object(VSDCClient, 'confirm_purchase', return_value=receipt), \
             patch.object(VSDCClient, 'update_import_item', return_value=ok):
            yield receipt
