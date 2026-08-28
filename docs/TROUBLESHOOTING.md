# Troubleshooting Guide

Solutions to common problems and error messages in the RRA EBM Connector.

---

## Critical Issues

### POS Session Won't Open: "this.config is undefined" or Employee Error

**Error Messages You Might See:**
```
TypeError: Cannot read properties of undefined (reading 'currency_id')
processServerData error

OR

"User '[name]' does not have an Employee record"

OR

"Employee does not have a POS Role assigned"
```

**Root Cause:**
One of these is missing:
1. User doesn't have an `hr.employee` record linked to their account
2. Employee record exists but `pos_role` is not set (blank field)

**Why Only Admin Works:**
- Admin account has all employee configurations pre-populated
- Regular users haven't been set up with employee records yet

**Solution:**

### For Admins: Set Up the User

**Step 1: Check if Employee Exists**
1. Go to **Employees**
2. Search for the user's name
3. If found → go to Step 2
4. If NOT found → Create new employee record:
   - Click **New**
   - Enter **Name**: Employee's full name
   - Set **User**: Select the Odoo user
   - Save

**Step 2: Verify POS Role is Set**
1. Open the employee record
2. Scroll to **POS Configuration** section
3. Check **POS Role** field:
   - If blank → select one: Cashier, Waiter, Manager
   - If already set → leave it
4. Click **Save**

**Step 3: User Logs Out & Back In**
1. Ask user to **log out** of Odoo
2. User **logs back in**
3. User tries to open **Point of Sale**
4. POS should now load without error

### For Users: What to Do If This Happens

**You see the error:**
1. **Don't refresh the page** (it won't help)
2. **Log out** of Odoo
3. **Contact your manager/admin** and say:
   - "I can't open Point of Sale, it says I don't have an Employee record"
4. **Wait** for admin to set up your employee record
5. **Log back in** and try POS again

**Verification (For Admins):**
- ✅ Employee record exists for the user
- ✅ **User** field is set to their account
- ✅ **POS Role** is selected (not blank)
- ✅ User has logged out and back in
- ✅ User can now open POS without error

---

### VSDC Connection Offline

**Symptoms:**
- POS still works
- Receipts print as "PENDING"
- EBM Dashboard shows "Offline" (red)

**Causes:**
1. Internet connection lost
2. VSDC server is down
3. Firewall/proxy blocking connection
4. Wrong VSDC URL configured

**Solution:**

**Step 1: Check Internet**
```bash
ping 8.8.8.8
# If no response: internet is down
```

**Step 2: Check VSDC Endpoint**
```bash
ping vsdc.rra.gov.rw
# If no response: VSDC server may be down
```

**Step 3: Verify Configuration**
1. Go to **Settings → Companies**
2. Select your company
3. Check **VSDC URL**: should be `https://vsdc.rra.gov.rw`
4. Check **Device Serial**: should match your VSDC device

**Step 4: Test Connection**
1. Go to **Settings → RRA EBM Connector → Connection**
2. Click **Test Connection**
3. Wait 10 seconds

**If still offline:**
1. Go to **Settings → RRA EBM Connector → Sync**
2. Click **Sync All Pending**
3. This retries all failed transactions
4. Wait 30-60 seconds

**When Back Online:**
- EBM Dashboard shows "Online" (green)
- All pending receipts auto-sign
- No data loss

---

### License Expired or Invalid

**Symptoms:**
- System is locked/unresponsive
- Error: "License not found" or "License expired"
- Can't process any transactions

**Solution:**

**If Expired:**
1. Go to **Settings → RRA EBM Connector → License**
2. Check **Expiry Date**
3. Click **Renew License**
4. Paste new **License Key**
5. Click **Activate**

**If Invalid:**
1. Copy your **License Key** from email
2. Remove any spaces or special characters
3. Go to **License Management**
4. Clear existing key
5. Paste exactly as received
6. Click **Activate**

**If Activation Fails:**
- [ ] Check internet connection
- [ ] Verify license key matches your company TIN
- [ ] Contact: license@iconsult.rw

**Grace Period:**
- System allows **7 days** after expiry before full lock
- Renew before grace period ends to avoid interruption

---

## POS & Receipt Issues

### Receipt Shows "PENDING" Instead of Signed

**Symptoms:**
- Receipt prints but signature is missing
- Shows "PENDING" status
- EBM hasn't signed the transaction

**Cause:**
- VSDC was offline when transaction occurred
- Network timeout during signing
- EBM queue processing failed

**Solution:**

**Immediate (For Users):**
1. Check **EBM Dashboard**: Is VSDC "Online"?
   - If NO → see "VSDC Connection Offline" above
   - If YES → proceed below

2. Go to **Settings → RRA EBM Connector → Queue**
3. Find the PENDING item (red status)
4. Click **Retry**
5. Wait 5-10 seconds
6. Status should change to "Signed" (green)

**If Retry Fails:**
1. Check error message in queue item
2. If error is "Network timeout":
   - Wait 1 minute
   - Try retry again
3. If error persists:
   - Contact manager
   - Check VSDC status
   - Check internet connection

**Manual Sync (For Managers):**
1. Go to **Settings → RRA EBM Connector → Sync**
2. Click **Sync All Pending**
3. Wait 30-60 seconds
4. All pending should now show "Signed"

---

### Receipt Amount is Wrong

**Symptoms:**
- Receipt shows different total than paid
- Tax amount doesn't match
- Discrepancy between display and invoice

**Cause:**
- Product has wrong tax type
- Tax rate misconfigured
- Price type (inclusive/exclusive) mismatched
- Rounding issue

**Solution:**

**Step 1: Check Product Tax Type**
1. Go to **Inventory → Products**
2. Find the product on receipt
3. Check **EBM Tax Type**: Should be A, B, C, or D
4. If wrong:
   - Edit product
   - Set correct tax type
   - Click **Save**
   - New transactions use correct tax

**Step 2: Check Tax Rate**
1. Go to **Accounting → Configuration → Taxes**
2. Find tax matching the product's type:
   - Type B → look for VAT 18%
   - Type A → look for VAT 0%
3. Verify **Tax Rate** is correct
4. If wrong:
   - Edit tax
   - Set correct rate
   - Click **Save**

**Step 3: Check Company Price Type**
1. Go to **Settings → Companies**
2. Select your company
3. Check **Price Type**:
   - **Inclusive**: Price shown = after-tax price
   - **Exclusive**: Price shown = before-tax price
4. If wrong:
   - Change setting
   - Click **Save**
   - Test new transaction

**Example - Debug Process:**
```
Receipt shows:
  Item: Widget (30,000 RWF)
  Tax: 5,400 RWF
  Total: 35,400 RWF

Expected (if Type B, 18%):
  Item: 30,000 RWF (taxable)
  Tax: 5,400 RWF (18% of 30,000)
  Total: 35,400 RWF ✓

Action: Amount is CORRECT
```

---

### Receipt Display Cuts Off Text

**Symptoms:**
- Receipt header/footer text is cut short
- Long product names wrap incorrectly
- Receipt prints but looks malformed

**Cause:**
- Thermal printer width doesn't match setting
- Font size too large
- Receipt template not optimized for printer

**Solution:**

**For 80mm Thermal Printer:**
1. Go to **Point of Sale → Configuration → Point of Sale**
2. Select register
3. Set **Receipt Format**: 80mm
4. Check **Receipt Header**: Keep under 40 characters
5. Click **Save**
6. Test print

**For 58mm Thermal Printer:**
1. Go to **Point of Sale → Configuration → Point of Sale**
2. Select register
3. Set **Receipt Format**: 58mm
4. Check **Receipt Header**: Keep under 28 characters
5. Click **Save**
6. Test print

**If Still Cutting Off:**
- Check printer settings in OS
- Verify paper width matches setting
- Try different header text (shorter)

---

### POS Session Won't Close

**Symptoms:**
- Close button is disabled
- Error: "Cannot close session"
- Discrepancy between theoretical and actual cash

**Cause:**
- Cash count doesn't match system calculation
- Unresolved payment variance
- Missing or incorrect transaction

**Solution:**

**Step 1: Count Actual Cash**
1. Physically count all cash in register
2. Note the amount

**Step 2: Compare with System**
1. Go to **Point of Sale → Sessions**
2. Select your session
3. View **Closing Report**:
   - Theoretical (system calculated)
   - Actual (what you counted)
   - Difference

**Step 3: Investigate Discrepancy**
- [ ] Recount cash (maybe you miscounted)
- [ ] Review transactions for errors
- [ ] Check if voided receipt was counted
- [ ] Ask manager if they added/removed cash

**Step 4: Resolve**

**If Small Variance (< 5,000 RWF):**
1. Go to **Closing Report**
2. Click **Adjust**
3. Enter difference: `difference_amount`
4. Enter reason: "Cash count variance"
5. Click **Confirm**
6. Session closes

**If Large Variance (> 5,000 RWF):**
1. Contact your **Manager**
2. Manager investigates transaction log
3. Manager may need to:
   - Void an erroneous transaction
   - Add missing transaction record
   - Override variance with approval
4. Try closing again

---

## Invoice & Accounting Issues

### Invoice Shows Wrong Tax Breakdown

**Symptoms:**
- Total A/B/C/D amounts don't match items
- Tax rates shown incorrectly
- Discrepancy with what's on receipt

**Cause:**
- Line items assigned wrong tax code
- Tax rates not mapped to EBM types
- Product tax type changed after creating invoice

**Solution:**

**Step 1: Check Each Line Item**
1. Open the invoice
2. For each line:
   - Check **Product** has correct **EBM Tax Type**
   - Check **Unit Price** is correct
   - Check **Quantity** is correct
3. If any are wrong:
   - Edit line
   - Fix the issue
   - Click **Save**
   - Totals recalculate

**Step 2: Verify Tax Mapping**
1. Go to **Accounting → Configuration → Taxes**
2. Check each tax has **EBM Tax Type** set:
   - VAT 18% → EBM Type B
   - VAT 0% → EBM Type A/C
3. If missing:
   - Edit tax
   - Set **EBM Tax Type**
   - Click **Save**

**Step 3: Recalculate Invoice**
1. Open invoice
2. Click **Recalculate Taxes**
3. Check totals now correct
4. If still wrong → check product configurations

---

### Import Processing Error

**Symptoms:**
- Can't create invoice from RRA import
- Error: "Cannot match supplier" or "Invalid data"
- Import stuck in queue

**Cause:**
- Supplier doesn't exist in Odoo
- Product codes don't match
- RRA data is malformed

**Solution:**

**Step 1: Verify Supplier Exists**
1. Go to **Accounting → Vendors**
2. Search for the supplier name from import
3. If not found:
   - Click **New**
   - Enter supplier name
   - Set **TIN** (if known)
   - Click **Save**
4. Go back to import
5. Try creating invoice again

**Step 2: Verify Products Exist**
1. Go to **Inventory → Products**
2. For each product in import:
   - Search by product code from import
   - If not found:
     - Click **New**
     - Enter product name
     - Enter product code
     - Set **EBM Tax Type**
     - Click **Save**
3. Go back to import
4. Try creating invoice again

**Step 3: If Still Fails**
1. Go to **Settings → EBM → Import Inbox**
2. Click the failed import
3. Click **View Details** to see error
4. Contact support with error message

---

### Purchase Code Rejected

**Symptoms:**
- POS shows a sticky red notification: `[881] Purchase Code is mandatory` or
  `[882] Purchase Code is invalid (not found on RRA)`
- B2B sale doesn't complete
- Dialog reappears with an **empty field** on the next payment attempt

**Error codes:**

| Code | Meaning |
|------|---------|
| 881 | Purchase code is mandatory (B2B customer, no code entered) |
| 882 | Purchase code is invalid / not found on RRA |
| 883 | Purchase code already used / expired |
| 884 | Purchase code mismatch |

**What happens automatically:**
When RRA rejects a purchase code (any 88x error), the system:
1. Shows the exact RRA error in a red sticky notification
2. **Clears the bad code** from the order so the next attempt starts with an empty field
3. Marks the queue item as permanently failed (no auto-retry — retrying the same bad code
   would never succeed)

**Step 1: Read the exact error shown**
- `[881]` → no code was entered (enforcement is on, B2B customer detected)
- `[882]` → the code you entered doesn't exist in RRA's system
- `[883/884]` → code is expired or linked to a different buyer

**Step 2: Verify the code with the customer**
- Ask customer for their **current RRA Purchase Code** (exactly 6 characters)
- Verify it hasn't been used up or expired
- Confirm it belongs to their business TIN

**Step 3: Retry the payment**
1. Tap **Validate** again on the POS
2. The purchase code dialog appears with an **empty field**
3. Enter the correct code
4. Tap **Confirm**
5. Sale processes if the code is valid

**If code is still rejected:**
- [ ] Verify code is exactly 6 alphanumeric characters (no spaces or dashes)
- [ ] Contact RRA to confirm the code is active for the customer's TIN
- [ ] Ask customer for an updated/replacement code

---

## Queue & Sync Issues

### Stock Movement Dead with Error 910: "custTin: Must be a valid TIN"

**Symptoms:**
- Queue item `SyntheticIO:...` shows status "Dead" with error
  `[910] ... 'custTin': Must be a valid TIN. rejected value: '07...'`
- The sale itself was signed fine (receipt printed)
- Stock on the RRA back office drifts / goes negative for the sold products

**Cause:**
- A phone number (10 digits) was saved in the customer's **TIN** field instead of the
  **Phone** field. The sale tolerates this; the stock movement submission does not.
- Since v3.1.28 this is prevented twice over: the TIN field rejects anything that is not
  exactly 9 digits, and stock submissions omit `custTin` unless it is a valid TIN. If you
  see this error on v3.1.28+, the module is outdated on this database — upgrade first.

**Solution:**
1. Open the customer (Contacts): move the phone number from **TIN** to **Phone**, clear TIN.
2. Open the dead queue item, check its payload no longer has the bad `custTin`, and **Retry**.
3. After it signs, verify the product's RRA stock: the movement and a corrected stock master
   are sent automatically on success.
4. If several items died over multiple days, the RRA-side ledger may need reconciliation —
   see `scripts/opening_stock_declaration.py` and Decision 31 in DEVELOPMENT_JOURNEY.md.

---

### RRA Back Office Shows Negative Stock but Odoo Stock Is Correct

**Symptoms:**
- Portal (Stock Management → Stock by item / Opening-Closing stock) shows negative quantities
- Odoo on-hand and the product's "Qty RRA" both look right

**Cause:**
- The portal's stock report is built **only from reported movements** (`saveStockItems`).
  `saveStockMaster` snapshots do not feed it. If the branch never reported stock-INs
  (e.g. inventory loaded before EBM go-live), every sale pushes the ledger further negative.

**Solution:**
- Declare opening stock through the device channel (adjustment-IN per product,
  `qty = Odoo on-hand − RRA ledger balance`). Use `scripts/opening_stock_declaration.py`
  with a fresh portal stock export — do **not** enter these through the portal's Stock
  Adjustment form (its adjustments sync down to the device, which this module does not
  consume; see Decision 31 in DEVELOPMENT_JOURNEY.md).
- Going forward, report replenishments as receipts/transfers so INs flow continuously.

---

### Queue Shows "Processing" for Hours

**Symptoms:**
- Queue item stuck on "Processing" status
- Hasn't changed for 30+ minutes
- No receipt signed

**Cause:**
- Network connection lost mid-processing
- VSDC server timeout
- Database lock

**Solution:**

**Step 1: Check Queue Status**
1. Go to **Settings → RRA EBM Connector → Queue**
2. Find the stuck item (status: "Processing")
3. Check **Last Update**: Should be recent

**Step 2: Retry the Item**
1. Click on queue item
2. Click **Retry**
3. Wait 10 seconds
4. Status should change to either:
   - ✅ "Signed" (green) - Success
   - 🔴 "Error" (red) - Failed, see error message

**Step 3: If Still Stuck**
1. Go to **Settings → RRA EBM Connector → Sync**
2. Click **Sync All Processing**
3. Wait 30-60 seconds
4. Items should either finish or show error

**Step 4: If Still Stuck After Sync**
1. Contact your Manager
2. Manager may need to:
   - Restart Odoo server
   - Check database logs
   - Contact RRA support

---

### Batch Sync Didn't Process All Items

**Symptoms:**
- "Sync All Pending" button was clicked
- Only some items signed
- Others still show "Pending"

**Cause:**
- Sync timed out before finishing
- Network interrupted mid-sync
- Too many items (sync is rate-limited)

**Solution:**

**Step 1: Check Network**
- Is internet connection stable?
- Is VSDC online?
- Try **Test Connection** first

**Step 2: Retry Sync**
1. Go to **Settings → RRA EBM Connector → Sync**
2. Click **Sync All Pending** again
3. Wait 60 seconds (don't interrupt)
4. Check if more items signed

**Step 3: Sync in Batches (If Many Items)**
1. Go to **Settings → RRA EBM Connector → Queue**
2. Click first failed item
3. Click **Retry**
4. Wait 10 seconds
5. Repeat for next item
6. (This is slower but more reliable with unstable connection)

---

## Permission & Access Issues

### User Can't Access EBM Features

**Symptoms:**
- Menu options grayed out
- "Access Denied" error
- Can't see certain screens/buttons

**Cause:**
- User not assigned correct group/role
- Permission rules not configured
- User doesn't have employee record

**Solution:**

**Step 1: Check User Groups**
1. Go to **Settings → Users & Companies → Users**
2. Select the user
3. Check **Groups** section
4. Depending on role, user should have:

**Cashier:**
- ✓ Point of Sale User
- ✓ EBM Cashier

**Manager:**
- ✓ Point of Sale Manager
- ✓ EBM Manager
- ✓ Accounting Manager (if invoice access needed)

**Accountant:**
- ✓ Accounting User
- ✓ EBM Accountant

5. If missing, check the group
6. Click **Save**

**Step 2: Verify Employee Record**
1. Go to **Employees**
2. Find employee linked to user
3. Check **POS Role**: Must be set to Cashier/Manager/Waiter
4. If not set:
   - Edit employee
   - Set **POS Role**
   - Click **Save**

**Step 3: Log User Out & Back In**
1. User logs out of Odoo
2. User logs back in
3. Groups/permissions refresh
4. Features should now be accessible

---

### Row-Level Access Error

**Symptoms:**
- "You don't have access to this record"
- User can't see their own orders/invoices
- Permission error on read/write

**Cause:**
- Row-level access rules too restrictive
- User's company doesn't match record company
- Record ownership not properly set

**Solution:**

**Step 1: Check Record Company**
1. Open the record (order, invoice, etc.)
2. Check **Company** field
3. Verify it matches **user's company**
4. If different:
   - Change company to match user's company
   - Click **Save**

**Step 2: Check Access Rules**
1. Go to **Settings → Security → Access Rights**
2. Look for rule affecting the model (POS Order, Invoice, etc.)
3. Check **Scope**: "Own records only" or "All records"
4. If "Own records only":
   - User can only access records they created
   - Ask user who created the record
   - Or ask manager to change access rule

**Step 3: As Manager, Override Access**
1. Go to **Settings → Security → Access Rights**
2. Find the rule
3. Click to edit
4. Change **Scope**: "All records"
5. Click **Save**
6. Now all users can access

---

## System & Database Issues

### Database Migration Failed

**Symptoms:**
- Error during module installation/upgrade
- "Migration failed" message
- Module stuck in "To Upgrade" state

**Solution:**

**Step 1: Check Error Log**
1. Go to **Settings → Logs**
2. Find entry about migration
3. Note the exact error message

**Step 2: Restart Odoo & Retry**
```bash
sudo systemctl restart odoo
# Wait 30 seconds

# Then in Odoo:
# Apps → RRA EBM Connector → [Upgrade or Install]
```

**Step 3: If Still Fails**
- Contact your IT administrator
- Share error log from Step 1
- May need to:
  - Restore database from backup
  - Manually run migrations
  - Reinstall module from scratch

---

### Module Installation Stuck

**Symptoms:**
- "Installing..." message doesn't complete
- Spinning wheel for 30+ minutes
- Browser hangs

**Solution:**

**Step 1: Wait Longer**
- Initial installation can take 5-10 minutes
- Very large databases may take 30 minutes
- Wait at least 15 minutes before interrupting

**Step 2: Check Server Logs**
```bash
tail -f /var/log/odoo/odoo.log
# Look for errors or "Installation complete"
```

**Step 3: If Still Stuck**
1. Open another browser tab
2. Go to **Settings → Logs**
3. Look for installation errors
4. If found, try again after fixing issue

**Step 4: Force Reinstall (Last Resort)**
1. Go to **Apps**
2. Find RRA EBM Connector
3. Click **Uninstall**
4. Confirm
5. Wait for uninstall to complete
6. Click **Install** again
7. Wait patiently

---

## When to Contact Support

**Contact support@iconsult.rw if:**
- [ ] You've tried all solutions above
- [ ] Error persists after 2-3 attempts
- [ ] Issue blocks all transactions
- [ ] Multiple users experiencing same issue
- [ ] Database needs recovery

**Provide:**
- Error message (exact text)
- Screenshots
- Steps you already tried
- Your username
- Date/time issue occurred
- How many users affected

**Contact RRA Support for:**
- VSDC connection issues
- License/activation issues
- RRA-specific error codes
- Integration questions

---

## Emergency Recovery

### System Locked (License Expired)

**Temporary Access:**
1. Contact license@iconsult.rw
2. Request **emergency temporary key**
3. Renew full license immediately

### Data Loss

**If Transactions Missing:**
1. Don't process new transactions
2. Check **Settings → EBM → Queue**
3. Check **Settings → EBM → Sync**
4. Restore from backup if needed
5. Contact support with exact date/time of loss

### Complete Failure

**If POS completely down:**
1. Continue taking orders manually
2. Process through backup system
3. Sync to Odoo when system recovers
4. Contact support immediately


---

## Receipt & Calculation Issues

### Receipt Shows Wrong Totals (Missing Decimals)

**Problem:**
```
Item line:     3.0x  24,353,426,773.96      73,060,280,321.88 B
TOTAL:                                      73,060,280,322.00 ❌
TOTAL B-18%:                                73,060,280,322.00 ❌
```

Item line shows `.88` but TOTAL shows `.00`

**Root Cause:**
Currency **Decimal Places** is set to **0** instead of **2**. This causes Odoo to round all prices to integers.

**Solution:**

1. Go to **Accounting → Configuration → Currencies**
2. Select **RWF (Rwandan Franc)**
3. In **PRICE ACCURACY** section, change:
   - **Decimal Places**: from `0` → to `2`
4. Click **Save**
5. Recreate the invoice
6. Receipt will now show correct decimals

**Why This Happens:**
- Odoo stores prices rounded to the nearest unit specified by Decimal Places
- 0 decimal places = round to nearest Franc
- 2 decimal places = preserve cents/santiimes

---

### Import/Purchase Fetch Returns Empty Results (No New Items)

**Problem:**
```
[EBM] Fetching imports with lastReqDt: 20260602111500
[EBM] RRA Response: resultCd=001, data=null
[EBM] Found 0 import items in response
```

**Root Cause:**
The `lastReqDt` (last request date) is set to a future time or an old time where no imports exist. RRA only returns imports AFTER the specified date.

**Solution:**

1. **Check Company Settings:**
   - Go to **Settings → Companies**
   - Select your company
   - Look for **EBM → Last Import Fetch** field
   - Note the date/time shown

2. **Reset the Date (if needed):**
   - Click **Last Import Fetch** field
   - Clear it or set to a past date (e.g., today at 00:00)
   - Click **Save**

3. **Fetch Again:**
   - Go to **RRA EBM → Import Inbox**
   - Click **Fetch Imports from RRA**
   - Check if new items appear

**Important:**
- `lastReqDt` must be in **Rwanda local time** (UTC+2)
- Must be **precise to seconds** (format: YYYYMMDDHHMMSS)
- Only imports **created after** this timestamp will be returned

---

## RRA API Issues

### Error 910: Request Parameter Error (ocrnDt or custTin)

**Error Message:**
```
EBM error [910]: Request parameter error: Validation error for fields:
[ 'ocrnDt': Must be a valid date in yyyyMMdd format.
  'custTin': Must be a valid TIN. ]
```

**Root Cause:**
- **ocrnDt**: Being sent with time (e.g., `20260603154257` instead of `20260603`)
- **custTin**: Being sent as empty string `""` instead of null or valid TIN

**Solution:**

This is typically a system configuration issue. If you see this:

1. **For ocrnDt issues**: Check stock movement dates (should be date-only, not datetime)
2. **For custTin issues**: Ensure customer TIN is either:
   - Valid 9-digit number, OR
   - Phone number (auto-extracted), OR
   - NULL (for walk-in customers)

Contact your system admin if this persists.

---

### Error 902: Device Already Initialized

**Error Message:**
```
Device is already initialized with RRA.

Message: This device is installed

Action: Verify that your MRC No matches what RRA has registered.
If different, contact RRA to un-initialize or use a new device serial.
```

**What This Means:**
- Your VSDC device (by serial number) is already registered with RRA
- You cannot re-initialize the same device with a different MRC number
- The MRC is permanently tied to that device serial + TIN combination

**Why This Happens:**
1. You already initialized this device with RRA before
2. RRA assigned an MRC number (e.g., `STR00000060`)
3. You try to initialize again (either with same or different MRC)
4. RRA rejects it because device is already installed

**How to Fix:**

**Option A: Accept the Original MRC (Recommended)**
1. Go to **Settings → Companies**
2. Check **MRC No** field — this is what RRA has registered
3. Leave it as is
4. Don't try to initialize again
5. Everything works now ✅

**Option B: Use a Different Device**
1. Get a new VSDC device with a **different Serial Number** from RRA
2. Go to **Settings → Companies**
3. Change **Device Serial** to the new one
4. Clear **MRC No** field
5. Click **Save**
6. Try **Initialize** again
7. RRA will assign a new MRC for this device ✅

**Option C: Contact RRA**
- Ask RRA to **un-initialize** the old device
- Then you can initialize again (usually requires device return)

**Important:** Odoo **automatically prevents overwriting** the MRC when error 902 occurs, so your existing configuration stays consistent with RRA. This is by design!

---

## Stock Reporting Issues (v3.1.0+)

### StockMaster Always Reports the Same Remaining Quantity

**Symptom:** Every `saveStockMaster` payload sent to VSDC has an identical `rsdQty` — consecutive
sales don't decrement it.

**Root Cause (pre-3.1.0):** `rsdQty` was read from `stock.quant` (`product.qty_available`). Since
synthetic Stock IO fires at invoice/POS confirmation — before the physical delivery — `stock.quant`
hasn't changed.

**Status:** Fixed in v3.1.0 with the `ebm_rsd_qty` shadow quantity. If you are still seeing this:

1. **Verify you are on v3.1.0+**: Go to **Settings → Apps**, search for "Pellucid EBM Connector",
   check the version shown.

2. **Check that `ebm_rsd_qty` is being set**: Go to **Pellucid EBM → Stock → Products**. The
   **Qty (RRA)** column shows `—` (with a yellow row tint) for products where no Stock IO has been
   confirmed yet — this is expected for newly added or rarely-sold products. Process one sale and
   confirm it through VSDC to initialize the shadow qty. You can also open the product form,
   click the **EBM** tab, and check **EBM Remaining Qty** and **EBM Qty Initialized**.

3. **Check for dead queue items**: A stuck or dead `stock_io` queue item prevents the shadow qty
   update. Open **EBM → Queue**, filter by status `Failed (dead)` and operation `Stock Movement`.
   Retry any dead items.

---

### Refund Reason Dialog Doesn't Appear (or Appears Too Late)

**Symptom:** When processing a POS refund, the Refund Reason selector isn't shown when tapping
Validate. The first attempt goes through without a reason, fails, and only on the second attempt
does the dialog appear.

**Root Cause (pre-3.1.0):** The dialog was triggered inside `afterOrderValidation`, which runs
after `super.afterOrderValidation()` has already navigated the UI to the receipt screen. The dialog
appeared over the receipt screen and was either obscured or interactive too late.

**Status:** Fixed in v3.1.0 — the dialog now fires in `validateOrder` before any commit.

**If still occurring after upgrade:**

1. **Clear POS browser cache**: The POS JavaScript bundle is cached aggressively. Hold **Shift**
   and click **Reload** in the POS browser tab, or open DevTools → Application → Clear Storage.

2. **Confirm the POS module is updated**: Restart the Odoo service and re-open the POS session
   to force a fresh asset bundle.

3. **Check order amount**: The refund reason gate only fires when `order.amount_total < 0`.
   If the total is exactly 0 (e.g., a fully discounted return), the order is not classified as
   a refund and no reason is collected.

---

### EBM Stock Movements Tab Not Visible on POS Order

**Symptom:** A POS order exists but the "EBM Stock Movements" tab and "EBM Stock" button are
missing from its backend form.

**Cause:** The tab and button are hidden when `ebm_stock_line_count == 0`. This happens when:

- The order has no storable products (services only — no physical stock to track).
- The order was created before v3.1.0 — historical orders don't have backfilled `ebm.stock.line`
  records.
- The `stock_io` queue item for this order is still pending (records are created at enqueue time,
  so if enqueue itself failed the tab won't appear).

**Check:**
1. Open the POS order in the backend.
2. Go to **EBM → Submission Queue**, filter by `pos_order_id` = this order.
3. If you find a `stock_io` queue item with status `pending` or `dead`, process or retry it.
4. Refresh the POS order page — the tab should now appear.

---

### Unmatched Stock Moves Count Is Growing

**Symptom:** The **Unmatched Stock Moves** KPI on the EBM dashboard is increasing and not
decreasing over time.

**What this means:** Confirmed Stock IOs exist for invoice-sourced orders where no validated
delivery picking is linked. RRA's ledger shows goods as moved; Odoo's warehouse hasn't confirmed
physical shipment.

**Normal vs. Problematic:**

| Situation | Normal? |
|---|---|
| Invoices raised before delivery in the same week | ✅ Normal — deliveries pending |
| Count increases but deliveries are being validated | ✅ Normal — link may lag by one cron cycle |
| Count stays high for weeks with no change | ⚠️ Investigate |
| Count keeps growing even for delivered orders | ❌ Problem |

**To investigate:**
1. Click **Unmatched Stock Moves** on the dashboard to open the filtered list.
2. Sort by **Date** ascending — oldest unmatched records are the problem ones.
3. For each record, check **Sale Order** → **Delivery** — is the picking validated (`Done`)?
4. If the picking is done but `picking_id` on the stock line is still empty, the auto-link hook
   may have been skipped. You can manually set `picking_id` on the `ebm.stock.line` record via
   the form view.

---

### Stock Divergence — EBM Qty ≠ Actual Qty

**Symptom:** The **Stock Divergences** table on the dashboard lists products where
`ebm_rsd_qty ≠ qty_available`.

**This is expected in normal operations.** Divergence means:
- Sales invoices are ahead of physical deliveries (EBM qty lower than actual).
- Or stock adjustments were made in Odoo without a corresponding EBM Stock IO.

**When to act:**

1. **Positive diff (actual > EBM):** A stock receipt or adjustment increased physical stock but
   no corresponding incoming Stock IO (`sarTyCd 01/02/03`) was sent to RRA. Check if an import
   or purchase confirmation was processed through EBM.

2. **Negative diff (EBM > actual):** More was reported to RRA as sold/moved than actually left
   the warehouse. This can happen if:
   - A sale was invoiced and reported to EBM, but the delivery was then cancelled without a
     corresponding credit note / return.
   - Create a credit note to reverse the invoice — this triggers a return Stock IO (`sarTyCd 03`)
     and corrects the EBM ledger.

3. **Divergence on a product that has never been sold since v3.1.0 upgrade:** The shadow quantity
   was seeded at the wrong time. You can correct it by opening the product → EBM tab → manually
   editing **EBM Remaining Qty** to match `qty_available`. The next confirmed Stock IO will use
   this corrected value as its base.

---

### Stock IO Not Submitted to RRA After Receipt Validation

**Symptom:** I validated a stock receipt, but no Stock IO appears in the EBM Queue, and RRA
doesn't see the movement.

**Root Cause:** The receipt was created **outside the RRA inbox workflow** — it has no
`ebm_purchase_inbox_id` or `ebm_import_inbox_id` link, so Stock IO submission is gated/skipped.

**When this is correct (expected behavior):**
- You created a receipt for an informal supplier (street vendor, non-EBM retailer)
- You created a manual stock adjustment or internal transfer
- You recorded stock received from a non-formal source

Physical stock updated in Odoo ✓. No VSDC submission ✓. **This is intentional.**

**When this is a problem:**
- You intended to receive from an **RRA-registered supplier** but created the receipt manually
  instead of using the receive wizard from the inbox

**Fix:**
1. Go to **Pellucid EBM → Purchases → Purchase Inbox** (or Import Inbox)
2. Find the supplier's invoice/declaration
3. Click **Receive into Stock** → follow the wizard
4. The wizard will create a properly linked picking
5. Upon validation, Stock IO will fire automatically

---

### Stock IO Fires Immediately But I See It in "Pending" in the Queue

**Symptom:** I validated a receipt, and the Stock IO shows `status=pending` in the EBM Queue,
but the VSDC receipt number is already filled in.

**Expected behavior:** Yes, this is normal in v3.1.2+:

1. Receipt validated → Stock IO enqueued and `_try_dispatch_now()` fires
2. If VSDC responds successfully → queue item is marked `sent`, VSDC receipt number populated
3. If VSDC is offline/timeout → `_try_dispatch_now()` fails, queue item reverts to `pending`,
   cron retries

So you might see `pending` + receipt number when:
- VSDC confirmed but network error prevented the queue status update
- Or the second VSDC call (saveStockMaster) timed out after the first succeeded

Check **EBM Queue** for the item — if `status=sent` and receipt number is present, VSDC accepted
it. If `status=pending` but receipt number is present, it's a partial success; cron will retry.

---
