# -*- coding: utf-8 -*-
import logging
import pytz
from datetime import datetime, timedelta
from odoo import models, fields, api, _
from odoo.exceptions import UserError, RedirectWarning

_RW_TZ = pytz.timezone('Africa/Kigali')
_logger = logging.getLogger(__name__)


def _dt_to_rra(dt_utc):
    #This should be changed from this defaulting behaviour to a dynamic one
    """Convert a naive UTC datetime to RRA YYYYMMDDHHMMSS in Rwanda local time."""
    if not dt_utc:
        return '20000101000000'
    return pytz.utc.localize(dt_utc).astimezone(_RW_TZ).strftime('%Y%m%d%H%M%S')



class EbmImportInbox(models.Model):
    _name = 'ebm.import.inbox'
    _description = 'RRA Import Inbox'
    _order = 'last_req_dt desc, id desc'
    _rec_name = 'declaration_no'

    # ─── RRA Data Fields ─────────────────────────────────────────────────────

    declaration_no = fields.Char(string='Declaration No.', readonly=True, index=True)
    declaration_dt = fields.Date(string='Declaration Date', readonly=True)

    item_nm = fields.Char(string='Item Name', readonly=True)
    hscode = fields.Char(string='HS Code', readonly=True)

    qty = fields.Float(string='Quantity', readonly=True)
    qty_unit_cd = fields.Char(string='Qty Unit', readonly=True)
    pkg = fields.Float(string='Package Count', readonly=True)
    pkg_unit_cd = fields.Char(string='Pkg Unit', readonly=True)
    tot_wt = fields.Float(string='Total Weight', readonly=True)
    net_wt = fields.Float(string='Net Weight', readonly=True)

    # Foreign currency data (raw from RRA)
    invc_fcur_amt = fields.Float(string='Invoice Amount (FCur)', readonly=True, digits=(16, 4))
    invc_fcur_cd = fields.Char(string='Invoice Currency', readonly=True)
    invc_fcur_excrt = fields.Float(string='Exchange Rate', readonly=True, digits=(16, 4))

    # Computed RWF equivalents (derived: invcFcurAmt × invcFcurExcrt)
    prc = fields.Float(string='Unit Price (RWF)', readonly=True, digits=(16, 2))
    sply_amt = fields.Float(string='Supply Amount (RWF)', readonly=True, digits=(16, 2))
    tot_amt = fields.Float(string='Total Amount (RWF)', readonly=True, digits=(16, 2))

    # Supplier & agent info
    spplr_nm = fields.Char(string='Supplier Name', readonly=True)
    agnt_nm = fields.Char(string='Clearing Agent', readonly=True)
    orgn_nat_cd = fields.Char(string='Origin Country', readonly=True)
    expt_nat_cd = fields.Char(string='Export Country', readonly=True)

    impt_item_stts_cd = fields.Char(string='RRA Status Code', readonly=True)
    impt_item_stts_name = fields.Char(string='RRA Status', compute='_compute_stts_name')

    task_cd = fields.Char(string='Task Code', readonly=True)
    item_seq = fields.Integer(string='Item Seq', readonly=True)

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
        help='True once updateImportItems has been successfully called for this record.',
    )

    product_id = fields.Many2one(
        'product.product', string='Odoo Product',
        readonly=True, copy=False,
        help='Mapped Odoo product — required before confirming with RRA.',
    )
    picking_id = fields.Many2one('stock.picking', string='Stock Receipt', readonly=True, copy=False)
    po_id = fields.Many2one('purchase.order', string='Purchase Order', readonly=True, copy=False)
    move_id = fields.Many2one('account.move', string='Vendor Bill', readonly=True, copy=False)

    last_req_dt = fields.Datetime(string='Fetched At', readonly=True)

    # ─── ORM Overrides ────────────────────────────────────────────────────────

    def unlink(self):
        for rec in self:
            if rec.rra_confirmed or rec.status in ('approved', 'rejected'):
                raise UserError(
                    f'Cannot delete import inbox record "{rec.declaration_no or rec.id}": '
                    'it has already been confirmed with RRA.\n\n'
                    'Deleting it is permanent — the RRA fetch cursor (lastReqDt) has '
                    'already moved past this record, so it cannot be re-fetched.\n\n'
                    'Use "Mark Ignored" if you no longer need to act on it.'
                )
            if rec.picking_id or rec.po_id or rec.move_id:
                raise UserError(
                    f'Cannot delete import inbox record "{rec.declaration_no or rec.id}": '
                    'it has linked Odoo documents (purchase order, receipt, or vendor bill).\n\n'
                    'Unlink or delete the related documents first.'
                )
        return super().unlink()

    @api.depends('impt_item_stts_cd')
    def _compute_stts_name(self):
        mapping = {'1': 'Unsent', '2': 'Waiting', '3': 'Approved', '4': 'Cancelled'}
        for rec in self:
            rec.impt_item_stts_name = mapping.get(rec.impt_item_stts_cd or '', 'Unknown')

    # ─── Fetch ────────────────────────────────────────────────────────────────

    @api.model
    def action_fetch_from_rra(self, *args):
        company = self.env.company
        if not company.ebm_enabled or not company.ebm_initialized:
            raise UserError('EBM is not initialized.')

        from ..vsdc_client import EBMConnectionError, EBMAPIError
        client = company._get_vsdc_client()

        try:
            payload = client._base_payload()
            # Send cursor+1s to RRA so the item that was already fetched (and may sit
            # exactly on the stored cursor) isn't returned again. The stored cursor
            # itself (ebm_last_import_req_dt) is left unmodified — this offset is only
            # ever applied here, at request time.
            request_dt = company.ebm_last_import_req_dt and company.ebm_last_import_req_dt + timedelta(seconds=1)
            last_req_dt_value = _dt_to_rra(request_dt)
            payload['lastReqDt'] = last_req_dt_value

            _logger.info(f"[EBM] Fetching imports with lastReqDt: {last_req_dt_value}")
            _logger.info(f"[EBM] Full payload: {payload}")

            result = client._post('/imports/selectImportItems', payload)

            data = result.get('data') or {}
            _logger.info(f"[EBM] RRA Response: resultCd={result.get('resultCd')}, data keys={list(data.keys())}")
        except (EBMConnectionError, EBMAPIError) as e:
            raise UserError(f'RRA Sync Error: {e}') from e

        rc = str(result.get('resultCd', ''))
        if rc not in ('000', '001'):
            raise UserError(f'RRA error [{rc}]: {result.get("resultMsg", "Unknown error")}')

        import_list = (result.get('data') or {}).get('itemList', [])
        total_from_rra = len(import_list)
        _logger.info(f"[EBM] Found {total_from_rra} import items in response")
        new_count = 0
        for rec in import_list:
            # Correct field names from RRA spec: dclNo, dclDe, imptItemsttsCd
            d_no = rec.get('dclNo', '')
            item_seq = rec.get('itemSeq')

            d_dt_raw = rec.get('dclDe') or ''
            d_dt = None
            if len(d_dt_raw) >= 8:
                try:
                    d_dt = datetime.strptime(d_dt_raw[:8], '%Y%m%d').date()
                except ValueError:
                    pass

            qty = float(rec.get('qty') or 0)
            invc_fcur_amt = float(rec.get('invcFcurAmt') or 0)
            invc_fcur_excrt = float(rec.get('invcFcurExcrt') or 0)
            tot_rwf = round(invc_fcur_amt * invc_fcur_excrt, 2)
            prc = round(tot_rwf / qty, 2) if qty else 0.0

            _logger.info(
                "[EBM] Import rec dclNo=%s seq=%s: invcFcurAmt=%s invcFcurExcrt=%s "
                "totWt=%s netWt=%s invcFcurCd=%s",
                d_no, item_seq,
                rec.get('invcFcurAmt'), rec.get('invcFcurExcrt'),
                rec.get('totWt'), rec.get('netWt'), rec.get('invcFcurCd'),
            )

            existing = self.search([
                ('company_id', '=', company.id),
                ('declaration_no', '=', d_no),
                ('item_seq', '=', item_seq),
            ], limit=1)
            if existing:
                continue

            self.create({
                'declaration_no': d_no,
                'declaration_dt': d_dt,
                'item_nm': rec.get('itemNm', ''),
                'hscode': rec.get('hsCd', ''),
                'qty': qty,
                'qty_unit_cd': rec.get('qtyUnitCd', '') or '',
                'pkg': float(rec.get('pkg') or 0),
                'pkg_unit_cd': rec.get('pkgUnitCd', '') or '',
                'tot_wt': float(rec.get('totWt') or 0),
                'net_wt': float(rec.get('netWt') or 0),
                'invc_fcur_amt': invc_fcur_amt,
                'invc_fcur_cd': rec.get('invcFcurCd', '') or '',
                'invc_fcur_excrt': invc_fcur_excrt,
                'prc': prc,
                'sply_amt': tot_rwf,
                'tot_amt': tot_rwf,
                'spplr_nm': rec.get('spplrNm', '') or '',
                'agnt_nm': rec.get('agntNm', '') or '',
                'orgn_nat_cd': rec.get('orgnNatCd', '') or '',
                'expt_nat_cd': rec.get('exptNatCd', '') or '',
                'impt_item_stts_cd': rec.get('imptItemsttsCd', ''),
                'task_cd': rec.get('taskCd', ''),
                'item_seq': item_seq or 0,
                'company_id': company.id,
                'last_req_dt': fields.Datetime.now(),
            })
            new_count += 1

        # Only advance the cursor when RRA actually returned items. Advancing on
        # an empty response would place the cursor ahead of any imports RRA adds
        # backdated to the gap window, causing them to be missed on the next fetch.
        if import_list:
            company.sudo().write({'ebm_last_import_req_dt': fields.Datetime.now()})

        if total_from_rra == 0:
            message = 'No import items found on RRA for this period.'
            msg_type = 'info'
        elif new_count == 0:
            message = f'All {total_from_rra} import item(s) from RRA are already in your inbox.'
            msg_type = 'info'
        else:
            message = f'{new_count} new import item(s) added ({total_from_rra} received from RRA).'
            msg_type = 'success'

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {'title': 'RRA Import Sync', 'message': message,
                       'type': msg_type, 'sticky': False},
        }

    # ─── RRA Confirmation ─────────────────────────────────────────────────────

    def _get_receipt_missing_lots(self):
        """Return (picking, products) for the first still-open incoming receipt on the
        linked PO that has lot/serial-tracked products with no lot assigned, or None.

        Approval fires updateImportItems + stockIO/stockMaster at RRA immediately, but
        auto-validation of the local receipt would then fail on Odoo's own tracking
        check — RRA's stock ledger moves, Odoo's doesn't (the EBMP/IN/00162 incident).
        Only meaningful when auto-validation is on; with it off, receipts are validated
        manually and lots get filled at that point anyway."""
        self.ensure_one()
        if not self.company_id.ebm_auto_validate_receipt or not self.po_id:
            return None
        pickings = self.po_id.picking_ids.filtered(
            lambda p: p.state == 'assigned' and p.picking_type_code == 'incoming'
        )
        for picking in pickings:
            missing = picking._ebm_products_missing_lots()
            if missing:
                return picking, missing
        return None

    @staticmethod
    def _missing_lots_message(picking, missing):
        product_list = '\n'.join(f'  • {p.display_name}' for p in missing)
        return (
            f'Cannot approve this import with RRA yet: receipt "{picking.name}" contains '
            'lot/serial-tracked products with no Lot/Serial Number assigned:\n\n'
            f'{product_list}\n\n'
            'Approving now would record the stock movement at RRA while the receipt fails '
            'validation in Odoo, leaving RRA and Odoo stock out of sync.'
        )

    @staticmethod
    def _raise_missing_lots(picking, missing):
        """Raise as RedirectWarning everywhere: it carries an "Open Receipt" button, and
        propagates the same as UserError through both the manual Approve button and the
        bill-post path (account_move._trigger_purchase_ebm re-raises it explicitly) —
        so either way the bill/approval is held back, never silently swallowed."""
        raise RedirectWarning(
            EbmImportInbox._missing_lots_message(picking, missing),
            {
                'type': 'ir.actions.act_window',
                'name': picking.name,
                'res_model': 'stock.picking',
                'res_id': picking.id,
                'view_mode': 'form',
                'views': [(False, 'form')],
            },
            'Open Receipt',
        )

    def _send_import_decision_to_rra(self, status_code):
        """Internal method to send approve/reject decision to RRA via /imports/updateImportItems."""
        self.ensure_one()
        if self.rra_confirmed:
            raise UserError('This import has already been decided (approved or rejected) with RRA.')
        # Approval requires product mapping; rejection does not.
        if status_code == '3' and not self.product_id:
            raise UserError(
                'Please map this import item to an Odoo product before approving. '
                'Use "Receive into Stock" to assign a product first.'
            )
        # Pre-flight the receipt's lot requirements BEFORE anything reaches RRA — from
        # both the manual Approve button AND the bill-post path (account_move's
        # _trigger_purchase_ebm explicitly re-raises RedirectWarning for this reason).
        if status_code == '3':
            gap = self._get_receipt_missing_lots()
            if gap:
                self._raise_missing_lots(*gap)

        company = self.company_id
        user = self.env.user

        product = self.product_id
        # For rejection (4), use hscode directly; for approval (3), use product mapping
        item_cd = product.ebm_item_cd or '' if product else ''
        item_cls_cd = product.ebm_item_cls_cd or '' if product else ''

        dcl_de = self.declaration_dt.strftime('%Y%m%d') if self.declaration_dt else ''

        payload = {
            'taskCd': self.task_cd or '',
            'dclNo': self.declaration_no or '',
            'dclDe': dcl_de,
            'itemSeq': self.item_seq,
            'hsCd': self.hscode or '',
            'itemClsCd': item_cls_cd,
            'itemCd': item_cd,
            'imptItemSttsCd': status_code,  # 3=Approve, 4=Reject
            'modrNm': user.name[:60],
            'modrId': user.login[:20],
        }

        # Route through the queue: fire immediately, fall back to the cron on failure.
        # The record is marked confirmed/ignored by the queue's write-back only once
        # RRA actually accepts the decision (see ebm.queue._write_back_to_source).
        old = self.env['ebm.queue'].sudo().search([
            ('import_inbox_id', '=', self.id),
            ('status', 'in', ['dead', 'retry', 'pending']),
        ])
        if old:
            old.write({'status': 'cancelled'})

        ref_prefix = 'ImportApprove' if status_code == '3' else 'ImportReject'
        queue_item = self.env['ebm.queue'].sudo().enqueue(
            operation='import_item',
            ref=f'{ref_prefix}:{self.declaration_no}/{self.item_seq}',
            payload=payload,
            import_inbox=self,
            company=company,
        )
        queue_item._try_dispatch_now()

        status_label = 'Approved ✅' if status_code == '3' else 'Rejected ❌'
        if queue_item.status == 'sent':
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {'title': f'Import {status_label}',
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

    def action_approve_import(self):
        """Approve the import with RRA (status 3)."""
        return self._send_import_decision_to_rra('3')

    def action_reject_import(self):
        """Reject/cancel the import with RRA (status 4)."""
        return self._send_import_decision_to_rra('4')

    def _auto_approve_with_rra(self):
        """Implicitly approve imports with RRA on bill creation or stock receipt.

        Honours the company's ebm_auto_confirm_imports toggle. Requires a mapped
        product (RRA's updateImportItems needs the item/class codes); records
        without a product are skipped for manual approval later. Never blocks the
        originating operation — failures are logged for manual retry via the
        "Approve with RRA" button.
        """
        for rec in self:
            if not rec.company_id.ebm_auto_confirm_imports:
                continue
            if rec.rra_confirmed or rec.status == 'rejected':
                continue
            if not rec.product_id:
                _logger.info(
                    'EBM: skipping implicit import approval for %s — no product mapped yet.',
                    rec.declaration_no,
                )
                continue
            try:
                rec.action_approve_import()
            except Exception as e:
                _logger.warning(
                    'EBM: implicit import approval failed for %s: %s',
                    rec.declaration_no, e,
                )

    @api.model
    def action_approve_all(self):
        """Batch-approve selected imports with RRA (list action)."""
        records = self.browse(self.env.context.get('active_ids', []))
        to_approve = records.filtered(lambda r: not r.rra_confirmed and r.status != 'rejected')
        if not to_approve:
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {'title': 'Nothing to approve',
                           'message': 'All selected imports are already decided or ignored.',
                           'type': 'info', 'sticky': False},
            }

        approved, errors = 0, []
        for rec in to_approve:
            try:
                rec.action_approve_import()
                approved += 1
            except Exception as e:
                errors.append(f'[{rec.declaration_no}] {e}')

        msg = f'{approved} import(s) approved with RRA.'
        if errors:
            msg += '\nFailed: ' + ' | '.join(errors[:5])
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {'title': 'RRA Approvals', 'message': msg,
                       'type': 'success' if not errors else 'warning', 'sticky': bool(errors)},
        }

    @api.model
    def action_reject_all(self):
        """Batch-reject selected imports with RRA (list header action)."""
        records = self.browse(self.env.context.get('active_ids', []))
        to_reject = records.filtered(lambda r: not r.rra_confirmed and r.status not in ('rejected', 'ignored'))
        if not to_reject:
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {'title': 'Nothing to reject',
                           'message': 'All selected imports are already decided or ignored.',
                           'type': 'info', 'sticky': False},
            }

        rejected, errors = 0, []
        for rec in to_reject:
            try:
                rec.action_reject_import()
                rejected += 1
            except Exception as e:
                errors.append(f'[{rec.declaration_no}] {e}')

        msg = f'{rejected} import(s) rejected with RRA.'
        if errors:
            msg += '\nFailed: ' + ' | '.join(errors[:5])
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {'title': 'RRA Rejections', 'message': msg,
                       'type': 'success' if not errors else 'warning', 'sticky': bool(errors)},
        }

    # ─── Actions ──────────────────────────────────────────────────────────────

    def action_view_product(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'product.product',
                'res_id': self.product_id.id, 'view_mode': 'form'}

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

    def action_mark_ignored(self):
        self.filtered(lambda r: r.status != 'rejected').write({'status': 'rejected'})

    def action_create_bill(self):
        """Create a vendor bill for this import item."""
        self.ensure_one()
        if self.move_id:
            return {
                'type': 'ir.actions.act_window',
                'res_model': 'account.move',
                'res_id': self.move_id.id,
                'view_mode': 'form',
            }
        # Supplier TIN/name are already on the inbox record and sent directly to RRA
        # in the payload — the Odoo partner is for internal accounting only, so the
        # user should choose freely. No auto-fill here.
        product = self.product_id or (
            self.env['product.product'].search([('ebm_item_cd', '=', self.hscode)], limit=1)
        )
        invoice_lines = [(0, 0, {
            'name': self.item_nm or self.declaration_no,
            'product_id': product.id if product else False,
            'quantity': self.qty or 1.0,
            'price_unit': self.prc or 0.0,
        })]
        move = self.env['account.move'].create({
            'move_type': 'in_invoice',
            'ref': self.declaration_no,
            'invoice_line_ids': invoice_lines,
        })
        vals = {'move_id': move.id}
        # Persist the matched product so implicit approval has the codes it needs.
        if product and not self.product_id:
            vals['product_id'] = product.id
        self.write(vals)

        # Implicit approval: creating the bill approves the import with RRA.
        self._auto_approve_with_rra()

        return {
            'type': 'ir.actions.act_window',
            'res_model': 'account.move',
            'res_id': move.id,
            'view_mode': 'form',
        }

    def action_create_product(self):
        self.ensure_one()
        item_cls = self.env['ebm.item.class'].search([('code', 'ilike', self.hscode[:6])], limit=1)
        product = self.env['product.template'].create({
            'name': f"[IMPORT] {self.item_nm}",
            'type': 'consu',
            'is_storable': True,
            'list_price': self.prc,
            'standard_price': self.prc,
            'ebm_item_cls_id': item_cls.id if item_cls else False,
            'ebm_qty_unit_id': self.env['ebm.code'].search(
                [('code_class', '=', '10'), ('code', '=', self.qty_unit_cd)], limit=1).id,
            'ebm_pkg_unit_id': self.env['ebm.code'].search(
                [('code_class', '=', '11'), ('code', '=', self.pkg_unit_cd)], limit=1).id,
        })
        pass  # status stays 'pending'; product_id field already tracks creation
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'product.template',
            'res_id': product.id,
            'view_mode': 'form',
        }


class ResCompanyImportFetch(models.Model):
    _inherit = 'res.company'

    import_inbox_ids = fields.One2many(
        'ebm.import.inbox', 'company_id', string='Import Inbox',
    )

    def action_fetch_imports(self):
        """Fetch import items from RRA for this company — callable from the company form."""
        self.ensure_one()
        return self.env['ebm.import.inbox'].with_company(self).action_fetch_from_rra()

    def action_open_import_inbox(self):
        self.ensure_one()
        view_id = self.env.ref('rra_ebm_connector.view_company_import_inbox').id
        return {
            'type': 'ir.actions.act_window',
            'name': 'Import Inbox',
            'res_model': 'res.company',
            'res_id': self.id,
            'view_mode': 'form',
            'views': [(view_id, 'form')],
            'target': 'current',
        }
