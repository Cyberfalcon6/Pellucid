# -*- coding: utf-8 -*-
import json
import logging
from decimal import Decimal, ROUND_HALF_UP
from odoo import api, fields, models, SUPERUSER_ID
from odoo.exceptions import UserError, RedirectWarning, ValidationError
from odoo.tools import html2plaintext
from ..vsdc_client import VSDCClient, EBM_RESPONSE_CODES, extract_duplicate_invoice_error

_CENTS = Decimal('0.01')

def _q(value):
    """Round to 2 decimal places with ROUND_HALF_UP; return float for JSON serialisation."""
    return float(Decimal(str(value)).quantize(_CENTS, rounding=ROUND_HALF_UP))

from ..tools import reraise_db_error
_logger = logging.getLogger(__name__)


def _schedule_postcommit_dispatch(env, queue_item_id, chain_stock_io_move_id=None, chain_sar_ty_cd=None):
    """Register a post-commit callback that dispatches a pending EBM queue item.

    Running after the outer transaction commits means the RRA network call is
    completely decoupled from Odoo accounting.  A failed dispatch leaves the
    queue item in retry for the cron — it can never roll back an already-posted
    invoice or cause a duplicate fiscal number if RRA already signed it.

    chain_stock_io_move_id / chain_sar_ty_cd: when set, _enqueue_purchase_stock_io
    is called on that move ONLY after the purchase item is confirmed sent by RRA,
    so the stock_io is never created for a purchase that ultimately failed.
    """
    registry = env.registry

    def _dispatch(qi_id=queue_item_id, mv_id=chain_stock_io_move_id,
                  sar=chain_sar_ty_cd, reg=registry):
        import time
        try:
            with reg.cursor() as new_cr:
                new_env = api.Environment(new_cr, SUPERUSER_ID, {})
                qi = new_env['ebm.queue'].browse(qi_id)
                if not qi.exists() or qi.status not in ('pending', 'retry'):
                    return
                for attempt in range(3):
                    try:
                        with new_cr.savepoint():
                            qi.write({'status': 'processing'})
                            qi._dispatch_item()
                        break  # Success, exit retry loop
                    except Exception as sp_err:
                        msg = str(sp_err).lower()
                        if 'serializ' in msg and attempt < 2:
                            backoff = 0.1 * (2 ** attempt)
                            _logger.warning(
                                'EBM post-commit: serialization error for queue item %s, retry %d/3 after %.1fs: %s',
                                qi_id, attempt + 1, backoff, sp_err
                            )
                            time.sleep(backoff)
                            try:
                                new_cr.rollback()
                            except Exception:
                                pass
                            continue
                        _logger.warning(
                            'EBM post-commit: savepoint failed for queue item %s (attempt %d/3): %s',
                            qi_id, attempt + 1, sp_err
                        )
                        break
                # Chain: only enqueue stock_io if purchase was confirmed sent by RRA
                if mv_id and sar:
                    qi.invalidate_recordset(['status'])
                    if qi.status == 'sent':
                        move = new_env['account.move'].browse(mv_id)
                        try:
                            move._enqueue_purchase_stock_io(sar)
                        except Exception as chain_err:
                            _logger.warning(
                                'EBM post-commit: stock_io chain failed for move %s: %s',
                                mv_id, chain_err,
                            )
        except Exception as e:
            _logger.warning(
                'EBM post-commit: dispatch failed for queue item %s: %s', queue_item_id, e
            )

    env.cr.postcommit.add(_dispatch)

# Mapping of internal key → RRA payment type code
PAYMENT_METHODS = {
    'cash': '01', 'credit': '02', 'cash_credit': '03',
    'bank_check': '04', 'card': '05', 'mobile_money': '06', 'other': '07',
}

# Human-readable selection for the UI (Align with Spec v1.0.5)
EBM_PAYMENT_SELECTION = [
    ('cash', '01 - CASH'),
    ('credit', '02 - CREDIT'),
    ('cash_credit', '03 - CASH/CREDIT'),
    ('bank_check', '04 - BANK CHECK'),
    ('card', '05 - DEBIT/CREDIT CARD'),
    ('mobile_money', '06 - MOBILE MONEY'),
    ('other', '07 - OTHER'),
]

# RRA tax type → default rate mapping (used as fallback)
EBM_TAX_RATES = {'A': 0, 'B': 18, 'C': 0, 'D': 0}

REFUND_REASON_CODES = [
    ('01', '01 - Missing Quantity'), ('02', '02 - Missing Item'),
    ('03', '03 - Damaged'), ('04', '04 - Wasted'),
    ('05', '05 - Raw Material Shortage'), ('06', '06 - Refund'),
    ('07', '07 - Wrong Customer TIN'), ('08', '08 - Wrong Customer name'),
    ('09', '09 - Wrong Amount/price'), ('10', '10 - Wrong Quantity'),
    ('11', '11 - Wrong Item(s)'), ('12', '12 - Wrong tax type'),
    ('13', '13 - Other reason'),
]


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    # ─── EBM: one product = one line ─────────────────────────────────────────
    # Mirrors sale.order.line: instant onchange warning in the form, hard
    # constraint on save. Customer invoices only — credit notes mirror their
    # original (which may predate the rule) and vendor docs don't print EBM
    # sales receipts.

    def _ebm_one_line_per_product_applies(self):
        self.ensure_one()
        move = self.move_id
        return (
            move.move_type == 'out_invoice'
            and move.company_id.ebm_enabled
            and self.product_id
            and self.display_type == 'product'
        )

    @api.onchange('product_id')
    def _onchange_ebm_duplicate_product(self):
        if not self._ebm_one_line_per_product_applies():
            return
        duplicate = self.move_id.invoice_line_ids.filtered(
            lambda l: l != self and l.display_type == 'product'
            and l.product_id == self.product_id
        )
        if duplicate:
            name = self.product_id.display_name
            self.product_id = False
            return {'warning': {
                'title': 'Product already on this invoice',
                'message': (
                    f'"{name}" is already on another line. EBM receipts must show '
                    'one line per product — increase the quantity on the existing '
                    'line instead of adding a new one.'
                ),
            }}

    @api.constrains('product_id', 'move_id')
    def _check_ebm_duplicate_product(self):
        for line in self:
            if not line._ebm_one_line_per_product_applies():
                continue
            duplicate = line.move_id.invoice_line_ids.filtered(
                lambda l: l != line and l.display_type == 'product'
                and l.product_id == line.product_id
            )
            if duplicate:
                raise ValidationError(
                    f'"{line.product_id.display_name}" appears on more than one line of '
                    f'{line.move_id.display_name}. EBM receipts must show one line per '
                    'product — increase the quantity on the existing line instead.'
                )


class AccountMove(models.Model):
    _inherit = 'account.move'

    ebm_company_initialized = fields.Boolean(
        related='company_id.ebm_initialized', store=False,
    )
    ebm_status = fields.Selection(
        selection=[
            ('not_required', 'Not Required'), ('pending', 'Pending'),
            ('queued', 'Queued'), ('sent', 'Sent to EBM'), ('error', 'Error'),
            ('pre_ebm', 'Pre-EBM (Not Sent)'),
        ],
        string='EBM Status', default='pending', copy=False, tracking=True,
    )
    ebm_last_error = fields.Text(
        string='EBM Queue Error',
        related='ebm_queue_id.last_error',
        readonly=True,
    )
    ebm_rcpt_no        = fields.Char(string='EBM Receipt No.',  readonly=True, copy=False)
    ebm_intrl_data     = fields.Char(string='EBM Internal Data',readonly=True, copy=False)
    ebm_rcpt_sign      = fields.Char(string='EBM Signature',    readonly=True, copy=False)
    ebm_vsdc_rcpt_date = fields.Char(string='VSDC Receipt Date',readonly=True, copy=False)
    ebm_confirm_datetime = fields.Datetime(string='EBM Confirm Date', readonly=True, copy=False)
    ebm_sdc_id         = fields.Char(string='EBM SDC ID',        readonly=True, copy=False)
    ebm_mrc_no         = fields.Char(string='EBM MRC No.',       readonly=True, copy=False)
    ebm_purchase_code  = fields.Char(string='EBM Purchase Code', copy=False, help='RRA Purchase Code provided by the B2B customer.')
    ebm_refund_reason  = fields.Selection(selection=REFUND_REASON_CODES, string='EBM Refund Reason')
    ebm_payment_method_id = fields.Many2one(
        'ebm.code', string='EBM Payment Method',
        domain="[('code_class','=','07')]",
    )
    ebm_payment_method = fields.Char(
        string='EBM Payment Method Code',
        compute='_compute_ebm_payment_method_cd',
        store=False,
    )
    def _default_ebm_sales_ty_cd(self):
        return self.env.company.ebm_default_sales_ty_cd or 'N'

    ebm_sales_ty_cd = fields.Selection([
        ('N', 'Normal'),
        ('P', 'Proforma'),
        ('T', 'Training'),
        ('C', 'Copy'),
    ], default=_default_ebm_sales_ty_cd, string='EBM Invoice Type', copy=False)
    ebm_is_prefiled = fields.Boolean(
        string='Pre-EBM Backfill', copy=False,
        help='This document predates EBM go-live and was already reported to RRA through '
             'whatever system was used before EBM. It will never be sent to RRA, and posting '
             'it never requires (or moves) stock — it exists in Odoo purely for accounting/audit '
             'continuity. Only selectable for documents dated before the company\'s EBM go-live '
             'date, and required for any document dated before it.',
    )
    ebm_company_lock_date = fields.Datetime(
        related='company_id.ebm_lock_date', string='Company EBM Go-Live', readonly=True,
    )
    ebm_queue_id = fields.Many2one('ebm.queue', string='EBM Queue Entry', readonly=True, copy=False)
    ebm_invoice_no = fields.Integer(string='EBM Invoice No.', readonly=True, copy=False, help='Numeric sequence sent to RRA/EBM.')
    ebm_stock_line_ids = fields.One2many('ebm.stock.line', 'move_id', string='EBM Stock Movements', readonly=True)
    ebm_stock_line_count = fields.Integer(compute='_compute_ebm_stock_line_count')
    ebm_print_count = fields.Integer(string='EBM Print Count', default=0, copy=False, readonly=True)
    ebm_first_sent_ref = fields.Char(
        string='First EBM Send', readonly=True, copy=False,
        help='Odoo invoice name recorded at the moment this document was first successfully sent to EBM. '
             'Write-once — never cleared — used to prevent duplicate submissions.',
    )
    ebm_qr_url = fields.Char(string='EBM QR URL', compute='_compute_ebm_qr', store=False)
    ebm_receipt_snapshot = fields.Text(
        string='EBM Receipt Snapshot', readonly=True, copy=False,
        help='Frozen JSON of the human-readable receipt fields (company, customer, '
             'product descriptions/tax letters) captured at signing time, so a '
             'reprint always reproduces the document as it was signed even if the '
             'underlying master data later changes.',
    )
    ebm_purchase_informal = fields.Boolean(
        string='Report as Informal Purchase', copy=False,
        help='Only relevant for vendor bills with no purchase-inbox link yet. Off (default): '
             'the vendor is treated as EBM-registered — physical stock updates normally, but '
             'nothing is sent to RRA now. RRA will be told about it exactly once, when this bill '
             'is later matched to the vendor\'s own purchase-inbox record. On: the vendor is '
             'genuinely informal (no TIN, RRA has no other way of ever learning about this stock) '
             '— sends saveStockItems(06) immediately, as before. Getting this backwards either '
             'way is not fatal: pick "Formal" (leave off) if unsure, since a purchase that never '
             'gets matched can still be sent informally later, but one sent informally can never '
             'be un-sent if the vendor turns out to also report it themselves.',
    )
    ebm_purchase_awaiting_match = fields.Boolean(
        string='Awaiting RRA Match', readonly=True, copy=False,
        help='True once this bill has posted as a Formal purchase but has not yet been matched '
             'to the vendor\'s own purchase-inbox record — physical stock has moved, but RRA has '
             'not been told about this delivery yet. Cleared the moment it is matched (EBM → '
             'Inbox → Match to Existing Purchase), which is also the moment RRA is actually told.',
    )

    @api.constrains('ebm_is_prefiled', 'invoice_date', 'date', 'company_id')
    def _check_ebm_is_prefiled_date(self):
        """The Pre-EBM Backfill flag is a compliance-sensitive escape hatch — it must never
        be usable to dodge RRA reporting on a document that's actually live. Only allow it
        for documents genuinely dated before the company's EBM go-live moment."""
        for move in self:
            if not move.ebm_is_prefiled:
                continue
            company = move.company_id
            if not company.ebm_lock_date:
                raise UserError(
                    f'Cannot mark this document as Pre-EBM Backfill: company "{company.name}" '
                    'has no recorded EBM go-live date yet.'
                )
            move_date = move.invoice_date or move.date
            if not move_date or move_date >= company.ebm_lock_date.date():
                raise UserError(
                    "'Pre-EBM Backfill' can only be used for documents dated before this "
                    f"company's EBM go-live date ({company.ebm_lock_date.date()}). "
                    "This document's date does not qualify — correct the date or untick the flag."
                )

    def _ebm_operator(self):
        """Return the human user to stamp on EBM payloads.

        self.env.user is OdooBot when a cron retry fires the dispatch, so we
        prefer the document's own responsible user over the current env user.
        """
        for u in (self.invoice_user_id, self.create_uid, self.env.user):
            if u and u.login and u.login != '__system__':
                return u
        return self.env.user

    @api.depends('ebm_rcpt_sign', 'ebm_intrl_data', 'ebm_rcpt_no', 'company_id.ebm_sdc_id', 'ebm_confirm_datetime', 'create_date')
    def _compute_ebm_qr(self):
        import pytz
        rw_tz = pytz.timezone('Africa/Kigali')
        for rec in self:
            if not rec.ebm_rcpt_sign:
                rec.ebm_qr_url = ''
                continue
            local_dt = (rec.ebm_confirm_datetime or rec.create_date or fields.Datetime.now()).astimezone(rw_tz)
            ddmmyyyy = local_dt.strftime('%d%m%Y')
            hhmmss = local_dt.strftime('%H%M%S')
            sdc_no = rec.company_id.ebm_sdc_id or ''
            rcpt_no = rec.ebm_rcpt_no or ''
            intrl = (rec.ebm_intrl_data or '').replace('-', '')
            sig = (rec.ebm_rcpt_sign or '').replace('-', '')
            rec.ebm_qr_url = f"{ddmmyyyy}%23{hhmmss}%23{sdc_no}%23{rcpt_no}%23{intrl}%23{sig}"

    def get_formatted_ebm_hash(self, hash_str):
        if not hash_str:
            return ''
        clean_str = hash_str.replace('-', '')
        return '-'.join(clean_str[i:i+4] for i in range(0, len(clean_str), 4))

    # ── Receipt snapshot (freeze human-readable fields at signing) ───────────
    def _build_ebm_receipt_snapshot(self):
        """Capture the mutable, human-readable receipt fields as they are NOW.

        Only master-data text is captured (company identity, customer identity,
        per-line product description/code/tax letter). Amounts, dates and the SDC
        signing fields are already immutable on the record, so they are not stored
        here. Keyed per line by id so the template can freeze names while still
        reading the (immutable) amounts from the line."""
        self.ensure_one()
        co = self.company_id
        vat_reg = co.ebm_vat_registered
        lines = {}
        for line in self.invoice_line_ids.filtered(lambda l: l.display_type == 'product'):
            tmpl = line.product_id.product_tmpl_id
            lines[str(line.id)] = {
                'name':    line.product_id.name or '',
                'item_cd': tmpl.ebm_item_cd or line.product_id.default_code or '',
                'tax_ty':  tmpl.ebm_tax_ty_cd or ('B' if vat_reg else 'D'),
            }
        return {
            'company': {
                'name':    co._ebm_taxpayer_name(),
                'street':  co.street or '',
                'city':    co.city or '',
                'zip':     co.zip or '',
                'phone':   co.phone or '',
                'email':   co.email or '',
                'vat':     co.vat or co.ebm_tin or '',
                'mrc':     co.ebm_mrc_no or '',
                'sdc_id':  self.ebm_sdc_id or co.ebm_sdc_id or '',
                'cis':     co.ebm_cis_version or '3.0.0',
                'branch':  co.ebm_branch_id or '00',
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
        """Freeze the snapshot once, at first signing. Never overwritten so the
        legal copy is stable across reprints."""
        for move in self:
            if move.ebm_receipt_snapshot:
                continue
            if not move.ebm_rcpt_sign:
                continue
            move.sudo().write({
                'ebm_receipt_snapshot': json.dumps(move._build_ebm_receipt_snapshot()),
            })

    def _get_ebm_receipt_view(self):
        """Return the frozen snapshot if the document is signed, else a live-built
        snapshot of the same shape. Templates read uniformly from this dict, so an
        unsigned/provisional document renders exactly as before."""
        self.ensure_one()
        if self.ebm_receipt_snapshot:
            try:
                return json.loads(self.ebm_receipt_snapshot)
            except Exception:
                pass
        return self._build_ebm_receipt_snapshot()

    def _compute_ebm_stock_line_count(self):
        for move in self:
            move.ebm_stock_line_count = len(move.ebm_stock_line_ids)

    def action_view_ebm_stock_lines(self):
        return {
            'type': 'ir.actions.act_window',
            'name': 'EBM Stock Movements',
            'res_model': 'ebm.stock.line',
            'view_mode': 'list,form',
            'domain': [('move_id', '=', self.id)],
        }

    def action_record_ebm_print(self):
        """Called from QWeb reports to track thermal receipt print counts.

        The first print of a freshly-signed document is the original receipt, not a
        copy. Only the 2nd+ print (ebm_print_count already > 0) is logged as a local
        Copy Sale/Refund event — for the X/Z report's CS/CR counts — via ebm.log.
        This never resubmits anything to RRA: a reprint reproduces the originally
        signed document as-is, it is not a new fiscal event.
        """
        for rec in self:
            if rec.state == 'posted':
                is_copy = rec.ebm_print_count > 0
                # Increment count using sudo to allow background updates during report rendering
                rec.sudo().write({'ebm_print_count': rec.ebm_print_count + 1})
                if is_copy:
                    self.env['ebm.log'].sudo().create_log(
                        company=rec.company_id,
                        operation='print',
                        status='success',
                        message=f'Local reprint #{rec.ebm_print_count} of {rec.name} (no RRA resubmission)',
                        move=rec,
                        receipt_type='CR' if rec.move_type == 'out_refund' else 'CS',
                    )
        return True

    def _is_ebm_b2b_customer(self):
        self.ensure_one()
        if not self.partner_id:
            return False
        # A sibling (same-TIN, different branch) is never a genuine B2B third party, no
        # matter how company-like or TIN-bearing the partner record looks — it's another
        # branch of this same taxpayer. Checked first: without this, the purchase-code
        # wizard demands a code for an internal transfer before action_post ever reaches
        # the sibling exemption further down, and posting never completes at all.
        if self.company_id._ebm_sibling_company(self.partner_id):
            return False
        vat = (self.partner_id.vat or '').strip()
        # B2B if explicitly a company, or if they have a valid 9-digit TIN that is not the B2C placeholder
        is_b2b = self.partner_id.is_company or (len(vat) == 9 and vat.isdigit())
        #Here I will need to add the logic to lookup the customer from RRA and if they are valid
        if vat == '999999999':
            is_b2b = False
        return is_b2b

    def _check_ebm_line_prices(self):
        """Validate product lines have a non-zero unit price (and quantity).

        Runs at the very start of action_post — before the purchase-code and
        sales-type wizards — so a zero-price/zero-qty error surfaces first
        instead of after the user has clicked through the dialogs.
        """
        for move in self:
            if move.move_type not in ('out_invoice', 'out_refund'):
                continue
            product_lines = move.invoice_line_ids.filtered(
                lambda l: l.product_id and l.display_type == 'product'
            )
            if not product_lines:
                raise UserError(
                    f"Cannot post invoice {move.name} — it has no product lines. "
                    "Every invoice must have at least one product with a quantity and price."
                )
            for line in product_lines:
                if not line.quantity:
                    raise UserError(
                        f"Product {line.product_id.name} has 0 quantity. "
                        "Set a valid quantity before posting. EBM does not accept zero-quantity lines."
                    )
                if not line.price_unit:
                    raise UserError(
                        f"Product {line.product_id.name} has a price of 0. "
                        "Set a valid price before posting. EBM does not accept zero-priced lines."
                    )

            # Validate EBM product classification codes BEFORE posting
            # (not after, so user gets immediate feedback on missing item class codes)
            if move.company_id.ebm_enabled:
                missing_cls = []
                for line in product_lines:
                    product = line.product_id.product_tmpl_id
                    if not product.ebm_item_cls_id:
                        missing_cls.append(product.name)
                if missing_cls:
                    raise UserError(
                        'The following products are missing their EBM Item Class Code (ebm_item_cls_cd). '
                        'Please configure it on each product before posting the invoice:\n\n'
                        + '\n'.join(f'  • {name}' for name in missing_cls)
                    )

    def _check_ebm_stock_availability(self):
        for move in self:
            if move.move_type != 'out_invoice' or move.company_id.ebm_training_mode or move.ebm_sales_ty_cd in ('T', 'P'):
                continue
            required_qty = {}
            for line in move.invoice_line_ids.filtered(
                    lambda l: l.product_id and l.display_type == 'product' and l.product_id.is_storable):
                required_qty[line.product_id.id] = required_qty.get(line.product_id.id, 0.0) + line.quantity
            insufficient = []
            for product_id, qty in required_qty.items():
                product = self.env['product.product'].browse(product_id)
                if qty > product.qty_available:
                    insufficient.append(
                        f"  • {product.display_name}: {product.qty_available} available, {qty} required"
                    )
            if insufficient:
                raise UserError(
                    "Cannot post invoice due to insufficient stock:\n\n"
                    + "\n".join(insufficient)
                )

    def _check_vsdc_reachable(self):
        """Raise UserError if the VSDC is not reachable for this company."""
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

    def _pos_source_order(self):
        """Return the POS order that generated this invoice, or an empty recordset."""
        return self.env['pos.order'].sudo().search([('account_move', '=', self.id)], limit=1)

    def _ebm_is_fiscal_sale(self):
        """True when this customer document counts as a REAL fiscal sale toward RRA.

        Training ('T') and Proforma ('P') documents are signed by the VSDC but fire
        no stockIO/stockMaster (see _enqueue_synthetic_stock_io), so RRA's stock
        ledger never moves. Local stock must mirror that: a non-fiscal document
        must never auto-validate a delivery, create a return, or satisfy the
        delivery gate — stockIO and the local stock movement are one transaction.
        Company training mode makes every send training-typed, hence non-fiscal.
        """
        self.ensure_one()
        return ((self.ebm_sales_ty_cd or 'N') not in ('P', 'T')
                and not self.company_id.ebm_training_mode)

    def action_post(self):
        for move in self:
            if move.move_type == 'entry':
                continue
            company = move.company_id
            # Two-way EBM go-live gate: a document dated before go-live MUST be marked
            # Pre-EBM Backfill to post (it wasn't handled by this EBM setup at all), and
            # one dated on/after go-live can NEVER be marked Pre-EBM Backfill (closes the
            # loophole of ticking the box on a live sale to dodge RRA reporting — the
            # _check_ebm_is_prefiled_date constraint enforces that direction).
            if (company.ebm_enabled and company.ebm_lock_date
                    and move.move_type in ('out_invoice', 'out_refund', 'in_invoice', 'in_refund')):
                move_date = move.invoice_date or move.date
                if move_date and move_date < company.ebm_lock_date.date() and not move.ebm_is_prefiled:
                    raise UserError(
                        f"Cannot post {move.name or 'this document'}: its date ({move_date}) is "
                        f"before this company's EBM go-live ({company.ebm_lock_date.date()}).\n\n"
                        "If this is a historical record already reported to RRA through the "
                        "previous system, tick 'Pre-EBM Backfill'. Otherwise correct the date."
                    )
                if move.reversed_entry_id and move.reversed_entry_id.ebm_is_prefiled and not move.ebm_is_prefiled:
                    raise UserError(
                        f"Cannot post this credit note: it reverses {move.reversed_entry_id.name}, "
                        "which is marked Pre-EBM Backfill (never sent to RRA, no EBM invoice number "
                        "assigned). RRA has no original receipt to link this refund to, so it can't "
                        "be sent either — tick 'Pre-EBM Backfill' on this credit note too."
                    )
            # Validate prices/quantities FIRST — before any EBM wizard pops up.
            if company.ebm_enabled and move.move_type in ('out_invoice', 'out_refund') and not move.ebm_is_prefiled:
                move._check_ebm_line_prices()
            # Check purchase code BEFORE skipping POS invoices (B2B customers need it regardless of source)
            if company.ebm_enabled and move.move_type in ('out_invoice', 'out_refund') and not move.ebm_is_prefiled:
                if move._is_ebm_b2b_customer() and not move.ebm_purchase_code:
                    return {
                        'name': 'EBM Purchase Code Required',
                        'type': 'ir.actions.act_window',
                        'res_model': 'ebm.purchase.code.wizard',
                        'view_mode': 'form',
                        'target': 'new',
                        'context': {'default_move_id': move.id},
                    }
            # POS-generated invoices skip other EBM checks — the POS flow already ran them
            if move.move_type in ('out_invoice', 'out_refund') and move._pos_source_order():
                continue
            # Block standalone invoices for storable products with no SO link.
            # Without a Sales Order there is no delivery to decrement Odoo stock, so
            # the synthetic stockIO we'd send to RRA would create a permanent divergence
            # between RRA records and Odoo inventory.
            if (company.ebm_enabled and company.ebm_initialized
                    and move.move_type == 'out_invoice'
                    and not company.ebm_training_mode
                    and not move.ebm_is_prefiled
                    and (move.ebm_sales_ty_cd or 'N') not in ('T', 'P')):
                storable_lines = move.invoice_line_ids.filtered(
                    lambda l: l.product_id and l.display_type == 'product' and l.product_id.is_storable
                )
                if storable_lines and not any(l.sale_line_ids for l in storable_lines):
                    raise UserError(
                        "Cannot post this invoice: it contains storable products but has no linked "
                        "Sales Order.\n\nWithout a Sales Order there is no delivery to decrement "
                        "Odoo stock, which would create a mismatch between RRA stock records and "
                        "your actual Odoo inventory.\n\n"
                        "Create the invoice from a Sales Order (Sales → Orders → Create Invoice) instead."
                    )
            # Block standalone vendor bills for storable products with no PO link —
            # the purchase-side mirror of the sales gate above. Posting such a bill
            # fires an informal stockIO(06) + stockMaster at RRA (their ledger gains
            # the quantity) while no receipt ever moves Odoo stock: a permanent
            # divergence. The PO flow keeps both sides in sync — the bill fires the
            # stockIO and the PO's receipt is auto-validated when RRA confirms it.
            # A plain PO with no RRA-inbox link routes as informal ('06'), so this
            # covers informal suppliers too.
            # Deliberately NOT gated: in_refund (posting a vendor credit note sends
            # nothing to RRA — no stock chain — and blocking would prevent reversing
            # pre-gate bills that already diverged), services-only bills (stockIO
            # no-ops without storable lines), training mode and Pre-EBM Backfill
            # (mirroring the sales gate; prefiled bills never reach the stockIO code).
            if (company.ebm_enabled and company.ebm_initialized
                    and move.move_type == 'in_invoice'
                    and not company.ebm_training_mode
                    and not move.ebm_is_prefiled):
                storable_bill_lines = move.invoice_line_ids.filtered(
                    lambda l: l.product_id and l.display_type == 'product' and l.product_id.is_storable
                )
                if storable_bill_lines and not any(l.purchase_line_id for l in storable_bill_lines):
                    raise UserError(
                        "Cannot post this vendor bill: it contains storable products but has no "
                        "linked Purchase Order.\n\nPosting it would report a stock movement to RRA "
                        "with no matching stock receipt in Odoo, permanently diverging RRA's stock "
                        "ledger from your actual inventory.\n\n"
                        "Start from a Purchase Order instead, then create the bill from it:\n"
                        "  • RRA-registered supplier: fetch the purchase from the EBM Inbox "
                        "(EBM → Inbox) and use Receive & Match.\n"
                        "  • Your own harvest: create a normal "
                        "Purchase Order (Purchase → Orders → New) — no RRA inbox link is needed. "

                    )
                # Block bills whose linked PO cannot actually receive stock. Posting fires
                # the stockIO immediately, but the receipt (which keeps Odoo's physical
                # stock in step with RRA's ledger) can only be auto-validated afterwards —
                # if the PO was never confirmed, or its receipt was already cancelled,
                # that auto-validate silently no-ops and RRA permanently believes it has
                # stock Odoo never received. See _auto_validate_purchase_receipt.
                po_problems = []
                seen_po_ids = set()
                for line in storable_bill_lines.filtered(lambda l: l.purchase_line_id):
                    po = line.purchase_line_id.order_id
                    if po.id in seen_po_ids:
                        continue
                    seen_po_ids.add(po.id)
                    if po.state != 'purchase':
                        po_problems.append(f'  • {po.name}: not confirmed (status: {po.state})')
                        continue
                    incoming = po.picking_ids.filtered(lambda p: p.picking_type_code == 'incoming')
                    if not incoming.filtered(lambda p: p.state != 'cancel'):
                        po_problems.append(f'  • {po.name}: its receipt has been cancelled')
                if po_problems:
                    raise UserError(
                        "Cannot post this vendor bill: the linked Purchase Order cannot receive "
                        "stock, so RRA's ledger would gain this quantity with no matching Odoo "
                        "receipt — a permanent, unrecoverable divergence.\n\n"
                        + '\n'.join(po_problems)
                        + "\n\nConfirm the Purchase Order and make sure it has an active "
                        "(non-cancelled) receipt before posting this bill."
                    )
                # Every purchased item must be EBM-registered (saveItems) BEFORE the bill
                # posts. Downstream, _enqueue_purchase_stock_io silently drops unregistered
                # lines from the stockIO — the bill posts cleanly, RRA never learns of the
                # stock-in, and the PO receipt is never auto-validated (it waits on a stockIO
                # confirmation that will never come). Blocking here also transitively blocks
                # receiving: the receipt gate in stock_picking._action_done requires a posted
                # bill, so an unregistered item can't enter stock through any path.
                EbmProductCompany = self.env['ebm.product.company'].sudo()
                unregistered = [
                    line.product_id.name
                    for line in move.invoice_line_ids.filtered(
                        lambda l: l.product_id and l.display_type == 'product'
                        and not EbmProductCompany._is_registered(l.product_id.product_tmpl_id, company)
                    )
                ]
                if unregistered:
                    raise UserError(
                        "Cannot post this vendor bill: the following products are not "
                        "EBM-registered with RRA:\n\n"
                        + '\n'.join(f'  • {name}' for name in dict.fromkeys(unregistered))
                        + "\n\nRegister each product first (product form → 'Register EBM Item'), "
                        "then post the bill again."
                    )
            if (company.ebm_enabled and company.ebm_initialized and not move.ebm_is_prefiled
                    and move.move_type in ('out_invoice', 'out_refund', 'in_invoice', 'in_refund')):
                move._check_vsdc_reachable()
            if company.ebm_enabled and company.ebm_initialized and not move.ebm_is_prefiled:
                move._check_ebm_stock_availability()

        res = super().action_post()
        # Flush the ORM so that account.move.name (sequence) is assigned in the DB
        # before any EBM enqueue reads self.name.  Without this, name is still '' / False
        # because Odoo 17+ defers the sequence INSERT until the first DB flush.
        self.env['account.move'].flush_model(['name', 'state'])
        now = fields.Datetime.now()
        for move in self:
            if move.state == 'posted' and not move.ebm_confirm_datetime:
                move.ebm_confirm_datetime = now
        for move in self:
            if move.move_type == 'entry':
                continue
            company = move.company_id
            if company.ebm_enabled and company.ebm_initialized:
                # Pre-EBM backfill: never sent to RRA, regardless of move type. No queue
                # item, no stockIO — this document exists in Odoo purely for audit continuity.
                if move.ebm_is_prefiled:
                    move.write({'ebm_status': 'pre_ebm'})
                    continue
                # Same-TIN inter-branch transfer (Odoo's Inter-Company Rules SO/PO): the
                # "customer" is really another branch of this same taxpayer, not a genuine
                # third party — RRA has no concept of a sale between siblings, and reporting
                # one as saveSales would tell RRA a fictitious commercial sale happened for
                # what is purely an internal stock reallocation. This invoice may still exist
                # (needed to keep each branch's own books/inventory valuation accurate — see
                # res.company._ebm_sibling_company), it just never reaches RRA. Checked before
                # _enqueue_to_ebm() is ever called, not inside it, so a sibling invoice never
                # consumes an EBM invoice-number counter either — one that's never assigned
                # can't leave a gap for RRA to flag as a missing invoice.
                if (move.move_type in ('out_invoice', 'out_refund')
                        and company._ebm_sibling_company(move.partner_id)):
                    move.write({'ebm_status': 'not_required'})
                    continue
                # Invoices born from a POS order must not be re-submitted — the POS order was
                # already signed. Set ebm_first_sent_ref so the manual button is also blocked.
                if move.move_type in ('out_invoice', 'out_refund'):
                    pos_src = move._pos_source_order()
                    if pos_src:
                        move.write({
                            'ebm_status': 'not_required',
                            'ebm_first_sent_ref': pos_src.pos_reference or pos_src.name,
                        })
                        continue
                if move.move_type in ('out_invoice', 'out_refund') and company.ebm_auto_submit_sales:
                    if move.move_type == 'out_invoice' and not company.ebm_vat_registered:
                        non_d_lines = [
                            inv_line.product_id.display_name
                            for inv_line in move.invoice_line_ids
                            if inv_line.product_id and inv_line.display_type == 'product'
                            and inv_line.product_id.ebm_effective_tax_ty_cd != 'D'
                        ]
                        if non_d_lines:
                            raise UserError(
                                "Your company is not VAT registered. Only Type D (Non-Taxable) products can be sold.\n\n"
                                "The following products have a non-D tax type:\n"
                                + "\n".join(f"  • {name}" for name in non_d_lines)
                            )
                if move.move_type == 'out_invoice' and company.ebm_ask_sales_ty_before_submit:
                        action = self.env.ref('pellucid.action_ebm_sales_type_wizard').read()[0]
                        action['context'] = {
                            'default_move_id': move.id,
                            'default_ebm_sales_ty_cd': move.ebm_sales_ty_cd or company.ebm_default_sales_ty_cd or 'N',
                        }
                        return action
                # Only customer invoices and refunds go through the saveSales endpoint.
                # Vendor bills trigger savePurchases + stockIO at bill confirmation (fiscal event).
                # Physical receipt is Odoo-only and never pings VSDC.
                if move.move_type in ('out_invoice', 'out_refund'):
                    queue_item = move._enqueue_to_ebm()
                    if queue_item:
                        # Dispatch synchronously and wait for the response: a terminal
                        # purchase-code rejection (881-884) raises a UserError here, which
                        # rolls back this entire action_post() — including the journal
                        # entry and the invoice-number counter (plain UPDATE on the same
                        # cursor, so it reverts too, leaving no gap). The move stays in
                        # draft, so the next Confirm click re-opens the purchase-code
                        # wizard because the field is empty again.
                        # Any other failure (VSDC offline, transient error) is NOT raised
                        # by _dispatch_item — it just marks the item failed for the cron,
                        # so a connectivity blip never blocks a legitimate sale.
                        queue_item.write({'status': 'processing'})
                        queue_item._dispatch_item(raise_user_errors=True)
                        # A duplicate-invoice-number rejection (924) does NOT raise above —
                        # by this point the move is already posted (super().action_post()
                        # already ran), so there's nothing left to roll back. Offer an
                        # interactive recovery instead of leaving it as a silent dead queue
                        # item: a wizard to release the stale number and resubmit.
                        dup_code = extract_duplicate_invoice_error(queue_item.last_error or '')
                        if dup_code:
                            reason = EBM_RESPONSE_CODES.get(dup_code, 'Duplicate invoice number rejected by RRA')
                            return {
                                'name': 'EBM Invoice Number Conflict',
                                'type': 'ir.actions.act_window',
                                'res_model': 'ebm.invoice.number.conflict.wizard',
                                'view_mode': 'form',
                                'target': 'new',
                                'context': {
                                    'default_move_id': move.id,
                                    'default_reason': f'[{dup_code}] {reason}',
                                },
                            }
                elif move.move_type == 'in_invoice' and move.state == 'posted':
                    move._trigger_purchase_ebm(company)
        return res

    def action_send_to_ebm(self):
        for move in self:
            if move.move_type == 'entry':
                raise UserError('EBM does not apply to journal entries.')
            if move.ebm_status == 'sent':
                return {
                    'type': 'ir.actions.client',
                    'tag': 'display_notification',
                    'params': {
                        'title': 'Already Sent to EBM',
                        'message': f'Invoice {move.name} has already been signed by the VSDC. To reverse it, issue a Credit Note instead.',
                        'type': 'warning',
                        'sticky': False,
                    },
                }
            if move.ebm_is_prefiled:
                raise UserError(
                    f"{move.name or 'This document'} is marked Pre-EBM Backfill — it predates "
                    "EBM go-live and was already reported to RRA through the previous system. "
                    "It cannot be sent to RRA now."
                )
            if not move.company_id.ebm_initialized:
                raise UserError('EBM is not initialized for this company.')
            move._check_vsdc_reachable()
            # Vendor bills go through the purchase (savePurchases) endpoint with immediate dispatch
            # so the receipt gate (ebm_status == 'sent') can resolve without waiting for cron.
            if move.move_type in ('in_invoice', 'in_refund'):
                move.action_confirm_ebm_purchase()
                queue = move.ebm_queue_id
                if queue and queue.status == 'queued':
                    queue.write({'status': 'processing'})
                    queue._dispatch_item(raise_user_errors=True)
                continue
            # Type D (Non-Taxable) cannot be mixed with other tax types on the same invoice
            tax_types = set()
            for line in move.invoice_line_ids.filtered(lambda l: l.product_id and l.display_type == 'product'):
                default_ty = 'B' if move.company_id.ebm_vat_registered else 'D'
                tax_types.add(line.product_id.product_tmpl_id.ebm_tax_ty_cd or default_ty)
            if 'D' in tax_types and len(tax_types) > 1:
                raise UserError(
                    "Type D (Non-Taxable) items cannot be mixed with other tax types (A, B, C) "
                    "on the same invoice. Please create a separate invoice for Type D items."
                )
            move._enqueue_to_ebm(force=True)

    def _enqueue_to_ebm(self, force=False, proforma=False):
        self.ensure_one()
        if self.move_type == 'entry':
            return
        if self.move_type in ('in_invoice', 'in_refund'):
            raise UserError(
                f"Invoice {self.name} is a vendor bill and cannot be submitted via the sales endpoint. "
                "Purchases are pull-only from the RRA inbox — stock IO fires automatically "
                "when the inbox-linked delivery is validated."
            )
        if self.ebm_is_prefiled:
            raise UserError(
                f"{self.name or 'This document'} is marked Pre-EBM Backfill and cannot be sent to RRA."
            )
        # Load-bearing guard, not just belt-and-suspenders: this is the actual assignment
        # site for the EBM invoice-number counter a few lines below. Checked here, not only
        # in action_post's loop, so every caller — auto-submit on post, the manual "Send to
        # EBM" button, the proforma action — is blocked before it can ever reach that
        # assignment, regardless of which one a future change might add or forget to guard.
        if self.move_type in ('out_invoice', 'out_refund') and self.company_id._ebm_sibling_company(self.partner_id):
            raise UserError(
                f"{self.name or 'This document'} is billed to a sibling branch (same RRA TIN, "
                "different company) and cannot be sent to RRA — an inter-branch transfer is not "
                "a commercial sale. It's reported to RRA through the delivery/receipt instead."
            )
        if self.ebm_first_sent_ref:
            raise UserError(
                f"Invoice {self.name} was already sent to EBM "
                f"(first recorded as '{self.ebm_first_sent_ref}'). "
                "A duplicate submission is not allowed. Contact your system administrator if a re-submission is truly required."
            )
        if not force and self.ebm_status in ('queued', 'sent'):
            return
        company = self.company_id

        # Validate MRC is configured — every invoice must have an MRC
        if not company.ebm_mrc_no:
            raise UserError(
                f'Company "{company.name}" does not have an MRC (Machine Registration Code) configured. '
                'Please set the MRC in the company settings before submitting invoices to EBM.'
            )

        # Validate that invoice has at least one product line
        product_lines = self.invoice_line_ids.filtered(
            lambda l: l.product_id and l.display_type == 'product'
        )
        if not product_lines:
            raise UserError(
                f"Cannot send invoice {self.name} to EBM — it has no product lines. "
                "Every invoice must have at least one product with a quantity and price."
            )

        # EBM receipts must show one line per product. This sits in the common funnel
        # so it guards every sales path: auto-submit on post, the manual Send button,
        # and proformas. During action_post the raise rolls the whole posting back,
        # so the invoice stays in draft for the user to combine the lines. Credit
        # notes are exempt — they mirror the original invoice, which may predate
        # this rule.
        if self.move_type == 'out_invoice':
            seen, repeated = set(), []
            for line in product_lines:
                if line.product_id.id in seen:
                    repeated.append(line.product_id.display_name)
                seen.add(line.product_id.id)
            if repeated:
                raise UserError(
                    f"Cannot send invoice {self.name} to EBM — the following product(s) "
                    "appear on more than one line:\n\n"
                    + "\n".join(f"  • {name}" for name in sorted(set(repeated)))
                    + "\n\nEBM receipts must show one line per product. Combine them "
                    "into a single line (adjust the quantity) and confirm again."
                )

        if not self.ebm_invoice_no:
            sales_ty = self.ebm_sales_ty_cd or company.ebm_default_sales_ty_cd or 'N'
            is_refund = self.move_type in ('out_refund', 'in_refund')
            if sales_ty == 'T' or company.ebm_training_mode:
                counter = 'last_train_invc_no'
            elif (sales_ty == 'P') and not is_refund:
                counter = 'last_profrm_invc_no'
            elif sales_ty == 'C' and not is_refund:
                counter = 'last_copy_invc_no'
            else:
                counter = 'last_sale_invc_no'
            self.ebm_invoice_no = company._next_ebm_counter(counter)

        # RRA §7.30: Block receipt if stock is insufficient for inventory-tracked products
        # Training mode / training-type invoices are test transactions — skip the stock gate.
        is_training = self.company_id.ebm_training_mode or (self.ebm_sales_ty_cd or '') in ('T', 'P')
        if self.move_type == 'out_invoice' and not is_training:
            required_qty = {}
            for line in self.invoice_line_ids.filtered(
                    lambda l: l.product_id and l.display_type == 'product' and l.product_id.is_storable):
                required_qty[line.product_id.id] = required_qty.get(line.product_id.id, 0.0) + line.quantity
            for product_id, qty in required_qty.items():
                product = self.env['product.product'].browse(product_id)
                if qty > product.qty_available:
                    raise UserError(
                        f"Cannot issue EBM receipt: '{product.display_name}' has insufficient stock "
                        f"({product.qty_available} available, {qty} required)."
                    )

        # Validate that all products have EBM classification codes before queuing.
        # Empty itemClsCd causes the VSDC bridge to crash with a garbled response.
        missing_cls = []
        for line in self.invoice_line_ids.filtered(
                lambda l: l.product_id and l.display_type == 'product'):
            product = line.product_id.product_tmpl_id
            if not product.ebm_item_cls_id:
                missing_cls.append(product.name)
            elif not self.env['ebm.product.company'].sudo()._is_registered(product, company):
                try:
                    product.sudo()._register_single_item(company)
                except Exception as e:
                    _logger.warning('Auto-register failed for %s: %s', product.name, e)

        if missing_cls:
            raise UserError(
                'The following products are missing their EBM Item Class Code (ebm_item_cls_cd). '
                'Please set it on each product before submitting to EBM:\n\n'
                + '\n'.join(f'  • {name}' for name in missing_cls)
            )

        payload = self._build_sale_payload(proforma=proforma)
        
        if proforma:
            operation = 'proforma'
        elif self.move_type == 'out_refund':
            operation = 'refund'
        else:
            operation = 'sale_invoice'

        # Fix H-10: Cancel old queue entries instead of deleting (preserve audit trail)
        old = self.env['ebm.queue'].sudo().search([
            ('move_id', '=', self.id), ('status', 'in', ['dead', 'retry', 'pending'])
        ])
        if old:
            old.write({'status': 'cancelled'})

        queue_item = self.env['ebm.queue'].sudo().enqueue(
            operation=operation, ref=self.name,
            payload=payload, move=self, company=company,
        )
        self.write({
            'ebm_status': 'queued',
            'ebm_queue_id': queue_item.id,
            'ebm_mrc_no': company.ebm_mrc_no or '',
        })
        return queue_item

    @api.depends('ebm_payment_method_id', 'ebm_payment_method_id.code')
    def _compute_ebm_payment_method_cd(self):
        for rec in self:
            rec.ebm_payment_method = rec.ebm_payment_method_id.code if rec.ebm_payment_method_id else ''

    def action_release_ebm_invoice_no(self):
        """Clear the stored EBM invoice number so the next send assigns a fresh one.

        Only allowed when the invoice is in error state — a successfully sent
        invoice must never have its number recycled.
        """
        self.ensure_one()
        if self.ebm_status == 'sent':
            raise UserError('Cannot release the invoice number of an already-sent EBM invoice.')
        self.write({'ebm_invoice_no': 0})

    def action_send_proforma_to_ebm(self):
        self.ensure_one()
        if self.state != 'draft':
            raise UserError('Proforma can only be sent for Draft invoices.')
        if not self.company_id.ebm_initialized:
            raise UserError('EBM is not initialized.')
        self._enqueue_to_ebm(force=True, proforma=True)

    @staticmethod
    def _compute_line_tax_amt(line, taxable_amt):
        """Compute tax amount from actual tax objects on the invoice line."""
        if line.tax_ids:
            return sum(t.amount / 100.0 * taxable_amt for t in line.tax_ids)
        return 0.0

    def _build_sale_payload(self, is_refund=False, proforma=False):
        is_refund = self.move_type in ('out_refund', 'in_refund')
        item_list = []
        tax_totals = {'A': Decimal('0'), 'B': Decimal('0'), 'C': Decimal('0'), 'D': Decimal('0')}
        taxable_totals = {'A': Decimal('0'), 'B': Decimal('0'), 'C': Decimal('0'), 'D': Decimal('0')}

        for seq, line in enumerate(self.invoice_line_ids.filtered(
                lambda l: l.product_id and l.display_type == 'product'), start=1):
            tmpl = line.product_id.product_tmpl_id
            tax_ty = tmpl.ebm_effective_tax_ty_cd
            if not line.quantity:
                raise UserError(f"Product {line.product_id.name} has 0 quantity. Cannot send to EBM. You can reset the invoice to draft and set quantity")
            if not line.price_unit:
                raise UserError(f"Product {line.product_id.name} has a price of 0. Cannot send to EBM. Reset the invoice to draft and set a valid price.")
            qty = Decimal(str(line.quantity))
            # Use EBM tax rate, not the Odoo line tax — A/C/D are always 0%, B is 18%
            ebm_rate = EBM_TAX_RATES.get(tax_ty, 0)
            ebm_rate_d = Decimal(str(ebm_rate))
            discount_pct = line.discount if hasattr(line, 'discount') and line.discount else 0.0
            discount_pct_d = Decimal(str(discount_pct))
            price_unit_d = Decimal(str(line.price_unit))

            # splyAmt = gross (price × qty); dcAmt = discount; taxblAmt = splyAmt - dcAmt.
            # This satisfies the EBM invariant and gives RRA the full discount breakdown.
            prc_r   = _q(price_unit_d)
            sply_r  = _q(price_unit_d * qty)
            dc_r    = _q(Decimal(str(sply_r)) * discount_pct_d / Decimal('100'))
            taxbl_r = _q(Decimal(str(sply_r)) - Decimal(str(dc_r)))

            if self.company_id.ebm_price_type == 'inclusive':
                tax_r = _q(Decimal(str(taxbl_r)) * ebm_rate_d / (Decimal('100') + ebm_rate_d)) if ebm_rate else 0.0
                tot_r = taxbl_r
            else:
                # taxbl_r already computed from price_unit × qty − discount above
                tax_r = _q(Decimal(str(taxbl_r)) * ebm_rate_d / Decimal('100'))
                tot_r = _q(Decimal(str(taxbl_r)) + Decimal(str(tax_r)))

            item_cd_val = tmpl.ebm_item_cd or tmpl.default_code or f"PRD{tmpl.id}"

            item_list.append({
                'itemSeq': seq,
                'itemCd': item_cd_val[:20],
                'itemClsCd': tmpl.ebm_item_cls_cd or '',
                'itemNm': line.product_id.name,
                'bcd': (tmpl.ebm_bcd or line.product_id.barcode or '')[:20],
                'pkgUnitCd': tmpl.ebm_pkg_unit_cd or 'NT',
                'pkg': 1,
                'qtyUnitCd': tmpl.ebm_qty_unit_cd or 'U',
                'qty': line.quantity,
                'prc': prc_r,
                'splyAmt': sply_r,
                'dcRt': discount_pct,
                'dcAmt': dc_r,
                'taxblAmt': taxbl_r,
                'taxTyCd': tax_ty,
                'taxAmt': tax_r,
                'totAmt': tot_r,
                'itemExprDt': '',
            })
            # Header totals must be sums of rounded item values
            tax_totals[tax_ty] += Decimal(str(tax_r))
            taxable_totals[tax_ty] += Decimal(str(taxbl_r))

        # orgInvcNo must be the CIS invoice number of the original invoice, not the Odoo DB id
        org_invc_no = 0
        if is_refund and self.reversed_entry_id:
            org_invc_no = self.reversed_entry_id.ebm_invoice_no or 0
        elif self.ref and self.ref.isdigit():
            org_invc_no = int(self.ref)

        # Fix H-6: Strip HTML from narration field
        remark = html2plaintext(self.narration or '') if self.narration else ''

        # RRA Pattern: Header totAmt is the sum of item totAmts
        h_tot_amt = sum(Decimal(str(i['totAmt']))   for i in item_list)
        h_taxable = sum(Decimal(str(i['taxblAmt'])) for i in item_list)
        h_tax     = sum(Decimal(str(i['taxAmt']))   for i in item_list)

        # Transaction type logic
        # Valid rcptTyCd values: 'S' (Sale) and 'R' (Refund) only.
        # Proforma and Training are expressed via salesTyCd ('P'/'T'); rcptTyCd stays 'S'.
        sales_ty = 'N'
        rcpt_ty = 'S'
        status_cd = '02'

        if is_refund:
            original = self.reversed_entry_id
            sales_ty = (original.ebm_sales_ty_cd if original else None) or self.ebm_sales_ty_cd or 'N'
            rcpt_ty = 'R'
            status_cd = '05'
        elif proforma:
            sales_ty = 'P'
            rcpt_ty = 'S'
            status_cd = '01'
        elif self.company_id.ebm_training_mode:
            sales_ty = 'T'
            rcpt_ty = 'S'
            status_cd = '02'
        else:
            sales_ty = self.ebm_sales_ty_cd or 'N'
            if sales_ty == 'P':
                rcpt_ty = 'S'
                status_cd = '01'
            elif sales_ty == 'T':
                rcpt_ty = 'S'

        # Payment method logic
        pmt_ty = self.ebm_payment_method or '01'
        
        # prcOrdCd: mandatory for business customers, null for individuals (per RRA spec)
        is_business = self.partner_id.is_company if self.partner_id else False
        if is_business and self.ebm_purchase_code:
            prc_ord_cd = self.ebm_purchase_code.replace('/', '').replace('-', '').strip()[:6].ljust(6, '0')
        else:
            prc_ord_cd = None

        payload = {
            'taxprNm': self.company_id._ebm_taxpayer_name(),
            'invcNo': self.ebm_invoice_no,
            'orgInvcNo': org_invc_no,
            'cfmDt': VSDCClient.now_dt(),
            'salesDt': VSDCClient.format_date(self.invoice_date or self.date),
            'stockRlsDt': VSDCClient.now_dt(),
            'salesSttsCd': status_cd,
            'rcptTyCd': rcpt_ty,
            'salesTyCd': sales_ty,
            'pmtTyCd': pmt_ty,
            'prcOrdCd': prc_ord_cd,
            'custNm': self.partner_id.name or 'Walk-in',
            'custBhfId': '00', 'prchrAcptcYn': 'Y',
            'totItemCnt': len(item_list),
            'taxblAmtA': _q(taxable_totals['A']), 'taxRtA': EBM_TAX_RATES['A'], 'taxAmtA': _q(tax_totals['A']),
            'taxblAmtB': _q(taxable_totals['B']), 'taxRtB': EBM_TAX_RATES['B'], 'taxAmtB': _q(tax_totals['B']),
            'taxblAmtC': _q(taxable_totals['C']), 'taxRtC': EBM_TAX_RATES['C'], 'taxAmtC': _q(tax_totals['C']),
            'taxblAmtD': _q(taxable_totals['D']), 'taxRtD': EBM_TAX_RATES['D'], 'taxAmtD': _q(tax_totals['D']),
            'totTaxblAmt': _q(h_taxable),
            'totTaxAmt': _q(h_tax),
            'totAmt': _q(h_tot_amt),
            'remark': remark,
            'regrId': (self._ebm_operator().login or 'system')[:20],
            'regrNm': (self._ebm_operator().name or 'System')[:20],
            'modrId': (self._ebm_operator().login or 'system')[:20],
            'modrNm': (self._ebm_operator().name or 'System')[:20],
            'itemList': item_list,
        }

        cust_tin = (self.partner_id.vat or '').strip()
        # 999999999 is an RRA-reserved invalid placeholder — treat as no TIN.
        if not (len(cust_tin) == 9 and cust_tin.isdigit() and cust_tin != '999999999'):
            cust_tin = ''
        cust_phone = (self.partner_id.phone or '').strip()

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
        elif sales_ty == 'C':
            payload['rfdRsnCd'] = self.ebm_refund_reason or '06'

        # receipt sub-object: company display info + customer identifiers for the VSDC receipt.
        # receipt.custTin must be a valid TIN — null if customer has none.
        co = self.company_id
        adrs_parts = [p for p in [co.street, co.city, co.zip] if p]
        payload['receipt'] = {
            'rptNo': self.ebm_invoice_no,
            # VSDC bridge's own TRNS_SALE_RECEIPT.TRDE_NM column is VARCHAR(20) — confirmed
            # directly against the bridge's WAR (javap on TrnsSaleReceipt.class), not assumed.
            # A longer legal name (e.g. "TERRASSA WINES Limited", 22 chars) overflows it and
            # the bridge's own local insert fails with a DataException, surfacing to the
            # cashier as a generic "[899] VSDC disconnected" error — observed live 2026-10-07.
            'trdeNm': co._ebm_taxpayer_name()[:20],
            'adrs': ', '.join(adrs_parts),
            'topMsg': "\n".join(filter(None, [co._ebm_taxpayer_name(), ', '.join(adrs_parts) or None, ('Tel: ' + co.phone) if co.phone else None, ('Email: ' + co.email) if co.email else None, ('TIN: ' + (co.vat or co.ebm_tin)) if (co.vat or co.ebm_tin) else None])),
            'btmMsg': '',
            'prchrAcptcYn': 'Y',
            'custTin': cust_tin if cust_tin else None,
            'custMblNo': cust_phone if cust_phone else None,
        }

        return payload

    def _get_ebm_receipt_totals(self):
        """
        Returns per-tax-type taxable and tax amounts using the SAME per-line rounding
        as _build_sale_payload, so receipt display matches exactly what was sent to the VSDC.
        KEY: Sum of rounded items, NOT round of sum (order matters!).
        """
        self.ensure_one()
        tax_totals = {'A': Decimal('0'), 'B': Decimal('0'), 'C': Decimal('0'), 'D': Decimal('0')}
        taxable_totals = {'A': Decimal('0'), 'B': Decimal('0'), 'C': Decimal('0'), 'D': Decimal('0')}

        for line in self.invoice_line_ids.filtered(lambda l: l.product_id and l.display_type == 'product'):
            tmpl = line.product_id.product_tmpl_id
            tax_ty = tmpl.ebm_effective_tax_ty_cd
            ebm_rate = EBM_TAX_RATES.get(tax_ty, 0)
            ebm_rate_d = Decimal(str(ebm_rate))
            qty = Decimal(str(line.quantity))
            price_unit_d = Decimal(str(line.price_unit))
            discount_pct = line.discount if hasattr(line, 'discount') and line.discount else 0.0
            discount_pct_d = Decimal(str(discount_pct))

            # Match _build_sale_payload logic EXACTLY:
            # Calculate fresh from price_unit × qty, apply discount, then round
            sply_r = _q(price_unit_d * qty)
            dc_r = _q(Decimal(str(sply_r)) * discount_pct_d / Decimal('100'))
            taxbl_r = _q(Decimal(str(sply_r)) - Decimal(str(dc_r)))

            if self.company_id.ebm_price_type == 'inclusive':
                tax_r = _q(Decimal(str(taxbl_r)) * ebm_rate_d / (Decimal('100') + ebm_rate_d)) if ebm_rate else 0.0
            else:
                tax_r = _q(Decimal(str(taxbl_r)) * ebm_rate_d / Decimal('100')) if ebm_rate else 0.0

            _logger.info(f"[EBM AUDIT] Line {line.id}: {line.product_id.name}, qty={line.quantity}, "
                        f"price_unit={line.price_unit}, subtotal={line.price_subtotal}, "
                        f"tax_ty={tax_ty}, ebm_rate={ebm_rate}%, taxbl_rounded={taxbl_r}, tax_rounded={tax_r}")

            # Sum the ROUNDED values (same as payload building)
            tax_totals[tax_ty] += Decimal(str(tax_r))
            taxable_totals[tax_ty] += Decimal(str(taxbl_r))

        _logger.info(f"[EBM AUDIT] Receipt totals (sum of rounded items): "
                    f"taxable={taxable_totals}, tax={tax_totals}")

        # For inclusive pricing, taxable is already the total amount
        if self.company_id.ebm_price_type == 'inclusive':
            total_amount = _q(sum(taxable_totals.values()))
        else:
            total_amount = _q(sum(taxable_totals.values()) + sum(tax_totals.values()))

        _logger.info(f"[EBM AUDIT] Final receipt totals: taxable_B={_q(taxable_totals['B'])}, "
                    f"tax_B={_q(tax_totals['B'])}, total={total_amount}")

        return {
            'taxable': {k: _q(v) for k, v in taxable_totals.items()},
            'tax': {k: _q(v) for k, v in tax_totals.items()},
            'total_tax': _q(sum(tax_totals.values())),
            'total_amount': total_amount,
        }

    def action_confirm_ebm_purchase(self):
        self.ensure_one()
        if not self.company_id.ebm_initialized:
            raise UserError('EBM is not initialized.')

        # ── Guardrail: validate all products have item classification ────────
        missing_cls = []
        for line in self.invoice_line_ids.filtered(lambda l: l.product_id and l.display_type == 'product'):
            if not line.product_id.product_tmpl_id.ebm_item_cls_id:
                missing_cls.append(line.product_id.name)

        if missing_cls:
            raise UserError(
                "The following products are missing their EBM Item Class Code. "
                "Please configure them on the product record before confirming the purchase:\n\n"
                + "\n".join(f"  • {name}" for name in missing_cls)
            )

        # ── Guardrail: all products must have a registered price ─────────────
        # savePurchases and saveStockItems both use ebm_registered_price (the
        # price registered with RRA via saveItems). A zero price produces an
        # invalid fiscal record at RRA — block early so the user can fix it.
        missing_price = []
        for line in self.invoice_line_ids.filtered(lambda l: l.product_id and l.display_type == 'product'):
            if not line.product_id.product_tmpl_id.ebm_registered_price:
                missing_price.append(line.product_id.name)

        if missing_price:
            raise UserError(
                "The following products have no EBM registered price (ebm_registered_price = 0). "
                "Set the price that was registered with RRA via saveItems on each product first:\n\n"
                + "\n".join(f"  • {name}" for name in missing_price)
            )

        if not self.ebm_invoice_no:
            self.ebm_invoice_no = self.company_id._next_ebm_counter('last_pchs_invc_no')

        item_list = []
        tax_totals = Decimal('0')
        taxable_totals = Decimal('0')

        # Header-level Tax Breakdown required for EBM 2.0 savePurchases
        tax_breakdown = {
            'A': {'taxbl': Decimal('0'), 'tax': Decimal('0'), 'rate': Decimal('0')},
            'B': {'taxbl': Decimal('0'), 'tax': Decimal('0'), 'rate': Decimal('18')},
            'C': {'taxbl': Decimal('0'), 'tax': Decimal('0'), 'rate': Decimal('0')},
            'D': {'taxbl': Decimal('0'), 'tax': Decimal('0'), 'rate': Decimal('0')},
        }

        for seq, line in enumerate(self.invoice_line_ids.filtered(
                lambda l: l.product_id and l.display_type == 'product'), start=1):
            tmpl = line.product_id.product_tmpl_id
            tax_ty = tmpl.ebm_tax_ty_cd or ('B' if self.company_id.ebm_vat_registered else 'D')

            # Compute all EBM amounts from ebm_registered_price × qty and EBM_TAX_RATES.
            # Odoo's price_subtotal / price_total / tax_ids are intentionally ignored —
            # those are internal Odoo accounting values, orthogonal to the EBM tax type.
            # ebm_registered_price = list_price = tax-inclusive price.
            # Purchase format requires tax-exclusive prc; tax is added on top.
            discount_pct = Decimal(str(getattr(line, 'discount', 0.0) or 0.0))
            qty_d       = Decimal(str(line.quantity)) if line.quantity else Decimal('1')
            ebm_rate_d  = Decimal(str(EBM_TAX_RATES.get(tax_ty, 0)))
            prc_incl_d  = Decimal(str(tmpl.ebm_registered_price or 0))
            prc_d       = prc_incl_d / (Decimal('1') + ebm_rate_d / Decimal('100')) if ebm_rate_d else prc_incl_d
            sply_r  = _q(prc_d * qty_d)
            dc_r    = _q(Decimal(str(sply_r)) * discount_pct / Decimal('100')) if discount_pct else 0
            taxbl_r = _q(Decimal(str(sply_r)) - Decimal(str(dc_r)))
            prc_r   = _q(prc_d)
            tax_r   = _q(Decimal(str(taxbl_r)) * ebm_rate_d / Decimal('100'))
            tot_r   = taxbl_r
            item_cd_val = tmpl.ebm_item_cd or tmpl.default_code or f"PRD{tmpl.id}"
            
            item_list.append({
                'itemSeq': seq,
                'itemCd': item_cd_val[:20],
                'itemClsCd': tmpl.ebm_item_cls_cd or '',
                'itemNm': line.product_id.name,
                'bcd': (tmpl.ebm_bcd or line.product_id.barcode or '')[:20],
                'spplrItemClsCd': None,
                'spplrItemCd': None,
                'spplrItemNm': None,
                'pkgUnitCd': tmpl.ebm_pkg_unit_cd or 'NT', 'pkg': 1,
                'qtyUnitCd': tmpl.ebm_qty_unit_cd or 'U',
                'qty': line.quantity,
                'prc': prc_r,
                'splyAmt': sply_r,
                'dcRt': line.discount if hasattr(line, 'discount') else 0,
                'dcAmt': dc_r,
                'taxblAmt': taxbl_r,
                'taxTyCd': tax_ty,
                'taxAmt': tax_r,
                'totAmt': tot_r,
                'itemExprDt': None,
            })
            taxable_totals += Decimal(str(taxbl_r))
            tax_totals     += Decimal(str(tax_r))

            # Accumulate in breakdown — rates stay at their EBM_TAX_RATES-derived
            # initialised values; no need to read line.tax_ids
            if tax_ty in tax_breakdown:
                tax_breakdown[tax_ty]['taxbl'] += Decimal(str(taxbl_r))
                tax_breakdown[tax_ty]['tax']   += Decimal(str(tax_r))

        remark = html2plaintext(self.narration or '') if self.narration else ''

        # Determine whether this is a formal purchase (fetched from RRA via selectTrnsPurchaseSales).
        # regTyCd "A" = Automatic (supplier's SDC already submitted; we matched from RRA inbox).
        # regTyCd "M" = Manual (created in Odoo without an RRA inbox match).
        po = self._get_purchase_order()
        purchase_inbox = po.ebm_purchase_inbox_id if po else self.env['ebm.purchase.inbox']
        import_inbox = po.ebm_import_inbox_id if po else self.env['ebm.import.inbox']
        is_formal = bool(purchase_inbox) or bool(import_inbox)
        reg_ty_cd = 'A' if is_formal else 'M'
        if purchase_inbox:
            spplr_invc_no = purchase_inbox.rra_invc_no
        elif import_inbox:
            spplr_invc_no = import_inbox.declaration_no
        else:
            spplr_invc_no = None

        payload = {
            'invcNo': self.ebm_invoice_no,
            'orgInvcNo': 0,
            # Prefer the RRA inbox supplier data — it is authoritative (straight from
            # the seller's VSDC submission). Fall back to the Odoo partner only when
            # there is no linked inbox (manual / informal purchase).
            'spplrTin': (purchase_inbox.spplr_tin if purchase_inbox and purchase_inbox.spplr_tin
                         else (self.partner_id.vat or '').strip() or '999999999'),
            'spplrBhfId': '00',
            'spplrNm': (purchase_inbox.spplr_nm if purchase_inbox and purchase_inbox.spplr_nm
                        else self.partner_id.name or ''),
            'spplrInvcNo': spplr_invc_no,
            'spplrSdcId': None,
            'regTyCd': reg_ty_cd, 'pchsTyCd': 'N', 'rcptTyCd': 'P',
            'pmtTyCd': PAYMENT_METHODS.get(self.ebm_payment_method or 'cash', '01'),
            'pchsSttsCd': '02',
            'cfmDt': VSDCClient.now_dt(),
            'pchsDt': VSDCClient.format_date(self.invoice_date or self.date),
            'wrhsDt': '', 'cnclReqDt': '', 'cnclDt': '', 'rfdDt': '',
            'totItemCnt': len(item_list),
            'taxblAmtA': _q(tax_breakdown['A']['taxbl']), 'taxRtA': _q(tax_breakdown['A']['rate']), 'taxAmtA': _q(tax_breakdown['A']['tax']),
            'taxblAmtB': _q(tax_breakdown['B']['taxbl']), 'taxRtB': _q(tax_breakdown['B']['rate']), 'taxAmtB': _q(tax_breakdown['B']['tax']),
            'taxblAmtC': _q(tax_breakdown['C']['taxbl']), 'taxRtC': _q(tax_breakdown['C']['rate']), 'taxAmtC': _q(tax_breakdown['C']['tax']),
            'taxblAmtD': _q(tax_breakdown['D']['taxbl']), 'taxRtD': _q(tax_breakdown['D']['rate']), 'taxAmtD': _q(tax_breakdown['D']['tax']),
            'totTaxblAmt': _q(taxable_totals),
            'totTaxAmt':   _q(tax_totals),
            'totAmt':      _q(taxable_totals),
            'remark': remark,
            'regrId': (self._ebm_operator().login or 'system')[:20],
            'regrNm': (self._ebm_operator().name or 'System')[:20],
            'modrId': (self._ebm_operator().login or 'system')[:20],
            'modrNm': (self._ebm_operator().name or 'System')[:20],
            'itemList': item_list,
        }

        # Fix H-10: Cancel old queue entries instead of deleting
        old = self.env['ebm.queue'].sudo().search([
            ('move_id', '=', self.id), ('status', 'in', ['dead', 'retry', 'pending'])
        ])
        if old:
            old.write({'status': 'cancelled'})

        queue_item = self.env['ebm.queue'].sudo().enqueue(
            operation='purchase', ref=self.name or str(self.id),
            payload=payload, move=self, company=self.company_id,
        )
        self.write({'ebm_status': 'queued', 'ebm_queue_id': queue_item.id})

    def _get_purchase_order(self):
        """Return the purchase.order linked to this vendor bill, if any."""
        self.ensure_one()
        orders = self.invoice_line_ids.mapped('purchase_line_id.order_id')
        return orders[:1] if orders else self.env['purchase.order']

    def _enqueue_purchase_stock_io(self, sar_ty_cd):
        """Enqueue saveStockItems for a confirmed vendor bill (fiscal event trigger).

        sar_ty_cd:
          '01' — Import Incoming   (PO from import inbox)
          '02' — Purchase Incoming (PO from purchase inbox)
          '06' — Adjustment Incoming (informal: street vendor / harvest — no inbox)

        All storable lines are bundled into ONE saveStockItems payload (one sarNo).
        rsdQty is NOT sent here — it belongs in saveStockMaster, not saveStockItems.
        Fires immediately; cron retries failures.
        """
        self.ensure_one()
        company = self.company_id
        if not company.ebm_enabled or not company.ebm_initialized:
            return

        # Second line of defense: never re-fire once a stock_io for this bill has
        # actually been accepted by RRA. The primary guard is button_draft (blocked
        # once ebm_status == 'sent'), but this catches any other path that could
        # re-enter here — a stuck-open transaction, a future caller, a data replay —
        # without relying on that one field being correctly set every time.
        already_sent = self.env['ebm.queue'].sudo().search_count([
            ('move_id', '=', self.id),
            ('operation', '=', 'stock_io'),
            ('status', '=', 'sent'),
        ])
        if already_sent:
            _logger.warning(
                'EBM: stock_io re-post blocked for %s — already sent to RRA.', self.name)
            return

        # Cancel any existing pending stock_io for re-post safety.
        old_io = self.env['ebm.queue'].sudo().search([
            ('move_id', '=', self.id),
            ('operation', '=', 'stock_io'),
            ('status', 'in', ['pending', 'processing', 'retry', 'dead']),
        ])
        if old_io:
            old_io.write({'status': 'cancelled'})

        user = self._ebm_operator()
        item_list = []
        stock_line_vals = []
        tot_taxbl = Decimal('0')
        tot_tax   = Decimal('0')
        tot_total = Decimal('0')

        for seq, line in enumerate(self.invoice_line_ids.filtered(
                lambda l: l.product_id and l.display_type == 'product'
                and l.product_id.is_storable and l.quantity > 0), start=1):
            product = line.product_id.product_tmpl_id
            if not self.env['ebm.product.company'].sudo()._is_registered(product, self.company_id):
                _logger.warning(
                    'EBM: skipping stockIO for "%s" on %s — product is not EBM-registered '
                    'at %s (use "Register EBM Item" on the product for this company)',
                    line.product_id.name, self.name, self.company_id.name,
                )
                continue
            qty = line.quantity

            tax_ty       = product.ebm_effective_tax_ty_cd or 'B'
            discount_pct = Decimal(str(getattr(line, 'discount', 0.0) or 0.0))
            ebm_rate_d   = Decimal(str(EBM_TAX_RATES.get(tax_ty, 0)))
            prc_incl     = Decimal(str(product.ebm_registered_price or 0))
            prc_d        = (prc_incl / (Decimal('1') + ebm_rate_d / Decimal('100'))).quantize(_CENTS, rounding=ROUND_HALF_UP) if ebm_rate_d else prc_incl
            qty_d        = Decimal(str(qty))
            sply_amt     = (prc_d * qty_d).quantize(_CENTS, rounding=ROUND_HALF_UP)
            tot_dc_amt   = (sply_amt * discount_pct / Decimal('100')).quantize(_CENTS, rounding=ROUND_HALF_UP) if discount_pct else Decimal('0')
            taxbl_amt    = (sply_amt - tot_dc_amt).quantize(_CENTS, rounding=ROUND_HALF_UP)
            tax_amt      = (taxbl_amt * ebm_rate_d / Decimal('100')).quantize(_CENTS, rounding=ROUND_HALF_UP)
            tot_amt      = taxbl_amt.quantize(_CENTS, rounding=ROUND_HALF_UP)
            prc          = prc_d.quantize(_CENTS, rounding=ROUND_HALF_UP)

            item_list.append({
                'itemSeq': seq,
                'itemCd': (product.ebm_item_cd or '')[:20],
                'itemClsCd': (product.ebm_item_cls_id.code if product.ebm_item_cls_id else '')[:10],
                'itemNm': product.name[:200],
                'bcd': (product.ebm_bcd or '')[:20],
                'pkgUnitCd': (product.ebm_pkg_unit_cd or 'NT')[:5],
                'pkg': 1,
                'qtyUnitCd': (product.ebm_qty_unit_cd or 'U')[:5],
                'qty': float(qty),
                'prc': float(prc),
                'splyAmt': float(sply_amt),
                'totDcAmt': float(tot_dc_amt),
                'taxblAmt': float(taxbl_amt),
                'taxTyCd': tax_ty,
                'taxAmt': float(tax_amt),
                'totAmt': float(tot_amt),
            })
            tot_taxbl += taxbl_amt
            tot_tax   += tax_amt
            tot_total += tot_amt

            stock_line_vals.append({
                'ref': f'PurchaseStockIO:{self.name}',
                'product_id': line.product_id.id,
                'qty': float(qty),
                'sar_ty_cd': sar_ty_cd,
                'move_id': self.id,
                'company_id': company.id,
            })

        if not item_list:
            return

        payload = {
            'sarNo': company._next_ebm_counter('last_sar_no'),
            'orgSarNo': 0,
            'regTyCd': 'M',
            'custTin': None,
            'custNm': None,
            'custBhfId': None,
            'sarTyCd': sar_ty_cd,
            'ocrnDt': VSDCClient.format_date(self.invoice_date or self.date),
            'totItemCnt': len(item_list),
            'totTaxblAmt': float(_q(tot_taxbl)),
            'totTaxAmt': float(_q(tot_tax)),
            'totAmt': float(_q(tot_total)),
            'remark': f'{"Import" if sar_ty_cd == "01" else "Purchase"} receipt: {self.name}',
            'regrNm': (user.name or 'Admin')[:60],
            'regrId': (user.login or 'Admin')[:20],
            'modrNm': (user.name or 'Admin')[:60],
            'modrId': (user.login or 'Admin')[:20],
            'itemList': item_list,
        }

        queue_item = self.env['ebm.queue'].sudo().enqueue(
            operation='stock_io',
            ref=self.name,
            payload=payload,
            move=self,
            company=company,
        )
        for vals in stock_line_vals:
            vals['ebm_queue_id'] = queue_item.id
            self.env['ebm.stock.line'].sudo().create(vals)
        return queue_item

        try:
            queue_item._try_dispatch_now()
        except Exception as e:
                _logger.warning('EBM: purchase stockIO immediate dispatch failed: %s', e)

    def _trigger_purchase_ebm(self, company):
        """Fire VSDC calls for a confirmed vendor bill (called from action_post).

        Formal purchase (PO → purchase inbox): savePurchases → stockIO(02)
        Formal import  (PO → import inbox):    updateImportItems → stockIO(01)
                                               (savePurchases is NOT called for imports —
                                               the two pipelines are non-overlapping per spec)
        Informal (no inbox link):              savePurchases(regTyCd=M) → stockIO(06)

        For purchases, savePurchases is dispatched immediately so the receipt gate
        (ebm_status == 'sent') can pass as soon as possible.
        For imports, updateImportItems is dispatched immediately; ebm_status is set from
        the result so the same receipt gate works for both paths.
        """
        self.ensure_one()
        if not company.ebm_enabled or not company.ebm_initialized:
            return
        if self.ebm_is_prefiled:
            return
        # Pure-expense bills (no storable lines — rent, utilities, services) have
        # nothing for RRA at all: stock reporting requires actual stock, and an
        # informal (non-PO) bill has no separate "purchase invoice" concept to
        # report either way — see the informal branch below, which sends stockIO
        # only, by design. Stay out of PO lookup, lot/serial pre-flight, and the
        # button_draft lock entirely for these; expenses are purely internal.
        if not self.invoice_line_ids.filtered(
            lambda l: l.product_id and l.display_type == 'product' and l.product_id.is_storable
        ):
            return

        po = self._get_purchase_order()
        is_formal_purchase = po and po.ebm_purchase_inbox_id
        is_formal_import = po and po.ebm_import_inbox_id

        # Pre-flight the PO receipt's lot/serial requirements BEFORE any branch fires
        # at RRA — same check the import-approval path runs inside
        # _send_import_decision_to_rra, extended to the purchase and informal branches.
        # If a tracked product has no lot/serial assigned on the pending receipt,
        # auto-validation is guaranteed to fail AFTER RRA already recorded the stock
        # movement: RRA's ledger moves, Odoo's doesn't (the EBMP/IN/00165 incident,
        # informal branch). Must stay OUTSIDE the per-branch try/except blocks below —
        # their `except Exception` handlers would swallow the RedirectWarning and let
        # the stockIO through anyway.
        # Raising here rolls back the whole posting; the user assigns the serials on
        # the receipt (via the "Open Receipt" button) and posts the bill again.
        if company.ebm_auto_validate_receipt and po:
            for pf_picking in po.picking_ids.filtered(
                    lambda p: p.state == 'assigned' and p.picking_type_code == 'incoming'):
                pf_missing = pf_picking._ebm_products_missing_lots()
                if pf_missing:
                    self.env['ebm.import.inbox']._raise_missing_lots(pf_picking, pf_missing)

        if is_formal_import:
            import_inbox = po.ebm_import_inbox_id
            if not import_inbox.rra_confirmed:
                try:
                    import_inbox._send_import_decision_to_rra('3')
                except (UserError, RedirectWarning):
                    # RedirectWarning (missing-lot pre-flight) must propagate with its
                    # "Open Receipt" button intact, same as UserError — both hold back
                    # this bill posting rather than letting RRA get ahead of Odoo stock.
                    raise
                except Exception as e:
                    reraise_db_error(e)
                    _logger.warning('EBM: updateImportItems failed for %s: %s', self.name, e)
                    return  # Do not do stockIO if approval wasn't queued
            import_inbox.invalidate_recordset()
            self.write({'ebm_status': 'sent' if import_inbox.rra_confirmed else 'queued'})
            try:
                self._enqueue_purchase_stock_io('01')
            except Exception as e:
                reraise_db_error(e)
                _logger.warning('EBM: import stockIO enqueue failed for %s: %s', self.name, e)

        elif is_formal_purchase:
            try:
                self.action_confirm_ebm_purchase()
            except UserError:
                raise  # Surface item-class / init errors before the bill commits
            except Exception as e:
                reraise_db_error(e)
                _logger.warning('EBM: savePurchases enqueue failed for %s: %s', self.name, e)
                return
            queue = self.ebm_queue_id
            if queue and queue.status == 'pending':
                # Defer RRA call + stock_io chain to post-commit so that a VSDC
                # failure or rejection can never roll back the already-posted bill.
                _schedule_postcommit_dispatch(
                    self.env, queue.id,
                    chain_stock_io_move_id=self.id,
                    chain_sar_ty_cd='02',
                )

        else:
            # No purchase-inbox link yet. Three distinct cases, checked in order —
            # each must send RRA exactly one report for this delivery, ever.

            # Case 1: same-TIN inter-branch transfer. The picking's own sibling-
            # transfer logic (sarTyCd 04/13, res_company._ebm_sibling_company)
            # already reports this movement to RRA. A bill must never also report
            # it informally — that's exactly how P00288/BILL/2026/08/0027 double-
            # fired live (picking sent '12', bill also sent '06' for the same
            # transfer). Do nothing at all here for a sibling vendor.
            if company._ebm_sibling_company(self.partner_id):
                return

            # Case 2: Formal (default) — vendor is EBM-registered (or presumed so;
            # this is a human call, not something inferable from data alone: a
            # registered vendor can still choose to sell a given delivery off-
            # book). Physical stock already moved via the normal receipt/bill
            # flow; nothing is sent to RRA now. This bill sits "awaiting match"
            # until EBM → Inbox → Match to Existing Purchase links it to the
            # vendor's own purchase-inbox record and re-fires this same method,
            # at which point po.ebm_purchase_inbox_id is set and it takes the
            # is_formal_purchase branch above instead — that is the only moment
            # this delivery is ever reported to RRA.
            if not self.ebm_purchase_informal:
                self.ebm_purchase_awaiting_match = True
                return

            # Case 3: explicit Informal — genuinely no TIN, RRA has no other path
            # to ever learn about this stock. saveStockItems(06) only, no
            # savePurchases. Unchanged from the original informal behaviour.
            #
            # This is the ONLY purchase-stock_io branch with no earlier step that sets
            # ebm_status='sent' (imports set it before calling stock_io; formal purchases
            # get it from their own 'purchase'-operation queue item, which — unlike
            # stock_io — isn't excluded from the write-back in
            # ebm_queue._write_status_to_source). Without setting it here, button_draft's
            # "already sent to RRA, cannot reset to draft" guard stays permanently blind
            # to this branch, since it only checks ebm_status == 'sent': the bill can be
            # reset and reposted, and _enqueue_purchase_stock_io fires again — a real
            # duplicate stock-in at RRA (observed live 2026-08-10, BILL/2026/08/0004).
            try:
                # Only lock the bill when something was actually sent — a storable
                # line can still fall out of item_list (e.g. unregistered at this
                # company), leaving nothing for RRA even though the bill has
                # storable lines in principle. Locking on a no-op send would
                # repeat the exact false-lock bug the upstream gate above fixes.
                result = self._enqueue_purchase_stock_io('06')
                if result:
                    self.ebm_status = 'sent'
            except Exception as e:
                reraise_db_error(e)
                _logger.warning('EBM: informal stockIO enqueue failed for %s: %s', self.name, e)

    def _enqueue_synthetic_stock_refund_io(self):
        """Enqueue a synthetic Incoming-Return stock_io (sarTyCd '03') to RRA.

        Called after an out_refund is confirmed sent to EBM — mirrors
        _enqueue_synthetic_stock_io for sales. Goods are returning from the
        customer, so the movement is incoming (spec §4.15 code 03).
        orgSarNo references the original invoice so RRA can link the return.
        """
        self.ensure_one()
        company = self.company_id
        if self.move_type != 'out_refund':
            return
        sales_ty = self.ebm_sales_ty_cd or 'N'
        orig_sales_ty = (self.reversed_entry_id.ebm_sales_ty_cd or 'N') if self.reversed_entry_id else 'N'
        if sales_ty in ('P', 'T') or orig_sales_ty in ('P', 'T') or company.ebm_training_mode:
            return

        storable_lines = self.invoice_line_ids.filtered(
            lambda l: l.product_id and l.display_type == 'product' and l.product_id.is_storable
        )
        if not storable_lines:
            return

        org_sar_no = 0
        if self.reversed_entry_id:
            orig_io = self.env['ebm.queue'].sudo().search([
                ('operation', '=', 'stock_io'),
                ('move_id', '=', self.reversed_entry_id.id),
                ('status', '=', 'sent'),
            ], order='id desc', limit=1)
            if orig_io:
                try:
                    import json as _json
                    org_sar_no = _json.loads(orig_io.payload_json or '{}').get('sarNo', 0) or 0
                except Exception:
                    pass

        item_list = []
        for seq, line in enumerate(storable_lines, start=1):
            tmpl = line.product_id.product_tmpl_id
            tax_ty = tmpl.ebm_effective_tax_ty_cd or 'B'
            tax_rt = EBM_TAX_RATES.get(tax_ty, 0.0)
            qty = abs(line.quantity)
            discount_pct = line.discount if hasattr(line, 'discount') and line.discount else 0.0

            prc_d   = Decimal(str(tmpl.ebm_registered_price or 0))
            sply_d  = prc_d * Decimal(str(qty))
            sply_r  = _q(sply_d)
            dc_r    = _q(sply_d * Decimal(str(discount_pct)) / Decimal('100'))
            taxbl_r = _q(sply_d - Decimal(str(dc_r)))
            ebm_rate_d = Decimal(str(tax_rt))
            if company.ebm_price_type == 'inclusive':
                tax_r = _q(Decimal(str(taxbl_r)) * ebm_rate_d / (Decimal('100') + ebm_rate_d)) if tax_rt else 0.0
                tot_r = taxbl_r
            else:
                tax_r = _q(Decimal(str(taxbl_r)) * ebm_rate_d / Decimal('100'))
                tot_r = _q(Decimal(str(taxbl_r)) + Decimal(str(tax_r)))

            prc_r = _q(prc_d)

            item_list.append({
                'itemSeq': seq,
                'itemCd': (tmpl.ebm_item_cd or tmpl.default_code or f'PRD{tmpl.id}')[:20],
                'itemClsCd': tmpl.ebm_item_cls_cd or '5000000000',
                'itemNm': line.product_id.name,
                'bcd': (tmpl.ebm_bcd or line.product_id.barcode or '')[:20],
                'pkgUnitCd': tmpl.ebm_pkg_unit_cd or 'NT',
                'pkg': 1,
                'qtyUnitCd': tmpl.ebm_qty_unit_cd or 'U',
                'qty': qty,
                'prc': prc_r,
                'splyAmt': sply_r,
                'totDcAmt': dc_r,
                'taxblAmt': taxbl_r,
                'taxTyCd': tax_ty,
                'taxAmt': tax_r,
                'totAmt': tot_r,
            })

        tot_taxable = sum(i['taxblAmt'] for i in item_list)
        tot_tax = sum(i['taxAmt'] for i in item_list)

        cust_tin = (self.partner_id.vat or '').strip() if self.partner_id else ''
        # Stock custTin must be a real 9-digit TIN or omitted — VSDC rejects
        # anything else with [910] and the stock IO dead-letters.
        if not (len(cust_tin) == 9 and cust_tin.isdigit() and cust_tin != '999999999'):
            cust_tin = ''

        payload = {
            'sarNo': self.company_id._next_ebm_counter('last_sar_no'),
            'orgSarNo': org_sar_no,
            'regTyCd': 'M',
            'custNm': (self.partner_id.name or 'Walk-in') if self.partner_id else 'Walk-in',
            'custBhfId': '00',
            'sarTyCd': '03',
            'ocrnDt': VSDCClient.format_date(self.invoice_date or self.date),
            'totItemCnt': len(item_list),
            'totTaxblAmt': round(tot_taxable, 2),
            'totTaxAmt': round(tot_tax, 2),
            'totAmt': round(sum(i['totAmt'] for i in item_list), 2),
            'remark': self.name or '',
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
            ref=f'SyntheticReturnIO:{self.name}',
            payload=payload,
            move=self,
            company=company,
        )
        # Create ebm.stock.line records (one per storable product line)
        sale_order = self.invoice_line_ids.mapped('sale_line_ids.order_id')[:1]
        sl_vals = []
        for line in storable_lines:
            sl_vals.append({
                'ref': f'SyntheticReturnIO:{self.name}',
                'product_id': line.product_id.id,
                'qty': abs(line.quantity),   # return = positive (incoming)
                'sar_ty_cd': '03',
                'move_id': self.id,
                'sale_id': sale_order.id if sale_order else False,
                'company_id': company.id,
                'ebm_queue_id': queue_item.id,
            })
        if sl_vals:
            self.env['ebm.stock.line'].sudo().create(sl_vals)
        queue_item._try_dispatch_now()

    def _enqueue_synthetic_stock_io(self):
        """Enqueue a synthetic stock_io to RRA based on invoice lines.

        Called after sale_invoice is confirmed sent to EBM.
        Skips proforma, training, and invoices with no storable products.
        """
        self.ensure_one()
        company = self.company_id
        if self.move_type != 'out_invoice':
            return
        sales_ty = self.ebm_sales_ty_cd or 'N'
        if sales_ty in ('P', 'T') or company.ebm_training_mode:
            return

        storable_lines = self.invoice_line_ids.filtered(
            lambda l: l.product_id and l.display_type == 'product' and l.product_id.is_storable
        )
        if not storable_lines:
            return

        item_list = []
        for seq, line in enumerate(storable_lines, start=1):
            tmpl = line.product_id.product_tmpl_id
            tax_ty = tmpl.ebm_effective_tax_ty_cd or ('B' if company.ebm_vat_registered else 'D')
            tax_rt = EBM_TAX_RATES.get(tax_ty, 0.0)
            qty = line.quantity
            discount_pct = line.discount if hasattr(line, 'discount') and line.discount else 0.0

            prc_d   = Decimal(str(tmpl.ebm_registered_price or 0))
            sply_d  = prc_d * Decimal(str(qty))
            sply_r  = _q(sply_d)
            dc_r    = _q(sply_d * Decimal(str(discount_pct)) / Decimal('100'))
            taxbl_r = _q(sply_d - Decimal(str(dc_r)))
            ebm_rate_d = Decimal(str(tax_rt))
            if company.ebm_price_type == 'inclusive':
                tax_r = _q(Decimal(str(taxbl_r)) * ebm_rate_d / (Decimal('100') + ebm_rate_d)) if tax_rt else 0.0
                tot_r = taxbl_r
            else:
                tax_r = _q(Decimal(str(taxbl_r)) * ebm_rate_d / Decimal('100'))
                tot_r = _q(Decimal(str(taxbl_r)) + Decimal(str(tax_r)))

            prc_r = _q(prc_d)

            item_list.append({
                'itemSeq': seq,
                'itemCd': (tmpl.ebm_item_cd or tmpl.default_code or f'PRD{tmpl.id}')[:20],
                'itemClsCd': tmpl.ebm_item_cls_cd,
                'itemNm': line.product_id.name,
                'bcd': (tmpl.ebm_bcd or line.product_id.barcode or '')[:20],
                'pkgUnitCd': tmpl.ebm_pkg_unit_cd,
                'pkg': 1,
                'qtyUnitCd': tmpl.ebm_qty_unit_cd,
                'qty': qty,
                'prc': prc_r,
                'splyAmt': sply_r,
                'totDcAmt': dc_r,
                'taxblAmt': taxbl_r,
                'taxTyCd': tax_ty,
                'taxAmt': tax_r,
                'totAmt': tot_r,
            })

        tot_taxable = sum(i['taxblAmt'] for i in item_list)
        tot_tax = sum(i['taxAmt'] for i in item_list)

        cust_tin = (self.partner_id.vat or '').strip() if self.partner_id else ''
        # Stock custTin must be a real 9-digit TIN or omitted — VSDC rejects
        # anything else with [910] and the stock IO dead-letters.
        if not (len(cust_tin) == 9 and cust_tin.isdigit() and cust_tin != '999999999'):
            cust_tin = ''

        payload = {
            'sarNo': self.company_id._next_ebm_counter('last_sar_no'),
            'orgSarNo': 0,
            'regTyCd': 'M',
            'custNm': (self.partner_id.name or 'Walk-in') if self.partner_id else 'Walk-in',
            'custBhfId': '00',
            'sarTyCd': '11',
            'ocrnDt': VSDCClient.format_date(self.invoice_date or self.date),
            'totItemCnt': len(item_list),
            'totTaxblAmt': round(tot_taxable, 2),
            'totTaxAmt': round(tot_tax, 2),
            'totAmt': round(sum(i['totAmt'] for i in item_list), 2),
            'remark': self.name or '',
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
            ref=f'SyntheticIO:{self.name}',
            payload=payload,
            move=self,
            company=company,
        )
        # Create ebm.stock.line records (one per storable product line)
        sale_order = self.invoice_line_ids.mapped('sale_line_ids.order_id')[:1]
        sl_vals = []
        for line in storable_lines:
            sl_vals.append({
                'ref': f'SyntheticIO:{self.name}',
                'product_id': line.product_id.id,
                'qty': -abs(line.quantity),   # outgoing = negative
                'sar_ty_cd': '11',
                'move_id': self.id,
                'sale_id': sale_order.id if sale_order else False,
                'company_id': company.id,
                'ebm_queue_id': queue_item.id,
            })
        if sl_vals:
            self.env['ebm.stock.line'].sudo().create(sl_vals)
        # Fire immediately; cron remains the fallback on failure.
        queue_item._try_dispatch_now()

    def _mark_so_lines_reported(self):
        """Update ebm_qty_reported on SO lines after synthetic stock IO is confirmed sent.

        A credit note (refund) carries POSITIVE line quantities but reports a stock
        RETURN to RRA (sarTyCd '03'), so it must DECREASE the reported qty. Without
        this sign a refund doubled ebm_qty_reported (5 sold + 5 refunded = 10)
        instead of cancelling the original sale's report.
        """
        self.ensure_one()
        now = fields.Datetime.now()
        sign = -1 if self.move_type in ('out_refund', 'in_refund') else 1
        for line in self.invoice_line_ids.filtered(
            lambda l: l.product_id and l.display_type == 'product' and l.product_id.is_storable
        ):
            for so_line in line.sale_line_ids:
                so_line.sudo().write({
                    'ebm_qty_reported': so_line.ebm_qty_reported + sign * line.quantity,
                    'ebm_report_date': now,
                })

    def button_draft(self):
        submitted = self.filtered(lambda m: m.ebm_status == 'sent')
        if submitted:
            names = ', '.join(submitted.mapped('name'))
            raise UserError(
                f"The following invoice(s) have been submitted to RRA and cannot be reset to draft: "
                f"{names}.\n\nTo reverse a submitted invoice, issue a Credit Note (refund) instead."
            )
        return super().button_draft()

    def unlink(self):
        """Block deletion of invoices already submitted to RRA."""
        submitted = self.filtered(lambda m: m.ebm_status == 'sent')
        if submitted:
            names = ', '.join(submitted.mapped('name'))
            raise UserError(
                f"The following invoice(s) have been submitted to RRA and cannot be deleted: "
                f"{names}.\n\nTo reverse a submitted invoice, issue a Credit Note (refund) instead."
            )
        return super().unlink()

    def action_print_electronic_journal(self):
        self.ensure_one()
        return self.env.ref('pellucid.action_report_ebm_ej_from_invoice').report_action(self)

    def get_payload_data(self):
        """Return the EBM payload dict for Electronic Journal report.
        Mirrors the ebm.log method so the EJ template works from invoices too."""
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
                ('move_id', '=', self.id),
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
        dt = self.ebm_confirm_datetime or self.create_date or fields.Datetime.now()
        return dt.astimezone(_KIGALI).strftime('%d/%m/%Y %H:%M:%S')