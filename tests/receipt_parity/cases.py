"""Deterministic receipt inputs covering every receipt type and edge amounts."""
import itertools, json, random
rnd = random.Random(20)
out = []
for paper, ty, training, state, nb, refund, signed, snap_tin in itertools.product(
        ('80mm', '58mm', 'A4'), 'NTP', (False, True), ('draft', 'paid'), (0, 1),
        (False, True), (False, True), ('123456789', '999999999', '')):
    sign = -1 if refund else 1
    lines = []
    for i in range(rnd.randint(1, 15)):
        qty = sign * rnd.choice([1, 2, 1.5, 0.125, 12, 1000])
        price = rnd.choice([1000, 999.995, 0.125, 1234567.89, 2.5, 100.005])
        disc = rnd.choice([0, 0, 10, 12.5])
        lines.append(dict(name=f'Wine {i}', item_cd=f'RW{i}', tax_ty=rnd.choice('ABCD'), qty=qty,
                          price_unit=price, discount=disc,
                          price_subtotal_incl=round(price * qty * (1 - disc / 100), 2)))
    total = round(sum(l['price_subtotal_incl'] for l in lines), 2)
    tot = {f'{k}_{t}': 0.0 for k in ('taxbl', 'tax') for t in 'abcd'}
    tot['taxbl_' + rnd.choice('abcd')] = total
    tot['tax_b'] = round(tot['taxbl_b'] * 18 / 118, 2)
    pay = rnd.choice([[('Cash', total)], [('Cash', total + sign * 500)], [('BK - Cash', total / 2), ('MTN-momo', total / 2)], []])
    out.append(dict(paper=paper, logo='L', checkmark='C', training_mode=training, sales_ty=ty, state=state,
        nb_print=nb, amount_total=total,
        company=dict(name='TWC', street=rnd.choice(['KN 1', '']), city=rnd.choice(['Kigali', '']), phone='078',
                     email='', vat='111222333', mrc='WIS1', sdc_id='SDC1', cis='3.0.0', bottom_msg='Murakoze\nThanks'),
        customer=dict(name=rnd.choice(['Bob', '']), vat=snap_tin, phone=rnd.choice(['0788', ''])),
        lines=lines, totals=tot, payments=[dict(name=n, amount=a) for n, a in pay],
        orig_rcpt_no='12' if refund else False, rcpt_no='45' if signed else False, sdc_id='SDC1' if signed else False,
        intrl_data='ABCDEFGH-IJ' if signed else False, rcpt_sign='QWERTYUIOP' if signed else False,
        qr='Q' if signed else '', qr_a4='Q4' if signed else '', invoice_no=77 if signed else 0,
        order_name='Order/1', date='29/11/2026', time='12:00:00'))
print(json.dumps(out))
