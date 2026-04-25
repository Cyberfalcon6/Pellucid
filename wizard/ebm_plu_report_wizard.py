# -*- coding: utf-8 -*-
from odoo import models, fields, api
from datetime import datetime

class EbmPluReportWizard(models.TransientModel):
    _name = 'ebm.plu.report.wizard'
    _description = 'EBM PLU Report Wizard'

    date_from = fields.Datetime(string='Start Date', required=True, default=fields.Datetime.now)
    date_to = fields.Datetime(string='End Date', required=True, default=fields.Datetime.now)
    company_id = fields.Many2one('res.company', string='Company', required=True, default=lambda self: self.env.company)

    def action_print(self):
        """Builds the PLU reporting data and triggers the QWeb PDF print action."""
        self.ensure_one()
        
        # Aggregate from ebm.queue to capture BOTH POS orders and backend invoices exactly as sent to VSDC.
        domain = [
            ('company_id', '=', self.company_id.id),
            ('status', '=', 'sent'),
            ('operation', 'in', ('sale_invoice', 'refund', 'pos_sale')),
            ('write_date', '>=', self.date_from),
            ('write_date', '<=', self.date_to),
        ]
        
        queues = self.env['ebm.queue'].search(domain)
        
        import json
        products_data = {}
        
        for q in queues:
            payload = json.loads(q.payload_json or '{}')
            if not payload:
                continue
                
            rcpt_ty = payload.get('rcptTyCd', 'S')
            sign = -1 if rcpt_ty == 'R' else 1
            
            for item in payload.get('itemList', []):
                item_cd = item.get('itemCd', '')
                item_nm = item.get('itemNm', '')
                tax_ty = item.get('taxTyCd', 'B')
                qty = float(item.get('qty', 0.0))
                prc = float(item.get('prc', 0.0))
                tot_amt = float(item.get('totAmt', 0.0))
                
                if item_cd not in products_data:
                    # Find product to get remaining stock
                    product = self.env['product.product'].search([('default_code', '=', item_cd)], limit=1)
                    if not product:
                        product = self.env['product.product'].search([('name', '=', item_nm)], limit=1)
                        
                    stock_qty = product.qty_available if product else 0.0
                    
                    products_data[item_cd] = {
                        'itemCd': item_cd,
                        'itemNm': item_nm,
                        'taxTyCd': tax_ty,
                        'unit_price': prc,
                        'qty_sold': 0.0,
                        'tot_amount': 0.0,
                        'stock_qty': stock_qty,
                    }
                
                products_data[item_cd]['qty_sold'] += (qty * sign)
                products_data[item_cd]['tot_amount'] += (tot_amt * sign)
                if prc > products_data[item_cd]['unit_price']:
                    products_data[item_cd]['unit_price'] = prc

        # Convert dictionary to list for the template
        plu_list = list(products_data.values())
        
        # Sort by item code
        plu_list.sort(key=lambda x: x['itemCd'])
        
        data = {
            'date_from': self.date_from.strftime('%Y-%m-%d %H:%M:%S'),
            'date_to': self.date_to.strftime('%Y-%m-%d %H:%M:%S'),
            'plu_list': plu_list,
        }
        
        return self.env.ref('rra_ebm_connector.action_report_ebm_plu').report_action(self, data=data)
