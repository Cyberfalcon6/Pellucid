# Changelog

All notable changes to the RRA EBM Connector are documented here.

---

## [3.1.34] - 2026-10-07

### v3.1.33 Regression: Legal Name Overflowed the VSDC Bridge's Own 20-Character Column, Blocking Live Sales

---

#### `trdeNm` Blew Past the Bridge's Local Database Column, Failing Every Sale With a Generic "[899] VSDC Disconnected" Error

**Bug, introduced by v3.1.33, caught live the same day**: `"TERRASSA WINES Limited"` is 22
characters; `"Sonatube Wine Shop"` (and the other two branch labels it replaced) was 18–19 —
just under a limit nobody knew existed until it was crossed. The VSDC bridge's own local
database table backing the sales receipt (`TRNS_SALE_RECEIPT.TRDE_NM`) is `VARCHAR(20)`,
confirmed directly against the bridge's own WAR (`javap` against `TrnsSaleReceipt.class` —
not assumed, not guessed). Every sale at Sonatube failed with a generic "[899] An error
regarding Request Status occurred: Client" / "VSDC is disconnected or malfunctioning" — the
bridge's own `DataException` from the oversized insert surfaces to the cashier as an opaque
connectivity error, with no indication the actual cause was a field-length overflow two
layers down. 2 real transactions blocked at Sonatube before this was caught and fixed the
same day — both cleanly stopped before completing (sitting as unposted drafts, `ebm_invoice_no`
never assigned), nothing corrupted or partially recorded anywhere.

**Investigated directly against the bridge's own schema, not inferred**: pulled the live WAR
(`docker cp`) and ran `javap -v` against the relevant JPA entity classes to read the actual
`@Column` annotations rather than guess at limits. Confirmed in the same pass that `taxprNm`
(also changed in v3.1.33) isn't a persisted column in either the parent sale entity or the
receipt entity at all — not at risk — and that `topMsg` (`VARCHAR(1000)`) and `adrs`
(`VARCHAR(200)`) have ample room for the longer legal name. Only `trdeNm` was the problem.

**Fix**, two layers:
- `account_move.py`/`pos_order.py`'s `trdeNm` now truncates to 20 chars at the source
  (`(co.ebm_taxpr_nm or co.name or '')[:20]`), the same treatment `regrNm`/`modrNm`/`itemCd`
  already get elsewhere in this codebase.
- `vsdc_client.py`'s existing generic truncation safety net (`_post`'s `trunc_map`, which only
  ever handled top-level payload keys) gained a second, explicit pass for the nested
  `payload['receipt']['trdeNm']` — so a future caller that forgets to truncate at the source
  can't silently reproduce this exact failure.

**Deliberately not changed**: the printed/fiscal receipt itself is unaffected — it reads through
the separate `ebm_receipt_snapshot`/`_get_ebm_receipt_view` mechanism (v3.1.33), which still
shows the full, untruncated "TERRASSA WINES Limited". Only the `trdeNm` field inside the RRA
payload itself — the bridge's own internal record, not what prints on paper — gets the
20-character-limited value, because the bridge's own schema leaves no other option.

**Verified**: called `_build_sale_payload()` directly (pure, side-effect-free — nothing
dispatched) against a real posted Sonatube invoice; confirmed `trdeNm` is now exactly 20
characters and fits the column. Deployed via module upgrade the same day; confirmed clean
reload with no new errors.

---

## [3.1.33] - 2026-10-06

### Branch Companies Showed Their Internal Location Label as the Business Name, on Both the Printed Receipt and the RRA Payload Itself

---

#### Receipts and RRA Submissions Both Used `res.company.name`, Which Is a Branch Label Here, Not the Legal Entity

**Problem:** branches of the same taxpayer (same TIN) have `res.company.name` set to a location
label for internal bookkeeping purposes (e.g. "Sonatube Wine Shop", "Gikondo Wine Shop") rather
than the registered legal business name. That branch label was what printed on the fiscal
receipt header — and, found while scoping this, what was actually sent to RRA as the taxpayer
name in every sale (`taxprNm`), the receipt trade name (`trdeNm`), and the receipt top message
(`topMsg`) in both the invoice and POS sales payloads. Not just a paper-presentation issue: RRA's
own system of record was being told the branch label was the taxpayer identity for every
transaction.

**No new field needed** — `res.company.ebm_taxpr_nm` already exists, already holds the correct
value for all three branches (`"TERRASSA WINES Limited"`, synced directly from RRA's own
`selectInitInfo` response, not manually entered), and was simply never read by any of these call
sites. Using it instead of introducing a parallel manually-maintained field avoids the staleness/
typo risk a new field would carry, and needed zero additional configuration — it was already
right for all three companies.

**Fix**, `co.ebm_taxpr_nm or co.name` (falls back to today's behavior for any company that has
never synced with RRA), applied at every site that builds a company name for a receipt or RRA
payload — nine locations across three code paths that must independently mirror each other
(flagged previously in [[pos-a4-receipt-mirror]] as a recurring source of bugs):

- `account_move.py` — the receipt snapshot builder (`_build_ebm_receipt_snapshot`), and the
  sales-payload `taxprNm`/`trdeNm`/`topMsg` (`_build_sale_payload`).
- `pos_order.py` — the same three payload fields, and its own receipt snapshot builder
  (explicitly documented as mirroring `account_move.py`'s).
- `pos_ebm.js` — `ebmCompany()`'s live-order fallback (used only when no frozen snapshot exists
  yet, i.e. an unsigned order) — the signed/frozen-snapshot path already reads through the
  snapshot dict both server methods above populate, so no second POS-side payload change was
  needed there, only this one client-side fallback.

**Deliberately left unchanged**: internal admin-facing surfaces where the branch label is
actually the useful value — error/confirmation messages shown to staff, `_logger` calls, the EBM
dashboard, and the back-office X/Z/PLU/closing-stock/purchases/sales reports (those are
per-branch operational reports; showing the shared legal name there would make it impossible to
tell which branch's report you're looking at).

**Verified live, read-only** (production — no test document created, given this touches payload
construction directly): called `account_move._build_sale_payload()` and `_get_ebm_receipt_view()`
directly against a real, already-posted Sonatube invoice — both are pure, side-effect-free
dict-construction methods, nothing dispatched to RRA. Confirmed `taxprNm`, `trdeNm`, `topMsg`,
and the receipt snapshot's company name all now resolve to `"TERRASSA WINES Limited"` instead of
`"Sonatube Wine Shop"`. The POS-side equivalent (`_enqueue_pos_to_ebm`) also dispatches as part of
the same method, so it wasn't called directly for testing — verified instead by confirming its
edits are textually identical to the already-proven `account_move.py` pattern.

---

## [3.1.32] - 2026-09-06

### Sibling-Branch Sales Invoices Could Report a Fictitious Sale to RRA, and Two Layers Were Needed to Stop It Without Leaving an Invoice-Number Gap

---

#### 1. The Sales Side Had the Same Missing Sibling Check the Purchase Side Just Got Fixed For

**Problem:** an inter-branch stock transfer (Odoo's Inter-Company Rules SO/PO) keeps each
branch's own books accurate by creating a customer invoice on the source branch and a vendor
bill on the destination branch — the same physical stock movement needs to be valued on both
sides of two genuinely separate sets of company books. v3.1.31 closed this gap on the bill/
purchase side (`_ebm_sibling_company` checked in the no-inbox-link branch), but the mirror-image
gap on the invoice/sales side was untouched: `action_post`'s `out_invoice`/`out_refund` handling
checked POS-source, VAT registration, and the sales-type wizard, but never sibling status. Posting
an invoice billed to a sibling company — auto-generated by Inter-Company Rules, or created by
hand to patch the accounting-sync gap the user was otherwise doing manually — would report a
fictitious commercial sale to RRA via `saveSales` for what is purely an internal stock
reallocation.

**Fix:** `_ebm_sibling_company(move.partner_id)` checked early in `action_post`'s per-move loop,
right after the pre-EBM-backfill check. A sibling invoice is marked `ebm_status = 'not_required'`
and skips straight past `_enqueue_to_ebm()` — the invoice still posts normally (still does its
accounting job of transferring stock value between the two companies' books), it just never
reaches RRA.

---

#### 2. That Alone Wasn't Enough — the EBM Invoice-Number Counter Is Assigned Inside `_enqueue_to_ebm()`, Which Has Two Other Callers

**Problem:** a guard only in `action_post`'s loop protects automatic posting, but
`_enqueue_to_ebm()` — where `ebm_invoice_no` actually gets assigned, drawn from
`last_sale_invc_no` or one of its training/proforma/copy variants — has two other callers: the
manual "Send to EBM" button and the proforma-send action. Either one, called on a sibling invoice
after the first guard, would still consume a counter value for an invoice that RRA will never
receive — an unexplained gap in RRA's own sequence, exactly the kind of anomaly EBM's own fraud
detection is designed to flag as a possibly-hidden sale.

**Fix:** a second guard directly inside `_enqueue_to_ebm()`, before the invoice-number assignment,
alongside the existing `ebm_is_prefiled`/`ebm_first_sent_ref` checks it already had — raises a
clear `UserError` rather than silently no-opping, so a user who tries to manually send a sibling
invoice is told why, instead of clicking a button that appears to do nothing. This is the
load-bearing layer: it protects the counter at its actual assignment site regardless of which of
the three current callers reaches it, and regardless of any future caller that doesn't exist yet.

---

#### 3. The Purchase-Code Wizard Fires *Before* Either Guard, and Also Isn't Sibling-Aware

**Problem:** found while testing #1 and #2 live — a real sibling company (Sonatube ↔ Gikondo,
for instance) legitimately has `is_company=True` and a valid 9-digit TIN, so
`_is_ebm_b2b_customer()` returns `True` for it. That check runs in a *separate*, earlier
pre-flight loop in `action_post`, before `super().action_post()` is even called — it returned the
"EBM Purchase Code Required" wizard action and posting never completed at all, so neither of the
two guards above was ever reached in testing.

**Fix:** `_is_ebm_b2b_customer()` now checks `_ebm_sibling_company` first and returns `False`
immediately if the partner is a sibling — a sibling is never a genuine B2B third party requiring
a purchase code, no matter how company-like or TIN-bearing the partner record looks. Fixed at
its single call site rather than duplicating the check where it's used, since the method's whole
purpose is exactly this question.

**Verified live** (test invoice created against a real sibling company using a non-storable
product, to isolate this fix from an unrelated pre-existing gate requiring storable lines to
trace back to a Sales Order — real Inter-Company-Rules invoices already have that link):
`_is_ebm_b2b_customer()` returns `False`, the invoice posts cleanly to `state='posted'` with
`ebm_status='not_required'`, `ebm.queue` for it stays empty, the sales invoice-number counter is
numerically confirmed unchanged (before/after both 549), and a manual `_enqueue_to_ebm(force=True)`
call correctly raises rather than silently succeeding. Test invoice fully reversed afterward
(cancelled; the earlier attempt that never posted at all was deleted outright).

---

## [3.1.31] - 2026-08-21

### Informal vs. Formal Purchase Classification, and Matching a Provisional Purchase to Its RRA Record

---

#### 1. A Registered Supplier's Purchase Could Be Reported to RRA Twice, With No Guard

**Problem:** `_trigger_purchase_ebm`'s routing decided informal vs. formal purely by whether the
PO already had a purchase-inbox link at bill-post time (`is_formal_purchase = po and
po.ebm_purchase_inbox_id`). That's the right signal for *how* to report, but the connector never
asked *whether* this delivery would also be reported some other way. Two concrete, live instances
of the same underlying gap:

- **Sibling (same-TIN inter-branch) transfers.** `_ebm_sibling_company` was checked in
  `stock_picking.py` (three call sites, all gating delivery/fiscal-sale requirements) but never
  in `account_move.py`. Inter-Company Rules auto-generates a draft bill for every inter-branch
  transfer (`intercompany_generate_bills_refund`); if anyone posts one, the bill falls into the
  informal branch (no inbox link — RRA never issues one for internal transfers) and fires its own
  `stockIO('06')` on top of the picking's already-correct `sarTyCd '12'`. Confirmed live:
  `P00288`/`BILL/2026/08/0027` (Hennessy Vsop 1L) sent both, both accepted by RRA.
- **Registered suppliers whose device hasn't synced yet.** A vendor with a real TIN who simply
  hasn't pushed their sale to RRA yet is indistinguishable, at bill-post time, from a genuinely
  informal seller — except that the registered one's purchase-inbox record *will* eventually
  arrive. Posting an informal bill for them now and later approving that inbox record fires
  `'06'` and `'02'` for the same delivery. Not yet observed as a double-fire in production, but
  confirmed exposed: `AMA-SUPPLY & TRADES Ltd`'s bill (`BILL/2026/07/0002`, informal, no inbox
  link) matches a still-pending, unapproved inbox record (`#16259`) on the exact date and amount.

**Design:** rather than infer the answer from stored data (a supplier's TIN-on-file says the
*entity* is registered, not that *this specific delivery* will be reported through EBM — a
registered vendor can still sell a given delivery off-book), this is made an explicit per-bill
choice, defaulting to the safe side:

- New `ebm_purchase_informal` (Boolean, default `False` = Formal) on `account.move`. Sibling check
  now runs first in the no-inbox-link branch and exits with nothing sent, regardless of the
  informal/formal choice — closes the `P00288` gap structurally, not just for new purchases.
  Formal (the default) marks the bill `ebm_purchase_awaiting_match=True` and sends nothing;
  physical stock still moves normally through the ordinary receipt/bill flow. Explicit Informal
  keeps today's exact behaviour, unchanged.
- New `ebm.match.purchase.wizard` ("Match to Existing Purchase", alongside the existing "Receive
  into Stock" on the purchase-inbox form) links an already-existing, already-posted PO/receipt/
  bill to a fetched inbox record instead of always creating fresh ones via the existing "Receive
  & Match" flow. Runs a discrepancy check (item count, total amount) before linking, blockable
  only by an explicit "match anyway" override. Once linked, re-invokes the same
  `_trigger_purchase_ebm` the bill already ran at post time -- now correctly takes the
  `is_formal_purchase` branch (`po.ebm_purchase_inbox_id` is set) and fires `confirm_purchase` +
  chained `stockIO('02')` through the same code path formal purchases have always used. This is
  the only moment a Formal purchase is ever reported to RRA, and it fires exactly once.
- `ebm_purchase_awaiting_match` clears on match, and `ebm_status` flips to `'sent'` via the
  existing write-back -- so the pre-existing `button_draft` guard (blocks reset-to-draft once
  `ebm_status == 'sent'`) already protects a matched purchase from being reset and re-fired,
  with no new guard needed. Before matching, `ebm_status` stays `'pending'`, so the same guard
  correctly allows a not-yet-matched bill to be freely reset to draft and edited -- nothing has
  been sent to RRA yet either way, and the discrepancy check re-runs against whatever the bill
  currently shows at match time regardless of when it was last edited.

**Verified live** (test PO/receipt/bill created against a real vendor, then fully reversed --
bill and PO cancelled, stock returned to its exact pre-test level, synthetic inbox record
deleted): a Formal bill posts and validates its receipt with `ebm.queue` staying completely
empty; matching against a same-totals synthetic inbox record links the records, clears
`awaiting_match`, and produces exactly one `ebm.queue` entry (`operation='purchase'`) -- not two,
and through the pre-existing formal code path rather than a new parallel one.

**Not yet covered** (left for the next pass): the discrepancy check's *rejection* path was not
exercised against a real mismatched pair; no automated staleness check yet for a Formal purchase
that never gets matched (mirrors the same open item noted for the informal-vs-provisional
classification generally); the ~30 pre-existing informal bills with a matching or still-pending
inbox record (including `P00288` and `AMA-SUPPLY`'s `#16259`) still need the RRA-side
reconciliation this release doesn't attempt.

---

## [3.1.30] - 2026-08-10

### Vendor Bill Double-Send on Draft-Reset, and False-Lock on Pure-Expense Bills

---

#### 1. Informal Purchase Bills Could Double-Send stockIO on Reset-to-Draft

**Bug:** `button_draft` already blocks resetting an invoice to draft once `ebm_status == 'sent'`
— but for informal (non-PO) vendor bills, nothing ever set that field. Imports set it from the
inbox confirmation before calling stock IO; formal purchases get it from their own `purchase`-
operation queue item's normal write-back. Informal bills send *only* stockIO (per RRA spec, no
separate purchase document exists for non-EBM-registered suppliers) — and `stock_io`/
`stock_master` operations are deliberately excluded from writing `ebm_status` back onto the move
(`ebm_queue._write_status_to_source`), an assumption that's correct for synthetic sale stock IO
(the invoice was already marked sent) but wrong here, since nothing else ever sets it. Result:
`button_draft` stayed permanently blind to these bills, so one could be reset to draft and
reposted, firing `_enqueue_purchase_stock_io('06')` a second time — a real, RRA-accepted
duplicate stock-in with no `orgSarNo` link tying it to the first. Observed live 2026-08-10 on
`BILL/2026/08/0004` (8 items, ~1.53M RWF taxable, sent twice, 5 minutes apart).

**Fix:** the informal branch now sets `ebm_status = 'sent'` on successful enqueue, so the
existing draft-reset guard actually sees it (matches the pattern already used for imports).
`_enqueue_purchase_stock_io` also gained its own re-entry guard (checks for an existing `sent`
stock_io for the move before doing anything) as a second layer, independent of that field being
set correctly. `BILL/2026/08/0004`'s `ebm_status` corrected to `sent` directly (data-only fix;
RRA-side double-count remediation tracked separately, not yet executed).

---

#### 2. Pure-Expense Bills Got Falsely Locked by the Fix Above

**Bug:** `_trigger_purchase_ebm` runs for every posted vendor bill unconditionally, with no
check for whether it has any storable lines. A pure-expense bill (rent, bank/momo charges — no
`product_id` at all) falls into the informal branch, where `_enqueue_purchase_stock_io` correctly
finds nothing storable and returns early — but the new `ebm_status = 'sent'` write (fix #1, same
day) ran unconditionally after that call regardless of outcome, locking bills that RRA had never
even heard of.

**Fix:** two layers. (a) `_trigger_purchase_ebm` now returns immediately, before any PO lookup
or lot/serial pre-flight, when the bill has zero lines with a storable `product_id` — expenses
never enter EBM logic at all, per the informal branch's own documented model (stockIO is the
*only* RRA touchpoint for a non-PO bill; a bill with nothing storable has nothing to report,
formally or informally). (b) `_enqueue_purchase_stock_io` now returns the queue item (or `None`)
instead of falling off the end unconditionally, and the informal branch only sets
`ebm_status = 'sent'` when that return value is truthy — covers the case where a bill *has*
storable lines but all of them get filtered out anyway (e.g. unregistered at that company).

**Remediation:** 4 bills falsely locked during the narrow window between fix #1 and fix #2
(`BILL/2026/07/0005`, `BILL/2026/07/0006` ×2, `BILL/2026/07/0033`) — confirmed no `ebm_queue`
entry ever sent for any of them, `ebm_status` reset to `not_required`. Pure local correction, no
RRA involvement.

---

## [3.1.29] - 2026-07-26

### Item Registration is Per-Branch — New Shadow Table, Fixed 4 Gates, Fixed Auto-Register ACL Bug

---

#### 1. `ebm_registered` Was a Single Global Boolean — Registration Is Actually Per-Branch

**Bug:** `product.template.ebm_registered` was one flag per product, but `saveItems` (registration)
and `selectItems` (the read-back) are both `bhfId`-scoped in `_base_payload()` — registration only
ever applies to the branch that made the call. Once any one company registered a shared product
(most products have `company_id = False`, used by all three shops), the flag flipped `True`
globally, and every gate reading it silently treated the product as registered everywhere —
including branches RRA had never heard of it from.

**Discovery:** investigated live rather than assumed. Found a direct empirical contradiction first
(`Sw Bushvine Syrah`: registered only at Sonatube per `ebm_log`, absent from Gikondo's portal
report; `Cielo Prosecco Brut Rose`: same "registered at Sonatube only" status, but showed correctly
at Gikondo from day one) — which looked like it refuted per-branch scoping until cross-checked
against a known, separate, already-confirmed gap: 118 products carry an `ebm_item_cd` with
`ebm_registered = False`, proof that item codes were assigned through an earlier bulk
import/migration that predates `ebm_log`. Cielo's case is explained by that gap in our own
records, not by RRA ignoring branch scope. Attempted to settle it directly via RRA's own
`GET /items/selectItems` — blocked by a `[899]` client error on this VSDC setup, so the fallback
was the structural argument (`bhfId` required on both the write *and* the read call) plus
defaulting to "unregistered" wherever local history has no explicit proof — which costs nothing
extra, since RRA's `006`/`902` ("already registered") response is already handled as success.

**Fix:**
- `ebm.product.company` gains `ebm_registered` (Boolean) and `ebm_registered_price` (Float),
  mirroring the `ebm_rsd_qty` per-company shadow pattern exactly. New `_is_registered(product_tmpl,
  company)` helper — the only thing any gate should call.
- `product.template.ebm_registered`/`ebm_item_cd` remain as a **write-only legacy mirror**
  ("registered somewhere") — same treatment the old global `ebm_rsd_qty` field got in the
  v3.1.27 shadow cutover. UI badges/filters/wizards (`product_views.xml`,
  `ebm_closing_stock_report_wizard.py`, `ebm_tax_type_change_wizard.py`,
  `ebm_vat_migration_wizard.py`) still read the legacy global field — deliberately deferred,
  since they're display/candidate-list convenience, not RRA-submission gates, and reworking
  them is a larger UI pass than this fix warranted.
- **Four real gates repointed** to `_is_registered`, one of which was an active, silent bug:
  - `account_move.py` vendor-bill posting gate (~line 677) — was letting a bill post for a
    product registered at a *different* branch, which per the comment already on that code
    silently drops the line from the stockIO downstream: RRA never learns of the stock-in,
    and the PO receipt auto-validation waits forever on a stockIO confirmation that never
    arrives. This was live and reachable before this fix.
  - `account_move.py` auto-register-on-invoice-submit (~line 929).
  - `account_move.py` purchase stockIO builder's per-line skip check (~line 1458).
  - `pos_order.py` auto-register-on-sale (~line 416).
- **Backfilled** the new per-company table from `ebm_log` history (`item_register:` and
  `item_sync:` operations, `status='success'`) rather than trusting the global flag: 175 new
  rows + 171 updates, matched by product name. 37 log entries had no matching product (renamed
  or discontinued products) — harmless, since anything still active re-registers safely on
  next touch.

#### 2. Auto-Register-on-Sale Silently Failed for Every Cashier — Missing `sudo()`

**Bug:** the auto-register call in both `pos_order.py` and `account_move.py` ran in the calling
user's own permission context. The base POS/cashier access level only has **read** on
`product.template` (write requires Inventory Manager); every attempt hit an `AccessError`,
caught by a broad `except Exception: log a warning`, and the sale proceeded anyway — this is the
source of the "Auto-register failed ... not allowed to modify 'Product'" warnings seen in
production logs. Fixed: `product.sudo()._register_single_item(company)`. This was blocking
registration even for products with complete data (price, item class, item type all present) —
the write itself was the failure, not missing data.

#### 3. Registration Campaign — 282 Products Registered, Per Branch (same day)

Candidates: unregistered *at that specific company* (per the new `_is_registered` check, not
the legacy global flag) AND has an item class AND has a price > 0 AND has current on-hand > 0
at that company. 282 (company, product) pairs qualified across the three shops — **all 282
registered successfully, zero failures.** Gikondo's registered-product count went from 5 to
152; Gishushu from 1 to 84; Sonatube (already mostly registered) 302→332. Verified against the
Decision 32 proof case directly: `Sw Bushvine Syrah` — previously registered at Sonatube only,
absent from Gikondo's report — is now registered at both.

Deliberately excluded from this pass (still open): 67 products with no price at all, and
whatever fraction of the 85 missing-item-class products don't overlap with those — both need
data (price/cost sheet, RRA taxonomy mapping) before they're registerable.

---

## [3.1.28] - 2026-07-25

### Phone-in-TIN Stock IO Dead-Letters, Partner TIN Constraint, RRA Opening Stock Declaration

---

#### 1. Synthetic Stock IOs Dead-Lettered When Customer TIN Held a Phone Number

**Bug:** When a cashier typed the customer's phone number into the POS TIN field (stored in
`res_partner.vat`, e.g. `0788777025`), the sale itself succeeded — the `saveSales` builders
sanitize `custTin` (strict 9-digit check, phone-derived fallback for the top-level lookup) —
but the follow-up synthetic `saveStockItems` was rejected by VSDC with
`[910] 'custTin': size must be between 0 and 9 / Must be a valid TIN`. After 5 retries
(~31 min of backoff) the queue item went dead **silently**. Result: RRA held signed sales
receipts with no matching stock-out movements, the shadow qty was never decremented, and no
`saveStockMaster` followed — permanent RRA/Odoo stock divergence per affected product. 9 items
died this way at Sonatube between July 23–25 (plus 4 more killed by a ~45-min RRA/bridge 503
outage on July 24 that outlasted the 5-retry budget).

**Root cause:** payload-builder asymmetry. The sales builders validated `custTin`; the five
synthetic stock IO builders only stripped the `999999999` placeholder and passed the raw
`vat` through: `pos_order.py` (SyntheticIO + SyntheticReturnIO), `account_move.py`
(SyntheticIO + SyntheticReturnIO), and `stock_picking.py` (which didn't even strip the
placeholder).

**Fix:** all five sites now apply the same guard as the sales builders — `custTin` is included
only when it is a real 9-digit numeric TIN (≠ `999999999`); otherwise it is omitted
(`custTin` is optional on stock endpoints).

---

#### 2. `res.partner` TIN Format Constraint (Blocks Phone-in-TIN at the Source)

`_check_ebm_tin_format` (`res_partner.py`): writing a `vat` that is not exactly 9 digits now
raises a `ValidationError` telling the cashier to put phone numbers in the Phone field. The
constraint propagates to the POS partner editor (it saves through the same ORM write). Blast
radius checked before adding: only 7 active partners had non-conforming values (6 were
phone numbers, since corrected; 1 legacy `258520` remains and will be blocked on next edit
until corrected).

---

#### 3. One-Time Data Remediation (2026-07-25, production)

- 6 partners with phone-in-`vat` fixed by SQL: value moved to `phone` (where empty), `vat`
  cleared, `ebm_tin_valid` reset.
- 13 dead `stock_io` queue items: invalid `custTin` stripped from stored payloads (one valid
  TIN preserved), requeued, and **all 13 accepted by RRA** (54 units of previously unreported
  stock-outs).
- Replay side-effect corrected: for products whose v3.1.27 per-company shadow snapshot was
  taken *after* the original (dead) sale, the replay double-decremented the shadow. 9 Sonatube
  `ebm.product.company` rows realigned to company-scoped on-hand and confirmed to RRA via
  `saveStockMaster` (all `000`). Sonatube shadow-vs-on-hand drift is now zero.

---

#### 4. RRA Opening Stock Declaration — `scripts/opening_stock_declaration.py`

The RRA back-office stock report is computed **purely from the device-reported movement ledger
(`saveStockItems`)**; `saveStockMaster` snapshots do not feed it (empirically proven: portal
export showed Bericanto Cabernet at −5 while an accepted stockMaster said 54). Branches that
went live with pre-EBM inventory (loaded via inventory adjustments under the backfill flag)
therefore show negative portal stock: zero INs ever reported, only sale-OUTs.

New one-off script declares opening stock through the device channel: reads a reconciliation
CSV (portal stock export vs Odoo on-hand; `adjustment = onhand − rra_ledger`), enqueues one
`sarTyCd 06`/`16` adjustment per product per branch plus a confirming `saveStockMaster`, via
the normal `ebm.queue` (retry/audit trail for free). Dry-run by default; idempotent by queue
ref `OpeningStock:<itemCd>`; never touches Odoo stock, valuation, or the shadow. See the
script docstring for usage and Decision 31 in DEVELOPMENT_JOURNEY.md for why the RRA portal's
own Stock Adjustment form was rejected as the vehicle. **Planned:** promote to a wizard
(CSV upload → preview → confirm) — every client going live with pre-existing stock needs this.

---

#### 5. Opening-Stock Execution Incident: Unlinked stock_io + Mirror Lines Double-Apply the Shadow

**Bug (caught mid-run on the first full execution, 2026-07-26):** the declaration script
created `ebm.stock.line` mirror rows (default `vsdc_confirmed=False`) for each adjustment.
In this module those rows are not passive bookkeeping — they are *movements pending
application to the shadow*: on success, the queue's unlinked-stock_io `else` branch in
`_write_back_to_source` (which assumes any unlinked item came from the manual adjustment
wizard) runs `_update_ebm_shadow_qty()`, which applies every unconfirmed line
(`shadow += qty`) and enqueues its own extra stockMaster. Since the opening-stock shadow
already equaled physical on-hand, each product's shadow was inflated by exactly its declared
quantity (e.g. 54 + 59 = 113) and the inflated value went to RRA's stockMaster store. The
`_recover_unconfirmed_stock_lines` cron sweep would have applied the lines even without the
else branch — with unconfirmed mirror lines, double-application was structurally unavoidable.

**Detected** by the user watching divergence grow live; run stopped, pending items held.
**Repair (deterministic):** all OpeningStock mirror lines force-confirmed, 186
`ebm.product.company` rows realigned to company-scoped on-hand (SQL, quant-summed), 186
corrective stockMasters re-sent (dispatch re-reads live shadow), held items released, run
resumed. RRA movement-ledger INs were correct throughout and needed no correction.

**Fix:** the script now creates mirror lines with `vsdc_confirmed=True` — they stay in the
ledger mirror but are invisible to both the success handler and the recovery sweep.
**Rule for the future wizard:** any RRA-only declaration whose quantities are already
reflected in the shadow MUST pre-confirm its mirror lines (or create none).

---

#### 6. Known Open Items (not addressed in this release)

- Queue retry policy treats permanent (`910` validation) and transient (`896`/503) errors the
  same: 5 retries/~31 min, then silent death. Outages longer than ~30 min kill valid items
  (happened July 24). Needed: fail-fast on validation errors, retry-forever with capped
  backoff on transient errors, alerting on dead items.
- Go-forward stock-INs: replenishments must flow as reported receipts/transfers (`sarTyCd 01`)
  from now on — the incoming-picking path has never fired in production for the shops; watch
  the first post-go-live restock end-to-end.
- RRA branches 00/01/02 (HQ, café: 61 items) are not managed by this Odoo and need their own
  opening-stock exercise.

---

## [3.1.20] - 2026-06-26

### Import/Purchase Shadow-Qty Doubling Fix, POS A4 Receipt Layout Fix, POS Receipt Font, Report Font Sizes

---

#### 1. `ebm_rsd_qty` Doubled on Imports (and Potentially Purchases) — Second Root Cause

**Bug:** Confirming an import (`updateImportItems` → `saveStockItems`) reported exactly double
the actual received quantity to RRA's `saveStockMaster` (e.g. 28000 units received, `rsdQty: 56000`
sent). This is a *second*, different root cause from the `rsdQty` doubling fixed in v3.1.18 —
that fix addressed an eager double-write; this one is a read-timing race in the seed formula
itself, only reachable via real imports (not exercised by the v3.1.18 fix's test coverage).

**Root cause:** `_write_back_to_source`'s `import_inbox_id` branch defensively validates the
receipt picking the moment `updateImportItems` confirms ("in case stock_io already confirmed
first") — which, in the normal flow, runs *before* the separate `stock_io` queue item's
`_update_ebm_shadow_qty()` seed read. The seed formula's fallback branch assumed "receipt not yet
validated, qty_available is the pre-move balance" and used `qty_available` as-is without backing
out the quantity — double-counting it.

**First fix attempt (insufficient):** added a check for `sl.picking_id.state == 'done'` to detect
this case. Didn't work: `_enqueue_purchase_stock_io` creates the `ebm.stock.line` *without* a
`picking_id` (only `ref`/`product_id`/`qty`/`sar_ty_cd`/`move_id` are set), then dispatches
synchronously two lines later in the same transaction — `picking_id` is only backfilled afterward
by a separate recovery pass. At the exact moment the seed code runs, `sl.picking_id` is still
empty, so the check silently fell through to the old buggy branch.

**Actual fix:** added `EbmQueue._stock_line_receipt_done(sl)`, which checks `sl.picking_id` first
but falls back to resolving the picking via `sl.move_id._get_purchase_order().picking_ids`
directly when `picking_id` isn't populated yet — this doesn't depend on the backfill having run.
Verified by replaying the exact original conditions (`picking_id` forced empty) in a rolled-back
transaction before deploying, and again live against a fresh test import after restart.

**Data remediation:** three products affected during testing (Ball Pen, Rooftop Bulb, PORODO Kit)
had `ebm_rsd_qty` corrected to match physical `qty_available`, with a fresh `saveStockMaster`
resent and accepted by RRA for each.

**Files:** `models/ebm_queue.py`

---

#### 2. POS A4 Receipt Layout — Root Cause Found After Several Prior Sessions

**Bug:** Printing a POS receipt at A4 paper size produced a badly broken layout — table columns
cut off mid-word, content overflowing the page, spilling onto a second page. Several earlier
sessions attempted to fix this by adjusting this addon's own `@media print` CSS on `.pos-receipt`
and its ancestor containers, without success.

**Root cause:** the actual print path renders `OrderReceipt` into an offscreen
`.render-container` (via Odoo core's `render_service.js`), not into the live `.pos-content`/
`.receipt-screen` DOM that every prior fix targeted — those classes don't even exist in this
print path. Inside the real container, core Odoo's `receipt_screen.scss` hardcodes
`.render-container .pos-receipt { width: 266px !important; }` (sized for an 80mm thermal
receipt). That selector (2 classes) has higher CSS specificity than this addon's existing
override (`.pos-receipt`, 1 class) — `!important` doesn't break specificity ties, so core's
266px always won regardless of what value was set here.

**Fix:** added `html .render-container .pos-receipt { width: 190mm !important; ... }` inside the
existing A4-only `@media print` block, matching (and slightly exceeding, for a safety margin)
core's selector specificity. 190mm = 210mm A4 width minus the 10mm `@page` margins already
declared on each side.

**Files:** `static/src/xml/pos_receipt.xml`

---

#### 3. POS Receipt Font Switched to Match Backend Invoice

Changed `.pos-receipt`'s base font from `'Courier New', Courier, monospace` to
`Arial, sans-serif`, matching `report_ebm_receipt.xml`'s backend invoice/receipt font exactly.
Applies to both the 58mm and 80mm thermal layouts (A4 already used Arial via its own print
override). Confirmed the receipt's column alignment uses CSS flexbox
(`justify-content: space-between`), not monospace character-width spacing, so this doesn't
affect layout.

**Files:** `static/src/xml/pos_receipt.xml`

---

#### 4. Report Font Sizes Nudged Up

Bumped body/table text by 1px across the X/Z daily report, PLU report, and the Imports/
Purchases/Sales reports (e.g. 12px→13px, 13px→14px), keeping each report's internal size
hierarchy (titles larger than body, nested tables smaller) proportionally consistent.

**Files:** `views/report_ebm_daily.xml`, `views/report_ebm_plu.xml`,
`views/report_ebm_imports.xml`, `views/report_ebm_purchases.xml`, `views/report_ebm_sales.xml`

---

## [3.1.19] - 2026-06-26

### POS Invoice-Number Counter Fix, Terminal-Error Handling (924), Transaction Decoupling, Dead-Letter Alerts, POS Picking Gate Parity

---

#### 1. POS Invoice-Number Counter Wrote to the Wrong Field

**Bug:** Two consecutive POS sales (with nothing else advancing the shared invcNo pool in
between) were assigned the *same* `invcNo`. RRA accepted the first and rejected the second with
`EBM error [924]: Invoice number already exists.` — confirmed live in production (POS queue item
1074 sent `invcNo=360`; backend invoice `INV/2026/00179` then collided on the same `360` nine
minutes later).

**Root cause:** `pos_order.py`'s counter-assignment fallback used
`counter = 'last_sale_rcpt_no'`. `last_sale_rcpt_no` is documented and used elsewhere as the
**VSDC-assigned** receipt number, explicitly excluded from the `GREATEST()` pool that
`_next_ebm_counter` uses to pick the next invoice number (see `res_company.py:_next_ebm_counter`).
Writing to it instead of `last_sale_invc_no` meant normal POS sales never advanced the real pool —
every call recomputed the same stale `GREATEST(...) + 1`.

**Fix:** Changed the fallback to `counter = 'last_sale_invc_no'`, matching
`account_move.py`'s equivalent branch. Verified via a rolled-back shell transaction: before the
fix, two consecutive calls returned the same number; after, they return unique, incrementing
numbers.

**Files:** `models/pos_order.py`

---

#### 2. RRA Code 924 ("Invoice Number Already Exists") Was Treated as a Transient Retry

**Bug:** A 924 rejection fell into the generic retry path and burned through `MAX_RETRIES`
retrying a payload that would fail identically every time (same stale `invcNo`), eventually going
`dead` with no clear explanation and no recovery path pointed out to the user.

**Fix:** Added `'924'` to `EBM_RESPONSE_CODES` and a new `extract_duplicate_invoice_error()` in
`vsdc_client.py`, mirroring the existing `extract_purchase_code_error()`. `_mark_failed` now marks
a 924 rejection `dead` immediately (no wasted retries). `_dispatch_item` deliberately does **not**
raise for this code — by the time it's dispatched, the parent document is usually already posted,
so there's nothing left to roll back via an exception. Instead, callers check the result and offer
interactive recovery: `account_move.action_post()` returns a new
`ebm.invoice.number.conflict.wizard` ("Take Next Invoice Number" — releases the stale number and
resubmits immediately) instead of leaving a silent dead queue item; POS's `write()` block
self-heals by releasing the number and retrying the dispatch once, transparently, only raising if
the retry also fails (POS has no backend-wizard equivalent to click through).

**Files:** `vsdc_client.py`, `models/ebm_queue.py`, `models/pos_order.py`, `models/account_move.py`,
`wizard/ebm_invoice_number_conflict_wizard.py`, `wizard/ebm_invoice_number_conflict_wizard_views.xml`

---

#### 3. Backend Sales Invoices Posted Regardless of a Terminal RRA Rejection

**Bug:** A B2C sales invoice could post successfully in Odoo even when RRA rejected the
submission for a deterministic, user-fixable reason (bad purchase code, duplicate invoice
number) — the dispatch was deferred to a post-commit callback with no synchronous feedback, so
the rejection was only visible by checking `ebm_last_error` after the fact.

**Fix:** `action_post()` now always dispatches the sale synchronously
(`queue_item._dispatch_item(raise_user_errors=True)`) instead of branching on B2B vs. B2C.
`_dispatch_item` already encodes the right policy with no further change: it only raises for
881-884/924 (terminal — rolls back the whole `action_post()`, including the invoice-number
counter, since nothing has committed yet), and silently falls through to the cron for everything
else (VSDC offline, server error) so a connectivity blip never blocks a legitimate sale. This
generalizes the B2B-only synchronous dispatch added earlier in the same session.

**Files:** `models/account_move.py`

---

#### 4. POS Sale and Its Stock Movements Shared One Transaction

**Bug:** The POS sale's RRA call and the resulting stock_io/stock_master RRA calls ran in the
same outer transaction (the stock calls were only `savepoint`-wrapped, not commit-isolated). A
crash between RRA confirming one of these calls and the outer transaction's final commit would
lose the local record of *both*, even though RRA already had it — risking a duplicate resend on
retry.

**Fix:** Added `pos.order._enqueue_synthetic_stock_postcommit()`, which schedules the
stock_io/stock_master dispatch via `env.cr.postcommit.add(...)` on a brand-new cursor (same
pattern as `account_move.py`'s `_schedule_postcommit_dispatch`), instead of calling
`_enqueue_synthetic_stock_io()`/`_enqueue_synthetic_stock_refund_io()` inline. The sale's
transaction now commits independently, immediately followed (not deferred to a cron tick) by the
stock movement's own transaction.

**Files:** `models/pos_order.py`, `models/ebm_queue.py`

---

#### 5. Dead Queue Items Had No Real Alert

**Bug:** The queue cron's own docstring claimed "after MAX_RETRIES → status='dead' → alert
sent," but no such alert existed — dead items were only visible via a dashboard COUNT query
(pull, not push).

**Fix:** `ebm.queue` now inherits `mail.thread`/`mail.activity.mixin`. A new `_notify_dead()`
helper, called from every place `_mark_failed` marks an item `dead` (881-884, the new 924 branch,
and the MAX_RETRIES branch), posts a chatter message on the queue record and the linked document
(when one exists), and schedules a To-Do activity on `company.ebm_alert_user_id` if one is
configured. New optional company setting **EBM Alert Responsible**.

**Files:** `models/ebm_queue.py`, `models/res_company.py`, `models/res_config_settings.py`,
`views/res_config_settings_views.xml`

---

#### 6. POS Pickings Were Exempt From the EBM Delivery Gate

**Context (parity fix, not an observed bug):** `stock_picking.py`'s `_action_done()` already
blocks validating a backend outgoing delivery until its invoice is RRA-confirmed. POS-linked
pickings were explicitly exempted ("EBM is handled directly by the POS order sync"), with no
equivalent check.

**Fix:** Added the same gate for POS-linked outgoing pickings: `pos_order_id.ebm_status` must be
`'sent'`. Verified this is a true no-op for the live flow — every `done` POS picking already
sampled in production already has `ebm_status='sent'` on its order, because `_create_order_picking()`
(core Odoo) always runs after `action_pos_order_paid()`'s blocking `write()` check
(`models/pos_order.py`). Protects only a future/manual path that might validate a POS picking
outside that sequence.

**Files:** `models/stock_picking.py`

---

#### 7. `_syncEbmBackground` Silently Logged Genuine Rejections

**Bug:** The JS background sync's `.then()` branch only `console.warn`'d when
`ebm_status !== 'sent'` — including for a genuine `'error'` result (as opposed to the normal
`'queued'`/`'pending'` "still waiting on the cron" case), with nothing shown to the cashier.

**Fix:** Added a sticky danger notification specifically for the `'error'` case, matching the
existing notification pattern already used for the purchase-code rejection in the `.catch()`
branch right below it.

**Files:** `static/src/js/pos_ebm.js`

---

## [3.1.18] - 2026-06-22

### Purchase/Import Price Fix, rsdQty Doubling Fix, Dashboard Fetch Cursors, Report Header Cleanup

---

#### 1. `action_fetch_from_rra` Arity Fix

**Bug:** Clicking "Fetch from RRA" from a list view (with a record selected) crashed with:
```
TypeError: EbmPurchaseInbox.action_fetch_from_rra() takes 1 positional argument but 2 were given
```
Odoo passes the selected record IDs as a second positional argument when a button is triggered
from a list view. The method signature only accepted `self`.

**Fix:** Added `*args` to both `action_fetch_from_rra` methods so extra positional arguments are
silently absorbed.

**Files:** `models/ebm_purchase_inbox.py`, `models/ebm_import_inbox.py`

---

#### 2. Purchase and Import Payloads — Tax-Exclusive Price Conversion

**Bug:** `ebm_registered_price` (sourced from `list_price`) is a **tax-inclusive** B2C price.
For sales, this is correct because `prc` in a sales receipt is inclusive and `taxAmt` is
extracted from it. But purchase and import payloads use a **tax-exclusive** convention: `prc` is
the net base, and `taxAmt = prc × rate`. Using the inclusive price as-is double-taxed every
purchase line — the tax was already embedded in `prc`, then `taxAmt` was added on top again.

**Fix:** Strip the embedded tax before computing purchase payloads:
```python
prc_d = prc_incl / (1 + rate / 100)   # tax-exclusive base
taxAmt = prc_d × qty × rate / 100      # correct tax on top
```
Applied in both `action_confirm_ebm_purchase` (savePurchases item list) and
`_enqueue_purchase_stock_io` (saveStockItems item list).

**Files:** `models/account_move.py`

---

#### 3. Informal Purchases Are `saveStockItems(06)` Only — No `savePurchases`

Clarification (no code change from correct state): informal vendor bills (no RRA inbox link) must
only trigger `saveStockItems` with `sarTyCd=06`. There is no `savePurchases` for informal
suppliers because they are not EBM-registered and RRA has no matching purchase record to
correlate. The `_trigger_purchase_ebm` path correctly calls only `_enqueue_purchase_stock_io('06')`
for these bills.

**Files:** `models/account_move.py`

---

#### 4. `rsdQty` Doubling — Remove Eager Shadow Stock Update

**Bug:** After a purchase bill was confirmed, `rsdQty` in `saveStockMaster` was exactly double
the purchased quantity (e.g. 5 units purchased → `rsdQty: 10`).

**Root cause:** `ebm_rsd_qty` was updated twice:
1. **Eagerly at enqueue time** — inside `_enqueue_purchase_stock_io`, immediately after building
   the item payload, `ebm_rsd_qty` was incremented by `qty`.
2. **Again after VSDC confirms** — `_write_back_to_source` calls `_update_ebm_shadow_qty()`,
   which adds `sl.qty` a second time to the already-incremented value.

**Fix:** Remove the entire eager update block from `_enqueue_purchase_stock_io`. Shadow stock is
now updated **exclusively** by `_update_ebm_shadow_qty()` after VSDC confirmation — a single,
authoritative write.

**Files:** `models/account_move.py`

---

#### 5. `rsdQty` Zero for Informal Purchases — Fix Shadow Stock Seed Formula

**Bug:** After fixing the doubling, informal purchases (`sarTyCd=06`) reported `rsdQty: 0.0`
for any product not yet initialized. With 4 units purchased: `rsdQty: 4` expected, `rsdQty: 0` sent.

**Root cause:** `_update_ebm_shadow_qty()` seeds the base for an uninitialized product as:
```python
base = product.qty_available - sl.qty
```
This formula assumes `qty_available` already includes the newly purchased goods (i.e. a physical
receipt was validated in Odoo). For **formal** purchases (01/02) that is true — the receipt picking
is validated before the bill is posted. For **informal** purchases (06) there is no receipt
picking, so `qty_available` is the pre-purchase level. With `qty_available = 0`:
```
base = 0 - 4 = -4
new_rsd = -4 + 4 = 0
```

**Fix:** Branch on `sar_ty_cd`:
```python
if tmpl.ebm_rsd_initialized:
    base = tmpl.ebm_rsd_qty
elif sl.sar_ty_cd == '06':
    base = product.qty_available          # goods not in Odoo yet — don't subtract
else:
    base = product.qty_available - sl.qty  # goods already received — back out qty to get pre-purchase base
```

**Files:** `models/ebm_queue.py`

---

#### 6. Reset Fetch Date Wizard Removed from UI

The "Reset EBM Fetch Date" wizard buttons (Reset Import / Reset Purchase / Reset Notice / Reset
Codes) have been removed from the Company settings page. These were debugging tools that confused
production operators. The wizard model and views remain intact for Odoo shell access when needed.

**Files:** `views/res_company_views.xml`

---

#### 7. VSDC Inbox Fetch Cursors Moved to Dashboard

`ebm_last_purchase_req_dt`, `ebm_last_import_req_dt`, and `ebm_last_notice_req_dt` are no longer
shown in company settings. A new "VSDC Inbox Fetch Cursors" table on the EBM Dashboard shows the
last fetch timestamp per inbox per company, with Fetch Now buttons for manual triggering. Buttons
show a spinner and disable during in-flight requests.

**Files:** `models/ebm_queue.py` (`get_dashboard_data`, `trigger_dashboard_fetch`),
`static/src/js/ebm_dashboard.js`, `static/src/xml/ebm_dashboard.xml`

---

#### 8. X / Z / PLU Report Headers — Full Company Info

X, Z, and PLU report headers now mirror the sales receipt style: company name, address, phone,
email, TIN, MRC, and CIS version all appear in the center header cell. The RRA logo previously
printed at the bottom of X/Z reports has been removed (the certified logos at the top are
sufficient).

**Files:** `views/report_ebm_daily.xml`, `views/report_ebm_plu.xml`

---

## [3.1.17] - 2026-06-20

### Shadow Stock Wizard, Inventory Adjustment Sync, Product Type Guard, Supplier Data Authority, A4 Receipt Fixes

---

#### 1. EBM Shadow Stock Wizard — Local-Only Reconciliation

**What it does:** Allows operators to reconcile the gap between Odoo's physical stock count and
`ebm_rsd_qty` (the shadow quantity Odoo tracks as what RRA believes we hold). Adjustments apply
directly to `ebm_rsd_qty` with no VSDC call, no queue entry.

**Pending moves guard:** If a product has unvalidated stock moves (confirmed/assigned transfers
not yet done), the wizard auto-unchecks that product and blocks confirmation with a `UserError`
listing the affected products. The gap is almost certainly explained by those in-flight moves —
validate or cancel them first.

**Key fix:** Readonly wizard line fields now carry `force_save="1"` so the web client transmits
their values on save. Without this, `self.delta` arrived as `0` server-side and direction was
always wrong.

**Files:** `wizard/ebm_stock_adjustment_wizard.py`, `wizard/ebm_stock_adjustment_wizard_views.xml`

---

#### 2. Inventory Adjustment Now Updates Shadow Stock After VSDC Confirmation

**Bug:** A standard Odoo Inventory Adjustment (Inventory → Adjustments) correctly sent a
`stockIO` to VSDC, but after VSDC confirmed it, `_write_back_to_source` never updated
`ebm_rsd_qty`. The physical stock and VSDC ledger moved; Odoo's shadow copy stayed stale.

**Fix:** `_write_back_to_source` now calls `_update_shadow_qty_for_adjustment()` after confirming
a `stock_move_id`-based `stockIO`. The method reads `sar_ty_cd` and `qty` from the queue payload
and applies the signed delta under the advisory lock.

**Files:** `models/ebm_queue.py`

---

#### 3. Unmatched Stock Line Count — Standalone Adjustments Excluded

**Bug:** Shadow-only adjustments (type `'06'`/`'16'`, no `move_id`) appeared in the dashboard
"Unmatched EBM Stock Movements" count. They have no physical move by design and would stale
forever, inflating the count.

**Fix:** Updated the unmatched domain in both Python and JS to:
```
sar_ty_cd NOT IN ['06','12','13','16'] OR move_id IS NOT NULL
```
Informal purchases (`sar_ty_cd='06'` with a linked bill) are still counted as unmatched.
Pure standalone adjustments (`sar_ty_cd IN ['06','16']` and `move_id=False`) are excluded.

**Files:** `models/ebm_queue.py`, `static/src/js/ebm_dashboard.js`

---

#### 4. Purchase Tax Convention Verified Correct (No Change)

Real RRA purchase inbox data from multiple suppliers confirmed that the current implementation
is correct: `taxAmt = taxblAmt × 18/118` and `totAmt = taxblAmt` (inclusive convention).
No code change was required.

---

#### 5. Non-Service EBM Product Type Enforces Inventory Tracking

**Bug:** A product set as "Finished Product" in EBM but "Consumable" in Odoo had
`is_storable = False`, causing `stockIO` and `stockMaster` to be silently skipped at
purchase confirmation.

**Rule:** Any EBM product type other than Service (`code != '3'`) must be Storable in Odoo.

**Enforcement (three layers):**
- `@api.onchange('ebm_item_ty_id')` — sets `type='product'` immediately in the form with a warning
- `@api.onchange('type')` — reverts non-storable change if EBM type is physical, with a warning
- `@api.constrains('type', 'ebm_item_ty_id')` — ORM-level hard block on any write/create
- `_coerce_type_from_ebm_item_ty()` in `write()`/`create()` — silently auto-corrects when
  `ebm_item_ty_id` is set programmatically

**Existing products:** Run a one-time fix in the Odoo shell after upgrading:
```python
env['product.template'].search([
    ('ebm_item_ty_id.code', '!=', '3'),
    ('ebm_item_ty_id', '!=', False),
    ('type', '!=', 'product'),
]).write({'type': 'product'})
env.cr.commit()
```

**Files:** `models/product_template.py`

---

#### 6. `savePurchases` Uses RRA Inbox Supplier Data as Authority

**Bug:** `savePurchases` read `spplrTin` and `spplrNm` from `partner_id.vat` / `partner_id.name`
on the vendor bill. If the Odoo partner didn't match the actual RRA supplier (wrong TIN, missing
contact, auto-created placeholder), the wrong supplier was sent to RRA.

**Fix:** When a `purchase_inbox` is linked (via `po.ebm_purchase_inbox_id`), use
`purchase_inbox.spplr_tin` and `purchase_inbox.spplr_nm`. These come directly from the seller's
VSDC submission and are exactly what RRA has on record. `partner_id` fields are only the fallback
for informal/manual purchases.

**Files:** `models/account_move.py`

---

#### 7. Receive Wizard — Vendor Is Now Optional

**Bug:** If the supplier's TIN didn't match any Odoo contact, the wizard blocked with
`UserError('A vendor is required...')`, preventing the receipt from being created at all.

**Fix:** `_resolve_vendor()` implements a priority chain: wizard selection → TIN lookup → 
auto-create minimal supplier contact from inbox data. The wizard proceeds regardless. The PO and
bill still get a valid `partner_id`, but `savePurchases` always uses the inbox supplier data
(fix #6 above), so the auto-created contact is structural only.

**Files:** `wizard/ebm_receive_wizard.py`, `wizard/ebm_receive_wizard_views.xml`

---

#### 8. A4 Receipt — TIN Display and POS Print Width

**Bug 1:** `Client TIN: null` — when a customer has no valid TIN, the literal string `"null"`
was printed. Fixed in both the backend A4 template and the POS A4 template by hiding the line
entirely with `t-if`/`t-if` when no valid TIN.

**Bug 2:** `&nbsp;&nbsp;` printed as literal text — `&amp;nbsp;` in XML becomes `&nbsp;` in the
text node; QWeb escapes it again to `&amp;nbsp;` in HTML output. Fixed by using `&#160;&#160;`
(numeric character reference, resolves to actual U+00A0 before QWeb sees it).

**Bug 3:** POS A4 constrained to thermal width — the POS receipt CSS set `width: 210mm` but no
`@page { size: A4; }` rule, so the browser's print dialog clipped the content at its own default
page width. Fixed by injecting `@media print { @page { size: A4 portrait; margin: 10mm; } }`
inside the `<style>` block when `getEbmPaperSize() == 'A4'`.

**Files:** `views/report_ebm_receipt.xml`, `static/src/xml/pos_receipt.xml`

---

## [3.1.13] - 2026-06-18

### POS Stock IO: `picking_id` AttributeError, `ebm_rsd_qty` not decrementing, and cron recovery sweep [CRITICAL]

**Bug:** After every POS sale, `_enqueue_synthetic_stock_io()` and
`_enqueue_synthetic_stock_refund_io()` crashed with:
```
AttributeError: 'pos.order' object has no attribute 'picking_id'
```

`pos.order` has `picking_ids` (one2many), not a single `picking_id`. The crash occurred while
building the `ebm.stock.line` vals list, after the `ebm.queue` item was already created. This
meant the queue item was left as `'pending'` with no linked stock lines, and `_try_dispatch_now()`
was never called.

**Cascading effect on `ebm_rsd_qty`:** `_update_ebm_shadow_qty()` searches for
`ebm.stock.line` records linked to the queue item to determine the qty delta. Because no stock
lines were ever created (exception before `create(sl_vals)`), the shadow qty was never updated —
`ebm_rsd_qty` on `product.template` never decremented after POS sales.

**Fix:** Replace `self.picking_id.id if self.picking_id else False` with
`self.picking_ids[:1].id if self.picking_ids else False` in both methods (lines 666 and 772 of
`models/pos_order.py`).

**Also fixed in this release:** The stock_io items were queued (not dispatched immediately)
because the `_try_dispatch_now()` call at the end of each method was unreachable. This is now
resolved — the cron is still the fallback but immediate dispatch works again.

**Bulletproof recovery sweep (`_recover_unconfirmed_stock_lines`):** Even if
`_update_ebm_shadow_qty()` fails silently in the future (exception caught to preserve the VSDC
'sent' status), the queue item would remain 'sent' and the cron would never retry it — permanently
losing the decrement. A new recovery method is called on every cron tick, inside the advisory lock,
per company. It searches for `ebm.stock.line` records with `vsdc_confirmed=False` whose parent
queue item is already 'sent' (VSDC confirmed), and re-runs `_update_ebm_shadow_qty()`. The
`vsdc_confirmed=False` guard in that method makes it idempotent — confirmed lines are never
double-counted.

---

## [3.1.5] - 2026-06-18

### Purchase Flow Hardening, Payload Spec Fixes, and `float/Decimal` Arithmetic Fixes

---

#### 1. `float / Decimal` Arithmetic Bug in All Three Stock IO Paths [CRITICAL]

**Bug:** Three separate enqueue methods each crashed with
`TypeError: unsupported operand type(s) for /: 'float' and 'decimal.Decimal'` when computing
`prc` (unit price = splyAmt ÷ qty). The exception was swallowed by `except Exception as e:`
in `_write_back_to_source`, so the queue item showed "Sent" but no stockIO was ever enqueued.

**Root cause:** `_q()` returns a Python `float`. Each method computed `sply_r = _q(...)` and
then used `sply_r / Decimal(str(qty))` — dividing a `float` by a `Decimal`. Python 3 does not
support mixed-type arithmetic between `float` and `Decimal`.

**Affected methods:**
- `_enqueue_purchase_stock_io` (purchase stockIO) — `account_move.py`
- `_enqueue_synthetic_stock_io` (sales stockIO) — `account_move.py`
- `_enqueue_synthetic_stock_refund_io` (refund stockIO) — `account_move.py`

**Fix:** Keep `sply_d` as a `Decimal` throughout all intermediate arithmetic. Only call `_q()`
when writing into the payload dict (for JSON serialisation). The problematic division is now
`_q(sply_d / Decimal(str(qty)))` where both operands are `Decimal`.

```python
# Before (broken):
sply_r = _q(Decimal(str(line.price_unit)) * Decimal(str(qty)))  # _q() → float
prc_r  = _q(sply_r / Decimal(str(qty)))                         # float / Decimal → TypeError

# After (fixed):
sply_d = Decimal(str(line.price_unit)) * Decimal(str(qty))      # stays Decimal
sply_r = _q(sply_d)                                             # float only in the dict
prc_r  = _q(sply_d / Decimal(str(qty)))                         # Decimal / Decimal → OK
```

**Files:** `models/account_move.py`

---

#### 2. Rounding Mismatch Between `savePurchases` and `saveStockItems` [BUG]

**Bug:** `taxAmt` and `totAmt` differed by ±0.01 between the savePurchases and saveStockItems
payloads for the same bill — RRA received two different tax totals for a single transaction.

**Example:** `savePurchases` sent `taxAmt: 305.08`; `saveStockItems` sent `taxAmt: 305.09`.

**Root cause:** `_enqueue_purchase_stock_io` recomputed `tax_amt = taxbl_amt × rate / 100`
independently, producing a different rounding result than `action_confirm_ebm_purchase`, which
derived `tax_r = price_total − price_subtotal` (Odoo's already-rounded value).

**Fix:** `_enqueue_purchase_stock_io` now derives `tax_amt` from `line.price_total − line.price_subtotal`
— identical to what `action_confirm_ebm_purchase` uses — so both payloads carry the exact same
value:

```python
# Before:
tax_amt = (taxbl_amt * Decimal(str(tax_rt)) / Decimal('100')).quantize(...)

# After:
tax_amt = Decimal(str((line.price_total or 0) - (line.price_subtotal or 0))).quantize(...)
```

**Files:** `models/account_move.py`

---

#### 3. `orgInvcNo` Incorrectly Populated on Purchase Submissions [BUG]

**Bug:** `savePurchases` payloads sent `orgInvcNo: 65` (or similar non-zero value) for normal
purchase approvals (`pchsSttsCd: "02"`).

**Root cause:** `action_confirm_ebm_purchase` was computing `orgInvcNo` from `self.ref`
(the bill's freeform "Payment Reference" field) via `int(self.ref) if self.ref and self.ref.isdigit() else 0`.
When `self.ref` happened to be a digit string (e.g. the vendor's own invoice number), it was
interpreted as the EBM original invoice number.

**Per spec:** `orgInvcNo` (Original Invoice Number) is only meaningful for cancellations and
refunds — never for a standard purchase approval.

**Fix:** Hardcoded to `0` for all `pchsSttsCd: "02"` submissions:

```python
'orgInvcNo': 0,   # was: int(self.ref) if self.ref and self.ref.isdigit() else 0
```

**Files:** `models/account_move.py`

---

#### 4. `regTyCd` Always `"M"` Even for Formal (Inbox-Fetched) Purchases [BUG]

**Bug:** Both `action_confirm_ebm_purchase` (bill confirmation) and `_send_purchase_decision_to_rra`
(inbox approve/reject) always sent `regTyCd: "M"` (Manual), even when the purchase was fetched
from RRA's `selectTrnsPurchaseSales` inbox — which is by definition an automatic match.

**Per spec:**
- `"A"` = Automatic — supplier's SDC already submitted the sale; buyer is acknowledging the match
- `"M"` = Manual — buyer is submitting a purchase without a prior RRA match

**Fix (bill confirmation):** `action_confirm_ebm_purchase` now walks `bill → PO → ebm_purchase_inbox_id`
to determine whether the purchase is formal. If linked to an inbox: `"A"`. Otherwise: `"M"`.
Also populates `spplrInvcNo` with `purchase_inbox.rra_invc_no` when `"A"`:

```python
po = self._get_purchase_order()
purchase_inbox = po.ebm_purchase_inbox_id if po else self.env['ebm.purchase.inbox']
is_formal = bool(purchase_inbox)
reg_ty_cd = 'A' if is_formal else 'M'
spplr_invc_no = purchase_inbox.rra_invc_no if is_formal else None
```

**Fix (inbox decisions):** `_send_purchase_decision_to_rra` now always sends `"A"` — all inbox
records are by definition fetched from RRA (automatic).

**Files:** `models/account_move.py`, `models/ebm_purchase_inbox.py`

---

#### 5. `rcptTyCd: "S"` on Purchase Inbox Approve/Reject Submissions [SPEC VIOLATION]

**Bug:** When approving or rejecting a purchase from the inbox, the payload contained
`rcptTyCd: "S"` (Sale) — a code from the Sales Receipt Type table (§4.9), not the Purchase
Receipt Type table (§4.13).

**Root cause:** `_send_purchase_decision_to_rra` was copying `rcptTyCd` verbatim from the raw
RRA response (`raw.get('rcptTyCd', 'P')`). The raw response reflects the **supplier's** sales
perspective — they recorded it as `"S"` (Sale). When we submit back as a purchase, valid values
are only `"P"` (Purchase) or `"R"` (Refund after Purchase).

**Fix:** Hardcoded to `"P"` — the supplier's sales `rcptTyCd` is never relevant for a purchase
submission:

```python
'rcptTyCd': 'P',   # was: raw.get('rcptTyCd', 'P') or 'P'
```

**Files:** `models/ebm_purchase_inbox.py`

---

#### 6. Purchase Inbox Status Not Updated After Bill Confirmation [BUG]

**Bug:** After a vendor bill was confirmed and `savePurchases` succeeded, the purchase inbox
record remained in `"pending"` status. `rra_confirmed` and `status: "approved"` were only
written when the user explicitly clicked "Approve with RRA" from the inbox form.

**Root cause:** `_write_back_to_source` in `ebm_queue.py` only updated the purchase inbox via
`elif self.purchase_inbox_id:` — a branch that is only reachable when the queue item itself
carries `purchase_inbox_id`. Queue items created by `action_confirm_ebm_purchase` carry
`move_id` (the bill) but not `purchase_inbox_id`.

**Fix:** Added an `elif self.operation == 'purchase':` block inside the `if self.move_id:` branch
that walks `bill → PO → ebm_purchase_inbox_id` and writes `rra_confirmed=True`, `status='approved'`:

```python
elif self.operation == 'purchase':
    po = self.move_id._get_purchase_order()
    inbox = po.ebm_purchase_inbox_id if po else None
    if inbox and not inbox.rra_confirmed:
        inbox.sudo().write({'rra_confirmed': True, 'status': 'approved'})
```

The `not inbox.rra_confirmed` guard prevents double-writes if the inbox was already approved
via the direct inbox flow.

**Files:** `models/ebm_queue.py`

---

#### 7. `InFailedSqlTransaction` on Bill Confirmation — `ref` NOT NULL Violation [BUG]

**Bug:** Confirming a vendor bill raised `RPC_ERROR: Odoo Server Error` with the root cause:
`null value in column "ref" of relation "ebm_queue" violates not-null constraint`.

The bill was left in `draft` state, the transaction was rolled back, and the user had to retry.

**Root cause:** `action_confirm_ebm_purchase` called `enqueue(ref=self.name, ...)` where
`self.name` was `''` (empty string → `False` in Odoo ORM) at the time of execution.

In Odoo 17+, `action_post` writes the sequence number (bill name) via a **deferred ORM flush**
— the DB record is not updated until `env.cr.flush()` is called. Our code was calling
`_trigger_purchase_ebm` before that flush, so `self.name` returned the pre-flush empty value.

**Fix (two-layer):**

1. Added `self.env['account.move'].flush_model(['name', 'state'])` immediately after
   `super().action_post()` to materialise the sequence before any EBM code reads `self.name`.

2. Added a `move.state == 'posted'` guard so `_trigger_purchase_ebm` is never called for a
   bill that wasn't actually posted:
   ```python
   elif move.move_type == 'in_invoice' and move.state == 'posted':
       move._trigger_purchase_ebm(company)
   ```

3. Defensive fallback in `enqueue()` call: `ref=self.name or str(self.id)` so a missing name
   never causes a NOT NULL crash even if the flush somehow fails:
   ```python
   operation='purchase', ref=self.name or str(self.id), ...
   ```

**Files:** `models/account_move.py`

---

#### 8. Inbox Status Field Renamed to Match RRA Spec Terminology

**Change:** The `status` selection field on both `ebm.purchase.inbox` and `ebm.import.inbox`
was renamed from an ad-hoc set of internal labels (`new`, `received`, `converted`, `ignored`,
`confirmed`, `product_created`) to the three states the RRA spec defines:

| Value | Meaning |
|---|---|
| `pending` | Fetched from RRA but not yet decided |
| `approved` | Approved with RRA (acknowledged) |
| `rejected` | Rejected/cancelled with RRA |

A SQL `UPDATE` was run to migrate existing records from old values to the nearest equivalent.
The module was upgraded (`-u rra_ebm_connector`) to push the new field metadata to the DB so
badge widgets rendered correctly in the Odoo client.

**Files:** `models/ebm_purchase_inbox.py`, `models/ebm_import_inbox.py`,
`views/ebm_purchase_inbox_views.xml`, `views/ebm_import_inbox_views.xml`,
`views/ebm_inbox_hub_views.xml`

---

#### 9. Per-Record Fetch Timestamp on Inbox Items

**Change:** `last_req_dt` on both inbox models was previously a **computed field** that mirrored
the company-level `ebm_last_purchase_req_dt` / `ebm_last_import_req_dt` cursor — meaning every
record showed the same timestamp (the last global fetch time).

It is now a **stored field** stamped at creation time. Each inbox record shows when it was
individually fetched from RRA.

The global company-level cursors are unchanged — they continue to serve as the `lastReqDt`
parameter sent to RRA to fetch only new items.

**Files:** `models/ebm_purchase_inbox.py`, `models/ebm_import_inbox.py`

---

#### 10. Import Inbox Wizard Always Uses PO Flow

**Change:** The "Receive into Stock" wizard for import inbox items previously offered a toggle
("Purchase Order Flow") that let the user choose between creating a PO (formal flow) or a
direct stock receipt (lean flow). It also showed an "Also Create Vendor Bill" checkbox for the
lean path.

Both options have been removed. The import flow is now **always** the PO flow — identical to
the purchase inbox — because:
- Imports require a vendor bill for customs duty accounting
- The PO flow auto-creates the draft bill alongside the PO
- There is no valid business case to bypass PO for customs imports

The vendor field is now visible for imports (previously hidden), since PO creation requires a
vendor.

When the PO flow completes for an import, the created bill is written back to
`import_inbox_id.move_id` (same as the purchase inbox already did).

**Files:** `wizard/ebm_receive_wizard.py`, `wizard/ebm_receive_wizard_views.xml`

---

#### 11. Receipt Gate: Product and Quantity Consistency Against RRA-Confirmed Bill [ENFORCEMENT]

**Enhancement:** The incoming receipt gate previously only verified that a vendor bill existed and
had been acknowledged by RRA (`ebm_status == 'sent'`). A formal receipt with three products could
pass the gate even if the bill declared only one product; a receipt for 100 units could pass even
if the bill declared 50.

**New check (formal purchases only):** After confirming that a sent bill exists, the gate now
cross-validates every stock move in the picking against the bill's invoice lines:

1. **Product presence:** Every product in the picking must appear on the RRA-confirmed bill.
   If a product is missing from the bill, the receipt is blocked with a line-level error.

2. **Quantity cap:** For each product, the sum of (already received on prior validated pickings)
   + (about to receive on this picking) must not exceed the billed quantity. Partial deliveries are
   supported — the cap is enforced cumulatively across all pickings for the same PO.

**Error message example:**
```
Cannot validate receipt for "P00042":
quantities or products do not match the RRA-confirmed bill.

  • Widget Pro 2000: not declared on the RRA-confirmed bill
  • Component A: bill allows 50 units, already received 30, now receiving 25 (total 55)

Adjust the bill lines or the receipt quantities to match, then retry.
```

This check only fires for **formal purchases** (PO linked to `ebm_purchase_inbox_id` or
`ebm_import_inbox_id`). Informal purchases (no inbox link) only require a posted bill and are not
quantity-checked — they have no RRA record to validate against.

**Files:** `models/stock_picking.py`

---

## [3.1.12] - 2026-06-18

### POS EBM Failure Visibility + float/Decimal Hotfix

---

#### 1. POS EBM Failures No Longer Silent [COMPLIANCE FIX]

**Problem:** When `_enqueue_pos_to_ebm()` crashed in the `create()` path (POS order created
directly in `paid` state), the exception was caught by a bare `except Exception`, logged only as
a `WARNING`, and discarded. The order was saved as paid, money changed hands, but no EBM record
was sent to RRA — with zero indication to staff.

**Fix:**
- Changed `_logger.warning` → `_logger.error(..., exc_info=True)` so the full traceback appears in logs.
- Added `order.sudo().write({'ebm_status': 'error'})` so the order is flagged red in the backend.
- Added `ebm_status` badge (green/orange/red) to the POS order **form view** (EBM Information group).
- Added `ebm_status` as an optional column in the POS order **list view** — staff can filter/sort
  to identify any orders that need manual EBM submission or retry.

**Files changed:** `models/pos_order.py`, `views/pos_order_views.xml`

---

#### 2. `float - Decimal` TypeError in POS Item Loop [HOTFIX]

**Problem:** The 3.1.11 arithmetic rewrite introduced `sply_r - dc_r` where `sply_r` is a `float`
(returned by `_q()`) and `dc_r` is a `Decimal`. Python 3 forbids mixed float/Decimal arithmetic,
causing a `TypeError` that crashed every POS sale before any EBM request was made.

**Fix:** Wrapped `sply_r` with `Decimal(str(sply_r))` before all intermediate arithmetic in all
three POS methods (`_enqueue_pos_to_ebm`, refund stockIO, sale stockIO). Same fix applied to
`prc_r = _q(Decimal(str(sply_r)) / Decimal(str(qty)))` in the stockIO methods.

**Files changed:** `models/pos_order.py`

---

## [3.1.11] - 2026-06-18

### POS EBM Amounts Decoupled from Odoo Tax System

---

#### 1. POS Payloads (saveSales, stockIO) No Longer Derived from Odoo Tax Values [ARCHITECTURAL FIX]

**Problem:** The same architectural flaw fixed in 3.1.10 for purchase/invoice methods also
existed in `pos_order.py`. Three methods derived `taxblAmt`/`taxAmt` from Odoo-computed
values (`line.price_subtotal_incl`, `line.price_subtotal`) instead of `price_unit × qty`:

- `_enqueue_pos_to_ebm()` — the main `saveSales` payload builder
- `_enqueue_synthetic_stock_refund_io()` — POS refund stockIO
- `_enqueue_synthetic_stock_io()` — POS sale stockIO

`dcAmt` was also derived after-the-fact as `sply_r - taxbl_r` (a hack that silently depended on
Odoo's discount application). Additionally, `_get_pos_line_tax_rate()` read `line.tax_ids` and
`line.tax_ids_after_fiscal_position` before falling back to `EBM_TAX_RATES` — meaning an Odoo
tax mismatch could corrupt the EBM rate.

**Fix:**
1. `_get_pos_line_tax_rate()` simplified to `return EBM_TAX_RATES.get(tax_ty, 0.0)` — Odoo tax
   fields are never consulted.
2. All three payload builders now compute forward:
   - `dc_r = sply_r × discount% / 100`
   - `taxbl_r = sply_r − dc_r`
   - `tax_r = taxbl_r × EBM_TAX_RATES[tax_ty] / 100` (exclusive) or back-calculated (inclusive)
   `line.price_subtotal`, `line.price_subtotal_incl`, and `line.tax_ids` are no longer read.

**Files changed:** `models/pos_order.py`

---

## [3.1.10] - 2026-06-18

### Purchase EBM Amounts Decoupled from Odoo Tax System

---

#### 1. `savePurchases` and StockIO Payloads No Longer Derived from Odoo Tax Values [ARCHITECTURAL FIX]

**Problem:** The EBM tax classification (`ebm_tax_ty_cd` / `ebm_effective_tax_ty_cd`) is a
separate field from Odoo's internal tax system (`line.tax_ids`). These are orthogonal: the
EBM field tells RRA the tax category; the Odoo tax drives journal entries and accounting
reports. They are not required to agree, and in practice often don't.

Despite this, both `action_confirm_ebm_purchase()` and `_enqueue_purchase_stock_io()` derived
`taxblAmt` and `taxAmt` from `line.price_subtotal` / `line.price_total` — values that Odoo
computes from whatever Odoo taxes happen to be on the line. This caused:
- D-type items with an 18% Odoo tax: `price_subtotal = price_total / 1.18`, producing
  non-zero `taxAmt` and `taxRtD: 18` (VSDC rejects this).
- Any mismatch between Odoo tax and EBM tax type would corrupt the payload.

The sales side (`_enqueue_synthetic_stock_io`) already did this correctly — it uses
`EBM_TAX_RATES[tax_ty]` and `price_unit` as the base. The purchase side did not.

**Fix:** Both purchase methods now mirror the sales approach:
1. `splyAmt = price_unit × qty` (pre-discount gross — the raw entered price, no Odoo tax)
2. `dcAmt = splyAmt × discount% / 100`
3. `taxblAmt = splyAmt − dcAmt`
4. `taxAmt = taxblAmt × EBM_TAX_RATES[tax_ty] / 100`
5. `totAmt = taxblAmt + taxAmt`

`line.price_subtotal`, `line.price_total`, and `line.tax_ids` are no longer read by either
method. The `tax_breakdown` rate-update block (which read `sum(t.amount for t in line.tax_ids)`)
was also removed — the rates were already correctly initialized from `EBM_TAX_RATES` at the
top of `action_confirm_ebm_purchase()`.

**Files changed:** `models/account_move.py` — `action_confirm_ebm_purchase()` item loop,
`_enqueue_purchase_stock_io()` tax/price block

---

## [3.1.9] - 2026-06-18

### Tax Type D Bug in Purchase StockIO and Import Remark Fix

---

#### 1. Tax Type D (and A, C) Incorrectly Computed in Purchase StockIO Payload [BUG FIX]

**Bug:** `_enqueue_purchase_stock_io()` used `line.price_subtotal` as `taxblAmt` and
computed `taxAmt = price_total - price_subtotal` for ALL tax types. For D-type items with
a misconfigured 18% Odoo tax, `price_subtotal` was Odoo's back-calculated VAT-exclusive
amount (`price_total / 1.18`), producing a non-zero `taxAmt` that should be 0.

This is the same root cause as the `savePurchases` bug fixed in 3.1.8, now in the
stockIO path. The `savePurchases` and stockIO payloads are built by different methods;
fixing one did not fix the other.

**Fix:** Same pattern as `action_confirm_ebm_purchase()`: for Type B use `price_subtotal`
as `taxblAmt` and compute `taxAmt` from the difference; for Types A/C/D use `price_total`
as `taxblAmt` and force `taxAmt = 0`.

**Files changed:** `models/account_move.py` — `_enqueue_purchase_stock_io()` (~line 980)

---

#### 2. StockIO Remark Says "Purchase receipt" for Import Movements [UX FIX]

**Bug:** `_enqueue_purchase_stock_io()` always produced `"remark": "Purchase receipt: BILL/..."`.
Since `sar_ty_cd` (`'01'` = Import, `'02'` = Purchase) was already passed to the method,
there was no reason to use the wrong label for imports.

**Fix:** `f'{"Import" if sar_ty_cd == "01" else "Purchase"} receipt: {self.name}'`

**Files changed:** `models/account_move.py` — `_enqueue_purchase_stock_io()` remark field

---

## [3.1.8] - 2026-06-18

### Import Pipeline Separation and Tax Type D Rate Fix

---

#### 1. Import Bills Must Use `updateImportItems`, Not `savePurchases` [CRITICAL BUG FIX]

**Bug:** Confirming a vendor bill linked to a formal import called `savePurchases`
(`/vsdc/trnsPurchase/savePurchases`). Per the RRA EBM 2.1 spec, imports and domestic
purchases are two completely separate, non-overlapping pipelines:

| Flow | Confirm Endpoint | Stock IO |
|---|---|---|
| Import (customs) | `/imports/updateImportItems` | `sarTyCd: "01"` |
| Purchase (local) | `/trnsPurchase/savePurchases` | `sarTyCd: "02"` |

Calling `savePurchases` for an import is a mis-routing — the payload shape is wrong
(`spplrTin`, `spplrNm` not part of import schema; `taskCd`, `dclNo`, `hsCd` missing).

**Root cause (3.1.7 partial fix):** The previous fix corrected `regTyCd` and `spplrInvcNo`
inside `action_confirm_ebm_purchase()`, but still called `savePurchases`. The real issue is
that imports should never enter the `savePurchases` path at all.

**Fix:** Split `_trigger_purchase_ebm()` into separate branches:

- `is_formal_import` → calls `import_inbox._send_import_decision_to_rra('3')`
  (`updateImportItems`), sets `ebm_status = 'sent'/'queued'` directly on the bill (the
  receipt gate checks this), then does `stockIO(01)`. Does NOT call `action_confirm_ebm_purchase()`.
- `is_formal_purchase` → unchanged: calls `action_confirm_ebm_purchase()` → `savePurchases`
  → `stockIO(02)`.
- Informal → `stockIO(06)` only.

At stock receipt, `_auto_approve_with_rra()` sees `rra_confirmed=True` (set by the immediate
dispatch at bill confirmation) and is a no-op — no double-send.

**Files changed:** `models/account_move.py` — `_trigger_purchase_ebm()` (refactored)

---

#### 2. Tax Type D (and A, C) Incorrectly Taxed at 18% [CRITICAL BUG FIX]

**Bug:** Products with `taxTyCd: "D"` (non-VAT/exempt) were being submitted with
`taxRtD: 18.0` and `taxAmtD: <18% of price>`. VSDC hardcodes `taxRt = 0` for non-B types
and rejects payloads that violate this. Same pattern applies to Types A and C.

**Root cause:** `action_confirm_ebm_purchase()` used `line.price_subtotal` as `taxblAmt` and
read the Odoo tax rate for ALL tax types:

```python
taxbl_r = _q(line.price_subtotal)        # ← price_subtotal is VAT-exclusive (already back-
tot_r   = _q(line.price_total)            #   calculated by Odoo when an 18% tax is on the line)
tax_r   = _q(tot_r - taxbl_r)            # ← non-zero when Odoo has 18% on a D-type product
...
real_rate = sum(t.amount for t in line.tax_ids)
if real_rate:
    tax_breakdown[tax_ty]['rate'] = Decimal(str(real_rate))  # ← sets taxRtD=18
```

When a Type D product has an 18% Odoo tax (even as a misconfiguration), Odoo's
`price_subtotal` back-calculates the VAT-exclusive amount, producing a non-zero `tax_r` and
a non-zero `taxRtD`.

**Fix:**
- For Type B: unchanged — `taxblAmt = price_subtotal`, `taxAmt = tot - taxbl`, `taxRt` from Odoo tax.
- For Types A/C/D: `taxblAmt = price_total` (full price, no tax applies), `taxAmt = 0`,
  `taxRt = 0` (left at the initialized `Decimal('0')` — never overwritten).

```python
if tax_ty == 'B':
    taxbl_r = _q(line.price_subtotal)
    tot_r   = _q(line.price_total)
    tax_r   = _q(Decimal(str(tot_r)) - Decimal(str(taxbl_r)))
else:
    taxbl_r = _q(line.price_total)  # full price, tax = 0
    tot_r   = taxbl_r
    tax_r   = 0
```

`splyAmt`/`dcAmt` discount back-calculation uses `taxbl_r` as its base in both cases —
now correctly derives pre-discount gross from the full price for non-B types.

**Files changed:** `models/account_move.py` — `action_confirm_ebm_purchase()` item loop and breakdown accumulation

---

## [3.1.7] - 2026-06-18

### Import Bill `savePurchases` Routing Fix

---

#### 1. Import Vendor Bills Sent `regTyCd: "M"` and `spplrInvcNo: null` Instead of Formal Import Values [BUG FIX]

**Bug:** Confirming a vendor bill linked to a formal import (PO has `ebm_import_inbox_id` set)
triggered `savePurchases` with `regTyCd: "M"` and `spplrInvcNo: null` — the same payload as a
completely manual (non-RRA-linked) domestic purchase.

**Root cause:** `action_confirm_ebm_purchase()` only checked `po.ebm_purchase_inbox_id` to
determine whether the purchase was "formal":

```python
purchase_inbox = po.ebm_purchase_inbox_id if po else self.env['ebm.purchase.inbox']
is_formal = bool(purchase_inbox)          # True only for domestic purchase inbox
reg_ty_cd = 'A' if is_formal else 'M'
spplr_invc_no = purchase_inbox.rra_invc_no if is_formal else None
```

When the PO was linked to an import inbox (`ebm_import_inbox_id`) rather than the domestic
purchase inbox, `purchase_inbox` was empty → `is_formal = False` → `regTyCd: "M"` and
`spplrInvcNo: null`.

**Fix:** Also check `po.ebm_import_inbox_id`. If set, `is_formal = True`, `regTyCd = "A"`,
and `spplrInvcNo = import_inbox.declaration_no` (the RRA declaration reference).

```python
purchase_inbox = po.ebm_purchase_inbox_id if po else self.env['ebm.purchase.inbox']
import_inbox   = po.ebm_import_inbox_id   if po else self.env['ebm.import.inbox']
is_formal = bool(purchase_inbox) or bool(import_inbox)
reg_ty_cd = 'A' if is_formal else 'M'
if purchase_inbox:
    spplr_invc_no = purchase_inbox.rra_invc_no
elif import_inbox:
    spplr_invc_no = import_inbox.declaration_no
else:
    spplr_invc_no = None
```

**Files changed:** `models/account_move.py` (lines ~863-876)

---

## [3.1.6] - 2026-06-18

### Inbox UX Cleanup, VAT Toggle Wizard, Items Table, and Deletion Guard

---

#### 1. VAT Registered Toggle Now Opens Migration Wizard Directly [UX FIX]

**Problem:** The "VAT Registered" boolean toggle in company settings was supposed to open
the VAT Registration Migration wizard when clicked (turning it from OFF to ON). Instead,
clicking it produced no visible response — the toggle snapped back to OFF silently.

**Root cause (layer 1 — Python):** The `_onchange_ebm_vat_registered` method raised
`RedirectWarning` to redirect the user to the wizard. In Odoo 17+ OWL, `RedirectWarning`
raised inside an `onchange` RPC is silently discarded — the OWL form controller only
processes `{value: ..., warning: ...}` from onchange responses; it never executes redirect
actions. The exception was swallowed and nothing happened.

**Fix (layer 1):** Changed `_onchange_ebm_vat_registered` to return a `warning` dict
(visible dialog) and reset the field to `False`. This is now a last-resort fallback only.

**Root cause (layer 2 — JavaScript):** `onchange` cannot reliably open a wizard dialog in
Odoo 17+. The only reliable mechanism is a button (`type="object"`) or a client-side
`action` service call.

**Fix (layer 2):** Created a custom OWL field widget `vat_registered_toggle`
(`static/src/js/vat_registered_toggle.js`) that subclasses `BooleanToggleField`. When the
toggle fires OFF → ON, the widget calls `actionService.doAction(...)` to open the migration
wizard directly — bypassing the `onchange` mechanism entirely.

**Implementation notes:**
- The widget descriptor is obtained from `registry.category("fields").get("boolean_toggle")`
  rather than via a versioned import path — more resilient across Odoo versions.
- The descriptor is spread when registering: `{ ...booleanToggleDescriptor, component: VatRegisteredToggle }`.
  Odoo 17+ field registry requires an object with `component` property, not a bare class.
- In Odoo 19, `BooleanToggleField.onChange` receives a `boolean` value (from its internal
  `CheckBox` sub-component), not a DOM event. The override uses `async onChange(newValue)`
  accordingly.

**Files:** `models/res_company.py`, `static/src/js/vat_registered_toggle.js`,
`views/res_company_views.xml`, `__manifest__.py`

---

#### 2. Redundant Inbox Action Buttons Removed [CLEANUP]

**Removed from purchase inbox form:**
- **"Create Vendor Bill"** (`action_convert_to_bill`) — the "Receive into Stock" wizard
  already creates a draft bill as part of the PO flow; a separate button is redundant.
- **"Approve with RRA"** (`action_approve_purchase`) — approval is sent automatically when
  the linked vendor bill is confirmed and `savePurchases` succeeds. A manual button that
  bypasses the bill flow could send a minimal approval to RRA without the full bill data.

**Removed from import inbox form:**
- **"Approve with RRA"** (`action_approve_import`) — same as above.
- **"Create Bill"** (`action_create_bill`) — redundant for the same reason as purchase inbox.

**"Approve All with RRA" list server action** unbound from both inbox list views
(`binding_model_id` set to `False`). Since individual approval is automatic, bulk manual
approval has no valid use case.

**Kept:** "Receive into Stock", "Reject with RRA", "Mark Ignored", "Create Product" (import).

**Files:** `views/ebm_purchase_inbox_views.xml`, `views/ebm_import_inbox_views.xml`

---

#### 3. Purchase Inbox Items Table [UX]

**Enhancement:** The purchase inbox form previously showed item details only as a raw
JSON code block (`item_list_json`). For a record with many line items, this required
manually parsing the JSON to understand what was purchased.

A computed `Html` field `item_list_html` now parses `item_list_json` and renders a
structured Bootstrap table above the raw JSON:

| # | Item Code | Item Name | Qty | Unit | Price | Supply Amt | Disc% | Disc Amt | Tax | Taxable Amt | Tax Amt | Total Amt |
|---|---|---|---|---|---|---|---|---|---|---|---|---|

Columns omitted from the table (still readable in raw JSON): barcode (`bcd`), package unit
(`pkgUnitCd`), package count (`pkg`), item class code (`itemClsCd`). Discount columns show
`—` when zero to reduce visual noise.

The raw JSON block is preserved below the table for complete field access.

**Files:** `models/ebm_purchase_inbox.py`, `views/ebm_purchase_inbox_views.xml`

---

#### 4. Inbox Deletion Guard — Cannot Delete Confirmed or Linked Records [COMPLIANCE]

**Problem:** Purchase inbox and import inbox records could be deleted via Odoo's standard
delete action even after they had been approved with RRA or linked to Odoo documents. Once
deleted, the record cannot be recovered — the RRA fetch cursor (`lastReqDt`) has already
moved past it, so re-fetching will not return it.

**Fix:** Added `unlink()` override to both `ebm.purchase.inbox` and `ebm.import.inbox`
that blocks deletion when any of the following is true:

| Condition | Blocked | Reason |
|---|---|---|
| `rra_confirmed = True` | ✓ | RRA has a confirmed ledger entry — deleting creates an unrecoverable ghost |
| `status = 'approved'` or `'rejected'` | ✓ | Fiscal event already reported to RRA |
| `picking_id` / `po_id` / `move_id` set | ✓ | Linked documents would become orphaned |
| `status = 'pending'`, no linked docs | ✗ | Safe — nothing has happened yet |
| `status = 'ignored'`, no linked docs | ✗ | Safe — no fiscal action taken |

Error message points users to "Mark Ignored" as the correct action for records they no
longer need to act on.

**Files:** `models/ebm_purchase_inbox.py`, `models/ebm_import_inbox.py`

---

## [3.1.4] - 2026-06-17

### Unified PO Hub Architecture — Symmetric Fiscal Event Rule for Purchases

This release implements the full purchase-side counterpart of the existing sale-side fiscal event
architecture (Decision 3). Every VSDC call for purchases now fires at bill confirmation, and
no physical receipt can be validated without a prior posted bill (formal paths also require VSDC
acknowledgment). Physical receipts (GRN) are Odoo-only and never ping VSDC.

#### 1. New: `purchase.order` as the EBM Hub

**Files:** `models/purchase_order.py` (new), `models/__init__.py`, `__manifest__.py`,
`views/purchase_order_views.xml` (new)

Added two fields to `purchase.order`:
- `ebm_purchase_inbox_id` — set when the PO was created from an RRA purchase inbox entry
- `ebm_import_inbox_id` — set when the PO was created from an RRA import inbox entry

The PO is now the central hub linking:
- The stock receipt (`picking_ids`)
- The vendor bill (`invoice_ids`)
- The RRA source (`ebm_purchase_inbox_id` or `ebm_import_inbox_id`)

The "EBM / RRA" tab on the PO form shows the linked inbox entry (hidden when no inbox is linked).

#### 2. Receive Wizard Now Links Inbox to PO

**File:** `wizard/ebm_receive_wizard.py`

When the receive wizard creates a PO (PO flow), it now writes the inbox IDs onto the PO in
addition to the picking. Previously only the picking was linked; the PO had no inbox reference.

#### 3. Purchase VSDC Calls Fire at Bill Confirmation (Fiscal Event)

**File:** `models/account_move.py`

Three new methods on `account.move`:

- **`_get_purchase_order()`** — returns the `purchase.order` linked to a vendor bill via PO
  line references (`invoice_line_ids.purchase_line_id.order_id`).

- **`_enqueue_purchase_stock_io(sar_ty_cd)`** — builds and enqueues a `saveStockItems` payload
  for an incoming vendor bill. Fires immediately (`_try_dispatch_now`); cron retries on failure.
  `sar_ty_cd` values: `'02'` = Purchase Incoming (formal), `'01'` = Import Incoming (formal),
  `'06'` = Adjustment Incoming (informal).

- **`_trigger_purchase_ebm(company)`** — orchestrates the full purchase VSDC sequence at bill
  confirmation:

  | PO type | savePurchases? | stockIO sarTyCd |
  |---|---|---|
  | PO → purchase inbox | Yes (dispatched immediately) | `02` |
  | PO → import inbox | Yes (dispatched immediately) | `01` |
  | PO with no inbox (informal) | No | `06` |

  `action_post` now calls `_trigger_purchase_ebm(company)` for every `in_invoice`.

**Correctness guarantees enforced:**
- `UserError` from `action_confirm_ebm_purchase` (invalid TIN, missing item class) propagates —
  the bill post fails with a clear error. Stock IO is not attempted.
- Non-`UserError` failures during enqueue cause early return — stock IO is never sent without
  a successful savePurchases queue entry.
- `savePurchases` is dispatched immediately (same pattern as sales invoices) so the receipt gate
  can resolve without waiting for the cron.

#### 4. Receipt Gate — Physical Receipt Requires Prior Bill Confirmation

**File:** `models/stock_picking.py`

`_action_done` now blocks incoming receipt (`picking_type_code == 'incoming'`) validation on
PO-linked receipts unless the fiscal document is confirmed:

- **Formal (inbox-linked PO):** vendor bill must be `state == 'posted'` AND `ebm_status == 'sent'`
- **Informal (no inbox link):** vendor bill must be `state == 'posted'`
- **Bypass:** `company.ebm_allow_delivery_without_invoice = True` (same flag as outgoing gate)

The old stockIO trigger in `_action_done` for inbox-linked pickings has been removed. VSDC is
never called from picking validation for purchases — that happened at bill confirmation.

---

## [3.1.3] - 2026-06-16

### Critical Bug Fixes

#### 1. Vendor Bills Were Being Submitted to VSDC as Customer Sales [CRITICAL]

**Bug:** Every time a vendor bill (`in_invoice`) was confirmed (`action_post`), it was being
submitted to RRA's `saveSales` endpoint — as if it were a customer sale.

**Root cause (two bugs compounding):**

1. In `action_post`, the line `queue_item = move._enqueue_to_ebm()` was not gated by move_type.
   It ran for ALL invoice types: `out_invoice`, `out_refund`, `in_invoice`, `in_refund`. The
   `elif move.move_type in ('in_invoice', 'in_refund') and company.ebm_auto_submit_purchases:`
   block below it was structural dead code — unreachable because `_enqueue_to_ebm()` always
   ran first and returned a queue item.

2. Inside `_enqueue_to_ebm`, the operation assignment was:
   ```python
   operation = 'refund' if self.move_type in ('out_refund', 'in_refund') else 'sale_invoice'
   ```
   `in_invoice` is not a refund → fell to `'sale_invoice'` → built a sale payload and submitted
   it to the `saveSales` VSDC endpoint.

**Impact:** Every posted vendor bill was sending incorrect data to RRA (reporting a purchase as
a sale, with reversed buyer/seller roles, wrong amounts, wrong direction).

**Fix:**
- `action_post`: wrapped the enqueue/dispatch block in
  `if move.move_type in ('out_invoice', 'out_refund'):`. Vendor bills now do nothing on post
  (correct per Decision 16 — purchases are pull-only from the RRA inbox).
- `_enqueue_to_ebm`: added hard guard at the top — raises `UserError` if called for
  `in_invoice` or `in_refund`. Prevents any other call path from accidentally submitting a
  bill as a sale.
- `operation` assignment: simplified to only map `out_refund` → `'refund'`; all other cases
  → `'sale_invoice'` (unreachable for `in_invoice` due to the guard above).

**Files:** `models/account_move.py`

---

#### 2. POS Purchase Code Dialog Skipped on Order Retry

**Bug:** When a B2B order failed at the Odoo level (payment rejected, network error, order held)
after the purchase code had already been entered, retrying the same order silently skipped the
purchase code dialog. The code was already set on the order in memory (`order.ebm_purchase_code`)
so `!order.ebm_purchase_code` evaluated to `false`, and the dialog was never shown. The wrong or
stale code was submitted automatically.

**Fix:**
- Dialog now shows whenever `order.ebm_status !== 'sent'` — i.e., whenever the order has not
  been successfully confirmed by VSDC yet, regardless of whether a code is already in memory.
- Dialog is pre-filled with the existing code (if any) so a correct code requires only one
  click to confirm; a wrong code can be corrected in place.
- When a pre-existing code is shown, the dialog header changes to a red warning:
  *"Previous code was not confirmed — correct it if needed."*

**Files:** `static/src/js/pos_ebm.js`, `static/src/xml/ebm_purchase_code_dialog.xml`

---

#### 3. POS Payment Screen Blocked by VSDC Round-Trip

**Bug:** The "Amount Paid / Some processes are still running, please wait..." screen in the POS
remained visible for the full duration of the VSDC `process_ebm_sync` HTTP call (typically 2–5
seconds), blocking the cashier from starting the next customer's order.

**Root cause:** `afterOrderValidation` was `await`-ing the `process_ebm_sync` ORM call. Since
the POS payment screen stays open while `afterOrderValidation` is pending, every payment was
held for the VSDC round-trip.

**Fix:** The VSDC sync is now fire-and-forget. `afterOrderValidation` only `await`s the two
quick ORM writes (persist purchase code, refund reason, and sales type — typically < 200ms).
The `process_ebm_sync` call runs in `_syncEbmBackground()` via `.then()/.catch()` — the
payment screen is unblocked immediately.

**Trade-off:** If the cashier prints the receipt before the background sync completes, the
printout will be provisional (no QR/signature). Since the VSDC bridge is local, sync typically
finishes in < 1–2 seconds — well before the cashier clicks "Print." Failures are queued for
cron retry. [881] purchase-code rejections still surface as sticky error notifications.

**Files:** `static/src/js/pos_ebm.js`

---

## [3.1.2] - 2026-06-15

### Purchase Model Correction & Stock IO Gating

#### 1. Purchases are Pull-Only (from RRA Inbox), Not Push-Based

**Spec Clarification:** RRA EBM spec does not document a way for buyers to initiate/submit
purchases to VSDC. The documented flow is:
- Supplier submits their sale → RRA forwards to buyer's inbox
- Buyer confirms/receives what the supplier reported

**Change:** Removed the conceptual "manual vendor bill submission" path. Vendor bills are never
submitted to VSDC. The `purchase` operation remains in `ebm.queue` only for confirming purchases
already reported by suppliers (not implemented in this version; reserved for future use).

**Files affected:** Conceptual removal only; code was gated but not actively used.

---

#### 2. Stock IO Gating by RRA Source (Purchase/Import Inbox Link)

**Problem:** Physical receipts from manual POs or informal purchases were triggering Stock IO
submissions to VSDC, even though they weren't sourced from RRA and shouldn't be reported back.

**Solution:** Stock IO now only fires if the picking is linked to an RRA source:
- `stock.picking.ebm_purchase_inbox_id` — receipt created from purchase inbox
- `stock.picking.ebm_import_inbox_id` — receipt created from import inbox

In `_action_done`, stock IO enqueue is gated:
```python
if picking.ebm_purchase_inbox_id or picking.ebm_import_inbox_id:
    picking._enqueue_stock_to_ebm_and_dispatch()
```

**Non-RRA Receipts** (informal purchases, internal adjustments, manual stock moves):
- Physical stock updates in Odoo
- NO Stock IO submitted to VSDC
- No impact on shadow stock
- Divergence between physical and shadow qty is expected and auditable

**Result:** Only RRA-authorized stock gets reported back to RRA.

---

#### 3. Immediate Dispatch for Stock IO on GRN Validation

**Previous behavior:** Stock IO was queued and awaited cron job (up to 1 minute lag).

**New behavior:** When a GRN is validated:
1. Stock IO is enqueued
2. `_try_dispatch_now()` fires immediately (in a savepoint)
3. If successful, RRA gets the update instantly
4. If network/VSDC failure, queue item reverts to pending, cron handles retry

**Method:** `_enqueue_stock_to_ebm_and_dispatch()` replaces manual "Send to EBM" button behavior.

**Benefit:** Stock movements are reported to RRA immediately upon warehouse confirmation, no lag.

---

#### 4. Receive Wizard Links Picking to Inbox

When the receive wizard creates a picking from a purchase/import inbox, it now sets:
- `picking.ebm_purchase_inbox_id = inbox.id` (purchase flow)
- `picking.ebm_import_inbox_id = inbox.id` (import flow)

This link is what gates the Stock IO submission. Manual pickings (outside the wizard) have no link
and therefore don't trigger Stock IO.

---

## [3.1.1] - 2026-06-15

### Menu Restructure, Shadow Stock Sentinel Fix, and Display Improvements

#### 1. Menu Restructure

The top-level navigation is now semantically grouped:

| Menu | Contents |
|---|---|
| **Purchases** | Purchase Inbox · Fetch Purchases from RRA · Import Inbox · Fetch Imports from RRA |
| **Sales** | Customers · Invoices & Sales (queue filtered) · Refunds (queue filtered) |
| **Stock** | Products (EBM-registered list with physical & shadow qty) · VSDC Items |
| **Operations** | Submission Queue · VSDC Notices · Transaction Logs |
| **Reports** | X / Z / PLU / Closing Stock reports |
| **Configuration** | Companies / Branches · Branches · Sync RRA Codes · Item Class Codes · RRA Standard Codes · Settings |

Changes from 3.1.0:
- "Customers" top-level menu renamed to **Sales**; RRA Customers submenu stays, two queue
  filtered views added (Invoices & Sales / Refunds).
- "Products" top-level menu renamed to **Stock**.
- **Operations** moved to sequence 45 — now sits between Stock and Reports.
- **Branches** moved from Customers to Configuration.
- New **Stock → Products** list: standalone view restricted to `ebm_registered=True` products,
  showing Qty (Physical), Qty (RRA), Tax Type, Item Class, EBM Code.

#### 2. `ebm_rsd_initialized` Boolean Sentinel (replaces `>= 0` guard)

**Problem:** Using `ebm_rsd_qty < 0` to mean "not yet initialized" conflates the sentinel with
genuine negative stock (e.g. selling 1 unit from 0 stock produces `ebm_rsd_qty = -1.0` which is
identical to the default sentinel).

**Fix:** Added `ebm_rsd_initialized = Boolean(default=False)` to `product.template`.
- Shadow qty update (`_update_ebm_shadow_qty`) sets `ebm_rsd_initialized = True` on first write.
- All `>= 0` guards in `ebm_queue.py` replaced with `ebm_rsd_initialized`.
- Dashboard divergence query filters on `('ebm_rsd_initialized', '=', True)`.
- Any real qty — including genuine negatives — now displays and reports correctly.

#### 3. `ebm_rsd_qty_display` Char Field

Added a computed `Char` field on `product.template` that renders `—` when
`not ebm_rsd_initialized` and the formatted float otherwise. Used in the Stock → Products list
column to avoid the misleading `-1.00` display for uninitialized products.

#### 4. Bug Fix: POS Order View Decoration Scope

`decoration-danger/warning/success` attributes on the EBM Stock Movements inline list were placed
on `<field name="ebm_stock_line_ids">` — Odoo validates those expressions against the parent model
(`pos.order`), which doesn't have `vsdc_confirmed` or `undelivered_qty`. Moved to the inner
`<list>` tag where they evaluate against `ebm.stock.line` rows.

---

## [3.1.0] - 2026-06-15

### EBM Shadow Stock Tracking, Refund Flows, and TIN Validation

#### 1. EBM Shadow Stock (`ebm_rsd_qty`) — Correct `rsdQty` in StockMaster

**Problem:** Every `stockMaster` payload sent to VSDC used `product.qty_available` (from Odoo's
`stock.quant`) as `rsdQty`. Since synthetic stock IO fires at invoice/POS confirmation time —
before the physical delivery — `stock.quant` hasn't changed. Every `stockMaster` therefore reported
the same stale quantity regardless of how many sales had been confirmed.

**Fix:** Added `ebm_rsd_qty` (Float, default `-1`) to `product.template`. This is the shadow
quantity representing what RRA's own ledger holds.

- **Seeding:** On the first-ever confirmed stockIO for a product, `ebm_rsd_qty` is seeded from
  `product.qty_available` and the sale delta is applied.
- **Update cadence:** Updated only inside the PostgreSQL advisory lock, after VSDC confirms the
  `stock_io` queue item — never at enqueue time. This eliminates race conditions between concurrent
  invoice confirmations.
- **StockMaster reads shadow, not actual:** `_enqueue_stock_master_for_invoice` and
  `_enqueue_stock_master_for_pos` now use `tmpl.ebm_rsd_qty if tmpl.ebm_rsd_qty >= 0 else
  product.qty_available`. Physical picking stockMaster (`_enqueue_stock_master_for_picking`)
  is unchanged — it fires after actual stock movement.

**Files:** `models/product_template.py`, `models/ebm_queue.py`

---

#### 2. New Model: `ebm.stock.line` — Synthetic Stock Movement Tracker

Each successful synthetic `stock_io` now creates one `ebm.stock.line` record per storable product
line. This model is the authoritative log of what has been reported to RRA's stock ledger.

**Fields:**

| Field | Description |
|---|---|
| `product_id` | Product reported |
| `qty` | Signed delta: negative = outgoing (sale), positive = incoming (purchase/return) |
| `rsd_qty` | Remaining qty written to `ebm_rsd_qty` after VSDC confirmation |
| `sar_ty_cd` | RRA type code: `11`=Sale, `03`=Return, `01`=Import, `02`=Purchase |
| `move_id` | Linked invoice or credit note |
| `pos_order_id` | Linked POS order |
| `sale_id` | Linked sale order (denormalized for unified view) |
| `picking_id` | Physical delivery/receipt (linked at enqueue or at picking validation) |
| `picking_state` | `none` / `pending` / `done` |
| `physical_qty` | Qty actually done on the picking (demand if pending, done qty if validated) |
| `undelivered_qty` | `abs(qty) − physical_qty`; 0 = fully matched, positive = gap |
| `vsdc_confirmed` | True after VSDC responds OK; `rsd_qty` and `ebm_rsd_qty` written at this point |
| `ebm_queue_id` | The queue item that sent this movement |

**Creation:** records are created at `_enqueue_synthetic_stock_io/refund_io` time with
`vsdc_confirmed=False`. The `rsd_qty` and shadow qty are filled in `_update_ebm_shadow_qty()`
which runs inside the advisory lock after VSDC confirms.

**Physical linking:**
- POS orders: `picking_id` is set at creation time from `pos_order.picking_id`.
- Invoice orders: `picking_id` is linked when the sale order's delivery picking is validated
  (hook in `stock_picking.py`).

**Files:** `models/ebm_stock_line.py`, `models/__init__.py`, `models/account_move.py`,
`models/pos_order.py`, `models/ebm_queue.py`, `models/stock_picking.py`,
`security/ir.model.access.csv`

---

#### 3. Dashboard: Stock Divergence and Unmatched Moves

Two new KPI cards added to the EBM dashboard:

- **Unmatched Stock Moves** — count of confirmed synthetic `stock_io` records for invoice-sourced
  orders that have no validated physical picking. Clicking navigates to the filtered `ebm.stock.line`
  list. POS orders are excluded because POS pickings are auto-created at session close.
- **Stock Divergences** — count of storable products where `ebm_rsd_qty ≠ qty_available`. A
  divergence is expected during normal operations (deliveries lag invoices); the widget flags
  products where the gap is structural or unexpected.

A new **Stock Divergences** table section appears below the failed submissions list when any
diverged products exist, showing: product name, EBM qty (what RRA knows), actual qty (stock.quant),
and the difference.

`get_dashboard_data` on `ebm.queue` is extended to return a `stock` dict with `diverged`,
`diverged_count`, and `unmatched_count`.

**Files:** `models/ebm_queue.py`, `static/src/js/ebm_dashboard.js`,
`static/src/xml/ebm_dashboard.xml`

---

#### 4. Smart Buttons: Invoice, Sale Order, POS Order

- **`account.move` (invoice/credit note):** "EBM Stock" stat button (hidden when 0) opens the
  list of `ebm.stock.line` records for that invoice.
- **`sale.order`:** "EBM Stock" stat button opens all stock lines linked to that sale order
  (covering all invoices and returns).
- **`pos.order`:** "EBM Stock" stat button + a new **"EBM Stock Movements" tab** embedded inline,
  showing the per-product delta between what was reported to RRA and what's been physically
  delivered. Color-coded: green = matched, orange = pending/gap, red = VSDC not yet confirmed.

**Files:** `models/account_move.py`, `models/sale_order.py`, `models/pos_order.py`,
`views/account_move_views.xml`, `views/sale_order_views.xml`, `views/pos_order_views.xml` (new),
`views/ebm_stock_line_views.xml` (new), `__manifest__.py`

---

#### 5. Refund Reason Dialog — Timing Fix

**Problem:** The `EbmRefundReasonDialog` was shown in `afterOrderValidation`, which runs after
`super.afterOrderValidation()` navigates the POS to the receipt screen. The dialog either appeared
over the receipt (confusing) or was obscured by the UI unblock animation, making it invisible on
the first attempt. Users had to cancel and retry to see it.

**Fix:** Moved the refund reason gate to `validateOrder`, before `super.validateOrder()` commits
the order. The dialog now appears immediately when the cashier taps Validate, in the same way the
purchase code dialog does.

- If the cashier cancels, `validateOrder` returns early — the order is never committed.
- After the order is committed and has an integer server ID, `afterOrderValidation` writes both
  `ebm_refund_reason` and `ebm_purchase_code` to the server in a single batched `orm.write` call.

The server-side "refund reason race correction" block in `process_ebm_sync` remains as a safety
net but should no longer be needed in normal operation.

**Files:** `static/src/js/pos_ebm.js`

---

#### 6. B2B Refund — Purchase Code Auto-Population

**Problem:** The purchase code gate in `validateOrder` applied to all orders including refunds,
requiring the cashier to manually re-enter a code that was already captured on the original sale.

**Fix:** The refund path in `validateOrder` now:
1. Looks up the original order via `order.lines.find(l => l.refunded_orderline_id)
   ?.refunded_orderline_id?.order_id`.
2. If the original order has `ebm_purchase_code`, copies it to the refund silently — no dialog.
3. Only falls back to the `EbmPurchaseCodeDialog` if the original had no code and the customer is
   B2B (which should be rare).

**Files:** `static/src/js/pos_ebm.js`

---

#### 7. Synthetic Stock Refund IO (`sarTyCd = '03'`)

**Problem:** Returns/refunds did not fire a reverse stock IO to RRA, leaving the EBM ledger
permanently decremented with no corresponding return.

**Fix:** Added `_enqueue_synthetic_stock_refund_io()` to both `account.move` and `pos.order`.
Called from `_write_back_to_source` after the credit note / POS refund is confirmed sent.

- `sarTyCd = '03'` (Incoming-Return, VSDC spec §4.15).
- `orgSarNo` references the original invoice/order so RRA can link the return.
- Quantities and amounts are absolute values (sign is conveyed by the type code).
- Fires via `_try_dispatch_now` with queue fallback.

**Files:** `models/account_move.py`, `models/pos_order.py`, `models/ebm_queue.py`

---

#### 8. Stock Master Refund Fix

**Problem:** `_enqueue_stock_master_for_pos` filtered POS order lines with `l.qty > 0`, which
excluded refund lines (qty < 0). Refund stock IOs were therefore never followed by a stock master
update.

**Fix:** Changed filter to `l.qty != 0`.

**Files:** `models/ebm_queue.py`

---

#### 9. Global TIN Validity Check (`check_tin_with_rra`)

Added `@api.model check_tin_with_rra(tin, company=None)` to `res.partner`. Returns
`{'valid': bool, 'name': str|None, 'error': str|None}`.

Currently uses the bulk TIN list scan as a fallback (the per-TIN endpoint,
`/customers/selectCustomer` with `custmTin`, is not yet activated by RRA per spec §3.3.2.3).
Once RRA enables it, only a small code block needs to be swapped.

Callable from anywhere: `self.env['res.partner'].check_tin_with_rra('123456789')`

`action_validate_tin_ebm` on the partner form now delegates entirely to this method.

**Files:** `models/res_partner.py`, `vsdc_client.py`

---

#### 10. POS Receipt Layout Fixes

- SDC Information section: labels left-aligned, values right-aligned (using flexbox `justify-content-between`).
- RECEIPT NUMBER and its value are now on a single row instead of two separate divs.
- Email line uses `word-break: break-all` to prevent the "Email:" label wrapping away from the address.

**Files:** `static/src/xml/pos_receipt.xml`

---

## [3.0.10] - 2026-06-12

### POS Purchase Code — Clear on 88x Rejection

**Problem:** After RRA rejected a purchase code with `[882] Purchase Code is invalid`, the bad
code remained on the order in the POS frontend. The next payment attempt would skip the dialog
entirely (because `order.ebm_purchase_code` was already set), making it impossible to retry with
a correct code without special intervention.

**Fix (`static/src/js/pos_ebm.js`):**
- In `afterOrderValidation`, the `catch` block now detects `[881–884]` patterns in the RPC error
  message.
- On detection: clears `order.ebm_purchase_code = null` on the frontend, writes `false` back to
  the server (best-effort), and shows a sticky danger notification with the exact RRA error text.
- Non-purchase-code errors continue to fall through to the silent `console.error` path (cron
  retries those).
- The next `validateOrder` call sees no purchase code → re-opens the dialog with an empty field.

**Files:** `static/src/js/pos_ebm.js`, `__manifest__.py` (version bump to 3.0.10)

---

## [3.0.9] - 2026-06-09

### Major Architectural Changes

#### 1. Synthetic Stock IO & Stock Master at Fiscal Event
- **Change:** Stock IO and Stock Master are now submitted to RRA at **invoice confirmation** and
  **POS order payment**, not at physical delivery.
- **Why:** RRA EBM 2.1 requires stock reporting tied to the fiscal event (the receipt), not the
  warehouse movement.
- **Files:** `models/account_move.py` (`_enqueue_synthetic_stock_io`),
  `models/pos_order.py` (`_enqueue_synthetic_stock_io`),
  `models/ebm_queue.py` (`_write_back_to_source`, `_enqueue_stock_master_for_invoice`,
  `_enqueue_stock_master_for_pos`)
- **Delivery pickings suppressed:** `models/stock_picking.py` — all outgoing pickings now set
  `ebm_status = 'not_required'` and return early to prevent double-counting.

#### 2. Immediate Dispatch with Queue Fallback
- **Change:** EBM submissions now attempt immediate dispatch (`_try_dispatch_now`) in a savepoint.
  The cron job is a fallback, not the primary path.
- **Why:** Cashiers and accountants see the EBM result synchronously; the PENDING state is now
  the exception rather than the rule.
- **Files:** `models/ebm_queue.py`

#### 3. Purchase Code Errors Surface Immediately (881–884)
- **Change:** When RRA rejects a purchase code, the error is raised as a `UserError` immediately
  to the user instead of being silently retried by cron.
- **Why:** Purchase code errors (881–884) are terminal — retrying with the same bad code will
  never succeed. The user must act.
- **Implementation:** `extract_purchase_code_error()` in `vsdc_client.py` uses
  `re.search(r'\[(88[1-4])\]', ...)` to detect structured 88x codes only (avoids false positives
  from amounts). `_mark_failed()` in the queue marks 88x items as `dead` immediately with no
  retry schedule.
- **Files:** `vsdc_client.py`, `models/ebm_queue.py`, `models/account_move.py`

#### 4. POS B2B Purchase Code Gate — Universal Hook
- **Change:** Moved from `PaymentScreen.validateOrder` to `OrderPaymentValidation.validateOrder`.
- **Why:** Fast-pay (restaurant mode) bypasses `PaymentScreen.validateOrder`, so the gate was
  silently skipped. `OrderPaymentValidation.validateOrder` is the universal payment hook in
  Odoo 19 POS.
- **API note:** `order.getPartner()` (camelCase) — not `get_partner()`.
- **Files:** `static/src/js/pos_ebm.js`

#### 5. Inbox Auto-Approval
- **Change:** Receiving a purchase (confirming receipt) or import now implicitly approves the
  RRA inbox entry — no separate approval step required.
- **Files:** `models/ebm_purchase_inbox.py`, `models/ebm_import_inbox.py`

#### 6. Zero-Price Invoice Validation
- **Change:** Invoices with a zero price on any line are blocked at post time with a clear
  `UserError` before any wizard fires.
- **Files:** `models/account_move.py` (`_check_ebm_line_prices`)

#### 7. SO Reconciliation Tracking
- **Change:** Added `ebm_qty_reported`, `ebm_qty_to_deliver`, and `ebm_stock_reconciliation`
  fields on SO lines/orders so staff can see what RRA thinks has been delivered vs what
  physically shipped.
- **Files:** `models/sale_order.py`, `views/sale_order_views.xml`

#### 8. Electronic Journal Compliance
- **Change:** EBM journal report now includes Invoice No, Customer TIN, Customer Mobile, formatted
  Receipt Date (`dd/MM/yyyy HH:mm:ss`), and SDC ID.
- **Files:** `views/report_ebm_journal.xml`, `models/ebm_log.py` (`get_formatted_vsdc_date`)

#### 9. Company Settings Additions
- `ebm_auto_confirm_imports` (default True)
- `ebm_allow_delivery_without_invoice` (default False)
- **Files:** `models/res_company.py`

#### 10. Test Suite Foundation
- `tests/common.py` — `EBMTestCommon` base class with fixtures, `mock_vsdc` context manager
- `tests/test_smoke.py` — smoke tests for fixture integrity and invoice → stock chain
- **Files:** `tests/common.py`, `tests/test_smoke.py`, `tests/__init__.py`

---

## [Latest] - 2026-06-03

### 🔧 Critical Fixes

#### 1. Receipt Total Precision (Rounding Order)
- **Issue**: Receipt totals showed `.00` instead of matching item line decimals (e.g., `.88`)
- **Root Cause**: Currency decimal places set to 0 instead of 2
- **Fix**: Updated receipt calculation to match payload rounding order (sum of rounded items, not round of sum)
- **Documentation**: CONFIGURATION.md (Currency Setup), TROUBLESHOOTING.md (Receipt Decimals)

#### 2. Stock Movement Date Format (ocrnDt)
- **Issue**: Error 910 "ocrnDt must be valid date in yyyyMMdd format"
- **Root Cause**: `ocrnDt` was being sent with time (YYYYMMDDHHMMSS) instead of date-only
- **Files**: `stock_move.py`
- **Fix**: Changed format from `%Y%m%d%H%M%S` to `%Y%m%d`

#### 3. Inventory Adjustment Customer Fields
- **Issue**: Error 910 "custTin/custNm validation error"
- **Root Cause**: Sending empty strings `""` instead of `null` for inventory operations with no customer
- **Files**: `stock_move.py`, `stock_scrap.py`
- **Fix**: Changed from `'custTin': ''` to `'custTin': None`

#### 4. Import/Purchase Fetch Logging
- **Issue**: `AttributeError: 'NoneType' has no attribute 'keys'` when RRA returns `data: null`
- **Root Cause**: Logging code assumed `result.get('data', {})` would always be a dict, but RRA can return `null`
- **Files**: `ebm_import_inbox.py`, `ebm_purchase_inbox.py`
- **Fix**: Added defensive check: `data = result.get('data') or {}`

#### 5. Purchase Code (prcOrdCd) Conditional
- **Issue**: Sending purchase code for individual customers (spec says optional for individuals)
- **Root Cause**: Always generating and sending prcOrdCd regardless of customer type
- **Files**: `account_move.py`, `pos_order.py`
- **Fix**: Only send prcOrdCd for business customers (is_company=True); empty for individuals
- **Documentation**: CONFIGURATION.md (Purchase Code), FAQ.md (Business vs Individual)

#### 6. Device Re-initialization (Error 902)
- **Issue**: When device already initialized, Odoo was overwriting MRC number
- **Root Cause**: Not checking for error 902 before applying initialization data
- **File**: `res_company.py`
- **Fix**: Added check for error 902 to prevent MRC overwrite; provide clear user message
- **Documentation**: TROUBLESHOOTING.md (Error 902), FAQ.md (Device Registration)

---

### 📚 Documentation Updates

#### CONFIGURATION.md
- ⚠️ **CRITICAL**: Added currency decimal places requirement (must be 2+, not 0)
- Added MRC Number section explaining permanence and re-initialization
- Added Purchase Code section for business vs individual customers

#### TROUBLESHOOTING.md
- **Receipt Decimals Issue**: Explains `.00` vs `.88` problem and currency fix
- **Import/Fetch Empty Results**: Explains `lastReqDt` timezone/format precision
- **Error 910**: Explains ocrnDt format and custTin validation
- **Error 902**: Device already initialized — solutions and options

#### FAQ.md
- Q: Why whole numbers instead of decimals? (Decimal places fix)
- Q: Inclusive vs Exclusive pricing?
- Q: What's a Purchase Code and when needed?
- Q: How does system identify business vs individual?
- Q: Why Fetch Imports returns nothing? (lastReqDt timing)
- Q: Why receipt total differs? (Rounding order explanation)
- Q: What is MRC No and can I change it? (Permanent assignment)
- Q: Why did initialization fail with error 902?
- Q: My MRC differs from RRA's — what do I do?

---

### 💾 Code Changes Summary

| Component | File | Change | Impact |
|-----------|------|--------|--------|
| Receipt Totals | account_move.py | Fixed rounding order in `_get_ebm_receipt_totals()` | Decimals now match payload |
| Stock Movements | stock_move.py | Fixed ocrnDt format and custTin/custNm | Error 910 resolved |
| Stock Scraps | stock_scrap.py | Fixed custTin/custNm to null | Error 910 resolved |
| Import Fetch | ebm_import_inbox.py | Added defensive None check in logging | Handles RRA null responses |
| Purchase Fetch | ebm_purchase_inbox.py | Added defensive None check in logging | Handles RRA null responses |
| Purchase Code | account_move.py | Made prcOrdCd conditional on is_company | Spec-compliant B2B/B2C handling |
| Purchase Code | pos_order.py | Made prcOrdCd conditional on is_company | Spec-compliant B2B/B2C handling |
| Device Init | res_company.py | Added error 902 check to prevent MRC overwrite | Consistency with RRA |

---

### ✅ Testing Checklist

- [x] Currency decimal places set to 2 — receipts show correct decimals
- [x] Stock movements send correct ocrnDt format (date-only)
- [x] Inventory adjustments with no customer don't cause error 910
- [x] Import/purchase fetch handles null data responses
- [x] Business customers get purchase code wizard; individuals don't
- [x] Re-initialization with error 902 doesn't overwrite MRC
- [x] Receipt totals match what was sent to RRA payload

---

### 🚀 Deployment Notes

1. **Database**: No schema changes required
2. **Backward Compatible**: Yes — all changes are fixes, no breaking changes
3. **Configuration Required**: Yes
   - Check currency decimal places (CONFIGURATION.md)
   - Verify MRC No is set correctly (TROUBLESHOOTING.md → Error 902)
4. **User Communication**: See FAQ.md for answers to common questions

---

### 📖 Reference

- **RRA API Specification**: prcOrdCd mandatory for B2B, optional for B2C
- **Odoo Pricing**: Decimal places control all financial calculations
- **Receipt Totals**: sum(round(items)) ≠ round(sum(items))
- **Device MRC**: Permanently assigned by RRA, cannot be changed


---

## [Patch] - MRC No Validation

### 🐛 Fixed: MRC No Field Validation

**Issue:** MRC No field accepted any length; user had to submit form to get error

**Fix:** Added dual validation:
- **Frontend**: maxlength="11" prevents typing beyond limit
- **Backend**: @api.constrains validates exactly 11 characters
- **UX**: Clear placeholder showing format and requirement

**Format:** Exactly 11 characters (e.g., `STR00000060`)

**Files Updated:**
- `wizard/ebm_init_wizard.py` - Added constraint
- `wizard/ebm_init_wizard_views.xml` - Added maxlength and better placeholder
- `models/res_company.py` - Enhanced error message
- `docs/CONFIGURATION.md` - Documented format requirement

