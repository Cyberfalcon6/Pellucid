# RRA EBM Connector - Odoo 19

**Real-time Electronic Billing Machine (EBM) 2.1 integration for Rwanda Revenue Authority**

Enable automated receipt signing, invoice compliance, and stock synchronization with RRA's VSDC (Verification Server, Device Code) for Odoo 19 Point of Sale, Accounting, and Inventory modules.

---

## ✨ Key Features

- **Real-time POS Receipt Signing** — Digital signatures and VSDC validation at checkout
- **Multi-format Receipt Support** — 80mm thermal, 58mm thermal, and A4 invoice formats
- **Automated Invoice Compliance** — Sales, purchases, and refund handling with tax breakdown
- **Stock Synchronization** — Automatic SAR (Stock Adjustment Record) reporting to RRA
- **B2B Purchase Code Enforcement** — Validate business transactions with RRA purchase codes
- **Offline Fallback** — Graceful degradation when VSDC is unreachable
- **Role-Based Access Control** — Cashier, Waiter, and Manager permissions
- **Comprehensive Audit Trail** — Full logging of all EBM operations
- **License Management** — Code-signing and license-key protection

---

## 🚀 Quick Start

### 1. Installation
```bash
# Clone the repository
git clone https://github.com/yourusername/rra_ebm_connector.git

# Navigate to Odoo addons directory
cd /opt/odoo-stack/custom_addons

# Activate the module in Odoo
# Apps → Search "RRA EBM Connector" → Install
```

### 2. Initialize EBM
Go to **Settings → EBM Initialization Wizard**
- Enter your **TIN** (Tax Identification Number)
- Configure **VSDC URL** (provided by RRA)
- Set **Price Type** (Inclusive or Exclusive)
- Select **Environment** (Production or Testing)

### 3. Start Using
- **POS**: Open a session and process sales normally—receipts auto-sign
- **Invoices**: Create sales/purchase invoices—amounts auto-calculate with tax
- **Stock**: Adjust inventory—movements auto-report to RRA

---

## 📖 Documentation

- **[Installation Guide](INSTALLATION.md)** — Complete setup instructions
- **[User Guide](USER_GUIDE.md)** — How to use for different roles
- **[Configuration Guide](../CONFIGURATION.md)** — Company settings & permissions
- **[Troubleshooting](../TROUBLESHOOTING.md)** — Common issues & solutions
- **[FAQ](../FAQ.md)** — Frequently asked questions

---

## 🔒 License & Security

This software is **proprietary and confidential**. 

- **Licensed under**: Custom EBM Connector License
- **Copyright**: Your Company Name © 2026
- **License Activation**: Required on first use
- **Support**: contact@yourcompany.com

See [Security & Licensing](../SECURITY_LICENSING.md) for full details.

---

## 📋 Requirements

- **Odoo**: Version 19.0+
- **Python**: 3.8+
- **Database**: PostgreSQL 12+
- **Internet**: VSDC connection (can operate offline with fallback)
- **RRA Credentials**: TIN, VSDC URL, Device Serial

---

## 🆘 Support

| Issue | Contact |
|-------|---------|
| Technical Support | support@yourcompany.com |
| License Issues | license@yourcompany.com |
| RRA Integration | rra-support@rra.gov.rw |
| Bugs/Features | issues@yourcompany.com |

---

## 📦 Version

**Current**: 3.0.5  
**Last Updated**: June 2026  
**Status**: Production Ready

See [Changelog](../CHANGELOG.md) for version history.

---

## 🎯 What's Next?

1. Read the [Installation Guide](INSTALLATION.md)
2. Follow the [User Guide](USER_GUIDE.md) for your role
3. Check [Troubleshooting](../TROUBLESHOOTING.md) if issues arise

**Need help?** See [FAQ](../FAQ.md) or contact support above.

