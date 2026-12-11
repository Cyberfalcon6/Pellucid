# -*- coding: utf-8 -*-
"""
ebm_queue.py
============
Concurrency-safe EBM submission queue.

The Problem
-----------
With multiple Odoo workers (processes/threads) running simultaneously:
 1. Worker A and Worker B both confirm invoices at the same millisecond.
 2. Both try to POST to the VSDC at the same time.
 3. VSDC may receive duplicate invoice numbers, reject one, or return
    the same receipt number to both – corrupting the audit trail.

The Solution
------------
Every EBM-bound document (invoice, bill, stock move, POS order) is first
written to this queue table with status='pending'.  A single PostgreSQL
advisory lock (pg_try_advisory_xact_lock) ensures only ONE worker at a time
processes the queue.  Failed items are retried automatically up to MAX_RETRIES
times with exponential back-off.

Flow
----
  1. Document confirmed → _enqueue() called → row inserted, status='pending'
  2. Odoo scheduled action (every 1 min) → _process_queue() called
  3. _process_queue() acquires pg advisory lock → processes ONE batch
  4. Success → status='sent', receipt data written back to source document
  5. Failure → retry_count += 1, next_retry_at = now + 2^retry_count minutes
  6. After MAX_RETRIES → status='dead' → visible in dashboard, alert sent
"""

import json
import logging
from datetime import timedelta
from odoo import api, fields, models
from odoo.exceptions import UserError
from ..vsdc_client import EBM_RESPONSE_CODES, extract_purchase_code_error, extract_duplicate_invoice_error
from .stock_scrap import SCRAP_SAR_TY_CD

from ..tools import reraise_db_error
_logger = logging.getLogger(__name__)

MAX_RETRIES = 5
ADVISORY_LOCK_KEY = 9874561230   # arbitrary unique int for this module
BATCH_SIZE = 50                   # max records processed per cron run
PROCESSING_TIMEOUT_MIN = 15       # orphaned 'processing' items older than this are reset


class EbmQueue(models.Model):
    _name = 'ebm.queue'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _description = 'EBM Submission Queue'
    # Tie-break by id: rows enqueued in the same transaction (e.g. a sale_invoice and
    # its synthetic stock_io/stock_master) share an identical create_date because
    # PostgreSQL now() is the transaction start time. id preserves true creation order.
    _order = 'create_date asc, id asc'
    _rec_name = 'ref'

    def init(self):
        """Fix H-12: Create partial unique indexes to prevent duplicate pending entries.
        Standard _sql_constraints don't support WHERE clauses, so we use raw SQL."""
        self.env.cr.execute("DROP INDEX IF EXISTS ebm_queue_unique_pending_move;")
        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS ebm_queue_unique_pending_move
            ON ebm_queue (move_id, operation)
            WHERE move_id IS NOT NULL AND status IN ('pending', 'processing');
        """)
        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS ebm_queue_unique_pending_picking
            ON ebm_queue (picking_id, operation)
            WHERE picking_id IS NOT NULL AND status IN ('pending', 'processing');
        """)
        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS ebm_queue_unique_pending_stock_move
            ON ebm_queue (stock_move_id, operation)
            WHERE stock_move_id IS NOT NULL AND status IN ('pending', 'processing');
        """)
        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS ebm_queue_unique_pending_pos
            ON ebm_queue (pos_order_id, operation)
            WHERE pos_order_id IS NOT NULL AND status IN ('pending', 'processing');
        """)
        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS ebm_queue_unique_pending_purchase_inbox
            ON ebm_queue (purchase_inbox_id, operation)
            WHERE purchase_inbox_id IS NOT NULL AND status IN ('pending', 'processing');
        """)
        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS ebm_queue_unique_pending_import_inbox
            ON ebm_queue (import_inbox_id, operation)
            WHERE import_inbox_id IS NOT NULL AND status IN ('pending', 'processing');
        """)

    # ── Identity ─────────────────────────────────────────────────────────────
    ref = fields.Char(string='Reference', required=True, index=True)
    company_id = fields.Many2one('res.company', required=True,
                                 default=lambda s: s.env.company, index=True)
    operation = fields.Selection(
        selection=[
            ('sale_invoice',  'Sales Invoice'),
            ('refund',        'Credit Note / Refund'),
            ('proforma',      'Proforma Invoice'),
            ('purchase',      'Purchase / Vendor Bill'),
            ('stock_io',      'Stock Movement'),
            ('stock_master',  'Stock Master Update'),
            ('pos_sale',      'POS Sale'),
            ('import_item',   'Import Item Approval'),
        ],
        required=True,
        string='Operation',
        index=True,
    )

    # ── Source document links (only one will be set) ─────────────────────────
    move_id    = fields.Many2one('account.move',  string='Invoice / Bill',   index=True, ondelete='set null')
    picking_id = fields.Many2one('stock.picking', string='Stock Picking',    index=True, ondelete='set null')
    pos_order_id = fields.Many2one('pos.order',   string='POS Order',        index=True, ondelete='set null')
    stock_move_id = fields.Many2one('stock.move', string='Stock Move (Adj)', index=True, ondelete='set null')
    purchase_inbox_id = fields.Many2one('ebm.purchase.inbox', string='Purchase Inbox', index=True, ondelete='set null')
    import_inbox_id   = fields.Many2one('ebm.import.inbox',   string='Import Inbox',   index=True, ondelete='set null')

    # ── Queue state ───────────────────────────────────────────────────────────
    status = fields.Selection(
        selection=[
            ('pending',     'Pending'),
            ('processing',  'Processing'),
            ('sent',        'Sent'),
            ('retry',       'Retry Scheduled'),
            ('dead',        'Failed – Max Retries'),
            ('cancelled',   'Cancelled'),          # Fix H-10: preserve audit trail
        ],
        default='pending',
        required=True,
        index=True,
        string='Status',
    )
    retry_count   = fields.Integer(string='Retry Count', default=0)
    next_retry_at = fields.Datetime(string='Next Retry At')
    last_error    = fields.Text(string='Last Error')

    # ── Payload (JSON snapshot of what to send – captured at enqueue time) ───
    payload_json = fields.Text(string='Payload (JSON)')

    # ── Result ────────────────────────────────────────────────────────────────
    ebm_rcpt_no          = fields.Char(string='EBM Receipt No.', readonly=True)
    ebm_intrl_data       = fields.Char(string='Internal Data',   readonly=True)
    ebm_rcpt_sign        = fields.Char(string='Signature',       readonly=True)
    ebm_vsdc_rcpt_date   = fields.Char(string='VSDC Date',       readonly=True)

    # ── Convenience navigation ────────────────────────────────────────────────
    sale_picking_ids = fields.Many2many(
        'stock.picking', string='Sale Deliveries',
        compute='_compute_sale_picking_ids',
        store=False,
    )
    sale_picking_count = fields.Integer(compute='_compute_sale_picking_ids')

    @api.depends('move_id')
    def _compute_sale_picking_ids(self):
        for rec in self:
            if rec.move_id:
                orders = rec.move_id.invoice_line_ids.mapped('sale_line_ids.order_id')
                pickings = orders.mapped('picking_ids')
                rec.sale_picking_ids = pickings
                rec.sale_picking_count = len(pickings)
            else:
                rec.sale_picking_ids = self.env['stock.picking']
                rec.sale_picking_count = 0

    def action_open_sale_pickings(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': 'Deliveries',
            'res_model': 'stock.picking',
            'view_mode': 'list,form',
            'domain': [('id', 'in', self.sale_picking_ids.ids)],
        }

    # ─────────────────────────────────────────────────────────────────────────
    # Public API
    # ─────────────────────────────────────────────────────────────────────────

    @api.model
    def enqueue(self, operation, ref, payload: dict,
                move=None, picking=None, pos_order=None, stock_move=None,
                purchase_inbox=None, import_inbox=None, company=None):
        """
        Add one item to the queue.  Safe to call from any worker – only
        writes a DB row, never talks to VSDC.
        """
        vals = {
            'ref':          ref,
            'company_id':   (company or self.env.company).id,
            'operation':    operation,
            'status':       'pending',
            'retry_count':  0,
            'payload_json': json.dumps(payload, default=str),
        }
        if move:            vals['move_id']           = move.id
        if picking:         vals['picking_id']        = picking.id
        if pos_order:       vals['pos_order_id']      = pos_order.id
        if stock_move:      vals['stock_move_id']     = stock_move.id
        if purchase_inbox:  vals['purchase_inbox_id'] = purchase_inbox.id
        if import_inbox:    vals['import_inbox_id']   = import_inbox.id
        record = self.sudo().create(vals)
        _logger.info('EBM queue: enqueued %s [%s] id=%s', operation, ref, record.id)
        return record

    # ─────────────────────────────────────────────────────────────────────────
    # Scheduled action entry point
    # ─────────────────────────────────────────────────────────────────────────

    @api.model
    def action_process_queue(self):
        """
        Called by the Odoo scheduler every minute.
        Iterates over ALL ebm-enabled+initialized companies so that a
        multi-company setup never has one company's queue starve another.
        Each company gets its own advisory lock attempt so a slow company
        doesn't block a fast one.
        """
        # Recover orphaned items across all companies first
        self._recover_orphaned_items()

        companies = self.env['res.company'].sudo().search([
            ('ebm_enabled', '=', True),
            ('ebm_initialized', '=', True),
        ])
        if not companies:
            _logger.debug('EBM queue: no active companies, nothing to process')
            return

        for company in companies:
            # Each company gets its own advisory lock key derived from the
            # base key + company id, so companies never block each other.
            lock_key = ADVISORY_LOCK_KEY + company.id
            acquired = self.with_company(company)._acquire_advisory_lock(lock_key)
            if not acquired:
                _logger.debug('EBM queue: lock busy for company %s, skipping', company.name)
                continue
            _logger.info('EBM queue: processing batch for company %s', company.name)
            try:
                self.with_company(company)._recover_unlinked_purchase_stock_lines()
                self.with_company(company)._recover_unconfirmed_stock_lines()
                self.with_company(company)._process_batch()
            except Exception:
                _logger.exception('EBM queue: unhandled error for company %s', company.name)

    # ─────────────────────────────────────────────────────────────────────────
    # Internal processing
    # ─────────────────────────────────────────────────────────────────────────

    def _acquire_advisory_lock(self, lock_key=None):
        """
        pg_try_advisory_xact_lock: acquires a transaction-level advisory lock.
        Returns True if we got the lock, False if another session holds it.
        The lock is automatically released at the end of this transaction.
        Each company uses its own derived key so companies never block each other.
        """
        key = lock_key if lock_key is not None else ADVISORY_LOCK_KEY
        self.env.cr.execute(
            'SELECT pg_try_advisory_xact_lock(%s)', (key,)
        )
        return self.env.cr.fetchone()[0]

    def _recover_orphaned_items(self):
        """
        Fix C-4/M-1: Reset items stuck in 'processing' state for longer
        than PROCESSING_TIMEOUT_MIN minutes. These are orphans from a
        crashed worker or interrupted cr.commit() cycle.
        """
        cutoff = fields.Datetime.now() - timedelta(minutes=PROCESSING_TIMEOUT_MIN)
        orphaned = self.sudo().search([
            ('status', '=', 'processing'),
            ('write_date', '<', cutoff),
        ])
        if orphaned:
            _logger.warning(
                'EBM queue: recovering %d orphaned processing items: %s',
                len(orphaned), orphaned.ids
            )
            orphaned.write({
                'status': 'retry',
                'last_error': 'Recovered from orphaned processing state (worker crash).',
            })

    def _recover_unlinked_purchase_stock_lines(self):
        """Retroactively link purchase/import ebm.stock.line records to their done pickings.

        Handles two timing gaps:
        1. _action_done() ran before VSDC confirmed the stock IO (vsdc_confirmed was False).
        2. Picking was validated before this backfill code existed (legacy records).

        Safe to run on every cron tick: the search returns an empty set once all
        stock lines are linked.
        """
        company = self.env.company
        unlinked = self.env['ebm.stock.line'].sudo().search([
            ('picking_id', '=', False),
            ('move_id', '!=', False),
            ('company_id', '=', company.id),
            ('sar_ty_cd', 'in', ['01', '02']),  # import (01) or purchase (02) incoming
        ])
        if not unlinked:
            return

        _logger.info(
            'EBM: recovering %d unlinked purchase/import stock line(s) for %s',
            len(unlinked), company.name,
        )
        for sl in unlinked:
            bill = sl.move_id
            if not bill or bill.move_type != 'in_invoice' or bill.state != 'posted':
                continue
            # bill → PO via bill line purchase_line_id
            po = bill.invoice_line_ids.mapped('purchase_line_id.order_id')[:1]
            if not po:
                continue
            picking = po.picking_ids.filtered(
                lambda p: p.state == 'done' and p.picking_type_code == 'incoming'
            )[:1]
            if picking:
                sl.sudo().write({'picking_id': picking.id})
                _logger.info(
                    'EBM: linked stock line %s (%s) → picking %s',
                    sl.id, sl.ref, picking.name,
                )

    def _recover_unconfirmed_stock_lines(self):
        """Recovery sweep for shadow qty updates that failed silently.

        If _update_ebm_shadow_qty() throws inside _write_back_to_source(), the
        exception is caught so VSDC success is preserved — but the queue item is
        already 'sent', meaning the cron will never retry it and ebm_rsd_qty is
        permanently un-decremented.

        This sweep finds ebm.stock.line rows that are still vsdc_confirmed=False
        but whose parent queue item is already 'sent', and re-runs the shadow qty
        update.  Safe on every cron tick: _update_ebm_shadow_qty() uses
        vsdc_confirmed=False as a guard so confirmed lines are never double-counted.

        Must be called inside the advisory lock to serialise qty writes.
        """
        unconfirmed = self.env['ebm.stock.line'].sudo().search([
            ('vsdc_confirmed', '=', False),
            ('ebm_queue_id.status', '=', 'sent'),
            ('ebm_queue_id.operation', '=', 'stock_io'),
            ('ebm_queue_id.company_id', '=', self.env.company.id),
        ])
        if not unconfirmed:
            return
        queue_items = unconfirmed.mapped('ebm_queue_id')
        _logger.warning(
            'EBM: recovering %d unconfirmed stock line(s) across %d queue item(s) for %s',
            len(unconfirmed), len(queue_items), self.env.company.name,
        )
        for qi in queue_items:
            try:
                qi._update_ebm_shadow_qty()
            except Exception as e:
                _logger.warning(
                    'EBM: shadow qty recovery failed for queue item %s [%s]: %s',
                    qi.id, qi.ref, e,
                )

    def _process_batch(self):
        """Process up to BATCH_SIZE pending/retry-due queue items.

        Fix H-7: Filter by company_id to avoid cross-company blocking.
        """
        now = fields.Datetime.now()
        domain = [
            ('company_id', '=', self.env.company.id),
            ('status', 'in', ['pending', 'retry']),
            '|',
            ('next_retry_at', '=', False),
            ('next_retry_at', '<=', now),
        ]
        items = self.sudo().search(domain, limit=BATCH_SIZE, order='create_date asc')
        if not items:
            return

        # Lock selected rows so no other worker touches them
        self.env.cr.execute(
            'SELECT id FROM ebm_queue WHERE id = ANY(%s) FOR UPDATE SKIP LOCKED',
            (items.ids,)
        )
        locked_ids = [r[0] for r in self.env.cr.fetchall()]
        if not locked_ids:
            return

        items = self.sudo().browse(locked_ids)

        # Fix C-4: Process items one-by-one with individual savepoints
        # instead of a blanket cr.commit(). Each item gets its own
        # savepoint so a failure in one doesn't affect others.
        for item in items:
            try:
                # Use a savepoint so each item is independent
                with self.env.cr.savepoint():
                    item.write({'status': 'processing'})
                    item._dispatch_item()
            except Exception as e:
                _logger.exception('EBM queue: unhandled exception on item %s', item.id)
                try:
                    item._mark_failed(str(e))
                except Exception:
                    _logger.exception('EBM queue: could not mark item %s as failed', item.id)

    def _dispatch_item(self, raise_user_errors=False):
        """Route one queue item to the correct VSDC method.

        raise_user_errors: when True (synchronous submission from a user action),
        a terminal purchase-code rejection (881–884) is re-raised as a UserError so
        the user sees the reason immediately, instead of being left in the queue.
        The cron path leaves it False so it never raises at the user.

        A duplicate-invoice-number rejection (924) is also terminal (marked dead by
        _mark_failed) but deliberately does NOT raise here — callers that want an
        interactive recovery path (account_move's "take next number" wizard, POS's
        auto-retry) check self.last_error / self.status after this call returns
        instead of catching an exception.
                # Fix D-1: Guard against duplicate dispatch from concurrent cron + post-commit
                # If already sent or processing by another worker, skip this attempt
                if self.status in ('sent', 'processing'):
                    _logger.info(
                        'EBM queue: item %s [%s] already %s, skipping duplicate dispatch',
                        self.id, self.ref, self.status
                    )
                    return

        """
        self.ensure_one()
        company = self.company_id

        if not company.ebm_initialized:
            self._mark_failed('Company EBM not initialized.')
            return

        # Fix M-4: Reject empty payloads
        if not self.payload_json or self.payload_json.strip() in ('', '{}'):
            self._mark_failed('Queue item has empty payload – cannot submit to VSDC.')
            return

        client = company._get_vsdc_client()
        payload = json.loads(self.payload_json)

        try:
            if self.operation in ('sale_invoice', 'refund', 'pos_sale', 'proforma'):
                result = client.save_sale(payload)
            elif self.operation == 'purchase':
                result = client.confirm_purchase(payload)
            elif self.operation == 'import_item':
                result = client.update_import_item(payload)
            elif self.operation == 'stock_io':
                result = client.save_stock_io(payload)
            elif self.operation == 'stock_master':
                item_cd = payload['itemCd']
                # Re-read rsdQty from the live shadow balance at dispatch time.
                # The value frozen in payload_json is stale on retries and wrong
                # when concurrent sales dispatched out of order.
                # Shared products have company_id = False, so the domain must
                # accept both company-owned and shared templates.
                tmpl = self.env['product.template'].sudo().search(
                    ['&', ('ebm_item_cd', '=', item_cd),
                     '|', ('company_id', '=', company.id), ('company_id', '=', False)],
                    limit=1,
                )
                if tmpl:
                    rsd, initialized = self.env['ebm.product.company']._get_stock(tmpl, company)
                else:
                    rsd, initialized = 0.0, False
                live_rsd = round(rsd, 2) if initialized else payload.get('rsdQty', 0)
                result = client.save_stock_master(
                    item_cd=item_cd,
                    rsd_qty=live_rsd,
                    user_id=payload.get('regrId', 'system'),
                    user_name=payload.get('regrNm', 'System'),
                )
            else:
                raise ValueError(f'Unknown operation: {self.operation}')
        except Exception as e:
            err = str(e)
            self._mark_failed(err)
            if raise_user_errors:
                pc_code = extract_purchase_code_error(err)
                if pc_code:
                    reason = EBM_RESPONSE_CODES.get(pc_code, 'Purchase code rejected by RRA')
                    raise UserError(
                        f"[{pc_code}] {reason}\n\n"
                        "Correct the EBM Purchase Code on the invoice and post again."
                    )
            return

        self._mark_sent(result)

    def _try_dispatch_now(self):
        """Best-effort synchronous dispatch, with the cron as fallback.

        Fires the item immediately (e.g. a synthetic stock_io / stock_master
        right after the invoice is signed) instead of waiting for the next cron
        tick. Wrapped in a savepoint so a downstream VSDC/DB failure can never
        roll back the already-signed parent document — on any failure the row
        simply stays in the queue and the cron retries it later.

        Never raises.
        """
        self.ensure_one()
        company = self.company_id
        if not (company.ebm_enabled and company.ebm_initialized):
            return
        try:
            with self.env.cr.savepoint():
                self.write({'status': 'processing'})
                self._dispatch_item()
        except Exception as e:
            _logger.warning(
                'EBM: immediate dispatch failed for %s [%s], will retry via cron: %s',
                self.operation, self.ref, e,
            )

    def _mark_sent(self, result):
        """Write success + receipt data back to queue row and source document."""
        rcpt = result.get('data') or result
        payload = json.loads(self.payload_json or '{}')
        
        # Construct exact A/B RT format required by RRA
        rcpt_no = rcpt.get('rcptNo', '')
        tot_rcpt_no = rcpt.get('totRcptNo', '')
        sales_ty = payload.get('salesTyCd', '')
        rcpt_ty = payload.get('rcptTyCd', '')
        
        if self.operation in ('sale_invoice', 'refund', 'proforma', 'pos_sale') and rcpt_no and tot_rcpt_no:
            final_rcpt_no = f"{rcpt_no}/{tot_rcpt_no} {sales_ty}{rcpt_ty}"
        else:
            final_rcpt_no = str(rcpt.get('sarNo', rcpt_no))

        # Fix D-3: Retry on serialization errors when writing receipt data.
        # This handles the race condition where cron + post-commit both try to write.
        for attempt in range(3):
            try:
                self.write({
                    'status':              'sent',
                    'last_error':          False,
                    'ebm_rcpt_no':         final_rcpt_no,
                    'ebm_intrl_data':      rcpt.get('intrlData', ''),
                    'ebm_rcpt_sign':       rcpt.get('rcptSign', ''),
                    'ebm_vsdc_rcpt_date':  rcpt.get('vsdcRcptPbctDate', ''),
                })
                self._write_back_to_source(rcpt, final_rcpt_no)
                break  # Success, exit retry loop
            except Exception as e:
                msg = str(e).lower()
                if 'serializ' in msg and attempt < 2:
                    # PostgreSQL serialization error — retry with backoff
                    import time
                    backoff = 0.1 * (2 ** attempt)  # 0.1s, 0.2s, 0.4s
                    _logger.warning(
                        'EBM: serialization error writing receipt for %s, retry %d/3 after %.1fs: %s',
                        self.ref, attempt + 1, backoff, e
                    )
                    time.sleep(backoff)
                    try:
                        # Roll back any partial write in this cursor
                        self.env.cr.rollback()
                    except Exception:
                        pass
                    continue
                else:
                    # Not a serialization error or last attempt — log and stop
                    _logger.warning('EBM: writeup error for %s (attempt %d/3): %s', self.ref, attempt + 1, e)
                    break

        # Fix M-9: Pass recordsets directly (empty recordsets are valid for create_log)
        self.env['ebm.log'].sudo().create_log(
            company=self.company_id,
            operation=self.operation,
            status='success',
            message=f'[Queue] {self.ref} → EBM receipt {rcpt.get("rcptNo")}',
            response=str(result),
            move=self.move_id if self.move_id else None,
            picking=self.picking_id if self.picking_id else None,
            pos_order=self.pos_order_id if self.pos_order_id else None,
            stock_move=self.stock_move_id if self.stock_move_id else None,
            rcpt_data=rcpt,
            payload_json=self.payload_json,
            receipt_type=f"{sales_ty}{rcpt_ty}" if sales_ty and rcpt_ty else None,
        )

    def _mark_failed(self, error_msg):
        """Increment retry counter or mark as dead if max retries exceeded."""
        new_count = self.retry_count + 1

        # Purchase-code rejection (881-884) is TERMINAL — retrying the same code can
        # never succeed. Mark it dead immediately with the human reason so it is never
        # silently retried; the synchronous caller raises a UserError to the user.
        pc_code = extract_purchase_code_error(error_msg)
        if pc_code:
            reason = EBM_RESPONSE_CODES.get(pc_code, 'Purchase code rejected by RRA')
            self.write({
                'status': 'dead',
                'retry_count': new_count,
                'last_error': f'[{pc_code}] {reason}',
            })
            self._write_status_to_source('error')
            self.env['ebm.log'].sudo().create_log(
                company=self.company_id,
                operation=self.operation,
                status='error',
                message=f'[Purchase code rejected] {self.ref} - [{pc_code}] {reason}',
                move=self.move_id if self.move_id else None,
                pos_order=self.pos_order_id if self.pos_order_id else None,
            )
            self._notify_dead(f'[{pc_code}] {reason}')
            return

        # Duplicate-invoice-number rejection (924) is also TERMINAL — the same stale
        # invcNo will be rejected identically on every retry until the counter is fixed.
        dup_code = extract_duplicate_invoice_error(error_msg)
        if dup_code:
            reason = EBM_RESPONSE_CODES.get(dup_code, 'Duplicate invoice number rejected by RRA')
            self.write({
                'status': 'dead',
                'retry_count': new_count,
                'last_error': f'[{dup_code}] {reason}',
            })
            self._write_status_to_source('error')
            self.env['ebm.log'].sudo().create_log(
                company=self.company_id,
                operation=self.operation,
                status='error',
                message=f'[Duplicate invoice number] {self.ref} - [{dup_code}] {reason}',
                move=self.move_id if self.move_id else None,
                pos_order=self.pos_order_id if self.pos_order_id else None,
            )
            self._notify_dead(f'[{dup_code}] {reason}')
            return

        if new_count >= MAX_RETRIES:
            self.write({'status': 'dead', 'retry_count': new_count,
                        'last_error': error_msg})
            _logger.error('EBM queue: item %s [%s] is DEAD after %s retries: %s',
                          self.id, self.ref, MAX_RETRIES, error_msg)
            self._write_status_to_source('error')
            self.env['ebm.log'].sudo().create_log(
                company=self.company_id,
                operation=self.operation,
                status='error',
                message=f'[Queue DEAD] {self.ref} - {error_msg}',
                move=self.move_id if self.move_id else None,
                picking=self.picking_id if self.picking_id else None,
                pos_order=self.pos_order_id if self.pos_order_id else None,
                stock_move=self.stock_move_id if self.stock_move_id else None, #
            )
            self._notify_dead(error_msg)
        else:
            # Exponential back-off: 2, 4, 8, 16, 32 minutes
            backoff_minutes = 2 ** new_count
            next_retry = fields.Datetime.now() + timedelta(minutes=backoff_minutes)
            self.write({
                'status':        'retry',
                'retry_count':   new_count,
                'last_error':    error_msg,
                'next_retry_at': next_retry,
            })
            _logger.warning(
                'EBM queue: item %s [%s] failed (attempt %s/%s). Retry in %s min. Error: %s',
                self.id, self.ref, new_count, MAX_RETRIES, backoff_minutes, error_msg
            )

    def _notify_dead(self, reason):
        """Push a same-day notice that this queue item permanently failed.

        Posts on the queue record itself (always supports chatter/activities,
        unlike res.company or stock.move, and carries the retry history and
        payload right there) — plus the linked document when one exists, for
        visibility to whoever is already following it. Additionally schedules a
        To-Do activity for company.ebm_alert_user_id if one is configured —
        without it, a dead item is only visible by checking the dashboard count,
        which is exactly the silent-divergence gap this is meant to close.
        """
        self.ensure_one()
        body = (
            f'EBM submission permanently failed ({self.operation}, ref={self.ref}): {reason}\n'
            'This item will not be retried automatically — review and resubmit manually.'
        )
        try:
            self.message_post(body=body)
        except Exception as e:
            _logger.warning('EBM: dead-letter chatter post failed for queue item %s: %s', self.id, e)
        doc = self.move_id or self.pos_order_id or self.picking_id
        if doc:
            try:
                doc.message_post(body=body)
            except Exception as e:
                _logger.warning('EBM: dead-letter document post failed for queue item %s: %s', self.id, e)
        alert_user = self.company_id.ebm_alert_user_id
        if alert_user:
            try:
                self.activity_schedule(
                    'mail.mail_activity_data_todo',
                    summary='EBM submission failed permanently',
                    note=body,
                    user_id=alert_user.id,
                )
            except Exception as e:
                _logger.warning('EBM: dead-letter activity failed for queue item %s: %s', self.id, e)

    def _write_back_to_source(self, rcpt, final_rcpt_no=None):
        """Push EBM receipt data back to the originating Odoo document."""
        vals = {
            'ebm_status':        'sent',
            'ebm_rcpt_no':       final_rcpt_no or rcpt.get('rcptNo', ''),
            'ebm_intrl_data':    rcpt.get('intrlData', ''),
            'ebm_rcpt_sign':     rcpt.get('rcptSign', ''),
        }
        if self.move_id:
            if self.operation in ('stock_io', 'stock_master'):
                # Synthetic stock op linked to an invoice — don't overwrite invoice receipt fields.
                # VSDC has already accepted this movement; downstream bookkeeping must never throw,
                # or the savepoint would roll back this row's 'sent' status and the cron would re-send.
                if self.operation == 'stock_io':
                    try:
                        self._update_ebm_shadow_qty()
                    except Exception as e:
                        _logger.warning('EBM: shadow qty update failed: %s', e)
                    try:
                        self._enqueue_stock_master_for_invoice(self.move_id)
                    except Exception as e:
                        _logger.warning('EBM: stock master enqueue failed for %s: %s', self.move_id.name, e)
                    try:
                        self.move_id._mark_so_lines_reported()
                    except Exception as e:
                        _logger.warning('EBM: SO reconciliation update failed for %s: %s', self.move_id.name, e)
                    try:
                        self._auto_validate_purchase_receipt()
                    except Exception as e:
                        _logger.warning('EBM: auto-validate picking failed for %s: %s', self.move_id.name, e)
                # stock_master: nothing to write back
            else:
                move_vals = {
                    **vals,
                    'ebm_vsdc_rcpt_date': rcpt.get('vsdcRcptPbctDate', ''),
                    'ebm_sdc_id':         rcpt.get('sdcId', ''),
                }
                # Never use response MRC — invoice MRC must be the configured MRC at send time only
                # Write-once duplicate-send guard: stamp the Odoo invoice name on first send.
                if not self.move_id.ebm_first_sent_ref:
                    move_vals['ebm_first_sent_ref'] = self.move_id.name
                self.move_id.sudo().write(move_vals)
                # Freeze the human-readable receipt fields at signing. Must never
                # throw — a snapshot failure cannot be allowed to roll back the
                # 'sent' status (that would trigger a duplicate re-send).
                try:
                    self.move_id.sudo()._store_ebm_receipt_snapshot()
                except Exception as e:
                    _logger.warning('EBM: receipt snapshot failed for %s: %s', self.move_id.name, e)
                # Persist to company for future loads
                if rcpt.get('sdcId') or rcpt.get('mrcNo'):
                    co = self.move_id.company_id.sudo()
                    update = {}
                    if rcpt.get('sdcId') and not co.ebm_sdc_id:
                        update['ebm_sdc_id'] = rcpt['sdcId']
                    if rcpt.get('mrcNo') and not co.ebm_mrc_no:
                        update['ebm_mrc_no'] = rcpt['mrcNo']
                    if update:
                        co.write(update)
                if self.operation == 'sale_invoice':
                    try:
                        self.move_id._enqueue_synthetic_stock_io()
                    except Exception as e:
                        reraise_db_error(e)
                        _logger.warning('EBM: synthetic stock IO failed for %s: %s', self.move_id.name, e)
                    try:
                        self._auto_validate_sale_delivery()
                    except Exception as e:
                        _logger.warning('EBM: auto-validate delivery failed for %s: %s', self.move_id.name, e)
                elif self.operation == 'refund':
                    try:
                        self.move_id._enqueue_synthetic_stock_refund_io()
                    except Exception as e:
                        reraise_db_error(e)
                        _logger.warning('EBM: synthetic refund stock IO failed for %s: %s', self.move_id.name, e)
                    try:
                        self._auto_return_sale_delivery()
                    except Exception as e:
                        _logger.warning('EBM: auto-return delivery failed for %s: %s', self.move_id.name, e)
                elif self.operation == 'purchase':
                    # The queue item links to the bill, not the inbox directly.
                    # Walk bill → PO → inbox and mark confirmed so the inbox status reflects reality.
                    try:
                        po = self.move_id._get_purchase_order()
                        inbox = po.ebm_purchase_inbox_id if po else None
                        if inbox and not inbox.rra_confirmed:
                            inbox.sudo().write({'rra_confirmed': True, 'status': 'approved'})
                    except Exception as e:
                        _logger.warning('EBM: purchase inbox write-back failed for %s: %s', self.move_id.name, e)
        elif self.picking_id:
            if self.operation == 'stock_io':
                self.picking_id.sudo().write({
                    'ebm_status':  'sent',
                    'ebm_sar_no':  rcpt.get('sarNo', self.ref),
                })
                # Enqueue stock master and immediately dispatch (don't wait for cron).
                # Must never throw — an enqueue failure here would otherwise propagate out of
                # _write_back_to_source and roll back this row's already-recorded 'sent' status,
                # causing the stock_io to be resent to RRA on the next retry.
                try:
                    queue_items = self._enqueue_stock_master_for_picking(self.picking_id)
                except Exception as e:
                    _logger.warning('EBM: stock master enqueue failed for %s: %s', self.picking_id.name, e)
                    queue_items = []
                for queue_item in queue_items:
                    try:
                        queue_item._try_dispatch_now()
                    except Exception as e:
                        _logger.warning('EBM: immediate dispatch of stock master failed: %s', e)
                        # Queue item is still pending; cron will retry
            # stock_master: picking already marked sent by its parent stock_io — nothing to write
        elif self.pos_order_id:
            if self.operation in ('stock_io', 'stock_master'):
                # Synthetic stock op linked to a POS order — don't overwrite POS receipt fields.
                # VSDC already accepted the movement; downstream bookkeeping must never throw.
                if self.operation == 'stock_io':
                    try:
                        self._update_ebm_shadow_qty()
                    except Exception as e:
                        _logger.warning('EBM: shadow qty update failed: %s', e)
                    try:
                        self._enqueue_stock_master_for_pos(self.pos_order_id)
                    except Exception as e:
                        _logger.warning('EBM: POS stock master enqueue failed for %s: %s', self.pos_order_id.name, e)
                # stock_master: nothing to write back
            else:
                pos_vals = {
                    **vals,
                    'ebm_vsdc_rcpt_date': rcpt.get('vsdcRcptPbctDate', ''),
                    'ebm_sdc_id':         rcpt.get('sdcId', ''),
                    # Never use response mrcNo — POS MRC must be the company's configured field only
                }
                # Write-once duplicate-send guard — mirrors the account.move ebm_first_sent_ref logic.
                if not self.pos_order_id.ebm_first_sent_ref:
                    pos_vals['ebm_first_sent_ref'] = self.pos_order_id.pos_reference or self.pos_order_id.name
                self.pos_order_id.sudo().write(pos_vals)
                # Freeze the human-readable receipt fields at signing (never throws).
                try:
                    self.pos_order_id.sudo()._store_ebm_receipt_snapshot()
                except Exception as e:
                    _logger.warning('EBM: POS receipt snapshot failed for %s: %s', self.pos_order_id.name, e)
                # Also persist sdcId/mrcNo to the company so future POS sessions load them
                if rcpt.get('sdcId') or rcpt.get('mrcNo'):
                    co = self.pos_order_id.company_id.sudo()
                    update = {}
                    if rcpt.get('sdcId') and not co.ebm_sdc_id:
                        update['ebm_sdc_id'] = rcpt['sdcId']
                    if rcpt.get('mrcNo') and not co.ebm_mrc_no:
                        update['ebm_mrc_no'] = rcpt['mrcNo']
                    if update:
                        co.write(update)
                if self.operation == 'pos_sale':
                    # Own transaction, after this one commits — see
                    # pos.order._enqueue_synthetic_stock_postcommit for why.
                    self.pos_order_id._enqueue_synthetic_stock_postcommit()
        elif self.stock_move_id:
            if self.operation == 'stock_io':
                self.stock_move_id.sudo().write({
                    'ebm_status': 'sent',
                    'ebm_sar_no': rcpt.get('sarNo', self.ref),
                })
                # Update local shadow stock FIRST, then enqueue stock_master so
                # it reads the freshly-updated ebm_rsd_qty as the rsdQty value.
                try:
                    self._update_shadow_qty_for_adjustment(self.stock_move_id)
                except Exception as e:
                    _logger.warning('EBM: shadow qty update failed for adjustment %s: %s', self.stock_move_id.id, e)
                try:
                    self._enqueue_stock_master_for_stock_move(self.stock_move_id)
                except Exception as e:
                    _logger.warning('EBM: stock master enqueue failed for adjustment %s: %s', self.stock_move_id.id, e)
            # stock_master: nothing to write back
        elif self.purchase_inbox_id:
            # Inbox approval/rejection — the decision is encoded in the payload.
            payload = json.loads(self.payload_json or '{}')
            inbox_vals = {
                'rra_confirmed': True,
                'status': 'rejected' if payload.get('pchsSttsCd') == '04' else 'approved',
            }
            self.purchase_inbox_id.sudo().write(inbox_vals)
        elif self.import_inbox_id:
            payload = json.loads(self.payload_json or '{}')
            code = payload.get('imptItemSttsCd')
            self.import_inbox_id.sudo().write({
                'rra_confirmed': True,
                'status': 'rejected' if code == '4' else 'approved',
                'impt_item_stts_cd': code,
            })
            # Approval: mark the linked bill as sent so the stock_io gate check
            # (ebm_status == 'sent') passes when stock_io confirms next.
            # Also attempt validation immediately in case stock_io already confirmed
            # first (import_item failed and was retried after stock_io succeeded).
            if code == '3':
                inbox = self.import_inbox_id
                if inbox.move_id and inbox.move_id.ebm_status in ('pending', 'queued'):
                    try:
                        inbox.move_id.sudo().write({'ebm_status': 'sent'})
                    except Exception as e:
                        _logger.warning(
                            'EBM: bill status update after import approve failed: %s', e,
                        )
                if inbox.po_id and self.company_id.ebm_auto_validate_receipt:
                    po = inbox.po_id
                    to_validate = po.picking_ids.filtered(
                        lambda p: p.state == 'assigned' and p.picking_type_code == 'incoming'
                    )
                    for picking in to_validate:
                        try:
                            self._fill_and_validate(picking)
                        except Exception as e:
                            _logger.warning(
                                'EBM: auto-validate after import approve failed for %s: %s',
                                picking.name, e,
                            )
        else:
            # No linked document — manual adjustment (e.g. EBM stock adjustment wizard).
            # Shadow qty was already updated eagerly in the wizard, but re-run here to
            # handle cron retries where the eager update may not have run.
            if self.operation == 'stock_io':
                try:
                    self._update_ebm_shadow_qty()
                except Exception as e:
                    _logger.warning(
                        'EBM: shadow qty update failed for unlinked adjustment %s: %s',
                        self.ref, e,
                    )
                # Send saveStockMaster so RRA's stockMaster reflects the reconciled qty
                try:
                    self._enqueue_stock_master_for_unlinked_adjustment()
                except Exception as e:
                    _logger.warning(
                        'EBM: stock master enqueue failed for unlinked adjustment %s: %s',
                        self.ref, e,
                    )

    @staticmethod
    def _fill_and_validate(picking):
        """Mark the reserved quantities as picked, then validate.

        stock.move.line has no qty_done field: the reserved qty already sits in
        ml.quantity, and _action_done() only processes moves flagged as picked.
        """
        picking.move_ids.filtered(lambda m: m.state not in ('done', 'cancel')).picked = True
        picking.with_context(skip_immediate=True, skip_backorder=True)._action_done()

    def _auto_validate_purchase_receipt(self):
        """Validate the stock receipt linked to this bill once RRA confirms the stock_io.

        Runs inside _write_back_to_source(), which is inside a savepoint. Any UserError
        from the gate checks (e.g. ebm_status not yet 'sent') is caught by the caller and
        logged as a warning — the receipt stays in 'assigned' state for manual retry.
        """
        company = self.company_id
        if not company.ebm_auto_validate_receipt:
            _logger.info('EBM auto-validate: skipped (ebm_auto_validate_receipt is off) for %s', self.move_id.name)
            return
        po = self.move_id._get_purchase_order()
        if not po:
            _logger.info('EBM auto-validate: no PO found for bill %s', self.move_id.name)
            return
        all_pickings = po.picking_ids
        to_validate = all_pickings.filtered(
            lambda p: p.state == 'assigned' and p.picking_type_code == 'incoming'
        )
        _logger.info(
            'EBM auto-validate: bill=%s po=%s all_pickings=%s states=%s to_validate=%s',
            self.move_id.name, po.name,
            all_pickings.mapped('name'),
            all_pickings.mapped('state'),
            to_validate.mapped('name'),
        )
        for picking in to_validate:
            self._fill_and_validate(picking)
            _logger.info(
                'EBM auto-validate: picking %s state after _action_done = %s',
                picking.name, picking.state,
            )

    def _auto_validate_sale_delivery(self):
        """Validate the outgoing delivery once RRA confirms the sale invoice.

        Mirror of _auto_validate_purchase_receipt — called from _write_back_to_source()
        after ebm_status is set to 'sent', so the delivery gate check passes.
        Any UserError is caught by the caller and logged; delivery stays 'assigned'.
        """
        company = self.company_id
        # Training/proforma sends fire no stockIO at RRA (_enqueue_synthetic_stock_io
        # skips them), so the local delivery must never be validated — and leaving it
        # 'assigned' would keep the quantities reserved (untradeable) forever. Delete
        # it instead (releases the reservation; falls back to cancel). Runs regardless
        # of the auto-validate setting: the gate blocks manual validation anyway.
        if not self.move_id._ebm_is_fiscal_sale():
            self._drop_nonfiscal_sale_delivery()
            return
        if not company.ebm_auto_validate_delivery:
            return
        so = self.move_id.invoice_line_ids.sale_line_ids.order_id
        if not so:
            return
        to_validate = so.picking_ids.filtered(
            lambda p: p.state == 'assigned' and p.picking_type_code == 'outgoing'
        )
        for picking in to_validate:
            self._fill_and_validate(picking)

    def _drop_nonfiscal_sale_delivery(self):
        """Delete the pending delivery of a training/proforma sale once the VSDC
        confirms it.

        A non-fiscal sale sends no stockIO to RRA, so its delivery can never be
        validated (the gate in stock_picking._action_done blocks it) — but a
        picking left 'assigned' keeps its quantities reserved and untradeable.
        Core stock.picking.unlink() cancels the moves first (releasing the
        reservation) and only refuses for done pickings, which are skipped here
        anyway. If unlink still fails (access rules, chained moves), fall back to
        cancelling so the reservation is released either way. The audit note goes
        on the sale order, which outlives the deleted picking.
        """
        move = self.move_id
        so = move.invoice_line_ids.sale_line_ids.order_id
        if not so:
            return
        to_drop = so.picking_ids.filtered(
            lambda p: p.picking_type_code == 'outgoing'
            and p.state not in ('done', 'cancel')
        )
        if not to_drop:
            return
        names = ', '.join(to_drop.mapped('name'))
        doc_ty = 'Proforma' if (move.ebm_sales_ty_cd or 'N') == 'P' else 'Training'
        try:
            to_drop.sudo().unlink()
            outcome = 'deleted'
        except Exception as e:
            _logger.warning(
                'EBM: could not delete non-fiscal delivery %s (%s) — cancelling instead',
                names, e,
            )
            to_drop.sudo().action_cancel()
            outcome = 'cancelled'
        so.message_post(body=(
            f'Delivery {names} {outcome} automatically: invoice {move.name} was '
            f'confirmed as {doc_ty} — no stock movement was reported to RRA, so no '
            'local stock may move either. Reserved quantities have been released.'
        ))
        _logger.info(
            'EBM: %s delivery %s for non-fiscal (training/proforma) sale %s — '
            'reservation released, no stockIO was sent to RRA',
            outcome, names, move.name,
        )

    def _auto_return_sale_delivery(self):
        """Create and validate a stock return when RRA confirms a credit note.

        Since every delivery in this flow matches the full invoice quantity (RRA
        requirement), the return always mirrors the original delivery completely.
        Uses Odoo's stock.return.picking wizard to produce a correctly linked
        return picking, then validates it via _fill_and_validate().
        An idempotency guard skips creation if a return for that delivery already
        exists (safe for cron retries).
        """
        company = self.company_id
        if not company.ebm_auto_return_delivery:
            _logger.info('EBM auto-return: skipped (ebm_auto_return_delivery is off) for %s', self.move_id.name)
            return
        credit_note = self.move_id
        original_invoice = credit_note.reversed_entry_id
        # Mirror of _enqueue_synthetic_stock_refund_io's skip: a training/proforma
        # refund (either side) sends no return stockIO to RRA, so no local return
        # picking may be created or validated either.
        if not credit_note._ebm_is_fiscal_sale() or (
                original_invoice and not original_invoice._ebm_is_fiscal_sale()):
            _logger.info(
                'EBM auto-return: skipped for %s — training/proforma document, '
                'no return stockIO was sent to RRA so local stock must not move',
                credit_note.name,
            )
            return
        if not original_invoice:
            _logger.info('EBM auto-return: no reversed_entry_id on %s', credit_note.name)
            return
        so = original_invoice.invoice_line_ids.sale_line_ids.order_id
        if not so:
            _logger.info('EBM auto-return: no sale order found for %s → %s', credit_note.name, original_invoice.name)
            return
        done_pickings = so.picking_ids.filtered(
            lambda p: p.state == 'done' and p.picking_type_code == 'outgoing'
        )
        _logger.info(
            'EBM auto-return: credit=%s orig=%s so=%s done_deliveries=%s',
            credit_note.name, original_invoice.name, so.mapped('name'),
            done_pickings.mapped('name'),
        )
        for picking in done_pickings:
            # Idempotency: skip if a return for this delivery already exists
            existing = self.env['stock.picking'].search([
                ('origin', 'like', picking.name),
                ('picking_type_code', '=', 'incoming'),
                ('state', 'not in', ('draft', 'cancel')),
            ], limit=1)
            if existing:
                _logger.info(
                    'EBM auto-return: return for %s already exists (%s), skipping',
                    picking.name, existing.name,
                )
                continue
            # Odoo 20 removed the stock.return.picking wizard: the return is created
            # straight from the delivery, as a draft whose quantities may be 0.
            return_picking = picking._create_return()
            # Fill from the original move's done qty
            # (in this flow delivery qty always equals invoice qty per RRA requirement)
            for return_move in return_picking.move_ids:
                move = return_move.origin_returned_move_id
                return_move.product_uom_qty = move.quantity or move.product_uom_qty
            return_picking.action_confirm()
            return_picking.action_assign()
            if return_picking.state == 'assigned':
                self._fill_and_validate(return_picking)
            _logger.info(
                'EBM auto-return: created %s for delivery %s (state: %s)',
                return_picking.name, picking.name, return_picking.state,
            )

    def _enqueue_stock_master_for_picking(self, picking):
        """Enqueue one saveStockMaster per distinct product after stock IO is confirmed sent.
        Returns list of enqueued queue items so caller can immediately dispatch them.

        Deliberately does NOT link picking=picking on the queue row: ebm_queue_unique_pending_picking
        only allows one pending/processing (picking_id, operation) row at a time, so a picking with
        2+ distinct products would have every enqueue after the first hit a duplicate-key error,
        poisoning the transaction and rolling back the just-recorded stock_io success — causing the
        same stock_io to be resent to RRA on every retry. Same fix already applied in
        _enqueue_stock_master_for_invoice for the same reason.
        """
        # Read user from the parent stock_io payload — this was captured when the user
        # validated the picking, so it reflects the real user rather than the cron runner.
        parent_payload = json.loads(self.payload_json or '{}')
        user_id = parent_payload.get('regrId') or (self.env.user.login or 'system')[:20]
        user_name = parent_payload.get('regrNm') or (self.env.user.name or 'System')[:20]
        seen = set()
        queue_items = []
        for move in picking.move_ids.filtered(lambda m: m.state == 'done' and m.product_id):
            product = move.product_id
            if product.id in seen:
                continue
            seen.add(product.id)
            tmpl = product.product_tmpl_id
            item_cd = (tmpl.ebm_item_cd or tmpl.default_code or f'PRD{product.id}')[:20]
            self.env['ebm.queue'].sudo().search([
                ('operation', '=', 'stock_master'),
                ('status', 'in', ['pending', 'retry']),
                ('ref', '=like', f'StockMaster:{item_cd}@%'),
                ('company_id', '=', picking.company_id.id),
            ]).write({'status': 'cancelled'})
            queue_item = self.env['ebm.queue'].sudo().enqueue(
                operation='stock_master',
                ref=f'StockMaster:{item_cd}@{picking.name}',
                payload={
                    'itemCd':  item_cd,
                    'rsdQty':  round(product.with_company(picking.company_id).qty_available, 2),
                    'regrId':  user_id,
                    'regrNm':  user_name,
                },
                company=picking.company_id,
            )
            queue_items.append(queue_item)
        return queue_items

    def _enqueue_stock_master_for_invoice(self, move):
        """Enqueue one saveStockMaster per distinct storable product on the invoice."""
        parent_payload = json.loads(self.payload_json or '{}')
        user_id = parent_payload.get('regrId') or (self.env.user.login or 'system')[:20]
        user_name = parent_payload.get('regrNm') or (self.env.user.name or 'System')[:20]
        seen = set()
        for line in move.invoice_line_ids.filtered(
            lambda l: l.product_id and l.display_type == 'product'
            and l.product_id.is_storable
        ):
            product = line.product_id
            if product.id in seen:
                continue
            seen.add(product.id)
            tmpl = product.product_tmpl_id
            item_cd = (tmpl.ebm_item_cd or tmpl.default_code or f'PRD{product.id}')[:20]
            rsd, initialized = self.env['ebm.product.company']._get_stock(tmpl, move.company_id)
            rsd_qty = rsd if initialized else product.with_company(move.company_id).qty_available
            # Collapse any pending/retry stock_master for this item — only the
            # freshest snapshot matters (saveStockMaster is last-write-wins).
            self.env['ebm.queue'].sudo().search([
                ('operation', '=', 'stock_master'),
                ('status', 'in', ['pending', 'retry']),
                ('ref', '=like', f'StockMaster:{item_cd}@%'),
                ('company_id', '=', move.company_id.id),
            ]).write({'status': 'cancelled'})
            queue_item = self.env['ebm.queue'].sudo().enqueue(
                operation='stock_master',
                ref=f'StockMaster:{item_cd}@{move.name}',
                payload={
                    'itemCd': item_cd,
                    'rsdQty': round(rsd_qty, 2),
                    'regrId': user_id,
                    'regrNm': user_name,
                },
                # No document link — avoids unique index conflicts for multi-product invoices
                company=move.company_id,
            )
            # Fire immediately; cron remains the fallback on failure.
            queue_item._try_dispatch_now()

    def _enqueue_stock_master_for_pos(self, pos_order):
        """Enqueue one saveStockMaster per distinct storable product on the POS order."""
        parent_payload = json.loads(self.payload_json or '{}')
        user_id = parent_payload.get('regrId') or (self.env.user.login or 'system')[:20]
        user_name = parent_payload.get('regrNm') or (self.env.user.name or 'System')[:20]
        seen = set()
        for line in pos_order.lines.filtered(
            lambda l: l.product_id and l.product_id.is_storable and l.qty != 0
        ):
            product = line.product_id
            if product.id in seen:
                continue
            seen.add(product.id)
            tmpl = product.product_tmpl_id
            item_cd = (tmpl.ebm_item_cd or tmpl.default_code or f'PRD{product.id}')[:20]
            rsd, initialized = self.env['ebm.product.company']._get_stock(tmpl, pos_order.company_id)
            rsd_qty = rsd if initialized else product.with_company(pos_order.company_id).qty_available
            self.env['ebm.queue'].sudo().search([
                ('operation', '=', 'stock_master'),
                ('status', 'in', ['pending', 'retry']),
                ('ref', '=like', f'StockMaster:{item_cd}@%'),
                ('company_id', '=', pos_order.company_id.id),
            ]).write({'status': 'cancelled'})
            queue_item = self.env['ebm.queue'].sudo().enqueue(
                operation='stock_master',
                ref=f'StockMaster:{item_cd}@{pos_order.pos_reference or pos_order.name}',
                payload={
                    'itemCd': item_cd,
                    'rsdQty': round(rsd_qty, 2),
                    'regrId': user_id,
                    'regrNm': user_name,
                },
                # No document link — avoids unique index conflicts for multi-product orders
                company=pos_order.company_id,
            )
            # Fire immediately; cron remains the fallback on failure.
            queue_item._try_dispatch_now()

    def _update_shadow_qty_for_adjustment(self, stock_move):
        """Update ebm_rsd_qty after a standalone inventory adjustment is VSDC-confirmed.

        Called from _write_back_to_source when operation='stock_io' and stock_move_id
        is set. Reads direction from sarTyCd in the payload:
          '06' = Incoming (inventory → internal) → shadow increases
          '16' = Outgoing (internal → inventory) → shadow decreases
          '13' = Outgoing scrap (stock.move.is_scrap) → shadow decreases
        """
        payload = json.loads(self.payload_json or '{}')
        sar_ty_cd = payload.get('sarTyCd', '')
        if sar_ty_cd not in ('06', '16') and not (sar_ty_cd == SCRAP_SAR_TY_CD and stock_move.is_scrap):
            return
        item_list = payload.get('itemList', [])
        qty = float(item_list[0].get('qty', 0.0)) if item_list else 0.0
        if not qty:
            return

        product = stock_move.product_id
        if not product:
            return
        tmpl = product.product_tmpl_id

        with self.env.cr.savepoint():
            self.env.cr.execute(
                "SELECT pg_try_advisory_xact_lock(hashtext(%s))",
                [f'ebm_rsd_{tmpl.id}'],
            )
            rsd, initialized = self.env['ebm.product.company']._get_stock(tmpl, self.company_id)
            current_rsd = rsd if initialized else 0.0
            signed = qty if sar_ty_cd == '06' else -qty
            new_rsd = round(current_rsd + signed, 4)
            tmpl.sudo().write({'ebm_rsd_qty': new_rsd, 'ebm_rsd_initialized': True})
            self.env['ebm.product.company'].sudo()._upsert(
                tmpl, self.company_id, {'ebm_rsd_qty': new_rsd, 'ebm_rsd_initialized': True},
            )
            _logger.info(
                'EBM shadow update [%s] adj %s: %.4f → %.4f',
                tmpl.name, sar_ty_cd, current_rsd, new_rsd,
            )

    def _enqueue_stock_master_for_stock_move(self, stock_move):
        """Enqueue one saveStockMaster after stock adjustment is confirmed sent."""
        parent_payload = json.loads(self.payload_json or '{}')
        user_id = parent_payload.get('regrId') or (self.env.user.login or 'system')[:20]
        user_name = parent_payload.get('regrNm') or (self.env.user.name or 'System')[:20]

        product = stock_move.product_id
        if not product:
            return
        tmpl = product.product_tmpl_id
        item_cd = (tmpl.ebm_item_cd or tmpl.default_code or f'PRD{product.id}')[:20]
        rsd, initialized = self.env['ebm.product.company']._get_stock(tmpl, stock_move.company_id)
        rsd_qty = rsd if initialized else product.with_company(stock_move.company_id).qty_available
        queue_item = self.env['ebm.queue'].sudo().enqueue(
            operation='stock_master',
            ref=f'StockMaster:{item_cd}@ADJ{stock_move.id}',
            payload={
                'itemCd': item_cd,
                'rsdQty': round(rsd_qty, 2),
                'regrId': user_id,
                'regrNm': user_name,
            },
            company=stock_move.company_id,
        )
        # Fire immediately; cron remains the fallback on failure.
        queue_item._try_dispatch_now()

    def _enqueue_stock_master_for_unlinked_adjustment(self):
        """Enqueue saveStockMaster for each product on a wizard adjustment (no document link).
        Reads products from the linked ebm.stock.line records."""
        parent_payload = json.loads(self.payload_json or '{}')
        user_id = parent_payload.get('regrId') or (self.env.user.login or 'system')[:20]
        user_name = parent_payload.get('regrNm') or (self.env.user.name or 'System')[:20]
        stock_lines = self.env['ebm.stock.line'].sudo().search([
            ('ebm_queue_id', '=', self.id),
        ])
        seen = set()
        for sl in stock_lines:
            product = sl.product_id
            if product.id in seen:
                continue
            seen.add(product.id)
            tmpl = product.product_tmpl_id
            item_cd = (tmpl.ebm_item_cd or tmpl.default_code or f'PRD{product.id}')[:20]
            rsd, initialized = self.env['ebm.product.company']._get_stock(tmpl, self.company_id)
            rsd_qty = rsd if initialized else product.with_company(self.company_id).qty_available
            queue_item = self.env['ebm.queue'].sudo().enqueue(
                operation='stock_master',
                ref=f'StockMaster:{item_cd}@{self.ref}',
                payload={
                    'itemCd': item_cd,
                    'rsdQty': round(rsd_qty, 2),
                    'regrId': user_id,
                    'regrNm': user_name,
                },
                company=self.company_id,
            )
            queue_item._try_dispatch_now()

    def _update_ebm_shadow_qty(self):
        """Update product.ebm_rsd_qty and confirm ebm.stock.line records
        after a stock_io is confirmed by VSDC. Called inside the advisory lock,
        so updates are serialised and the shadow qty is always consistent."""
        stock_lines = self.env['ebm.stock.line'].sudo().search([
            ('ebm_queue_id', '=', self.id),
            ('vsdc_confirmed', '=', False),
        ])
        for sl in stock_lines:
            tmpl = sl.product_id.product_tmpl_id
            rsd, initialized = self.env['ebm.product.company']._get_stock(tmpl, self.company_id)
            product_co = sl.product_id.with_company(self.company_id)
            if initialized:
                base = rsd
            elif sl.sar_ty_cd == '06':
                # Informal purchase: goods not physically received in Odoo, so
                # qty_available excludes this purchase — seed from qty_available as-is.
                base = product_co.qty_available
            elif self._stock_line_receipt_done(sl):
                # Receipt already validated before this stock_io confirmed — e.g. imports'
                # _write_back_to_source(import_inbox_id branch) defensively validates the
                # picking the moment updateImportItems confirms, which in the normal flow
                # (import_item before stock_io) runs BEFORE this code. qty_available already
                # includes sl.qty here, so it must be backed out or the seed double-counts.
                base = product_co.qty_available - sl.qty
            else:
                # Formal purchase/import/sale (first initialization), receipt not yet
                # validated: qty_available is still the pre-move balance — the incoming
                # quantity (sl.qty) will be applied when goods arrive.
                base = product_co.qty_available
            new_rsd = base + sl.qty   # qty is signed (neg=out, pos=in)
            tmpl.sudo().write({'ebm_rsd_qty': new_rsd, 'ebm_rsd_initialized': True})
            self.env['ebm.product.company'].sudo()._upsert(
                tmpl, self.company_id, {'ebm_rsd_qty': new_rsd, 'ebm_rsd_initialized': True},
            )
            sl.sudo().write({'rsd_qty': new_rsd, 'vsdc_confirmed': True})

    @staticmethod
    def _stock_line_receipt_done(sl):
        """True if the physical receipt for this stock line has already been validated.

        sl.picking_id itself is unreliable for this check: _enqueue_purchase_stock_io
        creates the ebm.stock.line WITHOUT a picking_id (only ref/product/qty/sar_ty_cd/
        move_id are set), then immediately dispatches synchronously in the same
        transaction — picking_id only gets backfilled later, by a separate recovery
        pass, once the timing gap has already closed. So at the exact moment this is
        evaluated, sl.picking_id can still be empty even though the picking it will
        eventually be linked to is already done. Resolve it via the move's own PO
        instead, which doesn't depend on that backfill having run yet.
        """
        if sl.picking_id:
            return sl.picking_id.state == 'done'
        if sl.move_id:
            po = sl.move_id._get_purchase_order()
            incoming = po.picking_ids.filtered(lambda p: p.picking_type_code == 'incoming')
            return bool(incoming) and all(p.state == 'done' for p in incoming)
        return False

    def _write_status_to_source(self, status):
        if self.move_id:
            # Don't overwrite invoice status for synthetic stock ops — invoice is already sent
            if self.operation not in ('stock_io', 'stock_master'):
                self.move_id.sudo().write({'ebm_status': status})
        elif self.picking_id:
            self.picking_id.sudo().write({'ebm_status': status})
        elif self.pos_order_id:
            # Don't overwrite POS status for synthetic stock ops — the order is already sent
            if self.operation not in ('stock_io', 'stock_master'):
                self.pos_order_id.sudo().write({'ebm_status': status})
        elif self.stock_move_id:
            # Don't overwrite status for synthetic stock_master ops — adjustment is already sent
            if self.operation not in ('stock_master',):
                self.stock_move_id.sudo().write({'ebm_status': status})

    # ─────────────────────────────────────────────────────────────────────────
    # Dashboard data
    # ─────────────────────────────────────────────────────────────────────────

    @api.model
    def get_dashboard_data(self):
        """
        Returns all data needed by the EBM dashboard in one RPC call.
        Called by the OWL dashboard component on mount and on refresh.
        """
        today_start = fields.Datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        cr = self.env.cr

        allowed_company_ids = tuple(self.env.companies.ids)
        if not allowed_company_ids:
            allowed_company_ids = (-1,)

        # ── Today's global KPIs ──────────────────────────────────────────────
        cr.execute("""
            SELECT
                COUNT(*) FILTER (WHERE status = 'sent'
                    AND write_date >= %s)        AS sent_today,
                COUNT(*) FILTER (WHERE status IN ('pending','processing','retry'))
                                                  AS pending_now,
                COUNT(*) FILTER (WHERE status = 'dead')
                                                  AS failed_total,
                COUNT(*) FILTER (WHERE status = 'dead'
                    AND write_date >= %s)         AS failed_today
            FROM ebm_queue
            WHERE company_id IN %s
        """, (today_start, today_start, allowed_company_ids))
        row = cr.fetchone()
        kpis = {
            'sent_today':   row[0],
            'pending_now':  row[1],
            'failed_total': row[2],
            'failed_today': row[3],
        }

        # ── Per-company breakdown ────────────────────────────────────────────
        cr.execute("""
            SELECT
                c.id,
                c.name,
                c.ebm_initialized,
                c.ebm_last_sync_dt,
                c.ebm_last_purchase_req_dt,
                c.ebm_last_import_req_dt,
                c.ebm_last_notice_req_dt,
                COUNT(q.id) FILTER (WHERE q.status = 'sent'
                    AND q.write_date >= %s)       AS sent_today,
                COUNT(q.id) FILTER (WHERE q.status IN ('pending','processing','retry'))
                                                  AS pending_now,
                COUNT(q.id) FILTER (WHERE q.status = 'dead')
                                                  AS failed_total
            FROM res_company c
            LEFT JOIN ebm_queue q ON q.company_id = c.id
            WHERE c.ebm_enabled = TRUE AND c.id IN %s
            GROUP BY c.id, c.name, c.ebm_initialized, c.ebm_last_sync_dt,
                     c.ebm_last_purchase_req_dt, c.ebm_last_import_req_dt, c.ebm_last_notice_req_dt
            ORDER BY c.name
        """, (today_start, allowed_company_ids))
        companies = []
        for r in cr.fetchall():
            companies.append({
                'id':                r[0],
                'name':              r[1],
                'initialized':       r[2],
                # ebm_last_sync_dt is a Char field already in RRA format
                # (YYYYMMDDHHMMSS) and already in Rwanda local time — pass through as-is.
                'last_sync':         r[3] or None,
                'last_purchase_req': fields.Datetime.to_string(r[4]) if r[4] else None,
                'last_import_req':   fields.Datetime.to_string(r[5]) if r[5] else None,
                'last_notice_req':   fields.Datetime.to_string(r[6]) if r[6] else None,
                'sent_today':        r[7],
                'pending_now':       r[8],
                'failed_total':      r[9],
            })
        kpis['active_companies'] = len([c for c in companies if c['initialized']])

        # ── Failing items (dead) — most recent 50 ───────────────────────────
        dead_items = self.sudo().search(
            [('status', '=', 'dead'), ('company_id', 'in', allowed_company_ids)],
            limit=50,
            order='write_date desc',
        )
        failing = []
        for item in dead_items:
            failing.append({
                'id':          item.id,
                'ref':         item.ref,
                'operation':   dict(item._fields['operation'].selection).get(
                                   item.operation, item.operation),
                'company':     item.company_id.name,
                'retry_count': item.retry_count,
                'last_error':  (item.last_error or '')[:120],
                'write_date':  fields.Datetime.to_string(item.write_date),
            })

        # ── Stock divergence: products where EBM qty ≠ actual stock ────────────
        diverged = []
        company_stocks = self.env['ebm.product.company'].sudo().search([
            ('company_id', '=', self.env.company.id),
            ('ebm_rsd_initialized', '=', True),
            ('product_tmpl_id.is_storable', '=', True),
        ])
        for cs in company_stocks:
            tmpl = cs.product_tmpl_id
            actual = tmpl.qty_available
            ebm_q  = cs.ebm_rsd_qty
            if abs(actual - ebm_q) > 0.001:
                diverged.append({
                    'id':          tmpl.id,
                    'name':        tmpl.name,
                    'ebm_qty':     round(ebm_q, 2),
                    'actual_qty':  round(actual, 2),
                    'diff':        round(actual - ebm_q, 2),
                })

        # ── Unmatched: stock lines confirmed by VSDC but no physical picking yet ──
        # Adjustment-family codes ('06', '13', '16') and internal transfers ('12')
        # have no physical picking to wait for — UNLESS they are backed by a
        # commercial document (move_id set). Informal purchases use sarTyCd '06'
        # but still have a bill (move_id != False) and DO need a physical receipt.
        # Rule: exclude only if (adjustment/internal type) AND (no bill link).
        unmatched_count = self.env['ebm.stock.line'].sudo().search_count([
            ('company_id', 'in', list(allowed_company_ids)),
            ('vsdc_confirmed', '=', True),
            ('has_physical_move', '=', False),
            ('pos_order_id', '=', False),
            '|',
            ('sar_ty_cd', 'not in', ['06', '12', '13', '16']),
            ('move_id', '!=', False),
        ])

        return {
            'kpis':      kpis,
            'companies': companies,
            'failing':   failing,
            'stock': {
                'diverged':        diverged,
                'diverged_count':  len(diverged),
                'unmatched_count': unmatched_count,
            },
        }

    @api.model
    def trigger_dashboard_fetch(self, company_id, category):
        """Called from the dashboard Fetch Now buttons. Triggers the appropriate
        inbox fetch for the given company and category ('purchases'|'imports'|'notices')."""
        company = self.env['res.company'].sudo().browse(int(company_id))
        if category == 'purchases':
            company.action_fetch_purchases()
        elif category == 'imports':
            company.action_fetch_imports()
        elif category == 'notices':
            company.action_fetch_ebm_notices()
        return True

    # ─────────────────────────────────────────────────────────────────────────
    # Manual actions
    # ─────────────────────────────────────────────────────────────────────────

    def action_retry_now(self):
        """Manually force a retry on selected dead/failed queue items."""
        count = len(self)
        for item in self:
            item.write({
                'status': 'pending',
                'retry_count': 0,
                'next_retry_at': False,
                'last_error': False,
            })
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Retry Scheduled',
                'message': f'{count} item(s) reset to pending. The queue will process them on the next cron run.',
                'type': 'success',
                'sticky': False,
            },
        }

    def action_mark_not_required(self):
        """Fix H-1: Mark items as not_required instead of falsely marking as sent."""
        for item in self:
            item.write({'status': 'cancelled', 'last_error': 'Manually marked as not required.'})
            self._write_status_to_source('not_required')
