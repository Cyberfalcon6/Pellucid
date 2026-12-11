# -*- coding: utf-8 -*-
"""Foundation smoke test — proves EBMTestCommon builds and the mock works.
Safe to delete once the real test files exist; it asserts no business rules
of its own, only that the scaffolding is sound."""
from odoo.tests.common import tagged
from .common import EBMTestCommon


@tagged('post_install', '-at_install', 'ebm_smoke')
class TestSmoke(EBMTestCommon):

    def test_fixtures_built(self):
        self.assertTrue(self.company.ebm_enabled and self.company.ebm_initialized)
        self.assertEqual(self.product_B.ebm_tax_ty_cd, 'B')
        self.assertGreaterEqual(self.product_B.product_variant_id.qty_available, 1)

    def test_invoice_signs_and_spawns_stock(self):
        inv = self._make_invoice([(self.product_B, 2, 1000.0)])
        delivery = inv.invoice_line_ids.sale_line_ids.order_id.picking_ids
        self.assertEqual(delivery.state, 'assigned')
        with self.mock_vsdc():
            inv.action_post()

        # invoice signed
        self.assertEqual(inv.ebm_status, 'sent')
        payload, _ = self._payload(inv, 'sale_invoice')
        self.assertEqual(payload['totItemCnt'], 1)
        # inclusive 18%: taxable 2000, tax = 2000*18/118 = 305.08
        self.assertAlmostEqual(payload['taxblAmtB'], 2000.0, places=2)
        self.assertAlmostEqual(payload['taxAmtB'], 305.08, places=2)

        # synthetic stock IO + stock master spawned and sent — no WAR touched
        io = self._queue(inv, 'stock_io')
        self.assertTrue(io and io.status == 'sent')
        master = self.env['ebm.queue'].search([('operation', '=', 'stock_master')])
        self.assertTrue(master and all(r.status == 'sent' for r in master))

        # Odoo stock follows RRA: the delivery is validated once the sale is signed
        self.assertEqual(delivery.state, 'done')
        self.assertEqual(self.product_B.product_variant_id.qty_available, 998.0)
