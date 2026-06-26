# -*- coding: utf-8 -*-
import logging
from odoo import api, fields, models, _
from odoo.exceptions import UserError
from datetime import timedelta

_logger = logging.getLogger(__name__)


class EbmDailyReport(models.Model):
    _name = 'ebm.daily.report'
    _description = 'EBM Daily X/Z Report'
    _order = 'create_date desc'

    name = fields.Char(string='Reference', readonly=True, default='New')
    company_id = fields.Many2one('res.company', string='Company', required=True, default=lambda self: self.env.company)
    report_type = fields.Selection([
        ('X', 'X Report (Current Sales)'),
        ('Z', 'Z Report (End of Day)')
    ], string='Report Type', required=True, default='X')

    date_from = fields.Datetime(string='From', required=True)
    date_to = fields.Datetime(string='To', required=True, default=fields.Datetime.now)
    is_closed = fields.Boolean(string='Closed (Z)', default=False, readonly=True)
    opening_deposit = fields.Float(string='Opening Deposit', readonly=True)

    # ── Computed Stats ──
    # Normal Sales (NS)
    ns_count = fields.Integer(string='NS Count')
    ns_amount = fields.Float(string='NS Amount (Inc. Tax)')
    
    # Normal Refunds (NR)
    nr_count = fields.Integer(string='NR Count')
    nr_amount = fields.Float(string='NR Amount (Inc. Tax)')
    
    # Copies & Training
    cs_cr_count = fields.Integer(string='Copy Count (CS/CR)')
    cs_cr_amount = fields.Float(string='Copy Amount (CS/CR, inc. tax)')
    ts_tr_count = fields.Integer(string='Training Count (TS/TR)')
    ts_tr_amount = fields.Float(string='Training Amount')
    cs_count = fields.Integer(string='CS Count (Copy Sales)')
    cr_count = fields.Integer(string='CR Count (Copy Refunds)')
    ts_count = fields.Integer(string='TS Count (Training Sales)')
    tr_count = fields.Integer(string='TR Count (Training Refunds)')
    
    # Proforma
    ps_count = fields.Integer(string='Proforma Count (PS)')
    ps_amount = fields.Float(string='Proforma Amount')

    # Item counts
    items_sold = fields.Integer(string='Items Sold')

    # Tax & Taxable breakdown (Sales - Refunds)
    taxbl_a = fields.Float(string='Taxable A-EX')
    taxbl_b = fields.Float(string='Taxable B-18%')
    taxbl_c = fields.Float(string='Taxable C-0%')
    taxbl_d = fields.Float(string='Taxable D-0%')
    
    tax_b = fields.Float(string='Tax B Amount')
    # A, C, D are 0% so tax amount is always 0.0

    # Discounts
    total_discount = fields.Float(string='Total Discount')
    
    # Incomplete sales
    incomplete_sales = fields.Integer(string='Incomplete Sales')

    # Payment Methods (net NS-NR for legacy/accounting use)
    pmt_cash = fields.Float(string='Cash')
    pmt_card = fields.Float(string='Card/Visa')
    pmt_mobile = fields.Float(string='Mobile Money')
    pmt_bank = fields.Float(string='Bank Transfer')

    # Payment amounts split by NS / NR (for A4 report rows)
    pmt_cash_ns = fields.Float(string='Cash (NS)')
    pmt_cash_nr = fields.Float(string='Cash (NR)')
    pmt_card_ns = fields.Float(string='Card (NS)')
    pmt_card_nr = fields.Float(string='Card (NR)')
    pmt_mobile_ns = fields.Float(string='Mobile (NS)')
    pmt_mobile_nr = fields.Float(string='Mobile (NR)')
    pmt_bank_ns = fields.Float(string='Bank (NS)')
    pmt_bank_nr = fields.Float(string='Bank (NR)')

    # Tax per payment method split by NS / NR
    tax_cash_ns = fields.Float(string='Tax Cash (NS)')
    tax_cash_nr = fields.Float(string='Tax Cash (NR)')
    tax_card_ns = fields.Float(string='Tax Card (NS)')
    tax_card_nr = fields.Float(string='Tax Card (NR)')
    tax_mobile_ns = fields.Float(string='Tax Mobile (NS)')
    tax_mobile_nr = fields.Float(string='Tax Mobile (NR)')
    tax_bank_ns = fields.Float(string='Tax Bank (NS)')
    tax_bank_nr = fields.Float(string='Tax Bank (NR)')

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', 'New') == 'New':
                # Just use sequence or standard name
                rt = vals.get('report_type', 'X')
                vals['name'] = f"{rt} Report - {fields.Datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
        return super().create(vals_list)

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        company = self.env.company
        
        # Date 'From' should be the last Z report's date_to, or start of today
        last_z = self.search([
            ('company_id', '=', company.id),
            ('report_type', '=', 'Z'),
            ('is_closed', '=', True)
        ], limit=1, order='date_to desc')
        
        if last_z and last_z.date_to:
            res['date_from'] = last_z.date_to
        else:
            res['date_from'] = fields.Datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
            
        res['opening_deposit'] = company.ebm_opening_deposit
        return res

    def action_generate(self):
        """Aggregate data from ebm.queue where status='sent' between date_from and date_to."""
        self.ensure_one()
        
        # Fix dates if needed
        if not self.date_to:
            self.date_to = fields.Datetime.now()
            
        queues = self.env['ebm.queue'].search([
            ('company_id', '=', self.company_id.id),
            ('status', '=', 'sent'),
            ('operation', 'in', ('sale_invoice', 'refund', 'proforma', 'pos_sale')),
            ('write_date', '>=', self.date_from),
            ('write_date', '<=', self.date_to),
        ])
        
        incompletes = self.env['ebm.queue'].search_count([
            ('company_id', '=', self.company_id.id),
            ('status', 'in', ('error', 'dead', 'retry')),
            ('operation', 'in', ('sale_invoice', 'refund', 'proforma', 'pos_sale')),
            ('write_date', '>=', self.date_from),
            ('write_date', '<=', self.date_to),
        ])
        
        # Accumulators
        st = {
            'ns_cnt': 0, 'ns_amt': 0.0,
            'nr_cnt': 0, 'nr_amt': 0.0,
            'ts_cnt': 0, 'ts_amt': 0.0,
            'ps_cnt': 0, 'ps_amt': 0.0,
            'cs_cnt': 0, 'cs_amt': 0.0,
            'items': 0, 'discount': 0.0,
            'tx_a': 0.0, 'tx_b': 0.0, 'tx_c': 0.0, 'tx_d': 0.0,
            'tx_amt_b': 0.0,
            'cash': 0.0, 'card': 0.0, 'mobile': 0.0, 'bank': 0.0,
            # Split counts for CS/CR and TS/TR
            'cs_s': 0, 'cr_s': 0, 'ts_s': 0, 'tr_s': 0,
            # Per-payment NS/NR gross amounts (01=Cash, 02=Bank, 03=Card, 04=Mobile)
            'pns': {'01': 0.0, '02': 0.0, '03': 0.0, '04': 0.0},
            'pnr': {'01': 0.0, '02': 0.0, '03': 0.0, '04': 0.0},
            # Per-payment NS/NR tax amounts
            'tns': {'01': 0.0, '02': 0.0, '03': 0.0, '04': 0.0},
            'tnr': {'01': 0.0, '02': 0.0, '03': 0.0, '04': 0.0},
        }

        import json
        for q in queues:
            payload = json.loads(q.payload_json or '{}')
            if not payload:
                continue

            sales_ty = payload.get('salesTyCd', 'N')
            rcpt_ty = payload.get('rcptTyCd', 'S')
            pmt_ty = payload.get('pmtTyCd', '01')
            if pmt_ty not in ('01', '02', '03', '04'):
                pmt_ty = '01'

            tot_amt = float(payload.get('totAmt', 0))
            items_list = payload.get('itemList', [])
            sign = 1 if rcpt_ty == 'S' else -1

            if sales_ty == 'N':
                if rcpt_ty == 'S':
                    st['ns_cnt'] += 1
                    st['ns_amt'] += tot_amt
                    # Payment NS breakdown
                    st['pns'][pmt_ty] += tot_amt
                    tot_tax = (float(payload.get('taxAmtA', 0)) + float(payload.get('taxAmtB', 0))
                               + float(payload.get('taxAmtC', 0)) + float(payload.get('taxAmtD', 0)))
                    st['tns'][pmt_ty] += tot_tax
                elif rcpt_ty == 'R':
                    st['nr_cnt'] += 1
                    st['nr_amt'] += tot_amt
                    # Payment NR breakdown
                    st['pnr'][pmt_ty] += tot_amt
                    tot_tax = (float(payload.get('taxAmtA', 0)) + float(payload.get('taxAmtB', 0))
                               + float(payload.get('taxAmtC', 0)) + float(payload.get('taxAmtD', 0)))
                    st['tnr'][pmt_ty] += tot_tax
            elif sales_ty == 'C':
                st['cs_cnt'] += 1
                st['cs_amt'] += tot_amt
                if rcpt_ty == 'S':
                    st['cs_s'] += 1
                else:
                    st['cr_s'] += 1
            elif sales_ty == 'T':
                st['ts_cnt'] += 1
                st['ts_amt'] += tot_amt
                if rcpt_ty == 'S':
                    st['ts_s'] += 1
                else:
                    st['tr_s'] += 1
            elif sales_ty == 'P':
                st['ps_cnt'] += 1
                st['ps_amt'] += tot_amt

            # Only count items and taxable bases for NS/NR
            if sales_ty not in ('P', 'T', 'C'):
                st['items'] += sum(float(item.get('qty', 0)) for item in items_list)
                st['tx_a'] += float(payload.get('taxblAmtA', 0)) * sign
                st['tx_b'] += float(payload.get('taxblAmtB', 0)) * sign
                st['tx_c'] += float(payload.get('taxblAmtC', 0)) * sign
                st['tx_d'] += float(payload.get('taxblAmtD', 0)) * sign
                st['tx_amt_b'] += float(payload.get('taxAmtB', 0)) * sign
                signed_amt = tot_amt * sign
                if pmt_ty == '01': st['cash'] += signed_amt
                elif pmt_ty == '02': st['bank'] += signed_amt
                elif pmt_ty == '03': st['card'] += signed_amt
                elif pmt_ty == '04': st['mobile'] += signed_amt
                st['discount'] += sum(float(item.get('dcAmt', 0)) for item in items_list)

        # CS/CR (Copy Sale/Refund) are never re-submitted to RRA — a reprint reproduces
        # the originally-signed document as-is, it's not a new fiscal event. So there is
        # no salesTyCd='C' queue payload to count here; the 'elif sales_ty == C' branch
        # above will never fire. CS/CR instead counts local reprints (the 2nd+ print of
        # an already-signed document — see account_move.action_record_ebm_print, which
        # logs an ebm.log(operation='print') entry only from the 2nd print onward).
        print_logs = self.env['ebm.log'].search([
            ('company_id', '=', self.company_id.id),
            ('operation', '=', 'print'),
            ('create_date', '>=', self.date_from),
            ('create_date', '<=', self.date_to),
        ])
        st['cs_s'] = len(print_logs.filtered(lambda log: log.receipt_type == 'CS'))
        st['cr_s'] = len(print_logs.filtered(lambda log: log.receipt_type == 'CR'))

        self.write({
            'ns_count': st['ns_cnt'],
            'ns_amount': st['ns_amt'],
            'nr_count': st['nr_cnt'],
            'nr_amount': st['nr_amt'],
            'cs_cr_count': st['cs_cnt'],
            'cs_cr_amount': st['cs_amt'],
            'ts_tr_count': st['ts_cnt'],
            'ts_tr_amount': st['ts_amt'],
            'cs_count': st['cs_s'],
            'cr_count': st['cr_s'],
            'ts_count': st['ts_s'],
            'tr_count': st['tr_s'],
            'ps_count': st['ps_cnt'],
            'ps_amount': st['ps_amt'],
            'items_sold': int(st['items']),
            'incomplete_sales': incompletes,
            'taxbl_a': st['tx_a'],
            'taxbl_b': st['tx_b'],
            'taxbl_c': st['tx_c'],
            'taxbl_d': st['tx_d'],
            'tax_b': st['tx_amt_b'],
            'total_discount': st['discount'],
            'pmt_cash': st['cash'],
            'pmt_card': st['card'],
            'pmt_mobile': st['mobile'],
            'pmt_bank': st['bank'],
            # Payment NS/NR split
            'pmt_cash_ns': st['pns']['01'],
            'pmt_cash_nr': st['pnr']['01'],
            'pmt_card_ns': st['pns']['03'],
            'pmt_card_nr': st['pnr']['03'],
            'pmt_mobile_ns': st['pns']['04'],
            'pmt_mobile_nr': st['pnr']['04'],
            'pmt_bank_ns': st['pns']['02'],
            'pmt_bank_nr': st['pnr']['02'],
            # Tax per payment NS/NR split
            'tax_cash_ns': st['tns']['01'],
            'tax_cash_nr': st['tnr']['01'],
            'tax_card_ns': st['tns']['03'],
            'tax_card_nr': st['tnr']['03'],
            'tax_mobile_ns': st['tns']['04'],
            'tax_mobile_nr': st['tnr']['04'],
            'tax_bank_ns': st['tns']['02'],
            'tax_bank_nr': st['tnr']['02'],
        })
        
        if self.report_type == 'Z':
            self.is_closed = True
            
        return self._print_report()

    def _print_report(self):
        """Return the action to print the daily report QWeb template."""
        return self.env.ref('rra_ebm_connector.action_report_ebm_daily').report_action(self)

    def action_print(self):
        return self._print_report()
