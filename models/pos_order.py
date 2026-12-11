# -*- coding: utf-8 -*-
import json
import logging
from decimal import Decimal, ROUND_HALF_UP
from odoo import api, fields, models, SUPERUSER_ID
from odoo.exceptions import UserError
from ..vsdc_client import VSDCClient, EBM_RESPONSE_CODES, extract_purchase_code_error, extract_duplicate_invoice_error

from ..tools import reraise_db_error
_logger = logging.getLogger(__name__)

EBM_TAX_RATES = {'A': 0, 'B': 18, 'C': 0, 'D': 0}

_CENTS = Decimal('0.01')

def _q(value):
    """Round to 2 decimal places with ROUND_HALF_UP; return float for JSON serialisation."""
    return float(Decimal(str(value)).quantize(_CENTS, rounding=ROUND_HALF_UP))

# Mapping of internal key → RRA payment type code — mirrors account_move.py PAYMENT_METHODS.
PAYMENT_METHODS = {
    'cash': '01', 'credit': '02', 'cash_credit': '03',
    'bank_check': '04', 'card': '05', 'mobile_money': '06', 'other': '07',
}

# Human-readable selection for the UI — mirrors account_move.py EBM_PAYMENT_SELECTION.
EBM_PAYMENT_SELECTION = [
    ('cash', '01 - CASH'),
    ('credit', '02 - CREDIT'),
    ('cash_credit', '03 - CASH/CREDIT'),
    ('bank_check', '04 - BANK CHECK'),
    ('card', '05 - DEBIT/CREDIT CARD'),
    ('mobile_money', '06 - MOBILE MONEY'),
    ('other', '07 - OTHER'),
]

# Mirrors account_move.py REFUND_REASON_CODES exactly.
REFUND_REASON_CODES = [
    ('01', '01 - Missing Quantity'), ('02', '02 - Missing Item'),
    ('03', '03 - Damaged'), ('04', '04 - Wasted'),
    ('05', '05 - Raw Material Shortage'), ('06', '06 - Refund'),
    ('07', '07 - Wrong Customer TIN'), ('08', '08 - Wrong Customer name'),
    ('09', '09 - Wrong Amount/price'), ('10', '10 - Wrong Quantity'),
    ('11', '11 - Wrong Item(s)'), ('12', '12 - Wrong tax type'),
    ('13', '13 - Other reason'),
]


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
    ebm_queue_id       = fields.Many2one('ebm.queue', string='EBM Queue Entry', readonly=True, copy=False)
    ebm_invoice_no     = fields.Integer(string='EBM Invoice No.', readonly=True, copy=False)
    ebm_qr_url         = fields.Char(string='EBM QR URL', compute='_compute_ebm_qr', store=False)
    ebm_receipt_snapshot = fields.Text(
        string='EBM Receipt Snapshot', readonly=True, copy=False,
        help='Frozen JSON of the human-readable receipt fields captured at signing, '
             'so a reprint reproduces the signed document even if master data changes.',
    )
    ebm_orig_rcpt_no   = fields.Char(string='Original Receipt No.', readonly=True, copy=False)
    ebm_purchase_code  = fields.Char(string='EBM Purchase Code', help='RRA Purchase Code for B2B transactions')
    ebm_sales_ty_cd    = fields.Selection([
        ('N', 'Normal'),
        ('T', 'Training'),
        ('P', 'Proforma'),
    ], string='EBM Sales Type', default='N', copy=False)
    ebm_first_sent_ref = fields.Char(
        string='First EBM Send', readonly=True, copy=False,
        help='POS order reference recorded at the moment this order was first successfully sent to EBM. '
             'Write-once — never cleared — used to prevent duplicate submissions.',
    )
    ebm_refund_reason  = fields.Selection(
        selection=REFUND_REASON_CODES,
        string='EBM Refund Reason',
        copy=False,
    )
    ebm_stock_line_ids = fields.One2many(
        'ebm.stock.line', 'pos_order_id',
        string='EBM Stock Movements', readonly=True,
    )
    ebm_stock_line_count = fields.Integer(compute='_compute_ebm_stock_line_count')

    def _compute_ebm_stock_line_count(self):
        for order in self:
            order.ebm_stock_line_count = len(order.ebm_stock_line_ids)

    def action_view_ebm_stock_lines(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': 'EBM Stock Movements',
            'res_model': 'ebm.stock.line',
            'view_mode': 'list,form',
            'domain': [('pos_order_id', '=', self.id)],
        }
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

    @api.depends('ebm_rcpt_sign', 'ebm_intrl_data', 'ebm_rcpt_no', 'date_order')
    def _compute_ebm_qr(self):
        import pytz
        _rw = pytz.timezone('Africa/Kigali')
        for rec in self:
            if not rec.ebm_rcpt_sign:
                rec.ebm_qr_url = ''
                continue
            src_dt = (rec.date_order or rec.create_date or fields.Datetime.now())
            local_dt = src_dt.astimezone(_rw)
            ddmmyyyy = local_dt.strftime('%d%m%Y')
            hhmmss   = local_dt.strftime('%H%M%S')
            sdc_no = rec.ebm_sdc_id or rec.company_id.ebm_sdc_id or ''
            rcpt_no = rec.ebm_rcpt_no or ''
            intrl = (rec.ebm_intrl_data or '').replace('-', '')
            sig = (rec.ebm_rcpt_sign or '').replace('-', '')
            rec.ebm_qr_url = f"{ddmmyyyy}%23{hhmmss}%23{sdc_no}%23{rcpt_no}%23{intrl}%23{sig}"

    def _ebm_operator(self):
        """Return the human user to stamp on EBM payloads — mirrors account_move._ebm_operator.

        self.env.user is OdooBot when the postcommit stock_io/stock_master dispatch
        fires (it runs in a detached cursor with no session to inherit), so prefer
        the order's own cashier/creator over the current env user.
        """
        for u in (self.user_id, self.create_uid, self.env.user):
            if u and u.login and u.login != '__system__':
                return u
        return self.env.user

    def _check_vsdc_reachable(self):
        """Raise UserError if the VSDC is not reachable — mirrors account_move._check_vsdc_reachable."""
        company = self.company_id
        if not company.ebm_enabled or not company.ebm_initialized:
            return

        # Validate TIN consistency (catch misconfiguration)
        if company.ebm_vsdc_tin_confirmed and company.ebm_tin != company.ebm_vsdc_tin_confirmed:
            raise UserError(
                f"VSDC TIN mismatch detected!\n"
                f"Company TIN: {company.ebm_tin}\n"
                f"VSDC Confirmed TIN: {company.ebm_vsdc_tin_confirmed}\n\n"
                f"This indicates a misconfiguration. Please verify that:\n"
                f"1. The company TIN is correct\n"
                f"2. The VSDC is configured for the same TIN\n"
                f"3. Contact RRA if you need to change TINs"
            )

        client = company._get_vsdc_client(timeout=10)
        try:
            res = client.check_health()
            if res.get('resultCd') != '000':
                raise UserError(
                    f"VSDC is not functioning correctly (response: {res.get('resultCd')} — {res.get('resultMsg', 'Unknown error')}).\n"
                    "Cannot issue a receipt until the VSDC unit is restored."
                )
            company.write({'ebm_vsdc_status': 'online', 'ebm_vsdc_last_ping': fields.Datetime.now()})
        except UserError:
            raise
        except Exception as e:
            company.write({'ebm_vsdc_status': 'offline', 'ebm_vsdc_last_ping': fields.Datetime.now()})
            raise UserError(
                f"Cannot reach the VSDC unit: {e}\n"
                "The receipt cannot be issued until the VSDC connection is restored."
            )

    def _prepare_invoice_vals(self):
        vals = super()._prepare_invoice_vals()
        if self.ebm_sales_ty_cd:
            vals['ebm_sales_ty_cd'] = self.ebm_sales_ty_cd
        return vals

    def _prepare_refund_values(self, current_session):
        # ebm_sales_ty_cd is copy=False (so a normal duplicate doesn't carry it forward),
        # but core's _refund() creates the refund via order.copy(_prepare_refund_values()) —
        # without this override that copy() resets it to the 'N' default regardless of the
        # original. A refund must carry the same classification as what it refunds: RRA has
        # no concept of a "Normal" refund against a Training/Proforma sale, and the training
        # skip in stock_picking._enqueue_stock_to_ebm / this order's own synthetic stock_io
        # only fires when the REFUND order's own ebm_sales_ty_cd says so.
        vals = super()._prepare_refund_values(current_session)
        if self.ebm_sales_ty_cd:
            vals['ebm_sales_ty_cd'] = self.ebm_sales_ty_cd
        return vals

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
                        reraise_db_error(e)
                        _logger.error('EBM POS enqueue failed for %s: %s', order.name, e, exc_info=True)
                        order.sudo().write({'ebm_status': 'error'})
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
                    lambda l: l.product_id and l.product_id.is_storable and l.qty > 0):
                required_qty[line.product_id.id] = required_qty.get(line.product_id.id, 0.0) + line.qty
            for product_id, qty in required_qty.items():
                product = self.env['product.product'].browse(product_id)
                if qty > product.qty_available:
                    raise UserError(
                        f"Cannot confirm POS receipt because '{product.display_name}' has insufficient stock "
                        f"({product.qty_available} available, {qty} required)."
                    )

    def write(self, vals):
        """
        Hook for EBM sync on POS order state transitions.

        'paid'     — Cashier is at the till waiting for a receipt. Sync immediately
                     and BLOCK (raise UserError) if VSDC fails: the spec forbids
                     issuing a receipt without a VSDC-signed number.

        'done' / 'invoiced' — These transitions happen at session close (batch write)
                     and inside _generate_pos_order_invoice. We must NOT block here:
                     a UserError at this point rolls back _reconcile_account_move_lines,
                     leaving all invoices stuck at payment_state='not_paid'. Enqueue
                     only; the cron will deliver to the VSDC and mark ebm_first_sent_ref.
        """
        # Stock pre-flight only applies at the till ('paid'): that's the only
        # transition this method still blocks on (see below). 'done'/'invoiced'
        # fire during session close's batch write / invoice generation, where the
        # docstring above forbids blocking — by then the order was already paid
        # and already passed this same check once; re-running it here just risks
        # a false block from stock movements that happened *after* payment
        # (other orders in the session, concurrent adjustments, etc.), unrelated
        # to this order and unrelated to RRA/VSDC (this check never reaches RRA).
        if vals.get('state') == 'paid':
            for order in self:
                if order.company_id.ebm_enabled and order.company_id.ebm_initialized:
                    order._check_ebm_stock_availability()

        # Core POS increments nb_print on every successful receipt print (see
        # PosStore.printReceipt in point_of_sale). Snapshot the pre-write counts so we
        # can tell a genuine reprint (count went up) from an unrelated write that just
        # happens to include nb_print.
        old_print_counts = {order.id: order.nb_print for order in self} if 'nb_print' in vals else {}

        res = super().write(vals)

        if 'nb_print' in vals:
            for order in self:
                if order.nb_print > old_print_counts.get(order.id, 0) and order.nb_print > 1 and order.ebm_status == 'sent':
                    # 1st print is the original receipt (NS/NR); the 2nd+ is a local
                    # reprint — log it as a Copy Sale/Refund for the X/Z report's CS/CR
                    # counts. This never resubmits anything to RRA.
                    self.env['ebm.log'].sudo().create_log(
                        company=order.company_id,
                        operation='print',
                        status='success',
                        message=f'Local reprint #{order.nb_print} of {order.pos_reference or order.name} (no RRA resubmission)',
                        pos_order=order,
                        receipt_type='CR' if order.amount_total < 0 else 'CS',
                    )

        new_state = vals.get('state')
        if new_state in ('paid', 'done', 'invoiced'):
            for order in self:
                company = order.company_id
                if company.ebm_enabled and company.ebm_initialized and not order.ebm_first_sent_ref:
                    order._enqueue_pos_to_ebm()
                    if new_state != 'paid':
                        # Session-close / invoice path: enqueue and let cron handle it.
                        continue
                    # 'paid' path: sync immediately and block on failure.
                    sync_data = order.process_ebm_sync(order.id)
                    if sync_data.get('ebm_status') != 'sent':
                        queue_item = order.ebm_queue_id
                        err_msg = queue_item.last_error if queue_item else "Unknown Error"
                        payload_dump = queue_item.payload_json if queue_item else "{}"
                        pc_code = extract_purchase_code_error(err_msg or '')
                        if pc_code:
                            reason = EBM_RESPONSE_CODES.get(pc_code, 'Purchase code rejected by RRA')
                            raise UserError(
                                f"[{pc_code}] {reason}\n\n"
                                "Correct the customer's purchase code and try again."
                            )
                        dup_code = extract_duplicate_invoice_error(err_msg or '')
                        if dup_code:
                            # Terminal, but almost always a one-off counter-pool race rather
                            # than a persistent problem — release the stale number and retry
                            # once, transparently. POS has no backend-wizard equivalent to
                            # click through, so self-heal here instead of dead-ending the sale.
                            order.with_context(_bypass_ebm_counter_validation=True).write({'ebm_invoice_no': 0})
                            order._enqueue_pos_to_ebm(force=True)
                            retry_data = order.process_ebm_sync(order.id)
                            if retry_data.get('ebm_status') == 'sent':
                                continue
                            queue_item = order.ebm_queue_id
                            err_msg = queue_item.last_error if queue_item else "Unknown Error"
                            reason = EBM_RESPONSE_CODES.get(dup_code, 'Duplicate invoice number rejected by RRA')
                            raise UserError(
                                f"[{dup_code}] {reason}\n\n"
                                "Automatic retry with a new invoice number also failed "
                                f"({err_msg}). This sale cannot be completed until an "
                                "administrator resolves it — contact support before retrying."
                            )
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
            if order.ebm_status == 'sent':
                raise UserError(
                    f"POS Order {order.name} has already been signed by the VSDC. "
                    "To reverse it, issue a Refund instead."
                )
            order._check_vsdc_reachable()
            order._enqueue_pos_to_ebm(force=True)

    @staticmethod
    def _get_pos_line_tax_rate(line, tax_ty):
        return EBM_TAX_RATES.get(tax_ty, 0.0)

    def _enqueue_pos_to_ebm(self, force=False):
        self.ensure_one()

        # Duplicate-submission guard — mirrors account_move._enqueue_to_ebm.
        if self.ebm_first_sent_ref:
            raise UserError(
                f"POS Order {self.name} was already sent to EBM "
                f"(first recorded as '{self.ebm_first_sent_ref}'). "
                "A duplicate submission is not allowed. Contact your system administrator if a re-submission is truly required."
            )

        if not force and self.ebm_status in ('queued', 'sent'):
            return

        # NOTE: no VSDC health-check here. This method runs synchronously inside
        # pos.order.create()/write() (the POS order sync), so a blocking HTTP
        # round-trip made every payment hang ("Some process are still running in
        # background…"), up to the 10s timeout when the VSDC was slow/offline.
        # Enqueue must stay a cheap local DB write — the actual VSDC call (and its
        # error handling/retry) happens at dispatch time via process_ebm_sync/cron.

        is_refund = self.amount_total < 0
        sales_ty = self.ebm_sales_ty_cd or 'N'
        rcpt_ty = 'R' if is_refund else 'S'
        status_cd = '02'
        if is_refund:
            if self.company_id.ebm_training_mode:
                sales_ty = 'T'
            rcpt_ty = 'R'
            status_cd = '05'
        elif sales_ty == 'P':
            rcpt_ty = 'S'
            status_cd = '01'
        elif self.company_id.ebm_training_mode:
            sales_ty = 'T'
            rcpt_ty = 'S'

        # Validate that all products have EBM classification codes before queuing —
        # mirrors account_move._enqueue_to_ebm item-class validation + auto-registration.
        company = self.company_id
        missing_cls = []
        for line in self.lines:
            product = line.product_id.product_tmpl_id
            if not product.ebm_item_cls_id:
                missing_cls.append(product.name)
            elif not self.env['ebm.product.company'].sudo()._is_registered(product, company):
                try:
                    # sudo(): registration writes product.template, which the
                    # POS cashier role only has read access to — without sudo
                    # this silently fails on every cashier-driven sale.
                    product.sudo()._register_single_item(company)
                except Exception as e:
                    _logger.warning('Auto-register failed for %s: %s', product.name, e)

        if missing_cls:
            raise UserError(
                'The following products are missing their EBM Item Class Code (ebm_item_cls_cd). '
                'Please set it on each product before submitting to EBM:\n\n'
                + '\n'.join(f'  • {name}' for name in missing_cls)
            )

        # Non-VAT-registered guard: only Type D products can be sold — mirrors
        # sale_order.action_confirm / account_move.action_send_to_ebm. Without it
        # the tax_ty coercion below silently misreports non-D lines as D. Uses the
        # raw ebm_tax_ty_cd (not ebm_effective_tax_ty_cd, whose compute reads
        # env.company — unreliable from the queue cron in multi-company setups);
        # under a non-VAT company an untyped product is effectively D anyway.
        # Refunds are exempt (as in account_move) so pre-guard sales stay refundable.
        if not is_refund and not company.ebm_vat_registered:
            non_d_lines = [
                line.product_id.display_name
                for line in self.lines
                if line.product_id
                and line.product_id.product_tmpl_id.ebm_tax_ty_cd
                and line.product_id.product_tmpl_id.ebm_tax_ty_cd != 'D'
            ]
            if non_d_lines:
                raise UserError(
                    "Your company is not VAT registered. Only Type D (Non-Taxable) products can be sold.\n\n"
                    "The following products have a non-D tax type:\n"
                    + "\n".join(f"  • {name}" for name in non_d_lines)
                )

        # Type D (Non-Taxable) cannot be mixed with other tax types on the same receipt —
        # mirrors the check in account_move.action_send_to_ebm.
        tax_types = set()
        for line in self.lines:
            product = line.product_id.product_tmpl_id
            tax_ty = 'D' if not company.ebm_vat_registered else (product.ebm_tax_ty_cd or 'B')
            tax_types.add(tax_ty)
        if 'D' in tax_types and len(tax_types) > 1:
            raise UserError(
                "Type D (Non-Taxable) items cannot be mixed with other tax types (A, B, C) "
                "on the same receipt. Please create a separate order for Type D items."
            )

        item_list = []
        tax_totals     = {'A': Decimal('0'), 'B': Decimal('0'), 'C': Decimal('0'), 'D': Decimal('0')}
        taxable_totals = {'A': Decimal('0'), 'B': Decimal('0'), 'C': Decimal('0'), 'D': Decimal('0')}
        # incl_totals: always price_subtotal_incl — used for receipt display.
        # Separate from taxable_totals which drives the VSDC payload.
        incl_totals    = {'A': Decimal('0'), 'B': Decimal('0'), 'C': Decimal('0'), 'D': Decimal('0')}

        for seq, line in enumerate(self.lines, start=1):
            product = line.product_id.product_tmpl_id
            # VAT-registration override: unregistered companies are all type D — mirrors account_move.
            tax_ty = 'D' if not company.ebm_vat_registered else (product.ebm_tax_ty_cd or 'B')

            qty = abs(line.qty or 1.0)
            qty_d = Decimal(str(qty))
            price_unit_d = Decimal(str(line.price_unit))
            tax_rt = self._get_pos_line_tax_rate(line, tax_ty)
            tax_rt_d = Decimal(str(tax_rt))

            # splyAmt = gross (price × qty, before discount)
            prc_r  = _q(price_unit_d)
            sply_r = _q(price_unit_d * qty_d)

            discount_pct = Decimal(str(line.discount or 0.0))
            dc_r    = _q(Decimal(str(sply_r)) * discount_pct / Decimal('100')) if discount_pct else 0
            taxbl_r = _q(Decimal(str(sply_r)) - Decimal(str(dc_r)))
            if company.ebm_price_type == 'inclusive':
                tax_r = _q(Decimal(str(taxbl_r)) * tax_rt_d / (Decimal('100') + tax_rt_d)) if tax_rt else 0.0
                tot_r = taxbl_r
            else:
                tax_r = _q(Decimal(str(taxbl_r)) * tax_rt_d / Decimal('100'))
                tot_r = _q(Decimal(str(taxbl_r)) + Decimal(str(tax_r)))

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
                'dcRt': float(line.discount or 0),
                'dcAmt': dc_r,
                'taxblAmt': taxbl_r, 'taxTyCd': tax_ty,
                'taxAmt': abs(tax_r), 'totAmt': abs(tot_r), 'itemExprDt': '',
            })
            tax_totals[tax_ty]     += Decimal(str(abs(tax_r)))
            taxable_totals[tax_ty] += Decimal(str(abs(taxbl_r)))
            incl_totals[tax_ty]    += Decimal(str(abs(line.price_subtotal_incl)))

        # Payment method code for EBM.
        # Customer Account (pay_later) is a deferred/credit arrangement — not a physical
        # payment collected at the time of sale. Strip it out before choosing the code:
        #   • Real payments present → use their code (mixed real methods → '03' CASH/CREDIT)
        #   • All pay_later (pure credit sale) → '02' CREDIT
        #   • No payments at all → '01' CASH (fallback)
        real_pmts = [p for p in self.payment_ids if p.payment_method_id.type != 'pay_later']
        if real_pmts:
            codes = {p.payment_method_id.ebm_pmt_ty_cd or '01' for p in real_pmts}
            pmt_cd = codes.pop() if len(codes) == 1 else '03'
        elif self.payment_ids:
            pmt_cd = '02'  # pure Customer Account → credit sale
        else:
            pmt_cd = '01'

        if not self.ebm_invoice_no:
            if sales_ty == 'T' or company.ebm_training_mode:
                counter = 'last_train_invc_no'
            elif sales_ty == 'P':
                counter = 'last_profrm_invc_no'
            else:
                counter = 'last_sale_invc_no'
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

        # prcOrdCd: mandatory for B2B — company partner OR valid 9-digit TIN (not 999999999).
        # Mirrors the JS _ebmIsB2BPartner() logic. Enforcement is at the JS validateOrder
        # gate; the server just includes it in the payload when present.
        _cust_vat = ((self.partner_id.vat or '') if self.partner_id else '').strip()
        is_b2b = (
            (self.partner_id.is_company if self.partner_id else False)
            or (len(_cust_vat) == 9 and _cust_vat.isdigit() and _cust_vat != '999999999')
        )
        if is_b2b and self.ebm_purchase_code:
            prc_code = self.ebm_purchase_code.replace('/', '').replace('-', '').strip()[:6].ljust(6, '0')
        else:
            prc_code = None

        payload = {
            'taxprNm': company._ebm_taxpayer_name(),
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

        cust_tin   = ((self.partner_id.vat or '') if self.partner_id else '').strip()
        # 999999999 is an RRA-reserved invalid placeholder — treat as no TIN.
        if not (len(cust_tin) == 9 and cust_tin.isdigit() and cust_tin != '999999999'):
            cust_tin = ''
        cust_phone = ((self.partner_id.phone or '') if self.partner_id else '').strip()

        # Top-level custTin (for VSDC lookup): can be TIN or phone-derived value per spec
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
            if not self.ebm_refund_reason:
                raise UserError("Refund reason is required. Please set the EBM refund reason before processing this refund.")
            payload['rfdRsnCd'] = self.ebm_refund_reason

        # receipt sub-object — mirrors account_move._build_sale_payload receipt block exactly.
        co = company
        adrs_parts = [p for p in [co.street, co.city, co.zip] if p]
        payload['receipt'] = {
            'rptNo': self.ebm_invoice_no,
            # VSDC bridge's own TRNS_SALE_RECEIPT.TRDE_NM column is VARCHAR(20) — see the
            # matching comment in account_move.py's _build_sale_payload for how this was
            # confirmed. Observed live 2026-10-07.
            'trdeNm': co._ebm_taxpayer_name()[:20],
            'adrs': ', '.join(adrs_parts),
            'topMsg': "\n".join(filter(None, [co._ebm_taxpayer_name(), ', '.join(adrs_parts) or None, ('Tel: ' + co.phone) if co.phone else None, ('Email: ' + co.email) if co.email else None, ('TIN: ' + (co.vat or co.ebm_tin)) if (co.vat or co.ebm_tin) else None])),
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
            payload=payload, pos_order=self, company=company,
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

    def _enqueue_synthetic_stock_postcommit(self):
        """Schedule the synthetic stock_io/stock_master dispatch on its own
        transaction, after the pos_sale transaction has committed.

        Today both run on the same cursor as the pos_sale dispatch (the stock
        calls are only savepoint-wrapped, not commit-isolated), so a crash
        between RRA confirming the stock call and the outer commit would lose
        the local record of BOTH the sale and the stock move, even though RRA
        already has them — risking a duplicate resend of both on retry.
        Splitting them means the sale's 'sent' status is durably committed
        before the stock call is ever attempted.
        """
        self.ensure_one()
        order_id = self.id
        registry = self.env.registry

        def _dispatch(oid=order_id, reg=registry):
            try:
                with reg.cursor() as new_cr:
                    order = api.Environment(new_cr, SUPERUSER_ID, {})['pos.order'].browse(oid)
                    if not order.exists():
                        return
                    try:
                        order._enqueue_synthetic_stock_io()
                    except Exception as e:
                        reraise_db_error(e)
                        _logger.warning('EBM: synthetic POS stock IO failed for %s: %s', order.name, e)
                    try:
                        order._enqueue_synthetic_stock_refund_io()
                    except Exception as e:
                        reraise_db_error(e)
                        _logger.warning('EBM: synthetic POS refund stock IO failed for %s: %s', order.name, e)
            except Exception as e:
                reraise_db_error(e)
                _logger.warning('EBM post-commit: POS stock dispatch failed for order %s: %s', oid, e)

        self.env.cr.postcommit.add(_dispatch)

    def _enqueue_synthetic_stock_refund_io(self):
        """Enqueue a synthetic Incoming-Return stock_io (sarTyCd '03') for a POS refund.

        Mirrors account.move._enqueue_synthetic_stock_refund_io. Fires after the
        POS refund is confirmed sent to EBM so the stock return is reported at the
        fiscal event, consistent with how sales are reported.
        orgSarNo links back to the original order via refunded_orderline_id.
        """
        self.ensure_one()
        company = self.company_id
        if self.amount_total >= 0:
            return
        sales_ty = self.ebm_sales_ty_cd or 'N'
        if sales_ty in ('P', 'T') or company.ebm_training_mode:
            return

        storable = self.lines.filtered(
            lambda l: l.product_id and l.product_id.is_storable and l.qty < 0
        )
        if not storable:
            return

        org_sar_no = 0
        orig_orders = self.lines.mapped('refunded_orderline_id.order_id')
        if orig_orders:
            org_sar_no = orig_orders[0].ebm_invoice_no or orig_orders[0].id or 0

        item_list = []
        for seq, line in enumerate(storable, start=1):
            tmpl = line.product_id.product_tmpl_id
            tax_ty = 'D' if not company.ebm_vat_registered else (tmpl.ebm_tax_ty_cd or 'B')
            tax_rt = self._get_pos_line_tax_rate(line, tax_ty)
            tax_rt_d = Decimal(str(tax_rt))
            qty = abs(line.qty)
            sply_r = _q(Decimal(str(line.price_unit)) * Decimal(str(qty)))
            discount_pct = Decimal(str(line.discount or 0.0))
            dc_r    = _q(Decimal(str(sply_r)) * discount_pct / Decimal('100')) if discount_pct else 0
            taxbl_r = _q(Decimal(str(sply_r)) - Decimal(str(dc_r)))
            if company.ebm_price_type == 'inclusive':
                tax_r = _q(Decimal(str(taxbl_r)) * tax_rt_d / (Decimal('100') + tax_rt_d)) if tax_rt else 0.0
                tot_r = taxbl_r
            else:
                tax_r = _q(Decimal(str(taxbl_r)) * tax_rt_d / Decimal('100'))
                tot_r = _q(Decimal(str(taxbl_r)) + Decimal(str(tax_r)))
            prc_r = _q(Decimal(str(sply_r)) / Decimal(str(qty))) if qty else 0
            item_list.append({
                'itemSeq': seq,
                'itemCd': (tmpl.ebm_item_cd or tmpl.default_code or f'PRD{tmpl.id}')[:20],
                'itemClsCd': tmpl.ebm_item_cls_cd or '5000000000',
                'itemNm': line.product_id.name,
                'bcd': (tmpl.ebm_bcd or line.product_id.barcode or '')[:20],
                'pkgUnitCd': tmpl.ebm_pkg_unit_cd or 'NT', 'pkg': 1,
                'qtyUnitCd': tmpl.ebm_qty_unit_cd or 'U',
                'qty': qty, 'prc': prc_r, 'splyAmt': sply_r, 'totDcAmt': dc_r,
                'taxblAmt': taxbl_r, 'taxTyCd': tax_ty, 'taxAmt': tax_r, 'totAmt': tot_r,
            })

        if not item_list:
            return

        tot_taxable = sum(i['taxblAmt'] for i in item_list)
        tot_tax = sum(i['taxAmt'] for i in item_list)
        cust_tin = ((self.partner_id.vat or '') if self.partner_id else '').strip()
        # Stock custTin must be a real 9-digit TIN or omitted — VSDC rejects
        # anything else (e.g. a phone number typed into the TIN field) with
        # [910] and the stock IO dead-letters.
        if not (len(cust_tin) == 9 and cust_tin.isdigit() and cust_tin != '999999999'):
            cust_tin = ''

        payload = {
            'sarNo': self.ebm_invoice_no or self.id,
            'orgSarNo': org_sar_no, 'regTyCd': 'M',
            'custNm': (self.partner_id.name or 'Walk-in') if self.partner_id else 'Walk-in',
            'custBhfId': '00', 'sarTyCd': '03',
            'ocrnDt': VSDCClient.format_date(self.date_order),
            'totItemCnt': len(item_list),
            'totTaxblAmt': round(tot_taxable, 2),
            'totTaxAmt': round(tot_tax, 2),
            'totAmt': round(sum(i['totAmt'] for i in item_list), 2),
            'remark': self.pos_reference or self.name or '',
            'regrId': (self._ebm_operator().login or 'system')[:20],
            'regrNm': (self._ebm_operator().name or 'System')[:20],
            'modrId': (self._ebm_operator().login or 'system')[:20],
            'modrNm': (self._ebm_operator().name or 'System')[:20],
            'itemList': item_list,
        }
        if cust_tin:
            payload['custTin'] = cust_tin

        queue_item = self.env['ebm.queue'].sudo().enqueue(
            operation='stock_io',
            ref=f'SyntheticReturnIO:{self.pos_reference or self.name}',
            payload=payload,
            pos_order=self,
            company=company,
        )
        # Create ebm.stock.line records (one per storable product line)
        sl_vals = []
        for line in storable:
            sl_vals.append({
                'ref': f'SyntheticReturnIO:{self.pos_reference or self.name}',
                'product_id': line.product_id.id,
                'qty': abs(line.qty),   # return = positive (incoming)
                'sar_ty_cd': '03',
                'pos_order_id': self.id,
                'picking_id': self.picking_ids[:1].id if self.picking_ids else False,
                'company_id': company.id,
                'ebm_queue_id': queue_item.id,
            })
        if sl_vals:
            self.env['ebm.stock.line'].sudo().create(sl_vals)
        queue_item._try_dispatch_now()

    def _enqueue_synthetic_stock_io(self):
        """Enqueue a synthetic outgoing stock_io from POS order lines — mirrors
        account.move._enqueue_synthetic_stock_io. Fires after the POS sale is
        confirmed sent, so the stock movement is reported to RRA at the fiscal
        event (the sale), exactly like invoices. The POS picking is suppressed
        from reporting (see stock.picking._enqueue_stock_to_ebm) to avoid a
        double-count. Refunds are skipped — their stock returns via the incoming
        picking, matching the invoice-refund behaviour.
        """
        self.ensure_one()
        company = self.company_id
        if self.amount_total < 0:
            return
        sales_ty = self.ebm_sales_ty_cd or 'N'
        if sales_ty in ('P', 'T') or company.ebm_training_mode:
            return

        storable = self.lines.filtered(
            lambda l: l.product_id and l.product_id.is_storable and l.qty > 0
        )
        if not storable:
            return

        item_list = []
        for seq, line in enumerate(storable, start=1):
            tmpl = line.product_id.product_tmpl_id
            tax_ty = 'D' if not company.ebm_vat_registered else (tmpl.ebm_tax_ty_cd or 'B')
            tax_rt = self._get_pos_line_tax_rate(line, tax_ty)
            tax_rt_d = Decimal(str(tax_rt))
            qty = abs(line.qty)
            sply_r = _q(Decimal(str(line.price_unit)) * Decimal(str(qty)))
            discount_pct = Decimal(str(line.discount or 0.0))
            dc_r    = _q(Decimal(str(sply_r)) * discount_pct / Decimal('100')) if discount_pct else 0
            taxbl_r = _q(Decimal(str(sply_r)) - Decimal(str(dc_r)))
            if company.ebm_price_type == 'inclusive':
                tax_r = _q(Decimal(str(taxbl_r)) * tax_rt_d / (Decimal('100') + tax_rt_d)) if tax_rt else 0.0
                tot_r = taxbl_r
            else:
                tax_r = _q(Decimal(str(taxbl_r)) * tax_rt_d / Decimal('100'))
                tot_r = _q(Decimal(str(taxbl_r)) + Decimal(str(tax_r)))
            prc_r = _q(Decimal(str(sply_r)) / Decimal(str(qty))) if qty else 0
            item_list.append({
                'itemSeq': seq,
                'itemCd': (tmpl.ebm_item_cd or tmpl.default_code or f'PRD{tmpl.id}')[:20],
                'itemClsCd': tmpl.ebm_item_cls_cd or '5000000000',
                'itemNm': line.product_id.name,
                'bcd': (tmpl.ebm_bcd or line.product_id.barcode or '')[:20],
                'pkgUnitCd': tmpl.ebm_pkg_unit_cd or 'NT', 'pkg': 1,
                'qtyUnitCd': tmpl.ebm_qty_unit_cd or 'U',
                'qty': qty, 'prc': prc_r, 'splyAmt': sply_r, 'totDcAmt': dc_r,
                'taxblAmt': taxbl_r, 'taxTyCd': tax_ty, 'taxAmt': tax_r, 'totAmt': tot_r,
            })

        if not item_list:
            return

        tot_taxable = sum(i['taxblAmt'] for i in item_list)
        tot_tax = sum(i['taxAmt'] for i in item_list)
        cust_tin = ((self.partner_id.vat or '') if self.partner_id else '').strip()
        # Stock custTin must be a real 9-digit TIN or omitted — VSDC rejects
        # anything else (e.g. a phone number typed into the TIN field) with
        # [910] and the stock IO dead-letters.
        if not (len(cust_tin) == 9 and cust_tin.isdigit() and cust_tin != '999999999'):
            cust_tin = ''

        payload = {
            'sarNo': self.ebm_invoice_no or self.id,
            'orgSarNo': 0, 'regTyCd': 'M',
            'custNm': (self.partner_id.name or 'Walk-in') if self.partner_id else 'Walk-in',
            'custBhfId': '00', 'sarTyCd': '11',
            'ocrnDt': VSDCClient.format_date(self.date_order),
            'totItemCnt': len(item_list),
            'totTaxblAmt': round(tot_taxable, 2),
            'totTaxAmt': round(tot_tax, 2),
            'totAmt': round(sum(i['totAmt'] for i in item_list), 2),
            'remark': self.pos_reference or self.name or '',
            'regrId': (self._ebm_operator().login or 'system')[:20],
            'regrNm': (self._ebm_operator().name or 'System')[:20],
            'modrId': (self._ebm_operator().login or 'system')[:20],
            'modrNm': (self._ebm_operator().name or 'System')[:20],
            'itemList': item_list,
        }
        if cust_tin:
            payload['custTin'] = cust_tin

        queue_item = self.env['ebm.queue'].sudo().enqueue(
            operation='stock_io',
            ref=f'SyntheticIO:{self.pos_reference or self.name}',
            payload=payload,
            pos_order=self,
            company=company,
        )
        # Create ebm.stock.line records (one per storable product line)
        sl_vals = []
        for line in storable:
            sl_vals.append({
                'ref': f'SyntheticIO:{self.pos_reference or self.name}',
                'product_id': line.product_id.id,
                'qty': -abs(line.qty),   # outgoing = negative
                'sar_ty_cd': '11',
                'pos_order_id': self.id,
                'picking_id': self.picking_ids[:1].id if self.picking_ids else False,
                'company_id': company.id,
                'ebm_queue_id': queue_item.id,
            })
        if sl_vals:
            self.env['ebm.stock.line'].sudo().create(sl_vals)
        # Fire immediately; cron remains the fallback on failure.
        queue_item._try_dispatch_now()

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
        queued_payload = json.loads(queue_item.payload_json or '{}')
        queued_sales_ty = queued_payload.get('salesTyCd', 'N')
        current_sales_ty = order.ebm_sales_ty_cd or 'N'
        if queued_sales_ty != current_sales_ty:
            queue_item.write({'status': 'cancelled'})
            order.with_context(_bypass_ebm_counter_validation=True).write({'ebm_invoice_no': 0})
            order._enqueue_pos_to_ebm(force=True)
            queue_item = self.env['ebm.queue'].sudo().search([
                ('pos_order_id', '=', order.id),
                ('status', 'in', ['pending', 'retry']),
            ], limit=1, order='create_date desc')
            if not queue_item:
                return self._get_ebm_receipt_data(order)

        # ── Refund reason race correction ─────────────────────────────────────
        # Mirrors the sales-type correction above. The JS collects the refund
        # reason in afterOrderValidation (after sync_from_ui), so the initial
        # queue item may have been built with the default '04'. If the user
        # selected a different reason, cancel and re-enqueue with the real one.
        if order.amount_total < 0:
            queued_refund_reason = queued_payload.get('rfdRsnCd')
            current_refund_reason = order.ebm_refund_reason
            if queued_refund_reason != current_refund_reason:
                if queue_item:
                    queue_item.write({'status': 'cancelled'})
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

    # ── Receipt snapshot (freeze human-readable fields at signing) ───────────
    def _build_ebm_receipt_snapshot(self):
        """Capture mutable, human-readable receipt fields as they are NOW.
        Mirrors account.move._build_ebm_receipt_snapshot — see there for rationale.
        Amounts/dates/SDC fields are already immutable on the order."""
        self.ensure_one()
        co = self.company_id
        vat_reg = co.ebm_vat_registered
        lines = {}
        for line in self.lines:
            tmpl = line.product_id.product_tmpl_id
            lines[str(line.id)] = {
                'name':    line.product_id.name or '',
                'item_cd': tmpl.ebm_item_cd or line.product_id.default_code or '',
                'tax_ty':  (tmpl.ebm_tax_ty_cd or 'B') if vat_reg else 'D',
            }
        return {
            'company': {
                'name':   co._ebm_taxpayer_name(),
                'street': co.street or '',
                'city':   co.city or '',
                'zip':    co.zip or '',
                'phone':  co.phone or '',
                'email':  co.email or '',
                'vat':    co.vat or co.ebm_tin or '',
                'mrc':    co.ebm_mrc_no or '',
                'sdc_id': self.ebm_sdc_id or co.ebm_sdc_id or '',
                'cis':    co.ebm_cis_version or '3.0.0',
                'branch': co.ebm_branch_id or '00',
                'bottom_msg': co.ebm_receipt_bottom_msg or '',
            },
            'customer': {
                'name':  self.partner_id.name or '',
                'vat':   (self.partner_id.vat or '').strip(),
                'phone': self.partner_id.phone or '',
            },
            'lines': lines,
        }

    def _store_ebm_receipt_snapshot(self):
        """Freeze the snapshot once, at first signing."""
        for order in self:
            if order.ebm_receipt_snapshot or not order.ebm_rcpt_sign:
                continue
            order.sudo().write({
                'ebm_receipt_snapshot': json.dumps(order._build_ebm_receipt_snapshot()),
            })

    def _get_ebm_receipt_data(self, order):
        """Return the EBM receipt fields for a single POS order as a dict."""

        # Calculate QR string — use date_order (Kigali time) to match the displayed receipt date.
        import pytz as _pytz
        _rw = _pytz.timezone('Africa/Kigali')
        src_dt = order.date_order or order.create_date or fields.Datetime.now()
        local_dt = src_dt.astimezone(_rw)
        ddmmyyyy = local_dt.strftime('%d%m%Y')
        hhmmss   = local_dt.strftime('%H%M%S')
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
            'ebm_mrc_no':          order.company_id.ebm_mrc_no or '',
            'ebm_qr_url':          qr_content,
            'ebm_orig_rcpt_no':    order.ebm_orig_rcpt_no or '',
            'ebm_sales_ty_cd':     order.ebm_sales_ty_cd or 'N',
            'ebm_rcpt_ty':         'REFUND' if order.amount_total < 0 else 'SALE',
            'ebm_receipt_snapshot': order.ebm_receipt_snapshot or '',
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

    def action_print_electronic_journal(self):
        self.ensure_one()
        return self.env.ref('pellucid.action_report_ebm_ej_from_pos').report_action(self)

    def get_payload_data(self):
        """Return the EBM payload dict for Electronic Journal report.
        Mirrors the ebm.log method so the EJ template works from POS orders too."""
        self.ensure_one()
        import json
        payload = {}
        # Try to get from linked queue entry
        if self.ebm_queue_id and self.ebm_queue_id.payload_json:
            try:
                payload = json.loads(self.ebm_queue_id.payload_json)
            except Exception:
                pass
        # Fallback to linked log
        if not payload:
            log = self.env['ebm.log'].sudo().search([
                ('pos_order_id', '=', self.id),
                ('status', '=', 'success'),
            ], limit=1)
            if log and log.payload_json:
                try:
                    payload = json.loads(log.payload_json)
                except Exception:
                    pass
        return payload

    def get_ebm_company_view(self):
        """Return frozen company identity for EJ (mirrors ebm.log method)."""
        self.ensure_one()
        import json
        snap_json = self.ebm_receipt_snapshot or False
        if snap_json:
            try:
                co = json.loads(snap_json).get('company') or {}
                if co:
                    return co
            except Exception:
                pass
        c = self.company_id
        return {
            'name':   c.name or '',
            'vat':    c.vat or c.ebm_tin or '',
            'sdc_id': c.ebm_sdc_id or '',
            'mrc':    c.ebm_mrc_no or '',
            'branch': c.ebm_branch_id or '00',
            'cis':    c.ebm_cis_version or '3.0.0',
        }

    def get_formatted_vsdc_date(self):
        """Format VSDC date for EJ (mirrors ebm.log method)."""
        self.ensure_one()
        raw = (self.ebm_vsdc_rcpt_date or '').strip()
        if len(raw) == 14 and raw.isdigit():
            return f"{raw[6:8]}/{raw[4:6]}/{raw[0:4]} {raw[8:10]}:{raw[10:12]}:{raw[12:14]}"
        return raw or ''

    def get_local_datetime(self):
        """Return local time formatted for EJ (mirrors ebm.log method)."""
        self.ensure_one()
        import pytz
        _KIGALI = pytz.timezone('Africa/Kigali')
        dt = self.date_order or self.create_date or fields.Datetime.now()
        return dt.astimezone(_KIGALI).strftime('%d/%m/%Y %H:%M:%S')


