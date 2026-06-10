# -*- coding: utf-8 -*-
import json
import logging
from odoo import models, fields, api, _
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class EbmReceiveWizardLine(models.TransientModel):
    _name = 'ebm.receive.wizard.line'
    _description = 'Receive & Match Wizard Line'
    _order = 'item_seq'

    wizard_id = fields.Many2one('ebm.receive.wizard', required=True, ondelete='cascade')
    rra_item_cd = fields.Char(string='RRA Item Code', readonly=True)
    rra_item_nm = fields.Char(string='RRA Item Name', readonly=True)
    product_id = fields.Many2one('product.product', string='Product')
    qty = fields.Float(string='Qty', digits=(16, 4))
    price_unit = fields.Float(string='Unit Price', digits=(16, 2))
    tax_ty_cd = fields.Char(string='Tax Type', readonly=True)
    item_seq = fields.Integer(string='Seq', readonly=True)


class EbmReceiveWizard(models.TransientModel):
    _name = 'ebm.receive.wizard'
    _description = 'Receive & Match RRA Items into Stock'

    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)
    source = fields.Selection([('purchase', 'Purchase'), ('import', 'Import')], readonly=True)
    purchase_inbox_id = fields.Many2one('ebm.purchase.inbox', readonly=True)
    import_inbox_id = fields.Many2one('ebm.import.inbox', readonly=True)
    partner_id = fields.Many2one('res.partner', string='Vendor')
    line_ids = fields.One2many('ebm.receive.wizard.line', 'wizard_id', string='Items')
    use_po_flow = fields.Boolean(related='company_id.ebm_use_po_flow', readonly=True)

    # Import-only optional bill creation
    create_bill = fields.Boolean(string='Also Create Vendor Bill', default=False)
    bill_partner_id = fields.Many2one('res.partner', string='Bill Vendor')

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        active_model = self.env.context.get('active_model')
        active_id = self.env.context.get('active_id')
        if not active_model or not active_id:
            return res

        if active_model == 'ebm.purchase.inbox':
            record = self.env['ebm.purchase.inbox'].browse(active_id)
            res['source'] = 'purchase'
            res['purchase_inbox_id'] = record.id
            res['partner_id'] = self._find_or_suggest_partner(record.spplr_tin).id or False
            res['line_ids'] = self._lines_from_purchase(record)

        elif active_model == 'ebm.import.inbox':
            record = self.env['ebm.import.inbox'].browse(active_id)
            res['source'] = 'import'
            res['import_inbox_id'] = record.id
            product = self.env['product.product'].search(
                [('ebm_item_cd', '=', record.hscode)], limit=1
            ) if record.hscode else self.env['product.product']
            res['line_ids'] = [(0, 0, {
                'rra_item_cd': record.hscode or '',
                'rra_item_nm': record.item_nm or '',
                'product_id': product.id if product else False,
                'qty': record.qty,
                'price_unit': record.prc,
                'tax_ty_cd': '',
                'item_seq': record.item_seq or 1,
            })]

        return res

    def _find_or_suggest_partner(self, tin):
        if not tin:
            return self.env['res.partner']
        partner = self.env['res.partner'].search(
            [('vat', '=', tin), ('parent_id', '=', False)], limit=1
        )
        if not partner:
            partner = self.env['res.partner'].search([('vat', '=', tin)], limit=1)
        return partner

    def _lines_from_purchase(self, record):
        items = json.loads(record.item_list_json or '[]')
        lines = []
        for item in items:
            item_cd = item.get('itemCd', '')
            product = self.env['product.product'].search(
                [('ebm_item_cd', '=', item_cd)], limit=1
            ) if item_cd else self.env['product.product']
            lines.append((0, 0, {
                'rra_item_cd': item_cd,
                'rra_item_nm': item.get('itemNm', ''),
                'product_id': product.id if product else False,
                'qty': item.get('qty', 1.0),
                'price_unit': item.get('prc', 0.0),
                'tax_ty_cd': item.get('taxTyCd', ''),
                'item_seq': item.get('itemSeq', 0),
            }))
        return lines

    def action_receive(self):
        self.ensure_one()
        mapped_lines = self.line_ids.filtered(lambda l: l.product_id)
        if not mapped_lines:
            raise UserError(
                'Please map at least one RRA item to an Odoo product before receiving.'
            )
        if self.use_po_flow:
            return self._create_po_receipt(mapped_lines)
        return self._create_lean_receipt(mapped_lines)

    # ── Lean Flow ─────────────────────────────────────────────────────────────

    def _create_lean_receipt(self, mapped_lines):
        company = self.company_id
        picking_type = self.env['stock.picking.type'].search([
            ('code', '=', 'incoming'),
            ('warehouse_id.company_id', '=', company.id),
        ], limit=1)
        if not picking_type:
            raise UserError('No incoming picking type found for this company. Please configure a warehouse.')

        origin = self._get_origin()
        picking = self.env['stock.picking'].create({
            'picking_type_id': picking_type.id,
            'partner_id': self.partner_id.id or False,
            'origin': origin,
            'company_id': company.id,
            'location_id': picking_type.default_location_src_id.id,
            'location_dest_id': picking_type.default_location_dest_id.id,
        })

        for line in mapped_lines:
            self.env['stock.move'].create({
                'picking_id': picking.id,
                'product_id': line.product_id.id,
                'product_uom_qty': line.qty,
                'product_uom': line.product_id.uom_id.id,
                'location_id': picking_type.default_location_src_id.id,
                'location_dest_id': picking_type.default_location_dest_id.id,
                'company_id': company.id,
            })

        picking.action_confirm()
        picking.action_assign()
        self._set_qty_done(picking)
        picking.button_validate()

        self._link_picking(picking, po=None)

        if self.source == 'import' and self.create_bill and self.bill_partner_id:
            self._create_import_bill(self.bill_partner_id, mapped_lines)

        return {'type': 'ir.actions.act_window_close'}

    # ── PO Flow ───────────────────────────────────────────────────────────────

    def _create_po_receipt(self, mapped_lines):
        if not self.partner_id:
            raise UserError('A vendor is required to create a Purchase Order. Please select a vendor.')

        company = self.company_id
        po_lines = [(0, 0, {
            'name': line.rra_item_nm or line.product_id.name,
            'product_id': line.product_id.id,
            'product_qty': line.qty,
            'product_uom': line.product_id.uom_po_id.id or line.product_id.uom_id.id,
            'price_unit': line.price_unit,
            'date_planned': fields.Date.today(),
        }) for line in mapped_lines]

        po = self.env['purchase.order'].create({
            'partner_id': self.partner_id.id,
            'company_id': company.id,
            'origin': self._get_origin(),
            'order_line': po_lines,
        })
        po.button_confirm()

        picking = po.picking_ids[:1]
        if picking:
            self._set_qty_done(picking)
            picking.button_validate()

        if self.source == 'import' and self.create_bill and self.bill_partner_id:
            self._create_import_bill(self.bill_partner_id, mapped_lines)

        self._link_picking(picking, po=po)

        return {'type': 'ir.actions.act_window_close'}

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _get_origin(self):
        if self.source == 'purchase' and self.purchase_inbox_id:
            return self.purchase_inbox_id.rra_invc_no or ''
        if self.source == 'import' and self.import_inbox_id:
            return self.import_inbox_id.declaration_no or ''
        return ''

    @staticmethod
    def _set_qty_done(picking):
        """Set qty done on all move lines so button_validate succeeds immediately."""
        for move in picking.move_ids:
            qty = move.product_uom_qty
            for ml in move.move_line_ids:
                # Odoo 17+ uses 'quantity'; older uses 'qty_done'
                if hasattr(ml, 'quantity') and 'quantity' in ml._fields:
                    ml.quantity = qty
                else:
                    ml.qty_done = qty
            if not move.move_line_ids:
                # No move lines yet — write directly on the move (Odoo 17)
                if hasattr(move, 'quantity') and 'quantity' in move._fields:
                    move.quantity = qty
                else:
                    move.quantity_done = qty

    def _link_picking(self, picking, po):
        vals = {'status': 'received', 'picking_id': picking.id if picking else False}
        if po:
            vals['po_id'] = po.id
        if self.source == 'purchase' and self.purchase_inbox_id:
            self.purchase_inbox_id.write(vals)
            # Implicit approval: receiving the stock approves the purchase with RRA.
            self.purchase_inbox_id._auto_approve_with_rra()
        elif self.source == 'import' and self.import_inbox_id:
            first_product = self.line_ids.filtered(lambda l: l.product_id)[:1].product_id
            if first_product:
                vals['product_id'] = first_product.id
            self.import_inbox_id.write(vals)
            # Implicit approval: receiving the stock approves the import with RRA.
            self.import_inbox_id._auto_approve_with_rra()

    def _create_import_bill(self, partner, mapped_lines):
        """Create a vendor bill for import items."""
        invoice_lines = [(0, 0, {
            'name': line.rra_item_nm or line.product_id.name,
            'product_id': line.product_id.id,
            'quantity': line.qty,
            'price_unit': line.price_unit,
        }) for line in mapped_lines]

        origin = self._get_origin()
        self.env['account.move'].create({
            'move_type': 'in_invoice',
            'partner_id': partner.id,
            'ref': origin,
            'invoice_line_ids': invoice_lines,
        })
