# -*- coding: utf-8 -*-
import json
import logging
from odoo import models, fields, api, _
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

class EbmImportInbox(models.Model):
    _name = 'ebm.import.inbox'
    _description = 'RRA Import Inbox'
    _order = 'declaration_dt desc, id desc'
    _rec_name = 'declaration_no'

    declaration_no = fields.Char(string='Declaration No.', readonly=True, index=True)
    declaration_dt = fields.Date(string='Declaration Date', readonly=True)
    
    item_nm = fields.Char(string='Item Name', readonly=True)
    hscode = fields.Char(string='HS Code', readonly=True)
    
    qty = fields.Float(string='Quantity', readonly=True)
    qty_unit_cd = fields.Char(string='Qty Unit', readonly=True)
    pkg = fields.Float(string='Package Count', readonly=True)
    pkg_unit_cd = fields.Char(string='Pkg Unit', readonly=True)
    
    prc = fields.Float(string='Price', readonly=True)
    sply_amt = fields.Float(string='Supply Amount', readonly=True)
    tot_amt = fields.Float(string='Total Amount', readonly=True)
    
    impt_item_stts_cd = fields.Char(string='RRA Status Code', readonly=True)
    impt_item_stts_name = fields.Char(string='RRA Status', compute='_compute_stts_name')
    
    company_id = fields.Many2one(
        'res.company', string='Company', required=True,
        default=lambda self: self.env.company, readonly=True,
    )
    
    status = fields.Selection([
        ('new', 'New'),
        ('confirmed', 'Confirmed with RRA'),
        ('product_created', 'Product Created'),
        ('ignored', 'Ignored'),
    ], string='Status', default='new', required=True)

    task_cd = fields.Char(string='Task Code', readonly=True) # Required for confirmation
    item_seq = fields.Integer(string='Item Seq', readonly=True)

    @api.depends('impt_item_stts_cd')
    def _compute_stts_name(self):
        # cdCls 26: 1=Unsent, 2=Waiting, 3=Approved, 4=Cancelled
        mapping = {'1': 'Unsent', '2': 'Waiting', '3': 'Approved', '4': 'Cancelled'}
        for rec in self:
            rec.impt_item_stts_name = mapping.get(rec.impt_item_stts_cd, 'Unknown')

    @api.model
    def action_fetch_from_rra(self):
        company = self.env.company
        if not company.ebm_enabled or not company.ebm_initialized:
            raise UserError('EBM is not initialized.')

        from ..vsdc_client import VSDCClient, EBMConnectionError, EBMAPIError
        client = company._get_vsdc_client()

        try:
            # Spec says selectImportItems
            payload = client._base_payload()
            payload['lastReqDt'] = '20000101000000'
            result = client._post('/imports/selectImportItems', payload)
        except (EBMConnectionError, EBMAPIError) as e:
            raise UserError(f'RRA Sync Error: {e}')

        rc = str(result.get('resultCd', ''))
        if rc not in ('000', '001'):
            msg = result.get('resultMsg', 'Unknown error')
            raise UserError(f'RRA error [{rc}]: {msg}')

        import_list = (result.get('data') or {}).get('importItemList', [])
        new_count = 0
        for rec in import_list:
            d_no = rec.get('declarationNo')
            item_seq = rec.get('itemSeq')
            
            existing = self.search([
                ('company_id', '=', company.id),
                ('declaration_no', '=', d_no),
                ('item_seq', '=', item_seq),
            ], limit=1)
            if existing:
                continue

            d_dt_raw = rec.get('declarationDt') or ''
            d_dt = None
            if len(d_dt_raw) >= 8:
                try:
                    from datetime import datetime
                    d_dt = datetime.strptime(d_dt_raw[:8], '%Y%m%d').date()
                except: pass

            self.create({
                'declaration_no': d_no,
                'declaration_dt': d_dt,
                'item_nm': rec.get('itemNm'),
                'hscode': rec.get('hscode'),
                'qty': rec.get('qty', 0.0),
                'qty_unit_cd': rec.get('qtyUnitCd'),
                'pkg': rec.get('pkg', 0.0),
                'pkg_unit_cd': rec.get('pkgUnitCd'),
                'prc': rec.get('prc', 0.0),
                'sply_amt': rec.get('splyAmt', 0.0),
                'tot_amt': rec.get('totAmt', 0.0),
                'impt_item_stts_cd': rec.get('imptItemSttsCd'),
                'task_cd': rec.get('taskCd'),
                'item_seq': item_seq,
                'company_id': company.id,
            })
            new_count += 1
        return new_count

    def action_confirm_import(self):
        """
        Call /imports/saveImportItems to acknowledge this item.
        Required fields per spec: tin, bhfId, declarationNo, taskCd, itemSeq ...
        """
        self.ensure_one()
        client = self.company_id._get_vsdc_client()
        
        payload = {
            'declarationNo': self.declaration_no,
            'taskCd': self.task_cd,
            'itemSeq': self.item_seq,
            # Spec requires some additional fields for confirmation usually
            'regrId': self.env.user.login[:20],
            'regrNm': self.env.user.name[:20],
            'modrId': self.env.user.login[:20],
            'modrNm': self.env.user.name[:20],
        }
        try:
            client.save_import_item(payload)
            self.write({'status': 'confirmed'})
        except Exception as e:
            raise UserError(f"Confirmation failed: {e}")

    def action_create_product(self):
        self.ensure_one()
        # Find item class by hscode or similar if possible
        item_cls = self.env['ebm.item.class'].search([('code', 'ilike', self.hscode[:6])], limit=1)
        
        # Create draft product
        product = self.env['product.template'].create({
            'name': f"[IMPORT] {self.item_nm}",
            'type': 'product',
            'list_price': self.prc,
            'standard_price': self.prc,
            'ebm_item_cls_id': item_cls.id if item_cls else False,
            'ebm_qty_unit_id': self.env['ebm.code'].search([('code_class','=','10'),('code','=',self.qty_unit_cd)], limit=1).id,
            'ebm_pkg_unit_id': self.env['ebm.code'].search([('code_class','=','11'),('code','=',self.pkg_unit_cd)], limit=1).id,
        })
        self.write({'status': 'product_created'})
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'product.template',
            'res_id': product.id,
            'view_mode': 'form',
        }
