# Installation Guide

Complete step-by-step instructions to install and configure the RRA EBM Connector for Odoo 19.

---

## 📋 Prerequisites

Before installation, verify you have:

| Requirement | Details |
|-------------|---------|
| **Odoo** | Version 19.0 or later |
| **Python** | 3.8 or later |
| **Database** | PostgreSQL 12+ |
| **Disk Space** | Minimum 1 GB free |
| **Internet** | Required for VSDC connection |
| **RRA TIN** | 9-digit Tax Identification Number |
| **VSDC URL** | Provided by Rwanda Revenue Authority |
| **Device Serial** | Serial number of your VSDC device |

---

## 🔧 Step 1: Clone & Install Module

### Via Git (Recommended)

```bash
# Navigate to Odoo addons directory
cd /opt/odoo-stack/custom_addons

# Clone the repository
git clone https://github.com/yourusername/rra_ebm_connector.git

# Verify the structure
ls -la rra_ebm_connector/
```

**Expected output:**
```
models/
  ├── __init__.py
  ├── account_move.py
  ├── pos_order.py
  ├── stock_move.py
  └── ...
static/
  └── src/
      ├── js/
      ├── xml/
      └── css/
views/
  └── *.xml
__manifest__.py
__init__.py
```

### Manual Installation

If not using Git:
1. Download the module ZIP file
2. Extract to `/opt/odoo-stack/custom_addons/rra_ebm_connector`
3. Restart Odoo

---

## 🚀 Step 2: Restart Odoo & Update Apps

```bash
# Restart Odoo server
sudo systemctl restart odoo
# or
docker-compose restart odoo
```

---

## 📦 Step 3: Install in Odoo UI

1. Open Odoo at `https://your-odoo-instance.com`
2. Go to **Apps**
3. Search for **"RRA EBM Connector"**
4. Click on the module
5. Click **Install**

**Expected time**: 2-5 minutes

---

## ⚙️ Step 4: Initial Configuration

### A. Create an EBM User (Optional but Recommended)

1. Go to **Settings → Users & Companies → Users**
2. Create a new user with **EBM Manager** access
3. Grant these groups:
   - Point of Sale Manager
   - Accounting Manager
   - Inventory Manager

### B. Initialize EBM for Your Company

1. Go to **Settings → RRA EBM Connector → EBM Initialization**
2. Or click the wizard link if it appears on the dashboard
3. Fill in the form:

**Field Details:**

| Field | Example | Description |
|-------|---------|-------------|
| **TIN** | `999969260` | Your 9-digit Tax ID |
| **VSDC URL** | `https://vsdc.rra.gov.rw` | Provided by RRA |
| **Device Serial** | `SDC001000059` | Your VSDC device serial |
| **Branch ID** | `00` | Main branch (default) |
| **Environment** | `Testing` | Use Testing first, then Production |
| **Price Type** | `Inclusive` | How prices include/exclude tax |
| **VAT Registered** | ✓ | Check if company is VAT registered |

4. Click **Initialize**

**Expected output:**
```
✅ EBM Initialized Successfully
Status: Ready for use
VSDC Connection: Online
```

---

## ✅ Step 5: Verification Checklist

After installation, verify everything works:

### Dashboard Check
```bash
# In Odoo, go to: Settings → EBM Dashboard
```

Verify:
- [ ] **EBM Status**: "Active" (green)
- [ ] **VSDC Connection**: "Online" (green)
- [ ] **TIN**: Shows your TIN
- [ ] **Device Serial**: Shows SDC ID
- [ ] **Last Heartbeat**: Recent timestamp

### POS Check
```bash
# Go to: Point of Sale → Sessions
# Click on any session
```

Verify:
- [ ] **Session opens** without errors
- [ ] **Receipt prints** with EBM footer
- [ ] **Signature fields** appear on receipt

### Invoice Check
```bash
# Go to: Accounting → Invoices
# Create a test invoice
```

Verify:
- [ ] **Invoice creates** without errors
- [ ] **Tax breakdown** shows (A, B, C, D)
- [ ] **EBM fields** populate automatically

### Stock Check
```bash
# Go to: Inventory → Adjustments
# Create a stock adjustment
```

Verify:
- [ ] **Adjustment creates** without errors
- [ ] **SAR status** shows in list view
- [ ] **No errors** in console

---

## 🔐 Step 6: License Activation

Your system requires a valid license to operate.

### Activate License

```bash
# In Odoo terminal or SSH
python manage.py activate_license YOUR_LICENSE_KEY_HERE --days 365
```

Or through the UI:
1. Go to **Settings → EBM → License Management**
2. Paste your license key
3. Click **Activate**

**Expected output:**
```
✅ License activated
Valid until: 2027-06-02
Status: Active
```

---

## 🐛 Troubleshooting Installation

### Issue: Module Not Found
**Solution:**
```bash
# Verify the module path
ls -la /opt/odoo-stack/custom_addons/rra_ebm_connector/

# Check __init__.py exists
cat /opt/odoo-stack/custom_addons/rra_ebm_connector/__init__.py
```

### Issue: Database Migration Failed
**Solution:**
```bash
# Restart Odoo and update module
sudo systemctl restart odoo

# Then reinstall module
# Apps → RRA EBM Connector → Upgrade
```

### Issue: VSDC Connection Failed
**Solution:**
1. Check internet connection: `ping vsdc.rra.gov.rw`
2. Verify VSDC URL is correct
3. Check firewall/proxy settings
4. Contact RRA support if endpoint is down

### Issue: License Expired
**Solution:**
```bash
# Renew license
python manage.py activate_license NEW_LICENSE_KEY --days 365

# Or contact: license@yourcompany.com
```

---

## 📊 Post-Installation Setup (Optional)

### Enable Advanced Features

#### A. Import/Purchase Sync
1. Go to **Settings → RRA EBM Connector → Import Inbox**
2. Click **Fetch from RRA**
3. Setup auto-sync in scheduled jobs

#### B. Daily Reports
1. Go to **Settings → RRA EBM Connector → Daily Reports**
2. Configure report generation schedule

#### C. Granular Access Control
1. Go to **Settings → Security → Access Rules**
2. Assign **EBM roles** to users:
   - **Cashier**: Can process sales, no refunds
   - **Manager**: Full access including refunds
   - **Waiter**: Can take orders, not process payments

---

## ✨ You're Ready!

Your RRA EBM Connector is installed and configured.

### Next Steps:
1. Read the [User Guide](USER_GUIDE.md) for your role
2. Process your first test transaction
3. Print a test receipt
4. Check [Troubleshooting](../TROUBLESHOOTING.md) if issues arise

### Support:
- **Technical Issues**: support@yourcompany.com
- **RRA Integration**: rra-support@rra.gov.rw
- **Documentation**: See [FAQ](../FAQ.md)

---

## 🔄 Updating the Module

To update to a newer version:

```bash
# Pull latest changes
cd /opt/odoo-stack/custom_addons/rra_ebm_connector
git pull origin main

# Restart Odoo
sudo systemctl restart odoo

# Upgrade module in Odoo UI
# Apps → RRA EBM Connector → Upgrade
```

See [Changelog](../CHANGELOG.md) for what's new in each version.

