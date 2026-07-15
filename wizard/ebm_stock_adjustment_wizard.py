# -*- coding: utf-8 -*-
import logging

from odoo import api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

_PENDING_STATES = ('confirmed', 'assigned', 'waiting', 'partially_available')


class EbmStockAdjustmentWizard(models.TransientModel):
    _name = 'ebm.stock.adjustment.wizard'
    _description = 'EBM Stock Adjustment — Reconcile Physical vs RRA Shadow'

    reason = fields.Char(
        string='Reason',
        required=True,
        help='Logged locally as the reason for this shadow quantity reset.',
    )
    line_ids = fields.One2many('ebm.stock.adjustment.line', 'wizard_id', string='Products')
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        template_ids = self.env.context.get('active_ids', [])
        if not template_ids:
            return res
        lines = []
        for tmpl in self.env['product.template'].browse(template_ids):
            if not tmpl.is_storable:
                continue
            physical_qty = tmpl.qty_available
            rsd, initialized = self.env['ebm.product.company']._get_stock(tmpl, self.env.company)
            ebm_qty = rsd if initialized else 0.0
            delta = round(physical_qty - ebm_qty, 4)

            # Count pending stock moves: these may fully explain the gap, so
            # adjusting the shadow would corrupt it. The user must validate or
            # cancel those moves first.
            variant_ids = tmpl.product_variant_ids.ids
            pending_moves = self.env['stock.move'].search_count([
                ('product_id', 'in', variant_ids),
                ('state', 'in', _PENDING_STATES),
                ('picking_id', '!=', False),
            ])

            lines.append((0, 0, {
                'product_tmpl_id': tmpl.id,
                'physical_qty': physical_qty,
                'ebm_shadow_qty': ebm_qty,
                'delta': delta,
                'adjustment_qty': abs(delta),
                'pending_move_count': pending_moves,
                # Auto-uncheck if pending moves exist — the gap is likely explained
                # by in-flight transfers that haven't been validated yet.
                'include': abs(delta) > 0.001 and not pending_moves,
            }))
        res['line_ids'] = lines
        return res

    def action_confirm(self):
        to_process = self.line_ids.filtered(lambda l: l.include and l.adjustment_qty > 0.001)
        if not to_process:
            pending_blocked = self.line_ids.filtered(lambda l: l.pending_move_count > 0)
            if pending_blocked:
                names = '\n'.join(
                    f'  • {l.product_tmpl_id.name} ({l.pending_move_count} pending move(s))'
                    for l in pending_blocked
                )
                raise UserError(
                    'No lines are ready to adjust. The following products were automatically '
                    'excluded because they have unvalidated stock moves that likely explain '
                    'the gap:\n\n'
                    f'{names}\n\n'
                    'Validate or cancel those transfers first, then reopen this wizard.'
                )
            raise UserError(
                'No lines selected for adjustment. '
                'Tick "Include" and set a non-zero quantity on at least one line.'
            )

        # Hard-block: never adjust a product that still has pending moves.
        # The gap is most likely caused by unvalidated transfers, not a real discrepancy.
        blocked = to_process.filtered(lambda l: l.pending_move_count > 0)
        if blocked:
            names = '\n'.join(
                f'  • {l.product_tmpl_id.name} ({l.pending_move_count} pending move(s))'
                for l in blocked
            )
            raise UserError(
                'The following products have unvalidated stock moves that may already '
                'explain the gap between physical and shadow stock.\n\n'
                f'{names}\n\n'
                'Validate or cancel those moves first, then reopen this wizard.'
            )

        for line in to_process:
            line._apply_local_adjustment(self.reason)
        return {'type': 'ir.actions.act_window_close'}


class EbmStockAdjustmentLine(models.TransientModel):
    _name = 'ebm.stock.adjustment.line'
    _description = 'EBM Stock Adjustment Line'

    wizard_id = fields.Many2one('ebm.stock.adjustment.wizard', required=True, ondelete='cascade')
    product_tmpl_id = fields.Many2one('product.template', string='Product', readonly=True)
    physical_qty = fields.Float('Physical Qty', readonly=True, digits='Product Unit of Measure')
    ebm_shadow_qty = fields.Float(
        'EBM Shadow (RRA)', readonly=True, digits='Product Unit of Measure',
        help='Quantity RRA currently has on record for this product.',
    )
    delta = fields.Float(
        'Gap', readonly=True, digits='Product Unit of Measure',
        help='Physical minus EBM shadow. Positive = we have more than RRA knows; '
             'negative = RRA thinks we have more than we do.',
    )
    direction = fields.Selection(
        [('in', 'IN ▲'), ('out', 'OUT ▼')],
        string='Direction',
        compute='_compute_direction',
        help='IN: shadow qty will be increased to close gap.\nOUT: shadow qty will be decreased.',
    )
    adjustment_qty = fields.Float(
        'Adj. Qty', digits='Product Unit of Measure',
        help='Quantity to report. Defaults to the full gap; reduce for a partial adjustment.',
    )
    pending_move_count = fields.Integer(
        'Pending Moves', readonly=True,
        help='Number of unvalidated stock moves for this product. '
             'If non-zero the gap is likely explained by in-flight transfers — '
             'validate or cancel those moves before adjusting the shadow stock.',
    )
    include = fields.Boolean('Include', default=True)

    @api.depends('delta')
    def _compute_direction(self):
        for rec in self:
            if rec.delta > 0.001:
                rec.direction = 'in'
            elif rec.delta < -0.001:
                rec.direction = 'out'
            else:
                rec.direction = False

    def _apply_local_adjustment(self, reason):
        """Reset the local EBM shadow qty — no VSDC ping, no queue entry.

        The wizard is purely an Odoo-side reconciliation tool. When you need
        RRA to know about a real stock movement use the normal inventory
        adjustment (which goes through stock.move → stock_io → saveStockMaster).
        """
        self.ensure_one()
        tmpl = self.product_tmpl_id

        # Read current shadow and physical from DB — not from wizard line fields,
        # which are readonly and may not be transmitted back by the client.
        company = self.wizard_id.company_id or self.env.company
        rsd, initialized = self.env['ebm.product.company']._get_stock(tmpl, company)
        current_rsd = rsd if initialized else 0.0
        physical = round(sum(tmpl.product_variant_ids.mapped('qty_available')), 4)

        # Direction from DB state, not from self.delta which may be 0 if the
        # client didn't transmit the readonly field.
        increase = physical >= current_rsd
        signed_qty = self.adjustment_qty if increase else -self.adjustment_qty
        new_rsd = round(current_rsd + signed_qty, 4)

        old_rsd = current_rsd
        tmpl.sudo().write({
            'ebm_rsd_qty': new_rsd,
            'ebm_rsd_initialized': True,
        })
        self.env['ebm.product.company'].sudo()._upsert(
            tmpl, company, {'ebm_rsd_qty': new_rsd, 'ebm_rsd_initialized': True},
        )
        _logger.info(
            'EBM shadow reset [%s]: %.4f → %.4f (physical=%.4f, reason: %s)',
            tmpl.name, old_rsd, new_rsd, physical, reason,
        )
