# -*- coding: utf-8 -*-
import json
import logging
import pytz
from datetime import datetime, timedelta
from odoo import models, fields, api, _
from odoo.exceptions import UserError

_RW_TZ = pytz.timezone('Africa/Kigali')
_logger = logging.getLogger(__name__)


def _dt_to_rra(dt_utc):
    """Convert a naive UTC datetime to RRA YYYYMMDDHHMMSS in Rwanda local time."""
    if not dt_utc:
        return '20000101000000'
    return pytz.utc.localize(dt_utc).astimezone(_RW_TZ).strftime('%Y%m%d%H%M%S')


def _cfm_dt_to_rra(raw):
    """Normalise cfmDt from SELECT response (YYYY-MM-DD HH:MM:SS) to YYYYMMDDHHMMSS."""
    if not raw:
        return ''
    return raw.replace('-', '').replace(' ', '').replace(':', '')[:14]


class EbmPurchaseInbox(models.Model):
    _name = 'ebm.purchase.inbox'
    _description = 'RRA Purchase Inbox'
    _order = 'last_req_dt desc, id desc'
    _rec_name = 'rra_invc_no'

    # ─── RRA Data Fields ─────────────────────────────────────────────────────

    rra_invc_no = fields.Char(
        string='Supplier Invoice No.', readonly=True, index=True,
        help='spplrInvcNo — the invoice number assigned by the seller on RRA.',
    )
    spplr_tin = fields.Char(string='Supplier TIN', readonly=True)
    spplr_nm = fields.Char(string='Supplier Name', readonly=True)
    spplr_bhf_id = fields.Char(string='Supplier Branch', readonly=True, default='00')

    pch_dt = fields.Date(string='Purchase Date', readonly=True)
    cfm_dt = fields.Char(string='Confirmed At', readonly=True)

    tot_item_cnt = fields.Integer(string='Item Count', readonly=True)
    currency_id = fields.Many2one(
        'res.currency', related='company_id.currency_id', readonly=True, store=False,
    )
    tot_taxbl_amt = fields.Monetary(string='Taxable Amount', readonly=True, currency_field='currency_id')
    tot_tax_amt   = fields.Monetary(string='Tax Amount', readonly=True, currency_field='currency_id')
    tot_amt       = fields.Monetary(string='Total Amount', readonly=True, currency_field='currency_id')

    item_list_json = fields.Text(string='Items (Raw JSON)', readonly=True)
    item_list_html = fields.Html(compute='_compute_item_list_html', sanitize=False)
    raw_json = fields.Text(
        string='Full Raw Record', readonly=True,
        help='Complete SELECT response record stored for savePurchases reconstruction.',
    )

    company_id = fields.Many2one(
        'res.company', string='Company', required=True,
        default=lambda self: self.env.company, readonly=True,
    )

    # ─── Status ───────────────────────────────────────────────────────────────

    status = fields.Selection([
        ('pending', 'Pending'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
    ], string='Status', default='pending', required=True)

    rra_confirmed = fields.Boolean(
        string='Confirmed with RRA', default=False, readonly=True, copy=False,
        help='True once savePurchases has been successfully called for this record.',
    )

    move_id = fields.Many2one('account.move', string='Vendor Bill', readonly=True, copy=False)
    picking_id = fields.Many2one('stock.picking', string='Stock Receipt', readonly=True, copy=False)
    po_id = fields.Many2one('purchase.order', string='Purchase Order', readonly=True, copy=False)

    last_req_dt = fields.Datetime(string='Fetched At', readonly=True)

    # ─── ORM Overrides ────────────────────────────────────────────────────────

    def unlink(self):
        for rec in self:
            if rec.rra_confirmed or rec.status in ('approved', 'rejected'):
                raise UserError(
                    f'Cannot delete purchase inbox record "{rec.rra_invc_no or rec.id}": '
                    'it has already been confirmed with RRA.\n\n'
                    'Deleting it is permanent — the RRA fetch cursor (lastReqDt) has '
                    'already moved past this record, so it cannot be re-fetched.\n\n'
                    'Use "Mark Ignored" if you no longer need to act on it.'
                )
            if rec.picking_id or rec.po_id or rec.move_id:
                raise UserError(
                    f'Cannot delete purchase inbox record "{rec.rra_invc_no or rec.id}": '
                    'it has linked Odoo documents (purchase order, receipt, or vendor bill).\n\n'
                    'Unlink or delete the related documents first.'
                )
        return super().unlink()

    # ─── Computed ─────────────────────────────────────────────────────────────

    @api.depends('item_list_json')
    def _compute_item_list_html(self):
        for rec in self:
            items = []
            try:
                items = json.loads(rec.item_list_json or '[]')
            except Exception:
                pass
            if not items:
                rec.item_list_html = False
                continue
            rows = []
            for it in items:
                dc_rt = it.get('dcRt') or 0
                dc_amt = it.get('dcAmt') or 0
                rows.append(
                    '<tr>'
                    f'<td class="text-center">{it.get("itemSeq", "")}</td>'
                    f'<td><small><code>{it.get("itemCd", "")}</code></small></td>'
                    f'<td>{it.get("itemNm", "")}</td>'
                    f'<td class="text-end">{(it.get("qty") or 0):g}</td>'
                    f'<td>{it.get("qtyUnitCd", "")}</td>'
                    f'<td class="text-end">{(it.get("prc") or 0):,.2f}</td>'
                    f'<td class="text-end">{(it.get("splyAmt") or 0):,.2f}</td>'
                    f'<td class="text-center">{f"{dc_rt:g}%" if dc_rt else "—"}</td>'
                    f'<td class="text-end">{f"{dc_amt:,.2f}" if dc_amt else "—"}</td>'
                    f'<td class="text-center"><strong>{it.get("taxTyCd", "")}</strong></td>'
                    f'<td class="text-end">{(it.get("taxblAmt") or 0):,.2f}</td>'
                    f'<td class="text-end">{(it.get("taxAmt") or 0):,.2f}</td>'
                    f'<td class="text-end"><strong>{(it.get("totAmt") or 0):,.2f}</strong></td>'
                    '</tr>'
                )
            rec.item_list_html = (
                '<table class="table table-sm table-striped table-bordered" '
                'style="font-size:0.82em;margin:0;">'
                '<thead class="table-dark"><tr>'
                '<th class="text-center">#</th>'
                '<th>Item Code</th><th>Item Name</th>'
                '<th class="text-end">Qty</th><th>Unit</th>'
                '<th class="text-end">Price</th>'
                '<th class="text-end">Supply Amt</th>'
                '<th class="text-center">Disc%</th>'
                '<th class="text-end">Disc Amt</th>'
                '<th class="text-center">Tax</th>'
                '<th class="text-end">Taxable Amt</th>'
                '<th class="text-end">Tax Amt</th>'
                '<th class="text-end">Total Amt</th>'
                '</tr></thead>'
                '<tbody>' + ''.join(rows) + '</tbody>'
                '</table>'
            )

    # ─── Fetch ────────────────────────────────────────────────────────────────

    @api.model
    def action_fetch_from_rra(self, *args):
        company = self.env.company
        if not company.ebm_enabled or not company.ebm_initialized:
            raise UserError('EBM is not initialized for this company. Please complete the EBM setup first.')

        from ..vsdc_client import VSDCClient, EBMConnectionError, EBMAPIError
        client = VSDCClient(
            vsdc_url=company.ebm_vsdc_url,
            tin=company.vat,
            branch_id=company.ebm_branch_id or '00',
            device_serial=company.ebm_device_serial,
        )

        try:
            # Send cursor+1s to RRA so the item that was already fetched (and may sit
            # exactly on the stored cursor) isn't returned again. The stored cursor
            # itself (ebm_last_purchase_req_dt) is left unmodified — this offset is only
            # ever applied here, at request time.
            request_dt = company.ebm_last_purchase_req_dt and company.ebm_last_purchase_req_dt + timedelta(seconds=1)
            last_req_dt_value = _dt_to_rra(request_dt)

            _logger.info(f"[EBM] Fetching purchases with lastReqDt: {last_req_dt_value}")

            result = client.get_purchases(last_req_dt=last_req_dt_value)

            data = result.get('data') or {}
            _logger.info(f"[EBM] RRA Response: resultCd={result.get('resultCd')}, data keys={list(data.keys())}")
        except (EBMConnectionError, EBMAPIError) as e:
            raise UserError(f'RRA Sync Error: {e}') from e

        rc = str(result.get('resultCd', ''))
        if rc not in ('000', '001'):
            raise UserError(f'RRA returned an error [{rc}]: {result.get("resultMsg", "Unknown error")}')

        purchase_list = (result.get('data') or {}).get('saleList', [])
        total_from_rra = len(purchase_list)
        _logger.info(f"[EBM] Found {total_from_rra} purchase items in response")

        for rec in purchase_list:
            invc_no = str(rec.get('spplrInvcNo', ''))
            spplr_tin = rec.get('spplrTin', '')

            pch_dt = None
            pch_dt_raw = rec.get('salesDt') or ''
            if pch_dt_raw and len(pch_dt_raw) >= 8:
                try:
                    pch_dt = datetime.strptime(pch_dt_raw[:8], '%Y%m%d').date()
                except ValueError:
                    pass

            self.create({
                'rra_invc_no': invc_no,
                'spplr_tin': spplr_tin,
                'spplr_nm': rec.get('spplrNm', ''),
                'spplr_bhf_id': rec.get('spplrBhfId', '00'),
                'pch_dt': pch_dt,
                'cfm_dt': rec.get('cfmDt', ''),
                'tot_item_cnt': rec.get('totItemCnt', 0),
                'tot_taxbl_amt': rec.get('totTaxblAmt', 0.0),
                'tot_tax_amt': rec.get('totTaxAmt', 0.0),
                'tot_amt': rec.get('totAmt', 0.0),
                'item_list_json': json.dumps(rec.get('itemList', []), indent=2),
                'raw_json': json.dumps(rec),
                'company_id': company.id,
                'status': 'pending',
                'last_req_dt': fields.Datetime.now(),
            })

        # Only advance the cursor when RRA actually returned items. Advancing on
        # an empty response would place the cursor ahead of any purchases RRA adds
        # backdated to the gap window, causing them to be missed on the next fetch.
        if purchase_list:
            company.sudo().write({'ebm_last_purchase_req_dt': fields.Datetime.now()})

        if total_from_rra == 0:
            message = 'No purchases found on RRA for this period.'
            msg_type = 'info'
        else:
            message = f'{total_from_rra} purchase(s) received from RRA and added to the inbox.'
            msg_type = 'success'

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {'title': 'RRA Purchase Sync', 'message': message,
                       'type': msg_type, 'sticky': False},
        }

    # ─── RRA Confirmation ─────────────────────────────────────────────────────

    def _send_purchase_decision_to_rra(self, status_code):
        """Send approve/reject decision to RRA via /trnsPurchase/savePurchases."""
        self.ensure_one()
        if self.rra_confirmed:
            raise UserError('This purchase has already been decided (approved or rejected) with RRA.')

        company = self.company_id
        user = self.env.user

        raw = json.loads(self.raw_json or '{}')
        items = json.loads(self.item_list_json or '[]')

        our_invc_no = company.with_context(_bypass_ebm_counter_validation=True)._next_ebm_counter('last_pchs_invc_no')

        item_list = []
        for item in items:
            item_list.append({
                'itemSeq': item.get('itemSeq', 0),
                'itemCd': item.get('itemCd', '') or '',
                'itemClsCd': item.get('itemClsCd', '') or '',
                'itemNm': item.get('itemNm', '') or '',
                'bcd': item.get('bcd', '') or '',
                'spplrItemClsCd': None,
                'spplrItemCd': None,
                'spplrItemNm': None,
                'pkgUnitCd': item.get('pkgUnitCd', '') or '',
                'pkg': item.get('pkg', 0),
                'qtyUnitCd': item.get('qtyUnitCd', '') or '',
                'qty': item.get('qty', 0),
                'prc': item.get('prc', 0),
                'splyAmt': item.get('splyAmt', 0),
                'dcRt': item.get('dcRt', 0),
                'dcAmt': item.get('dcAmt', 0),
                'taxblAmt': item.get('taxblAmt', 0),
                'taxTyCd': item.get('taxTyCd', 'B') or 'B',
                'taxAmt': item.get('taxAmt', 0),
                'totAmt': item.get('totAmt', 0),
                'itemExprDt': item.get('itemExprDt', '') or '',
            })

        pchs_dt = raw.get('salesDt', '')
        if not pchs_dt and self.pch_dt:
            pchs_dt = self.pch_dt.strftime('%Y%m%d')

        payload = {
            'invcNo': our_invc_no,
            'orgInvcNo': 0,
            'spplrTin': raw.get('spplrTin') or self.spplr_tin or None,
            'spplrBhfId': raw.get('spplrBhfId') or self.spplr_bhf_id or None,
            'spplrNm': raw.get('spplrNm') or self.spplr_nm or None,
            'spplrInvcNo': raw.get('spplrInvcNo') or None,
            'spplrSdcId': raw.get('spplrSdcId') or None,
            'regTyCd': 'A',
            'pchsTyCd': 'N',
            'rcptTyCd': 'P',
            'pmtTyCd': raw.get('pmtTyCd', '01') or '01',
            'pchsSttsCd': status_code,  # 02=Approve, 04=Reject/Cancel
            'cfmDt': _cfm_dt_to_rra(raw.get('cfmDt', '')),
            'pchsDt': pchs_dt,
            'wrhsDt': '',
            'cnclReqDt': '' if status_code != '04' else _cfm_dt_to_rra(raw.get('cfmDt', '')),
            'cnclDt': '' if status_code != '04' else _cfm_dt_to_rra(raw.get('cfmDt', '')),
            'rfdDt': '',
            'totItemCnt': raw.get('totItemCnt', len(items)),
            'taxblAmtA': raw.get('taxblAmtA', 0),
            'taxblAmtB': raw.get('taxblAmtB', 0),
            'taxblAmtC': raw.get('taxblAmtC', 0),
            'taxblAmtD': raw.get('taxblAmtD', 0),
            'taxRtA': raw.get('taxRtA', 0),
            'taxRtB': raw.get('taxRtB', 18),
            'taxRtC': raw.get('taxRtC', 0),
            'taxRtD': raw.get('taxRtD', 0),
            'taxAmtA': raw.get('taxAmtA', 0),
            'taxAmtB': raw.get('taxAmtB', 0),
            'taxAmtC': raw.get('taxAmtC', 0),
            'taxAmtD': raw.get('taxAmtD', 0),
            'totTaxblAmt': raw.get('totTaxblAmt', self.tot_taxbl_amt),
            'totTaxAmt': raw.get('totTaxAmt', self.tot_tax_amt),
            'totAmt': raw.get('totAmt', self.tot_amt),
            'remark': raw.get('remark', '') or '',
            'regrNm': user.name[:60],
            'regrId': user.login[:20],
            'modrNm': user.name[:60],
            'modrId': user.login[:20],
            'itemList': item_list,
        }

        # Route through the queue: fire immediately, fall back to the cron on failure.
        # The record is marked approved/ignored by the queue's write-back only once
        # RRA actually accepts the decision (see ebm.queue._write_back_to_source).
        old = self.env['ebm.queue'].sudo().search([
            ('purchase_inbox_id', '=', self.id),
            ('status', 'in', ['dead', 'retry', 'pending']),
        ])
        if old:
            old.write({'status': 'cancelled'})

        ref_prefix = 'PurchaseApprove' if status_code == '02' else 'PurchaseReject'
        queue_item = self.env['ebm.queue'].sudo().enqueue(
            operation='purchase',
            ref=f'{ref_prefix}:{self.rra_invc_no}',
            payload=payload,
            purchase_inbox=self,
            company=company,
        )
        queue_item._try_dispatch_now()

        status_label = 'Approved ✅' if status_code == '02' else 'Rejected ❌'
        if queue_item.status == 'sent':
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {'title': f'Purchase {status_label}',
                           'message': f'Decision sent to RRA: {status_label}',
                           'type': 'success', 'sticky': False},
            }
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {'title': 'Queued for RRA',
                       'message': 'Could not reach RRA right now — the decision is queued '
                                  'and will be retried automatically.',
                       'type': 'warning', 'sticky': False},
        }

    def action_approve_purchase(self):
        """Approve the purchase with RRA (status 02)."""
        return self._send_purchase_decision_to_rra('02')

    def action_reject_purchase(self):
        """Reject/cancel the purchase with RRA (status 04)."""
        return self._send_purchase_decision_to_rra('04')

    def _auto_approve_with_rra(self):
        """Implicitly approve purchases with RRA on bill creation or stock receipt.

        Honours the company's ebm_auto_confirm_purchases toggle and never blocks the
        originating operation — a failed RRA call is logged and left for manual retry
        via the "Approve with RRA" button.
        """
        for rec in self:
            if not rec.company_id.ebm_auto_confirm_purchases:
                continue
            if rec.rra_confirmed or rec.status == 'rejected':
                continue
            try:
                rec.action_approve_purchase()
            except Exception as e:
                _logger.warning(
                    'EBM: implicit purchase approval failed for %s: %s',
                    rec.rra_invc_no, e,
                )

    @api.model
    def action_approve_all(self):
        """Batch-approve selected purchases with RRA (list action)."""
        records = self.browse(self.env.context.get('active_ids', []))
        to_approve = records.filtered(lambda r: not r.rra_confirmed and r.status != 'rejected')
        if not to_approve:
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {'title': 'Nothing to approve',
                           'message': 'All selected purchases are already decided or ignored.',
                           'type': 'info', 'sticky': False},
            }

        approved, errors = 0, []
        for rec in to_approve:
            try:
                rec.action_approve_purchase()
                approved += 1
            except Exception as e:
                errors.append(f'[{rec.rra_invc_no}] {e}')

        msg = f'{approved} purchase(s) approved with RRA.'
        if errors:
            msg += '\nFailed: ' + ' | '.join(errors[:5])
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {'title': 'RRA Approvals', 'message': msg,
                       'type': 'success' if not errors else 'warning', 'sticky': bool(errors)},
        }

    # ─── Actions ──────────────────────────────────────────────────────────────

    def action_view_picking(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'stock.picking',
                'res_id': self.picking_id.id, 'view_mode': 'form'}

    def action_view_po(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'purchase.order',
                'res_id': self.po_id.id, 'view_mode': 'form'}

    def action_view_bill(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'account.move',
                'res_id': self.move_id.id, 'view_mode': 'form'}

    def action_open_receive_wizard(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'ebm.receive.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'active_model': self._name, 'active_id': self.id},
        }

    def action_open_match_wizard(self):
        """Open the Match-to-Existing wizard — for a purchase that was already received and
        billed provisionally (Formal, awaiting match) before this RRA record ever showed up,
        instead of always creating a fresh PO/receipt/bill via Receive & Match."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'ebm.match.purchase.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_purchase_inbox_id': self.id},
        }

    def action_mark_ignored(self):
        self.filtered(lambda r: r.status == 'pending').write({'status': 'rejected'})

    def action_convert_to_bill(self):
        self.ensure_one()
        if self.move_id:
            raise UserError('A vendor bill already exists for this record.')

        # Supplier TIN/name are already on the inbox and sent to RRA directly from there —
        # the Odoo partner is for internal accounting only. Suggest a match by TIN if one
        # already exists in Odoo, but leave it blank if not (user chooses freely; no auto-create).
        partner = self.env['res.partner'].search(
            [('vat', '=', self.spplr_tin), ('parent_id', '=', False)], limit=1
        )
        if not partner:
            partner = self.env['res.partner'].search([('vat', '=', self.spplr_tin)], limit=1)

        # Build invoice lines
        items = json.loads(self.item_list_json or '[]')
        invoice_lines = []
        for item in items:
            product = self.env['product.product'].search(
                [('ebm_item_cd', '=', item.get('itemCd'))], limit=1
            ) if item.get('itemCd') else self.env['product.product']
            invoice_lines.append((0, 0, {
                'name': item.get('itemNm'),
                'product_id': product.id if product else False,
                'quantity': item.get('qty', 1.0),
                'price_unit': item.get('prc', 0.0),
            }))

        move = self.env['account.move'].create({
            'move_type': 'in_invoice',
            'partner_id': partner.id,
            'invoice_date': self.pch_dt,
            'ref': self.rra_invc_no,
            'invoice_line_ids': invoice_lines,
            'ebm_status': 'sent',
        })
        self.write({'move_id': move.id})

        # Implicit approval: creating the bill approves the purchase with RRA.
        self._auto_approve_with_rra()

        return {
            'type': 'ir.actions.act_window',
            'res_model': 'account.move',
            'res_id': move.id,
            'view_mode': 'form',
        }


class ResCompanyPurchaseFetch(models.Model):
    _inherit = 'res.company'

    purchase_inbox_ids = fields.One2many(
        'ebm.purchase.inbox', 'company_id', string='Purchase Inbox',
    )

    def action_fetch_purchases(self):
        """Fetch purchase inbox from RRA for this company — callable from the company form."""
        self.ensure_one()
        return self.env['ebm.purchase.inbox'].with_company(self).action_fetch_from_rra()

    def action_open_purchase_inbox(self):
        self.ensure_one()
        view_id = self.env.ref('rra_ebm_connector.view_company_purchase_inbox').id
        return {
            'type': 'ir.actions.act_window',
            'name': 'Purchase Inbox',
            'res_model': 'res.company',
            'res_id': self.id,
            'view_mode': 'form',
            'views': [(view_id, 'form')],
            'target': 'current',
        }

    def action_confirm_all_purchases(self):
        self.ensure_one()
        unconfirmed = self.env['ebm.purchase.inbox'].search([
            ('company_id', '=', self.id),
            ('rra_confirmed', '=', False),
            ('status', '!=', 'rejected'),
        ])
        if not unconfirmed:
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {'title': 'Nothing to confirm',
                           'message': 'All purchases are already confirmed or ignored.',
                           'type': 'info', 'sticky': False},
            }
        confirmed, errors = 0, []
        for rec in unconfirmed:
            try:
                rec.action_approve_purchase()
                confirmed += 1
            except Exception as e:
                errors.append(f'[{rec.rra_invc_no}] {e}')
        msg = f'{confirmed} purchase(s) confirmed with RRA.'
        if errors:
            msg += '\nFailed: ' + ' | '.join(errors[:5])
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {'title': 'RRA Confirmation', 'message': msg,
                       'type': 'success' if not errors else 'warning', 'sticky': bool(errors)},
        }