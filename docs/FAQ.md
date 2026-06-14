# Frequently Asked Questions (FAQ)

Quick answers to common questions about using the RRA EBM Connector.

---

## POS & Sales Questions

### Q: Why does POS show "this.config is undefined" error or employee error?
 
**A:** You (or the user) don't have a proper Employee record set up in Odoo.

**This only happens if:**
- No Employee record exists for your user account
- Employee record exists but **POS Role** field is blank

**Why does admin work but other users don't?**
Admin accounts typically have all records pre-configured. Regular users need to be set up first.

**Fix (For Admins):**
1. Go to **Employees**
2. Find or create employee record for the user
3. Set **User** field to their Odoo account
4. Set **POS Role** to: Cashier, Waiter, or Manager
5. Click **Save**
6. Ask user to **log out and back in**

**Fix (For Users):**
1. Contact your admin with the error message
2. Ask them to set up your employee record
3. Wait for them to confirm it's done
4. Log out and back in
5. POS should work now

See [Troubleshooting](TROUBLESHOOTING.md#pos-session-wont-open-thisconfigis-undefined-or-employee-error) for step-by-step instructions.

---

### Q: What's the difference between Cashier and Waiter roles?

**A:** 
- **Cashier**: Can process full sales including payments and print receipts
- **Waiter**: Can take orders and print pre-sale receipts but cannot process payments or close sessions

Waiters help with order-taking; cashiers handle payment collection.

---

### Q: Can I give a discount on a sale?

**A:** Yes, POS has a built-in **Discount** button.

**How:**
1. Add items to order
2. Click **Discount**
3. Enter percentage (e.g., 10) or amount
4. Receipt recalculates automatically
5. Discount amount shows on receipt

---

### Q: What does "PENDING" mean on a receipt?

**A:** Receipt wasn't immediately signed by VSDC (offline or network timeout).

**What happens:**
- Receipt still prints
- Shows "PENDING" status
- Auto-signs when VSDC comes back online
- No data loss

**To sign immediately:**
1. Check if VSDC is online
2. Go to **Settings → RRA EBM Connector → Queue**
3. Find the PENDING item
4. Click **Retry**
5. Status changes to "Signed" in 5-10 seconds

See [Troubleshooting](TROUBLESHOOTING.md#receipt-shows-pending-instead-of-signed) for more details.

---

### Q: Why are receipt amounts wrong?

**A:** Usually the product has the wrong EBM tax type assigned.

**Fix:**
1. Go to **Inventory → Products**
2. Find the product
3. Set **EBM Tax Type** to correct type (A, B, C, or D)
4. Click **Save**
5. Next transaction uses correct tax

See [Troubleshooting](TROUBLESHOOTING.md#receipt-amount-is-wrong) for detailed debugging.

---

### Q: Can I process sales if VSDC is offline?

**A:** Yes! POS continues working even if VSDC is offline.

**What happens:**
- You can process sales normally
- Receipts print as "PENDING" (unsigned)
- When VSDC comes back online, receipts auto-sign
- No data loss

You can manually sync pending receipts: **Settings → RRA EBM Connector → Sync → Sync All Pending**

---

### Q: How do I handle a refund?

**A:** Refunds can only be processed by Managers.

**Steps:**
1. Click **Refund** button in POS
2. Select original receipt OR create new refund order
3. Enter **Refund Reason**:
   - Missing Quantity
   - Damaged
   - Wrong Item
   - Other
4. Click **Refund**
5. Receipt prints as "REFUND" with negative amounts

---

### Q: What's the difference between Normal, Training, and Proforma receipts?

**A:** 
- **Normal**: Standard taxable receipt (sent to RRA)
- **Training**: Test mode (not sent to RRA, for training purposes)
- **Proforma**: Quote/estimate (not legally binding, not sent to RRA)

Dialog appears automatically for B2B sales. Select appropriate type.

---

### Q: Can I close my POS session if there's a cash discrepancy?

**A:** Only with a Manager's approval.

**If small discrepancy (< 5,000 RWF):**
1. Go to **Closing Report**
2. Click **Adjust**
3. Enter the difference
4. Enter reason
5. Click **Confirm**

**If large discrepancy:**
- Contact your Manager
- Manager investigates
- Manager approves override
- Session closes with note

See [Troubleshooting](TROUBLESHOOTING.md#pos-session-wont-close) for more details.

---

### Q: Why is my receipt text cut off?

**A:** Receipt header is too long for printer width.

**Fix:**
1. Go to **Point of Sale → Configuration → Point of Sale**
2. Select your register
3. Scroll to **Receipt Header**
4. Keep text under:
   - **80mm printer**: 40 characters
   - **58mm printer**: 28 characters
5. Click **Save**
6. Test print

---

## Invoice & Accounting Questions

### Q: How do I create an invoice from an RRA import?

**A:**
1. Go to **Settings → EBM → Import Inbox**
2. Click **Fetch from RRA**
3. Find the import you want to process
4. Click **Create Invoice**
5. Review details
6. Click **Confirm**
7. Invoice auto-calculates taxes

---

### Q: Why is my invoice showing wrong tax amounts?

**A:** Line items probably have wrong EBM tax type.

**Fix:**
1. Open the invoice
2. For each line:
   - Click line to edit
   - Check product **EBM Tax Type**
   - Change if wrong
   - Save
3. Invoice recalculates automatically

See [Troubleshooting](TROUBLESHOOTING.md#invoice-shows-wrong-tax-breakdown) for detailed debugging.

---

### Q: How do I create a credit note (refund invoice)?

**A:**
1. Open original **Sales Invoice**
2. Click **Add Credit Note**
3. Select:
   - Full refund (entire invoice)
   - Partial refund (specific items)
4. Enter **Refund Reason**
5. Click **Confirm**
6. Credit note auto-signs and shows negative amounts

---

### Q: What are the different receipt formats?

**A:** 
- **80mm**: Standard thermal receipt (most common)
- **58mm**: Small thermal receipt
- **A4**: Standard invoice (on regular paper)

Format is set on the POS register configuration and can be changed per transaction in some views.

---

### Q: Can I export invoices to PDF?

**A:** Yes.

**For a single invoice:**
1. Open invoice
2. Click **Print → Print EBM Invoice**
3. Select format (80mm, 58mm, A4)
4. Choose **Save as PDF**
5. Save to your computer

**For multiple invoices:**
1. Go to **Accounting → Invoices**
2. Select invoices (checkboxes)
3. Click **Print → Print Selected**
4. Choose PDF
5. All invoices print to single PDF

---

### Q: How do I view my tax breakdown (A, B, C, D)?

**A:** Every invoice shows EBM summary.

**View it:**
1. Open any invoice/receipt
2. Scroll to **EBM Summary** section
3. See breakdown:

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

---

### Q: What if my import processing fails?

**A:** See [Troubleshooting](TROUBLESHOOTING.md#import-processing-error).

Common fixes:
1. **Supplier doesn't exist**: Create new vendor
2. **Products don't match**: Create missing products
3. **RRA data error**: Contact RRA support

---

## License & Activation Questions

### Q: How do I activate the license?

**A:**
1. Go to **Settings → RRA EBM Connector → License**
2. Click **Activate License**
3. Paste your license key
4. Click **Activate**

Status should show: "Active" with expiry date.

If activation fails:
- Check internet connection
- Verify license key is exact (no extra spaces)
- Contact: info@iconsult.rw

---

### Q: What happens when my license expires?

**A:** 
- System allows **7-day grace period** after expiry
- After grace period, system locks
- Renewal is instant (just activate new key)

**To renew:**
1. Go to **License Management**
2. Click **Renew License**
3. Paste new license key
4. Click **Activate**

---

### Q: How long is a license valid?

**A:** Licenses are typically valid for **1 year**. You'll receive a renewal notice 30 days before expiry.

---

### Q: Can I use one license for multiple companies?

**A:** No. Each company needs its own license key.

Each license is tied to a specific company **TIN** (Tax ID).

---

## VSDC & Connection Questions

### Q: What does "VSDC Connection" mean?

**A:** VSDC = Verification Server, Device Code (Rwanda Revenue Authority's signing service)

**What it does:**
- Signs your receipts digitally
- Validates all transactions
- Maintains audit trail for RRA

**If offline:**
- POS still works
- Receipts marked "PENDING"
- Auto-sign when back online

---

### Q: How do I check if VSDC is online?

**A:**
1. Go to **Settings → RRA EBM Connector Dashboard**
2. Look for **VSDC Connection** status
   - Green = Online
   - Red = Offline

Or click **Test Connection** for detailed status.

---

### Q: Why is VSDC always offline?

**A:** Check these in order:

1. **Internet connection**: `ping 8.8.8.8`
2. **VSDC endpoint**: `ping vsdc.rra.gov.rw`
3. **Firewall**: Check if your network blocks VSDC URL
4. **VSDC URL**: Verify it's correct in **Company Settings**
5. **Proxy**: If behind proxy, configure in **Network Settings**

See [Troubleshooting](TROUBLESHOOTING.md#vsdc-connection-offline) for detailed steps.

---

### Q: What's a heartbeat?

**A:** Periodic check that system is still talking to VSDC.

- Sent every 5 minutes
- Shows last successful time
- If heartbeat fails, connection is lost
- System auto-retries

You can see: **Settings → EBM Dashboard → Last Heartbeat**

---

## User & Permission Questions

### Q: How do I change a user's role?

**A:**
1. Go to **Settings → Users & Companies → Users**
2. Select the user
3. In **Groups** section:
   - Check/uncheck roles as needed:
     - Point of Sale User (base)
     - EBM Cashier
     - EBM Manager
     - EBM Waiter
4. Click **Save**
5. User logs out and back in (permissions refresh)

---

### Q: What's the difference between roles?

**A:** See [User Guide](USER_GUIDE.md#-role-overview) for full details.

Quick summary:
| Role | Can do what |
|------|---|
| Cashier | Process sales, print receipts, limited refunds |
| Waiter | Take orders, print pre-receipts |
| Manager | Everything, approve refunds, close sessions |
| Accountant | Invoices, imports, reports (no POS access) |

---

### Q: Can a user see other users' orders?

**A:** By default: **No**, cashiers only see their own orders.

Managers can see all orders.

To change this:
1. Go to **Settings → Security → Access Rights**
2. Find "POS Order" rule
3. Change **Scope**: "All records" (instead of "Own records only")
4. Click **Save**

**Be careful**: This allows users to see/modify others' sales.

---

### Q: Why does "Access Denied" error appear?

**A:** User doesn't have correct group assigned.

**Fix:**
1. Go to **Users**
2. Select user
3. Check **Groups**: Must have appropriate group for feature they're accessing
4. Save and log user out/in

See [Troubleshooting](TROUBLESHOOTING.md#user-cant-access-ebm-features) for detailed steps.

---

## Product & Inventory Questions

### Q: What's an EBM Tax Type (A, B, C, D)?

**A:** Categories for different tax rates per RRA rules:

| Type | Rate | Use Case |
|------|------|----------|
| **A** | 0% | Exempt items (medicine, books, exports) |
| **B** | 18% | Standard rate (most goods & services) |
| **C** | 0% | Government services, some essentials |
| **D** | Varies | Special rates (rare) |

Every product must be assigned one type.

---

### Q: How do I set a product's tax type?

**A:**
1. Go to **Inventory → Products**
2. Select product
3. Scroll to **RRA EBM Connector** section
4. Set **EBM Tax Type**: A, B, C, or D
5. Click **Save**

Next transaction using this product uses the correct tax.

---

### Q: Can I change a product's tax type after creating invoices?

**A:** Yes, but it only affects **new** invoices.

**For existing invoices:**
- They keep original tax type
- Don't edit them unless you have a good reason
- Create credit note if correction needed

**For future transactions:**
- Change product's EBM Tax Type
- Next sale uses new type

---

### Q: How does stock adjustment (SAR) work?

**A:** When you adjust inventory, system auto-reports to RRA:

**What happens:**
1. Create stock adjustment in Odoo
2. Validate adjustment
3. System auto-creates SAR (Stock Adjustment Record)
4. SAR includes: product, quantity, reason, date, user
5. SAR submitted to RRA

**View SAR records:**
1. Go to **Inventory → Adjustments**
2. Click adjustment
3. Check **SAR Status**

---

### Q: What if I make a mistake with stock?

**A:** Create an opposite adjustment.

**Example:**
- Adjustment 1: Added 10 units by mistake
- Adjustment 2: Remove 10 units (to correct)

Both adjustments report to RRA, creating audit trail.

---

## Backup & Data Questions

### Q: Is my data backed up?

**A:** Yes, regular backups are configured.

**Check backup schedule:**
1. Go to **Settings → Database → Backups**
2. See **Backup Frequency** and **Retention**

**To manually backup:**
1. Go to **Settings → Database**
2. Click **Backup**
3. Choose location
4. Click **Save**

---

### Q: Can I recover a deleted invoice?

**A:** Yes, from backup or from Odoo's trash.

**Try trash first:**
1. Go to **Accounting → Invoices**
2. Click menu → **Show Archived**
3. Find invoice (if archived, not deleted)
4. Click → **Restore**

**If actually deleted:**
- Restore database from backup
- Contact your IT administrator

---

### Q: How long is data kept?

**A:** By default: **2 years minimum** (per RRA compliance).

Check configuration:
1. Go to **Settings → RRA EBM Connector → Retention**
2. See **Data Retention Period**

---

## Technical Questions

### Q: Can I access POS from my phone/tablet?

**A:** Yes, POS works on tablets if Odoo is accessible.

**Requirements:**
- Tablet browser with access to Odoo
- Same network as thermal printer (for printing)
- Sufficient screen size (at least 7-inch recommended)

**Note:** Some receipts won't print correctly on small screens.

---

### Q: What if I lose internet connection?

**A:** POS continues working!

**What happens:**
- You can process sales
- Receipts print as "PENDING"
- When internet returns:
  - Receipts auto-sign
  - No data loss
  - Full audit trail maintained

---

### Q: How do I debug issues?

**A:** Enable detailed logging:

1. Go to **Settings → RRA EBM Connector → Logging**
2. Set **Log Level**: "Debug"
3. Process transaction to recreate issue
4. Go to **Settings → RRA EBM Connector → Logs**
5. Find the debug log entry
6. Share with support

---

### Q: Can I test the system before going live?

**A:** Yes! Use **Testing** environment.

**Setup:**
1. Go to **Company Settings**
2. Set **Environment**: "Testing" (not Production)
3. Process test transactions
4. Verify everything works
5. When ready: Change to "Production"

---

## Support Questions

### Q: Who do I contact for help?

**A:**
| Issue | Contact |
|-------|---------|
| Technical issues | support@iconsult.rw |
| License questions | license@iconsult.rw |
| RRA integration | rra-support@rra.gov.rw |
| Feature requests | features@iconsult.rw |

---

### Q: What info should I provide when reporting a bug?

**A:** Include:
1. **Error message** (exact text)
2. **Screenshots** (show the problem)
3. **Steps to reproduce** (what did you do?)
4. **Your username** (which user)
5. **Date & time** (when did it happen?)
6. **Affected users** (how many people?)
7. **System info** (Odoo version, browser)

---

### Q: How long does support response take?

**A:** 
- **Critical** (POS down): 1 hour
- **High** (can't process sales): 4 hours
- **Medium** (feature not working): 1 day
- **Low** (question/doc): 2 days

---

## Training Questions

### Q: Is there training available?

**A:** Yes!

**Resources:**
1. Read [User Guide](USER_GUIDE.md) for your role
2. Read [Installation Guide](INSTALLATION.md) for setup
3. Read this FAQ for common questions
4. Contact support for custom training

---

### Q: Can my team try before going live?

**A:** Absolutely!

**Best practice:**
1. Install in Testing environment
2. Create test users
3. Assign test products
4. Process test sales
5. Verify receipts print correctly
6. Do a full session close simulation
7. Once confident: switch to Production

See [Installation Guide](INSTALLATION.md) for setup steps.

---

## Documentation Questions

### Q: Where do I find the full documentation?

**A:** Documentation is organized in phases:

**Phase 1 (You're here):**
- [README](README.md) — Overview
- [Installation](INSTALLATION.md) — Setup
- [User Guide](USER_GUIDE.md) — How to use

**Phase 2:**
- [Configuration](CONFIGURATION.md) — Advanced setup
- [Troubleshooting](TROUBLESHOOTING.md) — Problem solving
- [FAQ](FAQ.md) — This file

**Phase 3 (Coming):**
- Architecture
- API Reference
- Development Guide
- Technical Details

---

### Q: My question isn't answered here

**A:** 
1. Check [Troubleshooting](TROUBLESHOOTING.md) for issue-specific help
2. Check [User Guide](USER_GUIDE.md) for step-by-step instructions
3. Check [Configuration](CONFIGURATION.md) for setup details
4. Contact support: support@iconsult.rw

---

**Last Updated**: June 2026  
**Module Version**: 3.0.10


---

## Pricing & Decimals

### Q: Why does my receipt show whole numbers instead of decimals?

**A:** Your RWF currency is configured with **0 decimal places**. This causes Odoo to round all prices to integers. You must set it to **2 decimal places minimum**.

**Fix:**
1. Go to **Accounting → Configuration → Currencies**
2. Select **RWF**
3. Set **Decimal Places** to **2**
4. Recreate invoices

This affects ALL financial calculations, not just receipts.

---

### Q: What's the difference between Inclusive and Exclusive pricing?

**A:**
- **Inclusive**: Price shown INCLUDES 18% tax (e.g., 30,000 RWF includes tax)
- **Exclusive**: Price shown BEFORE tax is added (e.g., 30,000 RWF + 5,400 tax)

Most Rwanda retailers use **Inclusive** pricing. Configure in **Settings → Companies → Price Type**.

---

## Business vs Individual Customers

### Q: What's a Purchase Code and when do I need it?

**A:** A **6-character Purchase Code** is:
- **Required** for B2B sales (selling to businesses with a valid TIN)
- **Not required** for B2C sales (walk-in individuals)

RRA uses it to link your sales receipt to the buyer's purchase record.

**How it works in POS:**
1. When you tap **Validate Payment** for a **Business Customer** (company or valid 9-digit TIN)
2. A dialog appears: **"Enter RRA Purchase Code"**
3. Enter the 6-character code provided by the customer
4. Tap **Confirm** — the code is sent to RRA with the receipt

**If RRA rejects the code (error 882/883/884):**
- A red notification shows the exact error
- The bad code is automatically cleared from the order
- Tap **Validate** again — the dialog reappears with an empty field
- Enter the correct code and try again

For individual customers, purchase code is automatically left blank.

---

### Q: How does the system know if a customer is a business or individual?

**A:** In Odoo, each customer record has an **"Is a Company"** checkbox:
- Checked = Business customer → Purchase code required
- Unchecked = Individual customer → Purchase code optional

Check this in **Customers → Select customer → General Information** section.

---

## Imports & Purchases

### Q: Why does "Fetch Imports" return no results?

**A:** RRA only returns imports created **after** the `lastReqDt` (last request date). If that date is in the future or very old, you'll get no results.

**Solution:**
1. Go to **Settings → Companies**
2. Find **Last Import Fetch** field
3. Clear it or set to a past date (e.g., yesterday)
4. Try fetching again

Also check that RRA actually has imports for your TIN/branch.

---

## Rounding & Calculations

### Q: Why does the receipt show a different total than what I calculated?

**A:** The system calculates totals in a specific order to match what was sent to RRA:

1. **Calculate each line** (price × quantity - discount)
2. **Round each line** to 2 decimals
3. **Sum the rounded values** (NOT: round the sum)

This order matters! `sum(round(items))` ≠ `round(sum(items))`

If you see a small discrepancy (0.1-0.5 RWF), this is normal due to rounding order.

---

## Device Registration & MRC

### Q: What is the MRC No and can I change it?

**A:** **MRC No** (Machine Registration Certificate Number) is:
- Assigned BY RRA when you initialize your device
- Permanently tied to your device serial number
- Cannot be changed once assigned
- Example: `STR00000060`

**You CANNOT:**
- Change it manually in Odoo
- Re-initialize with a different MRC
- Override it with a new value

**If you need a different MRC:**
- Get a new VSDC device with a different serial number
- Initialize the new device with Odoo
- RRA will assign a new MRC for the new device

---

### Q: Why did initialization fail with error 902?

**A:** Error 902 means: **"This device is already initialized with RRA"**

**This happens when:**
1. You already initialized this device before
2. RRA has it registered in their system
3. You try to initialize again

**Solution:**
- **Option 1**: Accept the current MRC (recommended) — it's already correct
- **Option 2**: Get a new device serial from RRA and initialize that instead
- **Option 3**: Contact RRA to un-initialize the old device

**Important:** Odoo PREVENTS accidental MRC overwrites when error 902 occurs. Your existing configuration is safe!

---

### Q: My MRC in Odoo is different from what RRA sent. What do I do?

**A:** This shouldn't happen, but if it does:

1. **Check the MRC field in Odoo:**
   - Go to **Settings → Companies**
   - Look at **MRC No** field
   - Note what's there

2. **Check what RRA has:**
   - Look at recent sales responses from RRA
   - Check the `mrcNo` field in responses
   - This is the MRC RRA thinks you have

3. **If they differ:**
   - Go back to **Settings → Companies**
   - Change **MRC No** to match what RRA returned
   - Click **Save**
   - Do NOT try to initialize again

4. **If it keeps happening:**
   - Contact RRA support
   - Provide both numbers
   - Ask which one is correct in their system

---
