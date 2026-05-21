# -*- coding: utf-8 -*-
import json
import logging
from decimal import Decimal, ROUND_HALF_UP
from odoo import api, fields, models
from odoo.exceptions import UserError
from ..vsdc_client import VSDCClient

_logger = logging.getLogger(__name__)

EBM_TAX_RATES = {'A': 0.0, 'B': 18.0, 'C': 0.0, 'D': 0.0}

_CENTS = Decimal('0.01')

def _q(value):
    """Round to 2 decimal places with ROUND_HALF_UP; return float for JSON serialisation."""
    return float(Decimal(str(value)).quantize(_CENTS, rounding=ROUND_HALF_UP))


class PosOrder(models.Model):
    _inherit = 'pos.order'


    ebm_status = fields.Selection(
        selection=[
            ('not_required', 'Not Required'), ('pending', 'Pending'),
            ('queued', 'Queued'), ('sent', 'Sent to EBM'), ('error', 'Error'),
        ],
        string='EBM Status', default='pending', copy=False,
    )
    ebm_rcpt_no        = fields.Char(string='EBM Receipt No.',   readonly=True, copy=False)
    ebm_intrl_data     = fields.Char(string='EBM Internal Data', readonly=True, copy=False)
    ebm_rcpt_sign      = fields.Char(string='EBM Signature',     readonly=True, copy=False)
    ebm_vsdc_rcpt_date = fields.Char(string='VSDC Receipt Date', readonly=True, copy=False)
    ebm_sdc_id         = fields.Char(string='EBM SDC ID',        readonly=True, copy=False)
    ebm_mrc_no         = fields.Char(string='EBM MRC No.',       readonly=True, copy=False)
    ebm_queue_id = fields.Many2one('ebm.queue', string='EBM Queue Entry', readonly=True, copy=False)
    ebm_invoice_no = fields.Integer(string='EBM Invoice No.', readonly=True, copy=False)
    ebm_qr_url = fields.Char(string='EBM QR URL', compute='_compute_ebm_qr', store=False)
    ebm_orig_rcpt_no = fields.Char(string='Original Receipt No.', readonly=True, copy=False)
    ebm_purchase_code = fields.Char(string='EBM Purchase Code', help='RRA Purchase Code for B2B transactions')
    ebm_sales_ty_cd = fields.Selection([
        ('N', 'Normal'),
        ('T', 'Training'),
        ('P', 'Proforma'),
    ], string='EBM Sales Type', default='N', copy=False)
    # Tax display fields — always stored as INCLUSIVE totals for the POS receipt.
    # (Separate from the VSDC taxblAmt* which may be exclusive depending on price_type.)
    ebm_taxbl_amt_a = fields.Float(string='EBM Incl Total A', readonly=True, copy=False, default=0.0)
    ebm_tax_amt_a   = fields.Float(string='EBM Tax A',        readonly=True, copy=False, default=0.0)
    ebm_taxbl_amt_b = fields.Float(string='EBM Incl Total B', readonly=True, copy=False, default=0.0)
    ebm_tax_amt_b   = fields.Float(string='EBM Tax B',        readonly=True, copy=False, default=0.0)
    ebm_taxbl_amt_c = fields.Float(string='EBM Incl Total C', readonly=True, copy=False, default=0.0)
    ebm_tax_amt_c   = fields.Float(string='EBM Tax C',        readonly=True, copy=False, default=0.0)
    ebm_taxbl_amt_d = fields.Float(string='EBM Incl Total D', readonly=True, copy=False, default=0.0)
    ebm_tax_amt_d   = fields.Float(string='EBM Tax D',        readonly=True, copy=False, default=0.0)

    @api.depends('ebm_rcpt_sign', 'ebm_intrl_data', 'ebm_vsdc_rcpt_date', 'ebm_rcpt_no')
    def _compute_ebm_qr(self):
        for rec in self:
            if not rec.ebm_rcpt_sign:
                rec.ebm_qr_url = ''
                continue
            date_str = rec.ebm_vsdc_rcpt_date or '00000000000000'
            if len(date_str) >= 14:
                ddmmyyyy = date_str[6:8] + date_str[4:6] + date_str[0:4]
                hhmmss = date_str[8:14]
            else:
                ddmmyyyy = ''
                hhmmss = ''
            sdc_no = rec.ebm_sdc_id or rec.company_id.ebm_sdc_id or ''
            rcpt_no = rec.ebm_rcpt_no or ''
            intrl = (rec.ebm_intrl_data or '').replace('-', '')
            sig = (rec.ebm_rcpt_sign or '').replace('-', '')
            # VSDC QR Format: ddmmyyyy#hhmmss#sdc_no#rcpt_no#intrl#sig
            rec.ebm_qr_url = f"{ddmmyyyy}%23{hhmmss}%23{sdc_no}%23{rcpt_no}%23{intrl}%23{sig}"

    @api.model_create_multi
    def create(self, vals_list):
        orders = super().create(vals_list)
        for order in orders:
            if order.state in ('paid', 'done', 'invoiced'):
                company = order.company_id
                if company.ebm_enabled and company.ebm_initialized:
                    order._check_ebm_stock_availability()
                    try:
                        order._enqueue_pos_to_ebm()
                    except Exception as e:
                        _logger.warning('EBM POS enqueue failed for %s: %s', order.name, e)
        return orders

    def _check_ebm_stock_availability(self):
        for order in self:
            if order.amount_total < 0:
                continue
            is_training = order.company_id.ebm_training_mode or (order.ebm_sales_ty_cd or '') == 'T'
            if is_training:
                continue
            required_qty = {}
            for line in order.lines.filtered(
                    lambda l: l.product_id and l.product_id.type == 'product' and l.qty > 0):
                required_qty[line.product_id.id] = required_qty.get(line.product_id.id, 0.0) + line.qty
            for product_id, qty in required_qty.items():
                product = self.env['product.product'].browse(product_id)
                if qty > product.qty_available:
                    raise UserError(
                        f"Cannot confirm POS receipt because '{product.display_name}' has insufficient stock "
                        f"({product.qty_available} available, {qty} required). [RRA §7.30]"
                    )

    def write(self, vals):
        """
        Odoo 17+ removed _process_order. The reliable hook for POS is to
        watch for the state transitioning to 'done' (or 'invoiced') via write().

        After enqueuing, we immediately call process_ebm_sync() IN THE SAME
        DB transaction as sync_from_ui. This means the VSDC signature is
        written to the order BEFORE sync_from_ui returns its response to the
        browser — the JS receipt template receives signed data on first render.
        No JS patching or extra RPC call is needed.
        """
        if 'state' in vals and vals.get('state') in ('paid', 'done', 'invoiced'):
            for order in self:
                if order.company_id.ebm_enabled and order.company_id.ebm_initialized:
                    order._check_ebm_stock_availability()
        res = super().write(vals)
        if vals.get('state') in ('paid', 'done', 'invoiced'):
            for order in self:
                company = order.company_id
                if company.ebm_enabled and company.ebm_initialized:
                    order._enqueue_pos_to_ebm()
                    # Immediately process — sign while sync_from_ui is still open
                    sync_data = order.process_ebm_sync(order.id)
                    if sync_data.get('ebm_status') != 'sent':
                        queue_item = order.ebm_queue_id
                        err_msg = queue_item.last_error if queue_item else "Unknown Error"
                        payload_dump = queue_item.payload_json if queue_item else "{}"
                        if 'itemClsCd' in (err_msg or ''):
                            raise UserError(
                                "One or more products in this order are not registered for EBM.\n\n"
                                "Please open each product, set its Item Class Code and ensure it is "
                                "registered before processing this sale.\n\n"
                                f"Error Details: {err_msg}"
                            )
                        raise UserError(
                            f"VSDC is disconnected or malfunctioning.\n\n"
                            f"Error Details: {err_msg}\n\n"
                            f"Payload: {payload_dump[:500]}...\n\n"
                            f"The CIS must not be able to issue receipt of any type if not connected to VSDC unit. "
                            f"Transaction blocked."
                        )
        return res

    def unlink(self):
        for order in self:
            if order.ebm_status == 'sent':
                raise UserError(
                    'You cannot delete a POS Order that has already been sent to RRA/EBM. '
                    'Please perform a Refund operation instead if the transaction was cancelled.'
                )
        return super().unlink()

    def action_send_pos_to_ebm(self):
        for order in self:
            if not order.company_id.ebm_initialized:
                raise UserError('EBM is not initialized.')
            order._enqueue_pos_to_ebm(force=True)

    @staticmethod
    def _get_pos_line_tax_rate(line, tax_ty):
        if line.tax_ids_after_fiscal_position:
            for tax in line.tax_ids_after_fiscal_position:
                if tax.amount:
                    return tax.amount
        elif line.tax_ids:
            for tax in line.tax_ids:
                if tax.amount:
                    return tax.amount
        return EBM_TAX_RATES.get(tax_ty, 0.0)

    def _enqueue_pos_to_ebm(self, force=False):
        self.ensure_one()
        if not force and self.ebm_status in ('queued', 'sent'):
            return

        if self.company_id.ebm_enabled and self.company_id.ebm_initialized:
            self._check_ebm_stock_availability()

        # Warn about products missing EBM Item Class Code but DO NOT block the order.
        # Raising here gets silently caught by the write() try/except — the order would
        # vanish from the queue with no trace. Instead we log and let VSDC reject it
        # visibly as a 'dead' queue item with a clear error message.
        missing_cls = []
        for line in self.lines:
            product = line.product_id.product_tmpl_id
            if not product.ebm_item_cls_cd:
                missing_cls.append(product.name)

        if missing_cls:
            _logger.warning(
                'EBM POS order %s: products missing ebm_item_cls_cd: %s — '
                'submitting anyway; VSDC may reject. Please set Item Class on these products.',
                self.name, ', '.join(missing_cls)
            )

        is_refund = self.amount_total < 0
        sales_ty = self.ebm_sales_ty_cd or 'N'
        rcpt_ty = 'R' if is_refund else 'S'
        status_cd = '02'
        if is_refund:
            if self.company_id.ebm_training_mode:
                sales_ty = 'T'
            # else: sales_ty already read from self.ebm_sales_ty_cd above
            rcpt_ty = 'R'
            status_cd = '05'
        elif sales_ty == 'P':
            rcpt_ty = 'S'
            status_cd = '01'
        elif self.company_id.ebm_training_mode:
            sales_ty = 'T'
            rcpt_ty = 'S'
        item_list = []
        tax_totals     = {'A': Decimal('0'), 'B': Decimal('0'), 'C': Decimal('0'), 'D': Decimal('0')}
        taxable_totals = {'A': Decimal('0'), 'B': Decimal('0'), 'C': Decimal('0'), 'D': Decimal('0')}
        # incl_totals: always price_subtotal_incl — used for receipt display.
        # Separate from taxable_totals which drives the VSDC payload.
        incl_totals    = {'A': Decimal('0'), 'B': Decimal('0'), 'C': Decimal('0'), 'D': Decimal('0')}

        for seq, line in enumerate(self.lines, start=1):
            product = line.product_id.product_tmpl_id
            tax_ty = product.ebm_tax_ty_cd or 'B'

            qty = abs(line.qty or 1.0)
            qty_d = Decimal(str(qty))
            price_unit_d = Decimal(str(line.price_unit))
            tax_rt = self._get_pos_line_tax_rate(line, tax_ty)
            tax_rt_d = Decimal(str(tax_rt))

            # splyAmt = gross (price × qty, before discount)
            prc_r  = _q(price_unit_d)
            sply_r = _q(price_unit_d * qty_d)

            if self.company_id.ebm_price_type == 'inclusive':
                # taxblAmt = net total including tax, after discount (Odoo already applies discount)
                taxbl_r = _q(abs(line.price_subtotal_incl))
                tax_r   = _q(Decimal(str(taxbl_r)) * tax_rt_d / (Decimal('100') + tax_rt_d)) if tax_rt else 0.0
                tot_r   = taxbl_r
            else:
                # taxblAmt = net subtotal excluding tax, after discount
                taxbl_r = _q(abs(line.price_subtotal))
                tax_r   = _q(Decimal(str(taxbl_r)) * tax_rt_d / Decimal('100'))
                tot_r   = _q(Decimal(str(taxbl_r)) + Decimal(str(tax_r)))

            # dcAmt derived from gross − net; guards against float noise producing negatives
            dc_r = _q(max(Decimal('0'), Decimal(str(sply_r)) - Decimal(str(taxbl_r))))

            item_list.append({
                'itemSeq': seq,
                'itemCd': (product.ebm_item_cd or product.default_code or f"PRD{product.id}")[:20],
                'itemClsCd': product.ebm_item_cls_cd or '',
                'itemNm': line.product_id.name,
                'bcd': (product.ebm_bcd or line.product_id.barcode or '')[:20],
                'pkgUnitCd': product.ebm_pkg_unit_cd or 'NT', 'pkg': 1,
                'qtyUnitCd': product.ebm_qty_unit_cd or 'U',
                'qty': qty,
                'prc': prc_r,
                'splyAmt': sply_r,
                'dcRt': line.discount or 0,
                'dcAmt': dc_r,
                'taxblAmt': taxbl_r, 'taxTyCd': tax_ty,
                'taxAmt': abs(tax_r), 'totAmt': abs(tot_r), 'itemExprDt': '',
            })
            tax_totals[tax_ty]     += Decimal(str(abs(tax_r)))
            taxable_totals[tax_ty] += Decimal(str(abs(taxbl_r)))
            incl_totals[tax_ty]    += Decimal(str(abs(line.price_subtotal_incl)))

        pmt_cd = '01'
        if self.payment_ids:
            pm = (self.payment_ids[0].payment_method_id.name or '').lower()
            if any(k in pm for k in ('card', 'visa', 'maste')):
                pmt_cd = '03'
            elif any(k in pm for k in ('mobile', 'mtn', 'airtel')):
                pmt_cd = '04'
            elif 'bank' in pm:
                pmt_cd = '02'

        if not self.ebm_invoice_no:
            company = self.company_id
            if sales_ty == 'T' or company.ebm_training_mode:
                counter = 'last_train_invc_no'
            elif sales_ty == 'P':
                counter = 'last_profrm_invc_no'
            else:
                counter = 'last_sale_rcpt_no'
            self.ebm_invoice_no = company._next_ebm_counter(counter)

        # Use sums from the actual item list to ensure 100% header/line consistency
        h_taxable = sum(Decimal(str(i['taxblAmt'])) for i in item_list)
        h_tax     = sum(Decimal(str(i['taxAmt']))    for i in item_list)
        h_tot     = sum(Decimal(str(i['totAmt']))    for i in item_list)

        # Resolve original invoice number for refunds
        orig_invc_no = 0
        orig_rcpt_no = ''
        if is_refund:
            orig_orders = self.lines.mapped('refunded_orderline_id.order_id')
            if orig_orders:
                orig_invc_no = orig_orders[0].ebm_invoice_no or 0
                orig_rcpt_no = orig_orders[0].ebm_rcpt_no or orig_orders[0].pos_reference or ''
            
            if not orig_invc_no:
                raise UserError(
                    "Invalid Refund Operation.\n\n"
                    "RRA EBM strictly requires an Original Receipt Number to process a refund.\n"
                    "Either this transaction is missing the link to the original sale (e.g., you entered a negative quantity manually), "
                    "OR the original sale was not synchronized with the VSDC.\n\n"
                    "Please ensure you use the 'Refund' button in the POS to select a valid, synced original transaction."
                )

        prc_code = (self.ebm_purchase_code or self.pos_reference or self.name or '').replace('/', '').replace('-', '').strip()[:6].ljust(6, '0')

        payload = {
            'taxprNm': self.company_id.name or '',
            'invcNo': self.ebm_invoice_no,
            'orgInvcNo': orig_invc_no,
            'cfmDt': VSDCClient.now_dt(),
            'salesDt': VSDCClient.format_date(self.date_order),
            'stockRlsDt': VSDCClient.now_dt(),
            'salesSttsCd': status_cd,
            'rcptTyCd': rcpt_ty,
            'salesTyCd': sales_ty,
            'pmtTyCd': pmt_cd,
            'prcOrdCd': prc_code,
            'custNm': (self.partner_id.name if self.partner_id else 'Walk-in') or 'Walk-in',
            'custBhfId': '00', 'prchrAcptcYn': 'Y',
            'totItemCnt': len(item_list),
            'taxblAmtA': _q(taxable_totals['A']), 'taxRtA': EBM_TAX_RATES['A'], 'taxAmtA': _q(tax_totals['A']),
            'taxblAmtB': _q(taxable_totals['B']), 'taxRtB': EBM_TAX_RATES['B'], 'taxAmtB': _q(tax_totals['B']),
            'taxblAmtC': _q(taxable_totals['C']), 'taxRtC': EBM_TAX_RATES['C'], 'taxAmtC': _q(tax_totals['C']),
            'taxblAmtD': _q(taxable_totals['D']), 'taxRtD': EBM_TAX_RATES['D'], 'taxAmtD': _q(tax_totals['D']),
            'totTaxblAmt': _q(h_taxable),
            'totTaxAmt': _q(h_tax),
            'totAmt': _q(h_tot),
            'remark': '',
            'regrId': (self.env.user.login or 'system')[:20],
            'regrNm': (self.env.user.name or 'System')[:20],
            'modrId': (self.env.user.login or 'system')[:20],
            'modrNm': (self.env.user.name or 'System')[:20],
            'itemList': item_list,
        }

        cust_tin   = (self.partner_id.vat   if self.partner_id else '').strip()
        cust_phone = (self.partner_id.phone or (self.partner_id.mobile if self.partner_id else '') or '').strip()

        # Top-level custTin: TIN if present, else last 9 digits of phone (drop leading zero)
        if cust_tin:
            top_cust_tin = cust_tin
        elif cust_phone:
            digits = ''.join(c for c in cust_phone if c.isdigit())
            top_cust_tin = digits.lstrip('0')[-9:] if digits else None
        else:
            top_cust_tin = None

        payload['custTin'] = top_cust_tin
        if cust_phone:
            payload['custMblNo'] = cust_phone

        if is_refund:
            # RRA Requires a Refund Reason Code (01: Missing, 02: Spoiled, 03: Return, 04: Other)
            # Default to 04 (Other) for POS refunds since standard Odoo POS doesn't capture reasons.
            payload['rfdRsnCd'] = '04'

        # receipt sub-object: company display info + customer identifiers.
        # receipt.custTin must be a valid TIN — null if customer has none.
        co = self.company_id
        adrs_parts = [p for p in [co.street, co.city, co.zip] if p]
        payload['receipt'] = {
            'rptNo': self.ebm_invoice_no,
            'trdeNm': co.name or '',
            'adrs': ', '.join(adrs_parts),
            'topMsg': "\n".join(filter(None, [co.name, ', '.join(adrs_parts) or None, ('TIN: ' + (co.vat or co.ebm_tin)) if (co.vat or co.ebm_tin) else None, ('Tel: ' + co.phone) if co.phone else None])),
            'btmMsg': '',
            'prchrAcptcYn': 'Y',
            'custTin': cust_tin if cust_tin else None,
            'custMblNo': cust_phone if cust_phone else None,
        }

        old = self.env['ebm.queue'].sudo().search([
            ('pos_order_id', '=', self.id), ('status', 'in', ['dead', 'retry', 'pending'])
        ])
        if old:
            old.write({'status': 'cancelled'})

        queue_item = self.env['ebm.queue'].sudo().enqueue(
            operation='pos_sale', ref=self.pos_reference or self.name,
            payload=payload, pos_order=self, company=self.company_id,
        )
        # Store inclusive totals for receipt display (separate from VSDC taxable_totals).
        # Apply negative sign for refunds so amounts display correctly on the receipt.
        sign = -1 if is_refund else 1
        self.write({
            'ebm_status': 'queued',
            'ebm_queue_id': queue_item.id,
            'ebm_orig_rcpt_no': orig_rcpt_no,
            'ebm_taxbl_amt_a': sign * _q(incl_totals['A']),
            'ebm_tax_amt_a':   sign * _q(tax_totals['A']),
            'ebm_taxbl_amt_b': sign * _q(incl_totals['B']),
            'ebm_tax_amt_b':   sign * _q(tax_totals['B']),
            'ebm_taxbl_amt_c': sign * _q(incl_totals['C']),
            'ebm_tax_amt_c':   sign * _q(tax_totals['C']),
            'ebm_taxbl_amt_d': sign * _q(incl_totals['D']),
            'ebm_tax_amt_d':   sign * _q(tax_totals['D']),
        })

    @api.model
    def process_ebm_sync(self, order_id):
        """
        Called asynchronously by the POS JS immediately after the order is saved,
        without blocking the POS transaction.

        Runs in its own DB transaction (separate RPC call), so holding the DB
        cursor while waiting for the VSDC HTTP response does NOT affect any
        POS order creation locks.

        Uses SELECT FOR UPDATE SKIP LOCKED so it silently no-ops if the cron
        already picked up the queue item — no deadlock risk.
        """
        order = self.sudo().browse(order_id)

        # Already processed — return data straight away
        if order.ebm_status == 'sent':
            return self._get_ebm_receipt_data(order)

        queue_item = self.env['ebm.queue'].sudo().search([
            ('pos_order_id', '=', order.id),
            ('status', 'in', ['pending', 'retry']),
        ], limit=1, order='create_date desc')

        if not queue_item:
            return self._get_ebm_receipt_data(order)

        # ── Sales-type race correction ────────────────────────────────────────
        # The JS writes ebm_sales_ty_cd AFTER the order is created on the server
        # (afterOrderValidation runs after sync_from_ui). This means the queue
        # item payload was built with the default 'N' type. If the user changed
        # the receipt type, cancel the stale item and re-enqueue with the correct
        # type and the correct invoice counter.
        queued_sales_ty = json.loads(queue_item.payload_json or '{}').get('salesTyCd', 'N')
        current_sales_ty = order.ebm_sales_ty_cd or 'N'
        if queued_sales_ty != current_sales_ty:
            queue_item.write({'status': 'cancelled'})
            # Reset invoice number so _next_ebm_counter uses the correct counter
            order.with_context(_bypass_ebm_counter_validation=True).write({'ebm_invoice_no': 0})
            order._enqueue_pos_to_ebm(force=True)
            queue_item = self.env['ebm.queue'].sudo().search([
                ('pos_order_id', '=', order.id),
                ('status', 'in', ['pending', 'retry']),
            ], limit=1, order='create_date desc')
            if not queue_item:
                return self._get_ebm_receipt_data(order)

        # Row-level lock: SKIP LOCKED means we back off gracefully if the cron
        # already holds the row, rather than blocking or throwing an error.
        self.env.cr.execute(
            'SELECT id FROM ebm_queue WHERE id = %s FOR UPDATE SKIP LOCKED',
            [queue_item.id],
        )
        if not self.env.cr.fetchone():
            # Cron has the lock — it will handle this item; just return current state
            return self._get_ebm_receipt_data(order)

        try:
            queue_item.write({'status': 'processing'})
            queue_item._dispatch_item()
        except Exception as e:
            _logger.warning(
                'EBM immediate sync failed for order %s (cron will retry): %s',
                order.name, e,
            )

        # Refresh the order to pick up any fields written by _dispatch_item
        order.invalidate_recordset()
        return self._get_ebm_receipt_data(order)

    def _get_ebm_receipt_data(self, order):
        """Return the EBM receipt fields for a single POS order as a dict."""
        
        # Calculate QR string
        date_str = order.ebm_vsdc_rcpt_date or '00000000000000'
        if len(date_str) >= 14:
            ddmmyyyy = date_str[6:8] + date_str[4:6] + date_str[0:4]
            hhmmss = date_str[8:14]
        else:
            ddmmyyyy = ''
            hhmmss = ''
        sdc_no = order.ebm_sdc_id or order.company_id.ebm_sdc_id or ''
        rcpt_no = order.ebm_rcpt_no or ''
        intrl_raw = (order.ebm_intrl_data or '').replace('-', '')
        sig_raw = (order.ebm_rcpt_sign or '').replace('-', '')
        qr_content = f"{ddmmyyyy}%23{hhmmss}%23{sdc_no}%23{rcpt_no}%23{intrl_raw}%23{sig_raw}" if sig_raw else ''

        def _dash(s):
            if not s: return ''
            s = str(s).replace('-', '')
            return '-'.join(s[i:i+4] for i in range(0, len(s), 4))

        return {
            'ebm_status':          order.ebm_status,
            'ebm_rcpt_no':         order.ebm_rcpt_no or '',
            'ebm_intrl_data':      _dash(order.ebm_intrl_data) or '',
            'ebm_rcpt_sign':       _dash(order.ebm_rcpt_sign) or '',
            'ebm_vsdc_rcpt_date':  order.ebm_vsdc_rcpt_date or '',
            'ebm_sdc_id':          order.ebm_sdc_id or order.company_id.ebm_sdc_id or '',
            'ebm_mrc_no':          order.ebm_mrc_no or order.company_id.ebm_mrc_no or '',
            'ebm_qr_url':          qr_content,
            'ebm_sales_ty_cd':     order.ebm_sales_ty_cd or 'N',
            'ebm_rcpt_ty':         'REFUND' if order.amount_total < 0 else 'SALE',
            # Tax totals computed server-side and stored on the order
            'ebm_taxbl_amt_a': order.ebm_taxbl_amt_a or 0.0,
            'ebm_tax_amt_a':   order.ebm_tax_amt_a   or 0.0,
            'ebm_taxbl_amt_b': order.ebm_taxbl_amt_b or 0.0,
            'ebm_tax_amt_b':   order.ebm_tax_amt_b   or 0.0,
            'ebm_taxbl_amt_c': order.ebm_taxbl_amt_c or 0.0,
            'ebm_tax_amt_c':   order.ebm_tax_amt_c   or 0.0,
            'ebm_taxbl_amt_d': order.ebm_taxbl_amt_d or 0.0,
            'ebm_tax_amt_d':   order.ebm_tax_amt_d   or 0.0,
        }


class PosSession(models.Model):

    _inherit = 'pos.session'

    @api.model
    def _load_pos_data_fields(self, model, *args, **kwargs):
        fields = super()._load_pos_data_fields(model, *args, **kwargs)
        if fields is None:
            return fields
            
        model_name = getattr(model, '_name', model)
        if model_name == 'res.company':
            fields.extend(['ebm_enabled', 'ebm_initialized', 'ebm_tin', 'ebm_branch_id', 'ebm_sdc_id', 'ebm_mrc_no', 'ebm_cis_version', 'ebm_vsdc_status', 'ebm_training_mode', 'ebm_enforce_purchase_code'])
        elif model_name == 'pos.order':
            fields.extend([
                'ebm_status', 'ebm_rcpt_no', 'ebm_intrl_data',
                'ebm_rcpt_sign', 'ebm_vsdc_rcpt_date',
                'ebm_sdc_id', 'ebm_mrc_no', 'ebm_qr_url',
                'ebm_invoice_no', 'ebm_orig_rcpt_no', 'ebm_purchase_code', 'ebm_sales_ty_cd',
                'ebm_taxbl_amt_a', 'ebm_tax_amt_a',
                'ebm_taxbl_amt_c', 'ebm_tax_amt_c',
                'ebm_taxbl_amt_d', 'ebm_tax_amt_d',
            ])
        elif model_name == 'product.product':
            fields.append('ebm_tax_ty_cd')
        return fields
