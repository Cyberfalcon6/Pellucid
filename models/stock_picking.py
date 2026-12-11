# -*- coding: utf-8 -*-
import logging
from odoo import api, fields, models
from odoo.exceptions import UserError
from ..vsdc_client import VSDCClient

from ..tools import reraise_db_error
_logger = logging.getLogger(__name__)

STOCK_IO_TYPES = {
    'outgoing': '11', 'incoming': '01',
    'internal': '12', 'adjust_in': '02', 'adjust_out': '13',
}

# RRA tax type → default rate (fallback)
EBM_TAX_RATES = {'A': 0.0, 'B': 18.0, 'C': 0.0, 'D': 0.0}


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    ebm_company_initialized = fields.Boolean(
        related='company_id.ebm_initialized', store=False,
    )
    ebm_status = fields.Selection(
        selection=[
            ('not_required','Not Required'), ('pending','Pending'),
            ('queued','Queued'), ('sent','Sent to EBM'), ('error','Error'),
        ],
        string='EBM Status', default='pending', copy=False, tracking=True,
    )
    ebm_sar_no   = fields.Char(string='EBM SAR No.', readonly=True, copy=False)
    ebm_queue_id = fields.Many2one('ebm.queue', string='EBM Queue Entry', readonly=True, copy=False)
    ebm_invoice_id = fields.Many2one(
        'account.move',
        string='Related Invoice (RRA Required)',
        help='RRA Spec: Every stock in/out must have invoice sent to RRA in advance',
        domain="[('move_type', 'in', ('out_invoice', 'in_invoice')), ('company_id', '=', company_id)]",
        copy=False,
    )
    ebm_delivery_blocked = fields.Boolean(
        compute='_compute_ebm_delivery_blocked', store=False,
    )
    ebm_purchase_inbox_id = fields.Many2one(
        'ebm.purchase.inbox',
        string='RRA Purchase Source',
        readonly=True,
        copy=False,
        help='If set, this receipt was created from an RRA purchase inbox entry.',
    )
    ebm_import_inbox_id = fields.Many2one(
        'ebm.import.inbox',
        string='RRA Import Source',
        readonly=True,
        copy=False,
        help='If set, this receipt was created from an RRA import inbox entry.',
    )

    @api.depends(
        'picking_type_code',
        'sale_id.invoice_ids.move_type',
        'sale_id.invoice_ids.ebm_status',
        'sale_id.invoice_ids.ebm_sales_ty_cd',
        'company_id.ebm_enabled', 'company_id.ebm_initialized',
        'company_id.ebm_training_mode',
    )
    def _compute_ebm_delivery_blocked(self):
        for picking in self:
            if (picking.picking_type_code == 'outgoing'
                    and not picking.pos_order_id
                    and picking.sale_id
                    and picking.company_id.ebm_enabled
                    and picking.company_id.ebm_initialized):
                # Training/proforma invoices reach 'sent' too but fire no stockIO,
                # so they must not unlock the delivery (see _ebm_is_fiscal_sale).
                sent = picking.sale_id.invoice_ids.filtered(
                    lambda inv: inv.move_type == 'out_invoice'
                    and inv.ebm_status == 'sent' and inv._ebm_is_fiscal_sale()
                )
                picking.ebm_delivery_blocked = not bool(sent)
            else:
                picking.ebm_delivery_blocked = False

    def _ebm_products_missing_lots(self):
        """Lot/serial-tracked products on this picking whose move lines still have no
        lot assigned — the exact condition that makes _action_done() raise Odoo's
        "You need to supply a Lot/Serial Number" error. Used to pre-flight EBM import
        approvals so RRA is never told stock moved when the local receipt is
        guaranteed to fail auto-validation."""
        self.ensure_one()
        missing = self.env['product.product']
        for move in self.move_ids.filtered(lambda m: m.state not in ('done', 'cancel')):
            # Odoo 20: untracked products have tracking=False (was 'none').
            if not move.product_id.tracking:
                continue
            if not move.move_line_ids or any(
                not ml.lot_id and not ml.lot_name for ml in move.move_line_ids
            ):
                missing |= move.product_id
        return missing

    def _action_done(self):
        """Hook into the core backend validation instead of the UI button_validate.
        This ensures we capture programmatically validated stock movements (like POS orders)."""
        # core Odoo's _create_order_picking() calls _action_done() on a freshly-created
        # picking BEFORE writing pos_order_id onto it (the write happens after
        # _create_picking_from_pos_order_lines returns) — so `picking.pos_order_id` is
        # empty at the exact moment this first, real-time validation attempt runs.
        # Detecting "this is a POS picking" via picking_type_id instead (set at creation,
        # always available) is what makes the POS exemption below actually take effect on
        # that first attempt, instead of silently falling through to the invoice gate and
        # being swallowed by core Odoo's `except (UserError, ValidationError): pass`.
        pos_picking_type_ids = self.env['pos.config'].sudo().search([]).picking_type_id.ids
        for picking in self:
            company = picking.company_id
            if not (company.ebm_enabled and company.ebm_initialized):
                continue
            is_pos_delivery = bool(picking.pos_order_id) or picking.picking_type_id.id in pos_picking_type_ids

            # Same-TIN inter-company transfer (e.g. Odoo's Inter-Company Rules SO/PO):
            # the "customer"/"vendor" is really another branch of this same taxpayer,
            # not a genuine third party, so the fiscal-sale gates below don't apply —
            # RRA sees this as sarTyCd 04/13 (Stock Movement), not a sale/purchase.
            # See res.company._ebm_sibling_company.
            sibling = self.env['res.company']
            if picking.sale_id:
                sibling = company._ebm_sibling_company(picking.sale_id.partner_id)
            elif picking.purchase_id:
                sibling = company._ebm_sibling_company(picking.purchase_id.partner_id)

            # RRA Spec: Sales deliveries must have invoice sent to RRA in advance
            # (Purchases/stock-in do not require RRA invoice)
            # Companies can opt out of this gate to decouple delivery from invoicing.
            if (picking.picking_type_code == 'outgoing' and not is_pos_delivery
                    and not sibling
                    and not company.ebm_allow_delivery_without_invoice):
                # Check 1: Link to SO with confirmed FISCAL invoice. Training/proforma
                # invoices also reach ebm_status 'sent' but fire no stockIO at RRA,
                # so they must not unlock a real local stock movement.
                if picking.sale_id:
                    sent = picking.sale_id.invoice_ids.filtered(
                        lambda inv: inv.move_type == 'out_invoice'
                        and inv.ebm_status == 'sent' and inv._ebm_is_fiscal_sale()
                    )
                    if not sent:
                        raise UserError(
                            f'Cannot validate delivery for "{picking.sale_id.name}": '
                            'the sales order has no EBM-confirmed fiscal invoice '
                            '(training/proforma invoices do not count — they send no '
                            'stock movement to RRA, so goods cannot be delivered '
                            'against them). Create a normal invoice, send it to EBM, '
                            'and try again.'
                        )
                # Check 2: Direct invoice link (for non-SO deliveries)
                elif picking.ebm_invoice_id:
                    if (picking.ebm_invoice_id.ebm_status != 'sent'
                            or not picking.ebm_invoice_id._ebm_is_fiscal_sale()):
                        raise UserError(
                            f'Cannot validate delivery: invoice {picking.ebm_invoice_id.name} '
                            'has not been sent to RRA as a fiscal document '
                            f'(status: {picking.ebm_invoice_id.ebm_status}, '
                            f'type: {picking.ebm_invoice_id.ebm_sales_ty_cd or "N"}).\n'
                            'RRA Spec: a normal (non-training, non-proforma) invoice must be '
                            'sent BEFORE stock in/out can be recorded.'
                        )
                else:
                    raise UserError(
                        f'Cannot validate stock movement "{picking.name}":\n'
                        'RRA Spec requires an invoice sent to RRA BEFORE any stock in/out can be recorded.\n\n'
                        'Action: Link this picking to a Sales/Purchase Invoice that has been sent to RRA.'
                    )
            # Mirrors the gate above, for POS-linked outgoing pickings. In the live POS
            # flow this is already guaranteed true (the order's 'paid' write() blocks on
            # EBM before the picking is even created — see pos_order.py), so this is a
            # structural parity fix, not a fix for an observed failure: it protects any
            # future/manual path that validates a POS picking outside that sequence.
            if (picking.picking_type_code == 'outgoing' and picking.pos_order_id
                    and not company.ebm_allow_delivery_without_invoice):
                if picking.pos_order_id.ebm_status != 'sent':
                    raise UserError(
                        f'Cannot validate delivery for POS order '
                        f'"{picking.pos_order_id.pos_reference or picking.pos_order_id.name}": '
                        f'it has not been confirmed sent to RRA yet (status: {picking.pos_order_id.ebm_status}).\n'
                        'RRA Spec: the sale must be signed by VSDC before its stock movement is recorded.'
                    )
            # RRA Spec: Incoming receipts must have their vendor bill confirmed with RRA
            # before stock can be physically received — mirrors the outgoing delivery gate.
            # ebm_allow_delivery_without_invoice also bypasses this gate (same fiscal rule).
            # If a receipt-only bypass is ever needed, add ebm_allow_receipt_without_invoice.
            if (picking.picking_type_code == 'incoming'
                    and picking.purchase_id
                    and not sibling
                    and not company.ebm_allow_delivery_without_invoice):
                po = picking.purchase_id
                is_formal = po.ebm_purchase_inbox_id or po.ebm_import_inbox_id
                if is_formal:
                    sent_bill = po.invoice_ids.filtered(
                        lambda inv: inv.move_type == 'in_invoice'
                        and inv.state == 'posted'
                        and inv.ebm_status == 'sent'
                    )
                    if not sent_bill:
                        raise UserError(
                            f'Cannot validate receipt for "{po.name}": '
                            'the vendor bill must be posted and the purchase confirmed with RRA '
                            '(EBM status: Sent) before receiving goods into stock.\n\n'
                            'Action: Post the bill and wait for RRA confirmation, then retry.'
                        )
                    # Cross-check products and quantities against the RRA-confirmed bill.
                    # A bill with 1 line cannot gate a 3-product receipt, and a bill for 10 units
                    # cannot gate a receipt of 15 — both are fiscal inconsistencies.
                    bill_qty_by_product = {}
                    for bill in sent_bill:
                        for line in bill.invoice_line_ids.filtered(
                            lambda l: l.product_id and l.display_type == 'product' and l.quantity > 0
                        ):
                            pid = line.product_id.id
                            bill_qty_by_product[pid] = bill_qty_by_product.get(pid, 0.0) + line.quantity
                    problems = []
                    for move in picking.move_ids.filtered(
                        lambda m: m.product_id and m.product_uom_qty > 0
                    ):
                        product = move.product_id
                        if product.id not in bill_qty_by_product:
                            problems.append(
                                f'  • {product.display_name}: not declared on the RRA-confirmed bill'
                            )
                            continue
                        billed_qty = bill_qty_by_product[product.id]
                        already_received = sum(
                            m.quantity
                            for p in po.picking_ids
                            for m in p.move_ids
                            if p.id != picking.id and p.state == 'done'
                            and m.product_id.id == product.id
                        )
                        receiving_now = move.product_uom_qty
                        if already_received + receiving_now > billed_qty + 0.001:
                            problems.append(
                                f'  • {product.display_name}: '
                                f'bill allows {billed_qty:g} units, '
                                f'already received {already_received:g}, '
                                f'now receiving {receiving_now:g} '
                                f'(total {already_received + receiving_now:g})'
                            )
                    if problems:
                        raise UserError(
                            f'Cannot validate receipt for "{po.name}": '
                            'quantities or products do not match the RRA-confirmed bill.\n\n'
                            + '\n'.join(problems)
                            + '\n\nAdjust the bill lines or the receipt quantities to match, then retry.'
                        )
                else:
                    posted_bill = po.invoice_ids.filtered(
                        lambda inv: inv.move_type == 'in_invoice' and inv.state == 'posted'
                    )
                    if not posted_bill:
                        raise UserError(
                            f'Cannot validate receipt for "{po.name}": '
                            'a posted vendor bill is required before receiving goods into stock.\n\n'
                            'Action: Create and post a vendor bill for this purchase order first.'
                        )
        res = super()._action_done()
        for picking in self:
            company = picking.company_id
            # Same-TIN inter-company transfer: report sarTyCd 04/13 (Stock Movement)
            # directly from the physical movement, since it bypassed the sale/purchase
            # fiscal-sale gates above and won't get a stockIO from any other path.
            if company.ebm_enabled and company.ebm_initialized:
                if picking.picking_type_code == 'outgoing' and picking.sale_id:
                    sibling = company._ebm_sibling_company(picking.sale_id.partner_id)
                    if sibling:
                        try:
                            picking._enqueue_sibling_transfer_out_to_ebm(sibling)
                        except Exception as e:
                            reraise_db_error(e)
                            _logger.warning(
                                'EBM: sibling transfer OUT failed for %s: %s', picking.name, e)
                elif picking.picking_type_code == 'incoming' and picking.purchase_id:
                    sibling = company._ebm_sibling_company(picking.purchase_id.partner_id)
                    if sibling:
                        try:
                            picking._enqueue_sibling_transfer_in_to_ebm(sibling)
                        except Exception as e:
                            reraise_db_error(e)
                            _logger.warning(
                                'EBM: sibling transfer IN failed for %s: %s', picking.name, e)
            # Mark inbox as received and auto-approve with RRA now that stock is actually validated.
            if picking.picking_type_code == 'incoming':
                if picking.ebm_purchase_inbox_id:
                    inbox = picking.ebm_purchase_inbox_id
                    try:
                        inbox._auto_approve_with_rra()
                    except Exception as e:
                        _logger.warning('EBM: inbox auto-approve failed for %s: %s', picking.name, e)
                if picking.ebm_import_inbox_id:
                    inbox = picking.ebm_import_inbox_id
                    try:
                        inbox._auto_approve_with_rra()
                    except Exception as e:
                        _logger.warning('EBM: inbox auto-approve failed for %s: %s', picking.name, e)
            # Link unmatched purchase/import stock lines once the receipt is physically validated.
            # vsdc_confirmed is NOT required here — the stock line exists from bill-post time and
            # VSDC confirmation is async; waiting for it causes a permanent miss when the queue
            # runs after picking validation.
            if (picking.picking_type_code == 'incoming'
                    and picking.purchase_id
                    and company.ebm_enabled and company.ebm_initialized):
                po = picking.purchase_id
                bill = po.invoice_ids.filtered(
                    lambda inv: inv.move_type == 'in_invoice' and inv.state == 'posted'
                )[:1]
                if bill:
                    unmatched = self.env['ebm.stock.line'].sudo().search([
                        ('move_id', '=', bill.id),
                        ('picking_id', '=', False),
                    ])
                    if unmatched:
                        unmatched.write({'picking_id': picking.id})

            # Link unmatched ebm.stock.line records for this sale's invoices
            if picking.sale_id:
                try:
                    unmatched = self.env['ebm.stock.line'].sudo().search([
                        ('sale_id', '=', picking.sale_id.id),
                        ('picking_id', '=', False),
                        ('vsdc_confirmed', '=', True),
                    ])
                    if unmatched:
                        unmatched.write({'picking_id': picking.id})
                except Exception as e:
                    _logger.warning('EBM: stock line picking link failed for %s: %s', picking.name, e)
            # Same for POS orders. The synthetic stock_io line is created at the
            # fiscal event (EBM send), which can happen BEFORE the POS picking is
            # created — so picking_id was saved as False and never backfilled. The
            # sale_id branch above does not cover POS (no sale_id), which is why POS
            # stock_io lines showed "No Picking" despite a validated delivery.
            if picking.pos_order_id:
                try:
                    unmatched = self.env['ebm.stock.line'].sudo().search([
                        ('pos_order_id', '=', picking.pos_order_id.id),
                        ('picking_id', '=', False),
                    ])
                    if unmatched:
                        unmatched.write({'picking_id': picking.id})
                except Exception as e:
                    _logger.warning('EBM: POS stock line picking link failed for %s: %s', picking.name, e)
        return res

    def _cron_validate_stuck_pos_pickings(self):
        """Catch up POS pickings that core Odoo silently failed to validate.

        point_of_sale/models/stock_picking.py's _create_picking_from_pos_order_lines
        wraps the immediate _action_done() attempt in `except (UserError,
        ValidationError): pass` — any failure there (e.g. stock not fully
        reservable yet at that exact moment) is dropped with no log and no error
        shown anywhere. The picking is left reserved but never finalized, with
        Odoo's inventory permanently out of sync with what's already been
        reported to RRA via the synthetic stock_io. Only retries pickings whose
        moves are now fully reserved; never raises, so a genuinely blocked
        picking is simply retried again next run.
        """
        stuck = self.search([
            ('pos_order_id', '!=', False),
            ('state', 'not in', ('done', 'cancel')),
        ])
        for picking in stuck:
            moves = picking.move_ids.filtered(lambda m: m.state not in ('done', 'cancel'))
            if not moves or any(m.quantity < m.product_uom_qty for m in moves):
                continue
            try:
                with self.env.cr.savepoint():
                    picking._action_done()
                _logger.info(
                    'EBM: cron-validated stuck POS picking %s (order %s)',
                    picking.name, picking.pos_order_id.name,
                )
            except Exception as e:
                _logger.warning('EBM: cron validation failed for POS picking %s: %s', picking.name, e)

    def action_send_stock_to_ebm(self):
        """Manual action to send stock IO to EBM with immediate dispatch.
        Enforces the same delivery gate as _action_done: outgoing sales must have
        an RRA-confirmed invoice before stock IO can be sent."""
        for picking in self:
            company = picking.company_id
            if not company.ebm_initialized:
                raise UserError('EBM is not initialized.')

            # Enforce delivery gate: outgoing sales must have RRA invoice
            if (picking.picking_type_code == 'outgoing' and not picking.pos_order_id
                    and not company.ebm_allow_delivery_without_invoice):
                if picking.sale_id:
                    sent = picking.sale_id.invoice_ids.filtered(
                        lambda inv: inv.move_type == 'out_invoice'
                        and inv.ebm_status == 'sent' and inv._ebm_is_fiscal_sale()
                    )
                    if not sent:
                        raise UserError(
                            f'Cannot send stock to EBM for "{picking.sale_id.name}": '
                            'the sales order has no EBM-confirmed fiscal invoice '
                            '(training/proforma invoices do not count). '
                            'Create a normal invoice, send it to EBM, and try again.'
                        )
                elif picking.ebm_invoice_id:
                    if (picking.ebm_invoice_id.ebm_status != 'sent'
                            or not picking.ebm_invoice_id._ebm_is_fiscal_sale()):
                        raise UserError(
                            f'Cannot send stock to EBM: invoice {picking.ebm_invoice_id.name} '
                            'has not been sent to RRA as a fiscal document '
                            f'(status: {picking.ebm_invoice_id.ebm_status}, '
                            f'type: {picking.ebm_invoice_id.ebm_sales_ty_cd or "N"}).\n'
                            'RRA Spec: a normal (non-training, non-proforma) invoice must be '
                            'sent BEFORE stock in/out can be recorded.'
                        )
                else:
                    raise UserError(
                        f'Cannot send stock to EBM for "{picking.name}":\n'
                        'RRA Spec requires an invoice sent to RRA BEFORE any stock in/out can be recorded.\n\n'
                        'Action: Link this picking to a Sales/Purchase Invoice that has been sent to RRA.'
                    )

            picking._enqueue_stock_to_ebm_and_dispatch()

    @staticmethod
    def _get_move_qty_done(move):
        """Fix H-8: Odoo 17 renamed quantity_done to quantity on stock.move.
        Try the new name first, fall back to old name for compatibility."""
        if hasattr(move, 'quantity') and not callable(getattr(move, 'quantity', None)):
            return move.quantity
        return getattr(move, 'quantity_done', 0)

    def _enqueue_stock_to_ebm(self, force=False):
        self.ensure_one()
        if not force and self.ebm_status in ('queued', 'sent'):
            return

        # Training/Proforma orders are test transactions — never report their stock
        # movements to RRA. The outgoing leg is already covered by the training check in
        # pos.order._enqueue_synthetic_stock_io / account.move._enqueue_synthetic_stock_io,
        # but a refund's RETURN picking is incoming, which falls through to the generic
        # reporting below with no training awareness — this is the gap that let training
        # refunds send stockIO/stockMaster. Covers both POS refunds (pos_order_id) and
        # backend credit-note refunds on a Sales Order (sale_id, via
        # ebm_queue._auto_return_sale_delivery — that return picking has no pos_order_id).
        if self.company_id.ebm_training_mode:
            self.ebm_status = 'not_required'
            return
        if self.pos_order_id:
            if (self.pos_order_id.ebm_sales_ty_cd or 'N') in ('P', 'T'):
                self.ebm_status = 'not_required'
                return
        elif self.sale_id:
            if any(inv.ebm_sales_ty_cd in ('P', 'T') for inv in self.sale_id.invoice_ids):
                self.ebm_status = 'not_required'
                return

        # Outgoing sales movements are ALREADY reported to RRA at the fiscal event via a
        # synthetic stock IO + stock master:
        #   • Customer invoices → account.move._enqueue_synthetic_stock_io
        #   • POS sales         → pos.order._enqueue_synthetic_stock_io
        # Re-submitting on delivery validation would double-count, so all outgoing pickings
        # are skipped here.
        #   • Incoming receipts (purchases, POS refund returns) → NOT covered → still report.
        #   • Internal transfers / adjustments → still report.
        if self.picking_type_code == 'outgoing':
            self.ebm_status = 'not_required'
            return

        sar_type = STOCK_IO_TYPES.get(self.picking_type_code, '12')
        item_list = []
        for seq, move in enumerate(self.move_ids.filtered(
                lambda m: m.state == 'done' and m.product_id), start=1):
            product = move.product_id.product_tmpl_id
            tax_ty = product.ebm_tax_ty_cd or 'B'
            qty_done = self._get_move_qty_done(move)
            unit_cost = move.product_id.standard_price
            tot_cost = unit_cost * qty_done
            # Fix C-7: Use actual tax rate from product taxes, not hardcoded
            tax_rt = EBM_TAX_RATES.get(tax_ty, 0.0)
            if move.product_id.taxes_id:
                for tax in move.product_id.taxes_id:
                    if tax.amount:
                        tax_rt = tax.amount
                        break
            tax_amt = tot_cost * (tax_rt / 100.0)
            
            tot_base = tot_cost
            gross_cost_ex = unit_cost * qty_done
            
            if self.company_id.ebm_price_type == 'inclusive':
                # Math MUST balance: taxblAmt + taxAmt = totAmt
                tot_r = round(tot_cost + tax_amt, 2)
                tax_r = round(tot_r * (tax_rt / (100.0 + tax_rt)), 2)
                taxbl_r = round(tot_r - tax_r, 2)
                sply_r = taxbl_r
                prc_r = round(tot_r / qty_done, 2) if qty_done else 0.0
            else:
                taxbl_r = round(tot_cost, 2)
                tax_r = round(taxbl_r * (tax_rt / 100.0), 2)
                tot_r = round(taxbl_r + tax_r, 2)
                sply_r = taxbl_r
                prc_r = round(tot_r / qty_done, 2) if qty_done else 0.0

            item_list.append({
                'itemSeq': seq,
                'itemCd': product.ebm_item_cd or product.default_code or f"PRD{product.id}",
                'itemClsCd': product.ebm_item_cls_cd or '5000000000',  # fallback: Other
                'itemNm': move.product_id.name,
                'bcd': product.ebm_bcd or move.product_id.barcode or '',
                'pkgUnitCd': product.ebm_pkg_unit_cd or 'NT', 'pkg': 1,
                'qtyUnitCd': product.ebm_qty_unit_cd or 'U',
                'qty': qty_done, 
                'prc': prc_r, 
                'splyAmt': sply_r, 
                'totDcAmt': 0.0, 
                'taxblAmt': taxbl_r,
                'taxTyCd': tax_ty, 
                'taxAmt': tax_r, 
                'totAmt': tot_r,
            })

        if not item_list:
            self.ebm_status = 'not_required'
            return

        tot_taxable = sum(i['taxblAmt'] for i in item_list)
        tot_tax = sum(i['taxAmt'] for i in item_list)
        
        payload = {
            'sarNo': self.id, 'orgSarNo': 0, 'regTyCd': 'M',
            'custNm': (self.partner_id.name if self.partner_id else 'Walk-in') or 'Walk-in',
            'custBhfId': '00', 'sarTyCd': sar_type,
            'ocrnDt': VSDCClient.format_date(self.date_done or self.scheduled_date),
            'totItemCnt': len(item_list), 
            'totTaxblAmt': round(tot_taxable, 2),
            'totTaxAmt': round(tot_tax, 2), 
            'totAmt': round(sum(i['totAmt'] for i in item_list), 2),
            'remark': self.note or '',
            'regrId': (self.env.user.login or 'system')[:20],
            'regrNm': (self.env.user.name or 'System')[:20],
            'modrId': (self.env.user.login or 'system')[:20],
            'modrNm': (self.env.user.name or 'System')[:20],
            'itemList': item_list,
        }

        cust_tin = (self.partner_id.vat or '') if self.partner_id else ''
        cust_tin = str(cust_tin).strip() if cust_tin else ''
        # Stock custTin must be a real 9-digit TIN or omitted — VSDC rejects
        # anything else with [910] and the stock IO dead-letters.
        if len(cust_tin) == 9 and cust_tin.isdigit() and cust_tin != '999999999':
            payload['custTin'] = cust_tin

        # Fix H-10: Cancel old entries instead of deleting
        old = self.env['ebm.queue'].sudo().search([
            ('picking_id', '=', self.id), ('status', 'in', ['dead', 'retry', 'pending'])
        ])
        if old:
            old.write({'status': 'cancelled'})

        queue_item = self.env['ebm.queue'].sudo().enqueue(
            operation='stock_io', ref=self.name,
            payload=payload, picking=self, company=self.company_id,
        )
        self.write({'ebm_status': 'queued', 'ebm_queue_id': queue_item.id})
        return queue_item

    def _enqueue_stock_to_ebm_and_dispatch(self):
        """Enqueue stock IO to VSDC and attempt immediate dispatch.
        Differs from _enqueue_stock_to_ebm in that it immediately fires the queue item
        instead of leaving it for cron. The cron is still the fallback for failures.
        """
        self.ensure_one()
        queue_item = self._enqueue_stock_to_ebm(force=True)
        if queue_item:
            queue_item._try_dispatch_now()  # Immediate dispatch in a savepoint; cron handles retries

    def _build_ebm_sibling_transfer_item_list(self):
        """Item list for a same-TIN inter-branch transfer, cost-based (mirrors the
        cost-based pricing used by stock.move._enqueue_adjustment_to_ebm — there is
        no sale price for an internal movement, only the product's own cost)."""
        self.ensure_one()
        company = self.company_id
        item_list = []
        tot_taxbl = tot_tax = tot_amt = 0.0
        for seq, move in enumerate(self.move_ids.filtered(
                lambda m: m.state == 'done' and m.product_id), start=1):
            product = move.product_id.product_tmpl_id
            tax_ty = 'D' if not company.ebm_vat_registered else (product.ebm_tax_ty_cd or 'B')
            tax_rt = EBM_TAX_RATES.get(tax_ty, 0.0)
            qty_done = self._get_move_qty_done(move)
            unit_cost = move.product_id.standard_price
            tot_cost = unit_cost * qty_done
            tax_amt = tot_cost * (tax_rt / 100.0)
            if company.ebm_price_type == 'inclusive':
                tot_r = round(tot_cost + tax_amt, 2)
                tax_r = round(tot_r * (tax_rt / (100.0 + tax_rt)), 2)
                taxbl_r = round(tot_r - tax_r, 2)
            else:
                taxbl_r = round(tot_cost, 2)
                tax_r = round(taxbl_r * (tax_rt / 100.0), 2)
                tot_r = round(taxbl_r + tax_r, 2)
            prc_r = round(tot_r / qty_done, 2) if qty_done else 0.0
            item_list.append({
                'itemSeq': seq,
                'itemCd': (product.ebm_item_cd or product.default_code or f'PRD{product.id}')[:20],
                'itemClsCd': product.ebm_item_cls_cd or '5000000000',
                'itemNm': move.product_id.name,
                'bcd': product.ebm_bcd or move.product_id.barcode or '',
                'pkgUnitCd': product.ebm_pkg_unit_cd or 'NT',
                'pkg': 1,
                'qtyUnitCd': product.ebm_qty_unit_cd or 'U',
                'qty': qty_done, 'prc': prc_r, 'splyAmt': taxbl_r, 'totDcAmt': 0.0,
                'taxblAmt': taxbl_r, 'taxTyCd': tax_ty, 'taxAmt': tax_r, 'totAmt': tot_r,
            })
            tot_taxbl += taxbl_r
            tot_tax += tax_r
            tot_amt += tot_r
        return item_list, round(tot_taxbl, 2), round(tot_tax, 2), round(tot_amt, 2)

    def _enqueue_sibling_transfer_out_to_ebm(self, sibling):
        """Report the outgoing leg of a same-TIN inter-branch transfer as
        sarTyCd 13 (Outgoing - Stock Movement), with custBhfId identifying the
        receiving branch — NOT sarTyCd 11 (Sale), since no real sale occurred
        between two branches of the same taxpayer."""
        self.ensure_one()
        company = self.company_id
        item_list, tot_taxbl, tot_tax, tot_amt = self._build_ebm_sibling_transfer_item_list()
        if not item_list:
            return
        user_id_str = (self.env.user.login or 'system')[:20]
        user_name_str = (self.env.user.name or 'System')[:20]
        payload = {
            'sarNo': company._next_ebm_counter('last_sar_no'),
            'orgSarNo': 0, 'regTyCd': 'M',
            'custTin': company.ebm_tin, 'custNm': sibling.name, 'custBhfId': sibling.ebm_branch_id,
            'sarTyCd': '13',
            'ocrnDt': VSDCClient.format_date(self.date_done or fields.Datetime.now()),
            'totItemCnt': len(item_list),
            'totTaxblAmt': tot_taxbl, 'totTaxAmt': tot_tax, 'totAmt': tot_amt,
            'remark': f'Inter-branch transfer to {sibling.name} ({self.name})',
            'regrId': user_id_str, 'regrNm': user_name_str,
            'modrId': user_id_str, 'modrNm': user_name_str,
            'itemList': item_list,
        }
        queue_item = self.env['ebm.queue'].sudo().enqueue(
            operation='stock_io', ref=f'SiblingTransferOut:{self.name}',
            payload=payload, picking=self, company=company,
        )
        self.ebm_status = 'queued'
        queue_item._try_dispatch_now()

    def _enqueue_sibling_transfer_in_to_ebm(self, sibling):
        """Report the incoming leg of a same-TIN inter-branch transfer as
        sarTyCd 04 (Incoming - Stock Movement), with custBhfId identifying the
        sending branch — NOT sarTyCd 01 (Import) or the vendor-bill-gated
        purchase path, since no real purchase occurred."""
        self.ensure_one()
        company = self.company_id
        item_list, tot_taxbl, tot_tax, tot_amt = self._build_ebm_sibling_transfer_item_list()
        if not item_list:
            return
        user_id_str = (self.env.user.login or 'system')[:20]
        user_name_str = (self.env.user.name or 'System')[:20]
        payload = {
            'sarNo': company._next_ebm_counter('last_sar_no'),
            'orgSarNo': 0, 'regTyCd': 'M',
            'custTin': company.ebm_tin, 'custNm': sibling.name, 'custBhfId': sibling.ebm_branch_id,
            'sarTyCd': '04',
            'ocrnDt': VSDCClient.format_date(self.date_done or fields.Datetime.now()),
            'totItemCnt': len(item_list),
            'totTaxblAmt': tot_taxbl, 'totTaxAmt': tot_tax, 'totAmt': tot_amt,
            'remark': f'Inter-branch transfer from {sibling.name} ({self.name})',
            'regrId': user_id_str, 'regrNm': user_name_str,
            'modrId': user_id_str, 'modrNm': user_name_str,
            'itemList': item_list,
        }
        queue_item = self.env['ebm.queue'].sudo().enqueue(
            operation='stock_io', ref=f'SiblingTransferIn:{self.name}',
            payload=payload, picking=self, company=company,
        )
        self.ebm_status = 'queued'
        queue_item._try_dispatch_now()
