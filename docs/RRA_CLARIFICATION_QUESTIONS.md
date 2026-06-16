# RRA Clarification Questions

**Purpose:** This document lists architectural and compliance questions that require explicit RRA guidance before full implementation. These questions arose from real operational scenarios in the module and cannot be safely answered by inference from the spec.

**Status:** To be submitted to RRA for official clarification.

**Date:** 2026-06-15

---

## 1. Informal Purchasing & Non-EBM Suppliers

**Scenario:**
- RRA sends us 100 kg of tomatoes (via purchase inbox)
- We buy 50 kg of tomatoes from a street vendor (non-EBM supplier, informal purchase)
- Physical inventory: 150 kg
- We sell 1 kg
- Physical inventory: 149 kg

**Question:** How should we report this in `saveStockMaster`?

**Options:**
- a) Report the truth (149 kg) — But RRA's ledger only knows about the 100 kg from you, so they see an unexplained +50 kg gain
- b) Report only RRA-sourced stock (99 kg) — But then our accounting doesn't match our operations
- c) Don't use stockMaster for products with informal sources — But then RRA is blind to our actual movements
- d) Register/require all suppliers with EBM — But informal suppliers won't comply

**Our constraint:** Restaurants cannot restrict themselves to only EBM-registered suppliers. Street vendors, market purchases, and informal suppliers are unavoidable.

**What RRA wants:** Clarification on policy for mixed-source inventory.

---

## 2. Stock Divergence & Physical vs. RRA Ledger

**Scenario:**
- RRA ledger: 100 kg (from confirmed deliveries)
- Physical stock: 150 kg (100 RRA + 50 informal)
- We're operating normally; the divergence is expected and explainable

**Question:** Is a persistent divergence (physical > RRA ledger) acceptable, or does it trigger audit flags?

**Why this matters:** 
- If divergence is flagged as suspicious, we can't use informal sources
- If divergence is accepted, we need guidance on how to document/explain it

---

## 3. "Mixed Source" Products

**Scenario:**
- Product: Tomatoes
- Source 1: 100 kg from RRA supplier (via purchase inbox)
- Source 2: 50 kg from street vendor (informal)
- Both sitting in the same warehouse bin

**Question:** 
- Can a single product have multiple origins in your ledger?
- If we sell 40 kg, how do we know which origin they came from?
- Should we track by origin (two SKUs: "Tomatoes-RRA" and "Tomatoes-Informal")?

---

## 4. Local-Only Inventory Pool

**Question:** Can we have a product category/location that never gets reported to RRA?

**Use case:** Small consumables, perishables, items from informal suppliers—track locally for operations, but exclude from VSDC submissions entirely.

**Would require:** A flag like `ebm_tracked = False` on products, and gating of all stock movements for untracked products.

---

## 5. Refunds & Adjustments for Informal Stock

**Scenario:**
- Informal-sourced tomatoes are returned by a customer
- Or spoiled and discarded

**Question:** 
- Do we report this to RRA as a stock adjustment (sarTyCd 13)?
- Or stay silent (since RRA never knew we had them)?
- If silent, how do we reconcile the adjustment in our audit trail?

---

## 6. Purchase Endpoint Clarification ✅ ANSWERED

**Spec reference:** `/trnsPurchase/savePurchases` endpoint

**RRA Answer (2026-06-16):** The endpoint serves both (b) and (c). For formal purchases
(goods received via RRA inbox), it is the buyer's acknowledgment of the supplier's submission.
For informal purchases (street vendor, harvest), the buyer initiates the submission — it is a
buyer-push. Both cases require the buyer to call `savePurchases`, then `saveStockItems`, then
`saveStockMaster` in sequence.

**Implementation:** `account.move.action_confirm_ebm_purchase()` fires at bill confirmation via
`_trigger_purchase_ebm()`. sarTyCd is derived from the linked PO's inbox fields (`02` for
formal purchase, `01` for import, `06` for informal adjustment). See Decision 20 in
DEVELOPMENT_JOURNEY.md.

---

## 7. Purchase Inbox Expiry & Obsolescence

**Scenario:**
- A purchase sits in our inbox for 3 months
- We never confirm/reject it with RRA
- Supplier may have already written it off

**Question:**
- Do purchase inbox items have an SLA or expiry?
- What happens if we don't confirm/reject within a time window?
- Can we safely ignore old inbox items?

---

## 8. Partial Receipts & Multi-Delivery Purchases

**Scenario:**
- RRA sends purchase: 100 kg tomatoes
- We receive 50 kg (GRN #1)
- We receive 50 kg later (GRN #2)

**Question:**
- Do we send one stockMaster per GRN (149, 99)?
- Or one consolidated (99) after all are received?
- How does RRA reconcile if GRN #1 is reported but GRN #2 is lost in the system?

---

## 9. Proforma & Training Mode for Purchases

**Question:** 
- Can purchase inboxes be received in training mode (sarTyCd training)?
- Or are purchases always live fiscal events?

---

## 10. Vendor TIN & Non-Registered Vendors

**Scenario:**
- Informal street vendor has no TIN (or refuses to give it)
- We still need to receive stock

**Question:**
- Can we use a placeholder/generic TIN?
- Or null TIN?
- Do we report this to RRA (and risk being flagged)?

---

## 11. Re-export & Cross-Warehouse Transfers

**Scenario:**
- We import 100 kg tomatoes from RRA
- We sell 30 kg domestically (report to RRA)
- We re-export 70 kg to another country

**Question:**
- Is re-export a special stock IO type?
- Or do we report it as a domestic sale (misleading to RRA's tax authority)?
- What's the RRA's jurisdiction for goods that leave the country?

---

## 12. Negative Stock in the Ledger

**Scenario:**
- RRA ledger: 50 kg (from one delivery)
- We sell 60 kg (backorder fulfilled from informal stock)
- RRA ledger now: -10 kg

**Question:** Is negative stock in your ledger allowed, or should we reject transactions that would cause overselling against RRA stock?

---

## 13. Is `saveStockItems` Required After Purchase / Import Confirmation? ✅ ANSWERED

**Background:**

When a buyer confirms a purchase via `savePurchases` or an import via `updateImportItems`, RRA already holds the full movement record — the seller submitted it via `saveSales`, and customs recorded the import declaration. RRA knows:
- What goods moved
- Under whose TIN
- In what quantities and amounts

The spec (Section 3.1) states: *"Every stock inventory information must have its stock in/out information sent in advance to EBM server"* — meaning `saveStockItems` must precede `saveStockMaster`.

**Question:** Is `saveStockItems` (stockIO) required after `savePurchases` / `updateImportItems`, or is the purchase/import confirmation itself treated as the stockIO trigger for `saveStockMaster`?

**Two interpretations:**

| Interpretation | Reasoning |
|---|---|
| **stockIO still required** | Spec states no exceptions — `saveStockMaster` always needs a prior `saveStockItems` regardless of who initiated the movement |
| **stockIO not required** | RRA already recorded the movement; `savePurchases` IS the buyer's acknowledgment; sending stockIO again would be redundant |

**Our current implementation:** We send `saveStockItems` after purchase/import receipt (when the delivery is linked to the RRA inbox). This follows the safe reading of the spec.

**The deeper distinction we believe applies:**

These three calls serve distinct purposes and can happen at different times:

```
savePurchases / updateImportItems
  → "I legally/financially acknowledge this transaction"
  → Happens: when buyer approves the invoice

saveStockItems
  → "Goods have physically entered my warehouse"
  → Happens: when the delivery order is validated (GRN)

saveStockMaster
  → "My current stock level is now X"
  → Happens: immediately after physical receipt, computed from shadow qty
```

If this interpretation is correct, the three calls are NOT redundant — they represent three distinct events (legal acknowledgment, physical receipt, balance update) that may be separated by hours or days (e.g., invoice approved on Monday, goods arrive on Wednesday).

**RRA Answer (2026-06-16):** All three calls are always required in sequence. `savePurchases`
does NOT substitute for `saveStockItems`. The three calls represent distinct events:
- `savePurchases` / `updateImportItems` → legal/financial acknowledgment
- `saveStockItems` → physical receipt (goods in warehouse)
- `saveStockMaster` → updated running balance

These can happen at different times (invoice approved Monday, goods arrive Wednesday), and RRA
tracks each separately. Implemented in v3.1.4 via `_trigger_purchase_ebm` →
`action_confirm_ebm_purchase` + `_enqueue_purchase_stock_io`.

---

## Summary of Recommended Policies (Pending RRA Approval)

Based on RRA's answers, we will implement one of these policies:

### **Policy A: RRA-Exclusive**
- All purchases must come from RRA-registered suppliers
- No informal sourcing allowed
- Physical stock = RRA ledger always
- **Trade-off:** Operationally infeasible for restaurants

### **Policy B: Segregated Tracking**
- RRA-sourced items tracked separately (with full EBM compliance)
- Informal items tracked locally (no VSDC submissions)
- Users must consciously choose sourcing method
- **Trade-off:** More complex SKU management; gaps in RRA visibility

### **Policy C: Federated Inventory**
- RRA tracks what RRA sent; we track total
- Divergence accepted and documented
- Shadow qty represents "confirmed with RRA"
- Physical qty represents "actual"
- **Trade-off:** RRA must accept that their ledger is incomplete

### **Policy D: Distributor Model**
- All purchases funnel through a single RRA-registered distributor
- Distributor consolidates informal purchases
- We receive from distributor (all via RRA)
- **Trade-off:** Higher cost, slower sourcing

---

## How to Submit to RRA

1. **Format:** Email these questions to RRA compliance/EBM team
2. **Framing:** "We are implementing EBM for a restaurant business. We've identified these scenarios during testing. To ensure full compliance, we need clarification on..."
3. **Timeline:** Request response before going live

---

## Follow-Up Actions

Once RRA responds:
1. Document their answers in a new "RRA Compliance Guidance" section
2. Update the module's purchasing workflow based on approved policy
3. Add gating/validation to enforce the chosen policy
4. Update user documentation with clear guidance

---
