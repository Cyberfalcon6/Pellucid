# Configuration Guide

Complete setup and configuration instructions for the RRA EBM Connector system and user roles.

---

## ⚙️ Company-Level Configuration

### EBM Initialization

After module installation, configure EBM for your company:

1. Go to **Settings → Companies**
2. Select your company
3. Scroll to **RRA EBM Connector** section
4. Fill in fields:

| Field | Required | Example | Notes |
|-------|----------|---------|-------|
| **TIN** | ✓ | `999969260` | 9-digit Tax ID from RRA |
| **VSDC URL** | ✓ | `https://vsdc.rra.gov.rw` | The path to where you hosted your tomcat |
| **Device Serial** | ✓ | `SDC001000059` | VSDC device serial number |
| **Branch ID** | ✓ | `00` | Main branch (00), or branch code |
| **Environment** | ✓ | `Testing` | Testing or Production |
| **Price Type** | ✓ | `Inclusive` | Inclusive or Exclusive tax |
| **VAT Registered** | ✓ | ☑ | Check if VAT-registered entity |

5. Click **Save**
6. Wait for **Heartbeat** to show "Online" (green)

**Verification:**
```
✅ EBM Status: Active
✅ VSDC Connection: Online
✅ Device Serial: SDC001000059
✅ Last Heartbeat: [recent timestamp]
```

---

## 🏢 Company & Currency Settings

### Currency Setup ⚠️ CRITICAL

**Currency decimal places MUST be set to 2 or higher for accurate price handling.**

Without proper decimal places, Odoo rounds prices to integers, causing receipt discrepancies (e.g., 73,060,280,321.88 stored as 73,060,280,322):

1. Go to **Accounting → Configuration → Currencies**
2. Select **RWF (Rwandan Franc)**
3. Scroll to **PRICE ACCURACY** section
4. Set **Decimal Places** to **2** (minimum)
5. Click **Save**

**Verification:**
```
Decimal Places: 2  ✅
Rounding Factor: 1.000000
Currency Unit: Franc
Currency Subunit: Santime
```

❌ **DO NOT use 0 decimal places** — this causes all prices to round to integers, breaking receipt calculations.

### MRC Number (Machine Registration Certificate)

The **MRC No** field stores your device's registration number assigned by RRA:

- **What it is**: Unique identifier for your VSDC device registration (exactly 11 characters)
- **Format**: 11 alphanumeric characters (e.g., `STR00000060`)
- **Who assigns it**: RRA (during initialization)
- **Can you change it**: NO — it's permanent for that device serial
- **What happens if you change it in Odoo**: RRA will reject it and return error 902
- **Validation**: System enforces exactly 11 characters (frontend and backend)

**During Initialization:**
1. Odoo sends device serial to RRA
2. RRA returns MRC number (e.g., `STR00000060`)
3. Odoo stores it in the **MRC No** field
4. If you try to re-initialize with a different MRC, RRA returns error 902

**If you see error 902:**
- DO NOT try to change the MRC
- Either accept the original MRC or get a new device
- See TROUBLESHOOTING → Error 902 for solutions

---

### Purchase Code (Business Customers Only)

**RRA requires a 6-character purchase code for B2B sales (business customers).**

The system automatically:
- **For Business Customers** (is_company=✓): Shows a wizard to enter purchase code
- **For Individual Customers** (is_company=blank): No purchase code required

**How it works:**
1. Create a sale with a **Business Customer** (marked as Company in Odoo)
2. Confirm the sale → **Purchase Code wizard** appears
3. Enter or let system auto-generate a 6-character code (e.g., `PO1234`)
4. Code is sent to RRA with the receipt

**Format:** Exactly 6 characters (alphanumeric, auto-padded with zeros if needed)

---

### Tax Calculation Mode

Configure how prices include/exclude tax:

1. Go to **Accounting → Configuration → Settings**
2. Look for **RRA EBM Connector → Price Type**
3. Select:
   - **Inclusive**: Prices shown include tax (most common in Rwanda)
   - **Exclusive**: Prices shown before tax is added

**Impact:**
- **Inclusive**: 30,000 RWF includes 18% tax = 25,424.24 taxable + 4,575.76 tax
- **Exclusive**: 30,000 RWF + 18% tax = 30,000 taxable + 5,400 tax

---

## 👥 User Roles & Permissions

### Role-Based Access Control

Assign roles to users to control what they can do:

#### Cashier Role
**Permissions:**
- Process sales in POS
- Print receipts
- Limited refund capability
- View session reports

**Setup:**
1. Go to **Settings → Users & Companies → Users**
2. Select user
3. In **Groups**, check:
   - ✓ Point of Sale User
   - ✓ EBM Cashier
4. Click **Save**

#### Waiter/Waitress Role
**Permissions:**
- Take orders in POS
- Cannot process payments
- Cannot print receipts
- Cannot close sessions

**Setup:**
1. Go to **Settings → Users & Companies → Users**
2. Select user
3. In **Groups**, check:
   - ✓ Point of Sale User
   - ✓ EBM Waiter
4. Click **Save**

#### Manager Role
**Permissions:**
- Full POS access (all operations)
- Approve/deny refunds
- Close sessions
- View EBM dashboard
- Access license management

**Setup:**
1. Go to **Settings → Users & Companies → Users**
2. Select user
3. In **Groups**, check:
   - ✓ Point of Sale Manager
   - ✓ EBM Manager
   - ✓ Accounting Manager (for invoice access)
4. Click **Save**

#### Accountant Role
**Permissions:**
- Create/edit invoices
- Process imports/purchases
- View reports
- Cannot access POS

**Setup:**
1. Go to **Settings → Users & Companies → Users**
2. Select user
3. In **Groups**, check:
   - ✓ Accounting User
   - ✓ EBM Accountant
4. Click **Save**

### Employee Configuration (CRITICAL)

**Every user who needs to use POS MUST have an Employee record with pos_role assigned.**

Without this, users will see an error when trying to open POS.

#### Step 1: Create Employee Record

1. Go to **Employees**
2. Click **New**
3. Fill in:
   - **Name**: Employee's full name
   - **User**: Link to the Odoo user (search and select)
   - **Department**: (optional)
4. Scroll down to **POS Configuration** section
5. Set **POS Role** to one of:
   - **Cashier** — Process sales and payments
   - **Waiter/Waitress** — Take orders, print pre-receipts
   - **Manager** — Full access including refunds
6. Click **Save**

#### Step 2: Verify User Can Log Into POS

1. Ask the user to log out
2. User logs back in
3. User opens Point of Sale
4. POS should now load without error

#### Troubleshooting

**If user still sees error:**

1. Go back to **Employees**
2. Find the employee record
3. Verify:
   - [ ] **User** field is set to the correct user
   - [ ] **POS Role** is selected (not blank)
4. Click **Save** again
5. User logs out and back in

**If employee record doesn't exist:**

The system will show: *"User '[name]' does not have an Employee record"*

**Fix:**
1. Create new employee record (see Step 1 above)
2. Make sure to link **User** field
3. Assign **POS Role**
4. Click **Save**

**Bulk Setup for Multiple Users:**

For companies with many POS users, use this process:

1. Go to **Employees**
2. For each POS user:
   - [ ] Create employee record
   - [ ] Set **User** to their account
   - [ ] Set **POS Role** (usually all Cashiers unless they're managers)
   - [ ] Save
3. Verify each user can log into POS

**Note:** This is a company-level requirement. Admins must complete this before POS can be used by any regular user.

---

## 💳 Payment Methods

### Setting Up Payment Methods

Payment methods determine how sales are recorded:

1. Go to **Point of Sale → Configuration → Payment Methods**
2. Create new or edit existing:

| Field | Example | Notes |
|-------|---------|-------|
| **Name** | Cash | Display name |
| **Journal** | Cash Journal | Accounting journal |
| **EBM Payment Type** | CASH | CASH, CARD, MOBILE |
| **Active** | ✓ | Enable/disable method |

**Payment Types:**
- **CASH** — Physical currency
- **CARD** — Credit/debit card
- **MOBILE** — Mobile money (MTN, Airtel)
- **CHEQUE** — Bank cheque
- **BANK** — Bank transfer

3. Click **Save**

### Linking to Accounting

Each payment method must link to a journal:

1. Go to **Accounting → Configuration → Journals**
2. For each payment method journal:
   - Set **Journal Type** to "Cash" or "Bank"
   - Set **Accounting Accounts** (Cash in / Cash out)
   - Enable **EBM Tracking** ✓
3. Click **Save**

---

## 📦 Product Configuration

### Tax Type Assignment

Each product must have an EBM tax type:

1. Go to **Inventory → Products**
2. Select or create product
3. Scroll to **RRA EBM Connector** section
4. Set **EBM Tax Type**:

| Type | Rate | Use Case |
|------|------|----------|
| **A (Exempt)** | 0% | Medicine, books, exports |
| **B** | 18% | Most goods & services |
| **C** | 0% | Government services |
| **D** | Other | Special rates (rare) |

5. If "Other (D)", enter **Tax Rate**: (e.g., 5)
6. Click **Save**

### Tax Rate Mapping

Configure tax rates in accounting settings:

1. Go to **Accounting → Configuration → Taxes**
2. Verify these exist:
   - **VAT 18%** → links to Tax Type B
   - **VAT 0%** → links to Tax Type A/C
   - **VAT Other** → links to Tax Type D
3. Each should have:
   - **EBM Tax Type** set correctly
   - **Active** ✓
   - **Scope**: Sales / Purchase

---

## 📍 Stock Management Settings

### Stock Locations

Configure stock locations for SAR (Stock Adjustment Record) reporting:

1. Go to **Inventory → Configuration → Locations**
2. For each location, set:
   - **Name**: e.g., "Main Warehouse"
   - **Location Type**: Physical Location
   - **Logical Location**: Warehouse
   - **Is a Scrap Location**: ✓ (only for scrap)
3. Click **Save**

### Stock Adjustment Configuration

When adjusting stock, system auto-reports to EBM:

1. Go to **Inventory → Adjustments**
2. Create new adjustment:
   - Select **Location** (must be configured)
   - Add **Product Lines**
   - Enter **New Quantity**
3. Click **Validate**

**Auto-Recorded in EBM:**
- ✅ Product code & name
- ✅ Quantity difference
- ✅ Reason (adjustment type)
- ✅ Timestamp
- ✅ User who created

---

## 🏪 Point of Sale Configuration

### Register/Terminal Setup

Create POS registers (terminals):

1. Go to **Point of Sale → Configuration → Point of Sale**
2. Create new or edit existing:

| Field | Example | Notes |
|-------|---------|-------|
| **Name** | Register 1 | Display name |
| **Journal Entries** | Sales Journal | Where to record |
| **Company** | Your Company | Must match EBM company |
| **Payment Methods** | [Cash, Card] | Available payment options |
| **Printer** | Thermal Printer 1 | Receipt printer |
| **Default Customer** | POS Customer | Walk-in customer |

3. Click **Save**

### Receipt Configuration

Customize receipt appearance:

1. Go to **Point of Sale → Configuration → Point of Sale**
2. Select register
3. Scroll to **RRA EBM Connector** section:

| Field | Example | Notes |
|-------|---------|-------|
| **Receipt Header** | "Welcome to [Company]" | Custom header text |
| **Receipt Footer** | "Thank you!" | Custom footer text |
| **Receipt Format** | 80mm | Thermal: 80mm or 58mm; Invoice: A4 |
| **Show Tax Breakdown** | ✓ | Display A/B/C/D breakdown |
| **Show Receipt Number** | ✓ | Display receipt/receipt count |

4. Click **Save**

---

## 🔐 Import/Purchase Inbox Configuration

### Auto-Sync Settings

Configure automatic fetching from RRA:

1. Go to **Settings → EBM → Import Inbox**
2. Set **Auto-Sync Frequency**:
   - Daily
   - Weekly
   - Manual only
3. Set **Last Fetch Date** (if known)
4. Click **Save**

### Purchase Code Management

Validate B2B customer purchase codes:

1. Go to **Settings → EBM → Purchase Codes**
2. View list of valid codes
3. Add new code:
   - **Code**: 6-character code from RRA
   - **Supplier**: Business name
   - **Valid Until**: Expiry date
4. Click **Save**

---

## 🔑 License Management

### License Activation

Your system requires a valid license:

1. Go to **Settings → RRA EBM Connector → License**
2. Click **Activate License**
3. Paste your **License Key**
4. Set **Renewal Date** (e.g., 365 days from today)
5. Click **Activate**

**Expected:**
```
✅ License Status: Active
✅ Valid Until: 2027-06-02
✅ Days Remaining: 365
```

### License Renewal

Before license expires:

1. Go to **Settings → RRA EBM Connector → License**
2. Click **Renew License**
3. Enter new **License Key**
4. Click **Confirm**

**Warning:** System locks when license expires. Renew at least 7 days before expiry.

---

## 📊 Reporting Configuration

### Daily Report Schedule

Auto-generate daily reports:

1. Go to **Settings → RRA EBM Connector → Reports**
2. Set **Daily Report Time**: e.g., 23:59 (11:59 PM)
3. Set **Report Recipients**: [email addresses]
4. Set **Report Format**: PDF or Excel
5. Click **Save**

### Report Types

| Report | When Generated | Contains |
|--------|---|---|
| **Daily EBM Report** | Every 23:59 | Today's totals by tax type |
| **PLU Report** | Manual request | Product-level sales data |
| **Closing Stock** | Monthly | Month-end inventory snapshot |
| **Journal Report** | On-demand | Full transaction journal |

---

## 🌐 VSDC & Network Configuration

### VSDC Connection Test

Verify VSDC connectivity:

1. Go to **Settings → RRA EBM Connector → Connection**
2. Click **Test Connection**
3. Check result:

**Success:**
```
✅ Connection: Online
✅ Response Time: 125ms
✅ Device Serial: SDC001000059
```

**Failure:**
```
❌ Connection Failed
⚠️ Check: firewall, proxy, VSDC URL, internet
```

### Proxy Configuration (if needed)

If behind a proxy:

1. Go to **Settings → RRA EBM Connector → Network**
2. Set **Proxy URL**: e.g., `http://proxy.company.com:8080`
3. Set **Proxy Username**: (if required)
4. Set **Proxy Password**: (if required)
5. Click **Test Connection**
6. Save if successful

---

## 📋 Access Rules & Security

### Row-Level Access Control

Restrict users from seeing other users' data:

1. Go to **Settings → Security → Access Rights**
2. For each model (POS Order, Invoice, etc.):
   - Set **Group**: Which users can access
   - Set **Scope**: All records OR Own records only
3. Click **Save**

**Example:**
- Cashier can only see their own POS orders
- Manager can see all orders
- Accountant can see own invoices

### Field-Level Encryption

Sensitive data encryption:

1. Go to **Settings → RRA EBM Connector → Security**
2. Enable **Encrypt Sensitive Fields**:
   - ✓ License key
   - ✓ VSDC credentials
   - ✓ Payment amounts (in logs)
3. Click **Save**

---

## 🔄 Backup & Recovery Configuration

### Automatic Backups

Configure regular backups:

1. Go to **Settings → Database → Backups**
2. Set **Backup Frequency**: Daily
3. Set **Backup Time**: 02:00 (2 AM)
4. Set **Retention**: Keep last 30 days
5. Set **Backup Destination**: [server path or cloud]
6. Click **Save**

---

## ✅ Configuration Checklist

Before going live:

- [ ] Company TIN configured
- [ ] VSDC URL & Device Serial set
- [ ] Price type (inclusive/exclusive) selected
- [ ] All users assigned roles & employee records
- [ ] Payment methods created & linked to journals
- [ ] All products have EBM tax type assigned
- [ ] Stock locations configured
- [ ] POS registers created
- [ ] Receipt formats configured
- [ ] License activated & valid
- [ ] VSDC connection test passes
- [ ] Import/Purchase sync configured
- [ ] Daily reports scheduled
- [ ] Backup configured

---

## 📞 Troubleshooting Configuration

### Issue: "VSDC Connection Failed"
- [ ] Check internet connection: `ping vsdc.rra.gov.rw`
- [ ] Verify VSDC URL in company settings
- [ ] Check firewall/proxy settings
- [ ] Try from different network if available

### Issue: "License Not Found"
- [ ] Go to License settings
- [ ] Paste full license key (no spaces)
- [ ] Click Activate
- [ ] Check expiry date hasn't passed

### Issue: "User Can't Log Into POS"
- [ ] Verify user has employee record
- [ ] Verify employee has POS role assigned
- [ ] Check user groups: Point of Sale User, EBM Cashier/Manager/Waiter
- [ ] Try relogging user

### Issue: "Wrong Tax on Receipt"
- [ ] Check product EBM tax type
- [ ] Verify tax rate mapped correctly
- [ ] Check company price type (inclusive/exclusive)
- [ ] Edit product → save → test new transaction

---

## 🎯 Next Steps

1. Complete all configuration above
2. Test POS transaction
3. Verify receipt looks correct
4. Check [Troubleshooting](TROUBLESHOOTING.md) if issues
5. See [FAQ](FAQ.md) for common questions

