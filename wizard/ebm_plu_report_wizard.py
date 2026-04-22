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
        
        # We need to aggregate sales from account.move.line for posted EBM invoices
        domain = [
            ('move_id.company_id', '=', self.company_id.id),
            ('move_id.state', '=', 'posted'),
            ('move_id.ebm_status', '=', 'sent'),
            ('move_id.invoice_date', '>=', self.date_from.date()),
            ('move_id.invoice_date', '<=', self.date_to.date()),
            ('display_type', '=', 'product'),
            ('product_id', '!=', False)
        ]
        
        lines = self.env['account.move.line'].search(domain)
        
        # Aggregate by product
        products_data = {}
        for line in lines:
            prod_id = line.product_id.id
            if prod_id not in products_data:
                product = line.product_id
                tmpl = product.product_tmpl_id
                products_data[prod_id] = {
                    'itemCd': tmpl.ebm_item_cd or product.default_code or f"PRD{product.id}",
                    'itemNm': product.name,
                    'taxTyCd': tmpl.ebm_tax_ty_cd or 'B',
                    'unit_price': line.price_unit,
                    'qty_sold': 0.0,
                    'tot_amount': 0.0,
                    'stock_qty': product.qty_available,
                }
            
            # Calculate sign (refunds are negatively added to qty sold and totals)
            sign = -1 if line.move_id.move_type == 'out_refund' else 1
            products_data[prod_id]['qty_sold'] += (line.quantity * sign)
            products_data[prod_id]['tot_amount'] += (line.price_total * sign)
            
            # Update unit price to be the last observed unit price (or max)
            if line.price_unit > products_data[prod_id]['unit_price']:
                products_data[prod_id]['unit_price'] = line.price_unit
                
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
