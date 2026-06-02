# User Guide

Complete instructions for using the RRA EBM Connector based on your role: Cashier, Manager, or Accountant.

---

## 👥 Role Overview

| Role | Responsibilities | Access Level |
|------|------------------|--------------|
| **Cashier** | Process sales, handle payments, print receipts | Full POS, Limited refunds |
| **Waiter/Waitress** | Take orders, print pre-sale receipts | Orders only, No payments |
| **Manager** | Approve refunds, close sessions, view reports | Full POS, Full controls |
| **Accountant** | Process invoices, imports, generate reports | Accounting module only |

---

## 💳 For Cashiers

### Opening a POS Session

1. Go to **Point of Sale → Sessions**
2. Click **New**
3. Select your **Register/Terminal**
4. Click **Open Session**

**Verification:**
- ✅ Session is now "Open"
- ✅ EBM status shows "Ready"
- ✅ VSDC is "Online" (green)

### Processing a Sale

1. **Add Products**
   - Scan barcode OR click product
   - Adjust quantity if needed
   - Price auto-calculates with tax

2. **Apply Discount** (if allowed)
   - Click **Discount** button
   - Enter percentage or amount
   - Receipt recalculates automatically

3. **Select Payment Method**
   - Click payment method (Cash, Card, Mobile Money)
   - If overpaid, change is calculated
   - System shows balance due in red

4. **Validate Order**
   - Review items and total on screen
   - Click **Validate**
   - EBM automatically signs the receipt

### Receipt Display

Your receipt shows:
```
═══════════════════════════════════
          Your Company Name
        Address | TIN | Phone
───────────────────────────────────
Product Name                 Price
Qty × Unit Price      Amount (Tax)
───────────────────────────────────
TOTAL B-18%          30,000.00
TOTAL TAX B           4,576.27
───────────────────────────────────
                    CASH 30,000.00
═══════════════════════════════────
Receipt No: 230/230 NS
Date: 02/06/2026    Time: 16:35:52
SDC ID: SDC001000059
═══════════════════════════════════
```

### Receipt Type Selection

When processing a **B2B sale**, a dialog appears:

- **Normal**: Standard taxable receipt ✓
- **Training**: Test mode (not sent to RRA)
- **Proforma**: Quote/estimate (not legally binding)

Select the appropriate type, then proceed.

### Handling Refunds (Manager Only)

1. Click **Refund** button
2. Select original receipt or create new refund order
3. Enter **Refund Reason**:
   - Missing Quantity
   - Damaged
   - Wrong Item
   - Other
4. Click **Refund**
5. Receipt prints as "REFUND" with minus amounts

### Closing a Session

At end of shift:

1. Go to **Point of Sale → Sessions**
2. Select your session
3. Click **Close**
4. Review **Closing Report**:
   - Theoretical cash (system calculation)
   - Actual cash (you count)
   - Difference (variance)
5. Resolve any variances
6. Click **Confirm Close**

---

## 🔑 For Managers

### Approving B2B Transactions

**B2B customers** (businesses) require a valid **Purchase Code** from RRA.

#### When a B2B Sale is Made:

1. If no Purchase Code is entered, dialog appears
2. Click **Add Purchase Code**
3. Paste the 6-character code provided by customer
4. Click **Confirm**

**Note:** Validate codes at: **Settings → EBM → Purchase Codes**

### Viewing EBM Status

**Dashboard:** Settings → EBM Dashboard

Monitor:
- ✅ **VSDC Connection** status (Online/Offline)
- 📊 **Today's Transactions** (signed/pending)
- 🔴 **Errors** (if any)
- 📡 **Last Heartbeat** timestamp

### Managing Failed Transactions

If a transaction fails to sign:

1. Go to **Settings → EBM → Queue**
2. Find the failed item (red status)
3. Click **Retry**
   - System attempts to sign again
   - Takes 5-10 seconds

**If still failing:**
- Verify VSDC is online
- Check for error message in queue item
- Contact support if issue persists

### Offline Mode

If VSDC goes offline:

- ✅ POS **still works** (continues recording sales)
- ⏳ Receipts print as "PENDING" (unsigned)
- 📡 Queue stores all transactions
- ✅ When VSDC is back online, receipts auto-sign

**Manual sync:**
1. Go to **Settings → EBM → Sync**
2. Click **Sync All Pending**
3. Wait 30-60 seconds
4. Receipts will be signed

### Viewing Sales Reports

1. Go to **Point of Sale → Reports**
2. Select **EBM Receipt Report**
3. Choose date range
4. View/print report

Reports show:
- Daily totals by tax type (A, B, C, D)
- Number of receipts signed
- Amount of each payment method
- Tax collected

---

## 📝 For Accountants

### Processing Purchases (Imports)

#### Fetching RRA Imports:

1. Go to **Settings → EBM → Import Inbox**
2. Click **Fetch from RRA**
3. System pulls recent imports
4. Review list of new items

#### Creating Invoice from Import:

1. Select import item
2. Click **Create Invoice**
3. Review fields:
   - Supplier name ✓
   - Items listed ✓
   - Quantities correct ✓
   - Prices match ✓
4. Click **Confirm**
5. Invoice auto-calculates taxes

### Processing Sales Invoices

#### Creating a Sales Invoice:

1. Go to **Accounting → Invoices**
2. Click **New**
3. Select **Customer**
4. Add line items:
   - Product ✓
   - Quantity ✓
   - Price (auto-fills) ✓
5. Tax breakdown auto-calculates:
   - TOTAL B-18%
   - TOTAL TAX B
   - TOTAL (inclusive)
6. Click **Confirm** to finalize

**EBM auto-populates:**
- ✅ Tax type (A, B, C, D)
- ✅ Tax rate per item
- ✅ Tax totals by category

#### Printing Invoice:

1. Click **Print → Print EBM Invoice**
2. Select format:
   - **80mm** (thermal receipt)
   - **58mm** (small thermal)
   - **A4** (standard invoice)
3. Print to printer or PDF

### Processing Credit Notes (Refunds)

#### Creating a Credit Note:

1. Open original **Sales Invoice**
2. Click **Add Credit Note**
3. Select refund type:
   - Full refund
   - Partial refund (specify items)
4. Enter **Refund Reason** (matches POS reasons)
5. Click **Confirm**
6. Credit note auto-signs

**Credit note shows:**
- Original invoice reference
- Refund reason
- Negative amounts (red)
- Same tax breakdown as original

### Viewing EBM Tax Breakdown

For any invoice/receipt:

1. Click document to view
2. Scroll to **EBM Summary** section
3. See breakdown by tax type:

```
TOTAL A-EX (Exempt):        0.00
TOTAL B-18%:           30,000.00
  TAX B:                4,576.27
TOTAL C (0%):              0.00
TOTAL D (0%):              0.00
───────────────────────────────
TOTAL TAX:             4,576.27
TOTAL AMOUNT:         34,576.27
```

### Generating Reports

#### Daily Report:

1. Go to **Reports → EBM Daily Report**
2. Select date
3. View/print

#### Journal Report:

1. Go to **Reports → EBM Journal**
2. Select date range
3. Download as PDF or Excel

#### Closing Stock Report:

1. Go to **Reports → EBM Closing Stock**
2. Select month
3. View/export

---

## 🔍 Troubleshooting

### Issue: Receipt says "PENDING"

**Cause:** VSDC was offline when transaction occurred  
**Solution:**
1. Check VSDC status: Settings → EBM Dashboard
2. If online, go to Settings → EBM → Sync
3. Click **Sync All Pending**
4. Wait 30-60 seconds

### Issue: Can't add Purchase Code

**Cause:** Invalid or expired code  
**Solution:**
1. Verify code is 6 characters
2. Check code is not expired
3. Contact customer for new code

### Issue: Wrong tax calculated

**Cause:** Product has wrong tax type  
**Solution:**
1. Go to **Products**
2. Edit product
3. Set correct **EBM Tax Type** (A, B, C, D)
4. Save
5. New transactions use correct tax

### Issue: Session won't close

**Cause:** Unresolved discrepancy  
**Solution:**
1. Recount cash
2. Review receipts for errors
3. Contact manager to override variance
4. Manager can force close with note

---

## 📞 Getting Help

| Question | Where to Go |
|----------|------------|
| How do I activate a license? | See [Installation Guide](INSTALLATION.md) |
| What does "PENDING" mean? | See Troubleshooting above |
| How do I handle refunds? | See **For Managers** section |
| Invoice shows wrong tax | See **For Accountants** section |
| System is locked | Check license: Settings → EBM → License |
| Connection to VSDC fails | See [Troubleshooting](../TROUBLESHOOTING.md) |

---

## 💡 Quick Tips

✅ **Daily Checklist:**
- [ ] Open POS session at start of shift
- [ ] Process sales normally
- [ ] Close session at end of shift
- [ ] Verify EBM status is "Online"

✅ **Manager Checklist:**
- [ ] Check EBM dashboard each morning
- [ ] Review failed transactions (if any)
- [ ] Resolve VSDC connection issues
- [ ] Approve refunds as needed

✅ **Accountant Checklist:**
- [ ] Fetch new RRA imports daily
- [ ] Process invoices promptly
- [ ] Verify tax breakdown is correct
- [ ] Generate daily/weekly reports

---

## 🔐 Security Reminders

⚠️ **Do NOT:**
- Share your POS login with others
- Process transactions for another cashier
- Modify receipt amounts manually
- Force-close sessions without manager approval

✅ **Do:**
- Log out at end of shift
- Report connection issues immediately
- Keep license key confidential
- Contact manager for any unusual errors

