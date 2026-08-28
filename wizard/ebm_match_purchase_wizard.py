# -*- coding: utf-8 -*-
import logging

from odoo import api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

_AMOUNT_TOLERANCE = 1.0  # currency units — absorbs rounding, not real mismatches


class EbmMatchPurchaseWizard(models.TransientModel):
    _name = 'ebm.match.purchase.wizard'
    _description = 'Match a fetched RRA purchase to an already-existing PO/receipt/bill'

    purchase_inbox_id = fields.Many2one('ebm.purchase.inbox', required=True, readonly=True)
    company_id = fields.Many2one(related='purchase_inbox_id.company_id', readonly=True)

    # Inbox side, read-only, for side-by-side comparison
    inbox_spplr_nm = fields.Char(related='purchase_inbox_id.spplr_nm', readonly=True)
    inbox_tot_item_cnt = fields.Integer(related='purchase_inbox_id.tot_item_cnt', readonly=True)
    inbox_tot_amt = fields.Monetary(related='purchase_inbox_id.tot_amt', readonly=True,
                                     currency_field='currency_id')
    currency_id = fields.Many2one(related='purchase_inbox_id.currency_id', readonly=True)

    move_id = fields.Many2one(
        'account.move', string='Provisional Bill', required=True,
        domain="[('move_type', '=', 'in_invoice'), ('state', '=', 'posted'), "
               "('ebm_purchase_awaiting_match', '=', True), ('company_id', '=', company_id)]",
        help='The already-posted bill that represents the same physical delivery this RRA '
             'record describes. Only bills posted as Formal and not yet matched are offered.',
    )

    # Bill side, computed for comparison once a candidate is picked
    move_item_cnt = fields.Integer(compute='_compute_move_summary')
    move_amount_total = fields.Monetary(compute='_compute_move_summary', currency_field='currency_id')
    discrepancy_note = fields.Char(compute='_compute_move_summary')

    force_mismatch = fields.Boolean(
        string='Match anyway despite the discrepancy',
        help='Tick only after actually reviewing why the numbers differ — a wrong match here '
             'reports the wrong physical delivery to RRA, which is worse than the double-count '
             'this whole flow exists to prevent.',
    )

    @api.depends('move_id')
    def _compute_move_summary(self):
        for wiz in self:
            move = wiz.move_id
            if not move:
                wiz.move_item_cnt = 0
                wiz.move_amount_total = 0.0
                wiz.discrepancy_note = ''
                continue
            wiz.move_item_cnt = len(move.invoice_line_ids.filtered(
                lambda l: l.product_id and l.display_type == 'product'
            ))
            wiz.move_amount_total = move.amount_total
            notes = []
            if wiz.move_item_cnt != wiz.purchase_inbox_id.tot_item_cnt:
                notes.append(
                    f'item count {wiz.move_item_cnt} vs RRA {wiz.purchase_inbox_id.tot_item_cnt}'
                )
            if abs(move.amount_total - wiz.purchase_inbox_id.tot_amt) > _AMOUNT_TOLERANCE:
                notes.append(
                    f'total {move.amount_total:.2f} vs RRA {wiz.purchase_inbox_id.tot_amt:.2f}'
                )
            wiz.discrepancy_note = '; '.join(notes)

    def action_confirm(self):
        self.ensure_one()
        inbox = self.purchase_inbox_id
        move = self.move_id

        if inbox.move_id or inbox.po_id or inbox.picking_id:
            raise UserError(
                'This RRA record is already linked to Odoo documents. Unlink it first if you '
                'really need to re-match it.'
            )

        if self.discrepancy_note and not self.force_mismatch:
            raise UserError(
                'This bill does not match the RRA record:\n\n'
                f'  {self.discrepancy_note}\n\n'
                'Double-check you picked the right bill before ticking "Match anyway" — '
                'a wrong match reports the wrong delivery to RRA.'
            )

        po = move._get_purchase_order()
        if not po:
            raise UserError(
                'This bill has no linked Purchase Order, so there is nothing to attach the RRA '
                'confirmation to. Only bills created through the normal Purchase → Receipt → '
                'Bill flow can be matched this way.'
            )
        picking = po.picking_ids[:1]

        inbox.write({
            'po_id': po.id,
            'move_id': move.id,
            'picking_id': picking.id if picking else False,
        })
        po.ebm_purchase_inbox_id = inbox.id
        if picking:
            picking.ebm_purchase_inbox_id = inbox.id

        move.ebm_purchase_awaiting_match = False

        # po.ebm_purchase_inbox_id is now set, so this re-entry takes the
        # is_formal_purchase branch it couldn't take at original post time —
        # the one and only moment this delivery is reported to RRA.
        try:
            move._trigger_purchase_ebm(move.company_id)
        except Exception as e:
            _logger.warning('EBM: match-time savePurchases/stockIO enqueue failed for %s: %s',
                             move.name, e)

        return {
            'type': 'ir.actions.act_window',
            'res_model': 'account.move',
            'res_id': move.id,
            'view_mode': 'form',
        }
