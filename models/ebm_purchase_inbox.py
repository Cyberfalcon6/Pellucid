# -*- coding: utf-8 -*-
"""
RRA EBM Purchase Inbox
======================
Fetches and stores incoming purchases (sales directed to this company as buyer)
from the RRA server. Records are persistent for audit trail purposes.

Future: The 'Create Bill' feature will be added after product-matching
strategy is confirmed with the user.
"""

import json
import logging
from odoo import models, fields, api, _
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class EbmPurchaseInbox(models.Model):
    _name = 'ebm.purchase.inbox'
    _description = 'RRA Purchase Inbox'
    _order = 'pch_dt desc, id desc'
    _rec_name = 'rra_invc_no'

    # ─── RRA Data Fields ─────────────────────────────────────────────────────

    rra_invc_no = fields.Char(
        string='RRA Invoice No.', readonly=True, index=True,
        help='Invoice number as reported by RRA (from the seller).',
    )
    spplr_tin = fields.Char(string='Supplier TIN', readonly=True)
    spplr_nm = fields.Char(string='Supplier Name', readonly=True)
    spplr_bhf_id = fields.Char(string='Supplier Branch', readonly=True, default='00')

    pch_dt = fields.Date(string='Purchase Date', readonly=True)
    cfm_dt = fields.Char(string='Confirmed At', readonly=True)

    tot_item_cnt = fields.Integer(string='Item Count', readonly=True)
    tot_taxbl_amt = fields.Float(string='Taxable Amount', readonly=True, digits=(16, 2))
    tot_tax_amt = fields.Float(string='Tax Amount', readonly=True, digits=(16, 2))
    tot_amt = fields.Float(string='Total Amount', readonly=True, digits=(16, 2))

    # Stored raw line data as JSON for future bill-creation use
    item_list_json = fields.Text(
        string='Items (Raw JSON)', readonly=True,
        help='Raw item lines as received from RRA. Used when creating a vendor bill.',
    )

    company_id = fields.Many2one(
        'res.company', string='Company', required=True,
        default=lambda self: self.env.company, readonly=True,
    )

    # ─── Status ───────────────────────────────────────────────────────────────

    status = fields.Selection([
        ('new', 'New'),
        ('converted', 'Bill Created'),
        ('ignored', 'Ignored'),
    ], string='Status', default='new', required=True)

    move_id = fields.Many2one(
        'account.move', string='Vendor Bill',
        readonly=True, copy=False,
        help='The Odoo Vendor Bill created from this RRA purchase record.',
    )

    # ─── RRA Fetch ────────────────────────────────────────────────────────────

    @api.model
    def action_fetch_from_rra(self):
        """
        Pull the list of incoming purchases from the RRA server for the current
        company and store new records persistently.
        Returns an action to refresh the current view.
        """
        company = self.env.company
        if not company.ebm_enabled or not company.ebm_initialized:
            raise UserError(
                'EBM is not initialized for this company. '
                'Please complete the EBM setup first.'
            )

        from ..vsdc_client import VSDCClient, EBMConnectionError, EBMAPIError
        client = VSDCClient(
            vsdc_url=company.ebm_vsdc_url,
            tin=company.vat,
            branch_id=company.ebm_branch_id or '00',
            device_serial=company.ebm_device_serial,
        )

        try:
            result = client.get_purchases()
        except (EBMConnectionError, EBMAPIError) as e:
            raise UserError(f'RRA Sync Error: {e}') from e

        rc = str(result.get('resultCd', ''))
        if rc not in ('000', '001'):
            msg = result.get('resultMsg', 'Unknown error')
            raise UserError(f'RRA returned an error [{rc}]: {msg}')

        data = result.get('data', {})
        purchase_list = data.get('saleList', []) if isinstance(data, dict) else []

        new_count = 0
        for rec in purchase_list:
            invc_no = str(rec.get('invcNo', ''))
            spplr_tin = rec.get('spplrTin', '')

            # Avoid duplicates: unique per (company, supplier TIN, invoice no)
            existing = self.search([
                ('company_id', '=', company.id),
                ('spplr_tin', '=', spplr_tin),
                ('rra_invc_no', '=', invc_no),
            ], limit=1)
            if existing:
                continue

            pch_dt_raw = rec.get('salesDt') or rec.get('pchsDt') or ''
            pch_dt = None
            if pch_dt_raw and len(pch_dt_raw) >= 8:
                try:
                    from datetime import datetime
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
                'company_id': company.id,
                'status': 'new',
            })
            new_count += 1

        message = (
            f'Fetched successfully. {new_count} new purchase(s) added to the inbox.'
            if new_count > 0
            else 'No new purchases found. Inbox is up to date.'
        )
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'RRA Purchase Sync',
                'message': message,
                'type': 'success' if new_count > 0 else 'info',
                'sticky': False,
            },
        }

    def action_mark_ignored(self):
        """Mark selected records as ignored (no bill will be created)."""
        self.filtered(lambda r: r.status == 'new').write({'status': 'ignored'})

    def action_convert_to_bill(self):
        """
        Create a Draft Vendor Bill from this RRA purchase record.
        Attempts to match the supplier TIN to an existing Odoo partner.
        """
        self.ensure_one()
        if self.move_id:
            raise UserError("A vendor bill already exists for this record.")
            
        # 1. Match Partner
        partner = self.env['res.partner'].search([
            ('vat', '=', self.spplr_tin),
            ('parent_id', '=', False)
        ], limit=1).exists() or self.env['res.partner'].search([
            ('vat', '=', self.spplr_tin)
        ], limit=1)
        
        if not partner:
            # Create a placeholder partner if not found? 
            # Better to ask user to create/link first, but for now we fallback to name match or create.
            partner = self.env['res.partner'].create({
                'name': self.spplr_nm,
                'vat': self.spplr_tin,
                'is_company': True,
            })

        # 2. Parse Items
        items = json.loads(self.item_list_json or '[]')
        invoice_lines = []
        
        for item in items:
            product = self.env['product.product'].search([
                ('ebm_item_cd', '=', item.get('itemCd'))
            ], limit=1)
            
            # Note: tax mapping depends on taxTyCd (A, B, C, D)
            # For simplicity, we use a generic logic; a full implementation might need a mapping table.
            invoice_lines.append((0, 0, {
                'name': item.get('itemNm'),
                'product_id': product.id if product else False,
                'quantity': item.get('qty', 1.0),
                'price_unit': item.get('prc', 0.0),
                # link to ebm fields if needed
            }))

        # 3. Create Move
        move = self.env['account.move'].create({
            'move_type': 'in_invoice',
            'partner_id': partner.id,
            'invoice_date': self.pch_dt,
            'ref': self.rra_invc_no,
            'invoice_line_ids': invoice_lines,
            'ebm_status': 'sent', # It's already sent on the RRA side
            'ebm_invoice_no': self.rra_invc_no,
        })
        
        self.write({
            'move_id': move.id,
            'status': 'converted'
        })
        
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'account.move',
            'res_id': move.id,
            'view_mode': 'form',
        }
