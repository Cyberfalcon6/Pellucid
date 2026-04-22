# -*- coding: utf-8 -*-
"""Migration 19.0.3.0.1 — backfill ebm_cis_version default.

When ebm_cis_version was added to res.company (as a Char with default='3.0.0'),
Odoo's ORM only applied the default to new records.  Pre-existing company rows
were left with NULL, causing receipts and reports to silently omit the CIS version
string.  This migration sets the column to '3.0.0' for every row that still has
a NULL or empty value.
"""
import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Backfill ebm_cis_version = '3.0.0' for existing res_company rows."""
    cr.execute("""
        UPDATE res_company
        SET    ebm_cis_version = '3.0.0'
        WHERE  ebm_cis_version IS NULL
           OR  ebm_cis_version = ''
    """)
    _logger.info(
        "EBM migration 3.0.1: backfilled ebm_cis_version for %d company row(s).",
        cr.rowcount,
    )
