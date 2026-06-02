# RRA EBM Connector - Documentation Structure

## Overview
This document outlines the structure for comprehensive documentation of the RRA EBM Connector module.

---

## 📚 Documentation Sections

### 1. **README.md** (Entry Point)
- What is RRA EBM Connector?
- Key features (one-liner each)
- Quick start (3 steps to get running)
- Links to detailed docs
- Support/License info

### 2. **INSTALLATION.md** (Setup Guide)
- System requirements (Python, Odoo version, dependencies)
- Step-by-step installation
  - Clone the repository
  - Install dependencies
  - Database migrations
  - Module installation in Odoo
- Initial configuration
- Verification checklist
- Troubleshooting common issues

### 3. **ARCHITECTURE.md** (System Design)
- System overview diagram
- Component breakdown:
  - POS Module
  - Accounting/Invoices Module
  - Stock Management
  - EBM Queue & Processing
  - VSDC Integration
  - License Management
- Data flow diagrams
- Database schema overview
- API endpoints (internal)
- Integration points with Odoo

### 4. **CONFIGURATION.md** (Setup & Settings)
- Company-level settings
  - EBM initialization
  - VSDC configuration
  - Currency & tax settings
  - Price type (inclusive/exclusive)
- User roles & permissions
  - Cashier vs Waiter vs Manager
  - Access control rules
- Payment methods setup
- Product configuration
  - Tax codes (A, B, C, D)
  - Item classification
- Stock management settings

### 5. **FEATURES.md** (What It Does)
- **Point of Sale (POS)**
  - Receipt types (Normal, Training, Proforma)
  - Receipt formats (80mm, 58mm, A4)
  - EBM signing & validation
  - Receipt display fields
  - Tax breakdown display

- **Invoicing**
  - Sales invoices
  - Purchase orders/imports
  - Credit notes/refunds
  - EBM payload generation

- **Stock Management**
  - Inventory adjustments
  - Stock scraps
  - SAR (Stock Adjustment Record) reporting

- **EBM Integration**
  - Real-time VSDC signing
  - Queue management
  - Error handling & retry logic
  - Offline mode fallback

- **Reporting**
  - Daily reports
  - PLU reports
  - Closing stock reports
  - Journal reports

### 6. **USER_GUIDE.md** (How to Use)
- **For Cashiers**
  - Opening a POS session
  - Processing sales
  - Receipt types dialog
  - Handling refunds
  - Closing session

- **For Managers**
  - Viewing EBM status
  - Managing import/purchase inboxes
  - Handling sync errors
  - Viewing VSDC status
  - License management

- **For Accountants**
  - Processing imports
  - Creating invoices
  - Viewing EBM logs
  - Generating reports

### 7. **API_REFERENCE.md** (Developers)
- **Models & Fields**
  - pos.order (EBM fields)
  - account.move (EBM fields)
  - stock.move (EBM fields)
  - res.company (EBM config)
  - ebm.queue (queue items)
  - ebm.log (audit logs)

- **Methods/Functions**
  - _build_sale_payload()
  - _enqueue_to_ebm()
  - process_ebm_sync()
  - _get_ebm_receipt_totals()
  - action_fetch_from_rra()

- **RPC Endpoints**
  - /ebm/heartbeat
  - /ebm/sync
  - /ebm/status

### 8. **TECHNICAL_DETAILS.md** (Deep Dive)
- **Tax Calculation**
  - Inclusive vs Exclusive pricing
  - Tax breakdowns (A, B, C, D)
  - Rounding rules
  - Tax rate mappings

- **Receipt Generation**
  - Receipt template rendering
  - QR code generation
  - Signature formatting
  - MRC/SDC information

- **VSDC Integration**
  - VSDC API overview
  - Request/response format
  - Error codes & handling
  - Heartbeat mechanism

- **Queue Management**
  - Queue status states
  - Retry logic
  - Dead letter handling
  - Processing order

- **Database Schema**
  - Key tables
  - Relationships
  - Indexes
  - Data types

### 9. **SECURITY_LICENSING.md** (Protection & Terms)
- **License Management**
  - License activation
  - License validation
  - Renewal process
  - Offline grace period

- **Security Features**
  - Code signing (GPG)
  - License key verification
  - Audit logging
  - Data encryption

- **Compliance**
  - RRA requirements
  - Data retention policies
  - Audit trail requirements
  - GDPR compliance (if applicable)

### 10. **TROUBLESHOOTING.md** (Common Issues)
- **POS Issues**
  - POS won't load (config is undefined)
  - Receipt display issues
  - VSDC signing failures
  - Session sync errors

- **EBM Integration**
  - VSDC connection fails
  - Queue stuck in processing
  - Signature validation errors
  - Heartbeat timeout

- **Data Issues**
  - Tax calculation mismatch
  - Amount discrepancies
  - Stock sync problems
  - Import/Purchase inbox errors

- **System Issues**
  - License expired
  - Permission denied
  - Database migration failed
  - Module installation issues

### 11. **DEVELOPMENT.md** (For Contributors)
- Development setup
  - Clone repo
  - Install dev dependencies
  - Set up test database
  - Run tests

- Code standards
  - Python style (PEP 8)
  - JavaScript style
  - XML formatting
  - Commit message format

- Testing
  - Unit tests
  - Integration tests
  - Test data setup
  - Running test suite

- Debugging
  - Enable debug logging
  - Common debugging techniques
  - Breakpoints & IDE setup

- Contributing
  - Branch naming
  - Pull request process
  - Code review checklist
  - Release process

### 12. **CHANGELOG.md** (Version History)
- Version 3.0.5 (latest)
  - New features
  - Bug fixes
  - Breaking changes
  - Upgrade notes

- Previous versions
- Migration guides for major versions

### 13. **FAQ.md** (Common Questions)
- How do I activate the license?
- Why is the receipt showing wrong amounts?
- How do I handle offline VSDC?
- Can I use this with multiple companies?
- How do I export reports?
- What if a transaction fails to sync?
- Can I recover a lost receipt?

### 14. **GLOSSARY.md** (Terms)
- EBM - Electronic Billing Machine
- VSDC - Verification Server, Device Code
- SAR - Stock Adjustment Record
- MRC - Merchant Registration Certificate
- SDC - Serial Device Code
- RRA - Rwanda Revenue Authority
- POS - Point of Sale
- B2B - Business to Business
- B2C - Business to Consumer
- TIN - Tax Identification Number

---

## 📋 Documentation Files Layout

```
rra_ebm_connector/
├── README.md                          (Main entry point)
├── DOCUMENTATION_STRUCTURE.md         (This file)
├── docs/
│   ├── INSTALLATION.md
│   ├── ARCHITECTURE.md
│   ├── CONFIGURATION.md
│   ├── FEATURES.md
│   ├── USER_GUIDE.md
│   ├── API_REFERENCE.md
│   ├── TECHNICAL_DETAILS.md
│   ├── SECURITY_LICENSING.md
│   ├── TROUBLESHOOTING.md
│   ├── DEVELOPMENT.md
│   ├── CHANGELOG.md
│   ├── FAQ.md
│   ├── GLOSSARY.md
│   ├── assets/                       (Images, diagrams)
│   │   ├── architecture-diagram.png
│   │   ├── data-flow.png
│   │   └── pos-receipt-layout.png
│   └── examples/                     (Code examples)
│       ├── license-activation.md
│       ├── api-usage.md
│       └── integration-example.md
└── CLAUDE.md                          (Development instructions for Claude)
```

---

## 📌 Content Guidelines

### For Each Section:
1. **Start with a summary** - 2-3 lines on what this section covers
2. **Use clear headings** - H2/H3 hierarchy
3. **Add examples** - Real code or screenshots
4. **Include diagrams** - For complex concepts
5. **Link to related sections** - Cross-reference
6. **Add a TL;DR** - Quick summary at the end

### Style:
- Write in **active voice**
- Use **second person** (you, your)
- Keep sentences **short and clear**
- Use **bullet points** for lists
- Add **callout boxes** for important notes
  ```
  ⚠️ WARNING: ...
  💡 TIP: ...
  ℹ️ INFO: ...
  ```

---

## 🎯 Priority Order

**Phase 1 (Must-have):**
- README.md
- INSTALLATION.md
- USER_GUIDE.md

**Phase 2 (Important):**
- CONFIGURATION.md
- TROUBLESHOOTING.md
- FAQ.md

**Phase 3 (Nice-to-have):**
- ARCHITECTURE.md
- API_REFERENCE.md
- DEVELOPMENT.md
- TECHNICAL_DETAILS.md

**Phase 4 (Maintenance):**
- CHANGELOG.md
- GLOSSARY.md
- SECURITY_LICENSING.md

---

## ✅ Quality Checklist

Before publishing each doc:
- [ ] Grammar & spelling checked
- [ ] Code examples tested
- [ ] Links are working
- [ ] Screenshots are current
- [ ] No sensitive data exposed
- [ ] Follows style guide
- [ ] Has table of contents (for long docs)
- [ ] Links to related docs included

---

## 🚀 Next Steps

1. **Create docs/ directory** (if not exists)
2. **Start with Phase 1** (README, INSTALLATION, USER_GUIDE)
3. **Use this structure as template**
4. **Fill in section by section**
5. **Get team review** before publishing
6. **Host on**: GitHub Wiki, ReadTheDocs, or docs.yourcompany.com

---

**Questions?** This structure can be customized based on your needs. What section would you like to start with?
