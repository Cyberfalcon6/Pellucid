# Pellucid on Odoo 20

Branch `Odoo20`, ported from `manual_path_1` @ `9d555c6`. The Odoo 19 branch is untouched.

## Not changed (certified behaviour)
`vsdc_client.py`, `models/account_move.py`, `models/pos_order.py`: identical to Odoo 19, so
sale, refund, purchase and POS payloads and their counters are the same code. CIS version
stays `3.0.0`; only the module version moved, to `3.2.0`.

## Changed
| Area | Odoo 20 change | Port |
|---|---|---|
| Access | `ir.model.access` and `ir.rule` became `ir.access` | `security/ir.access.csv`: 52 rights, 5 rules |
| Scrap | `stock.scrap` removed, a scrap is a `stock.move` | Reported once, `sarTyCd` 13 (`SCRAP_SAR_TY_CD`) |
| Returns | Return wizard removed | `picking._create_return()` in `ebm_queue.py` |
| Lots | Untracked `tracking` is `False`, not `'none'` | `stock_picking.py` |
| Units | `product_uom` / `product_uom_id` became `uom_id` | Receive wizard |
| POS stock | Moved to `pos_stock` | Manifest dependency |
| Frontend | OWL 3 | Dashboard, dialogs, navbar, toggle |
| Receipt | `OrderReceipt` component removed | `receipt/pos_ebm_receipt.xml`, one template for browser and server |
| Printing | Browser prints no longer counted | Counted, so a reprint is marked COPY |
| Payments | Unprinted paid orders can be edited | Blocked once signed, in browser and server |
| Reports | `report_file` removed from report actions | Deleted from 12 actions; names, templates and paper sizes unchanged |

## Receipt
`static/src/js/ebm_receipt_data.js` and `models/ebm_receipt_data.py` must stay identical in
output: run `tests/receipt_parity/run.sh` after touching either.

## Behaviour that differs from Odoo 19
- Scrap: Odoo 19 could report a standalone scrap twice (16 from the stock move, 13 from the scrap).
- Receipt validation after RRA approval: the old code used `qty_done`, a field Odoo 19 and 20
  do not have. It now marks moves as picked, so automatic validation and returns actually run.
- `res.partner.is_company` is computed from the VAT number: a company without one is no longer B2B.
- A4 tickets always print through the browser; thermal rows are tables instead of flex boxes.

## Kept as on Odoo 19, worth a decision
- A4 POS refunds re-apply the minus sign to negative totals, so totals print positive (CIS item 56).
- `_sql_constraints` are ignored by Odoo 19 and 20; those unique keys are not enforced.
- `pos_session.py` requires `pos_role`, which no module in this repository provides.

## Sandbox
`sandbox/run.sh install`, then `up`. `up` also starts RRA's sandbox VSDC bridge, its own stack in
`/opt/Odoo-stack/vsdc-sandbox`; set the company's VSDC URL to `http://vsdc:8080/vsdc`.

`sandbox/run.sh staging` copies the live TWC database into the sandbox as `twc_staging`,
neutralizes it and installs Pellucid. The live stack is only read.
