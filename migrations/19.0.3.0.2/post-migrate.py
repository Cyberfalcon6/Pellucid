# -*- coding: utf-8 -*-
"""Migration 19.0.3.0.2 — Add ebm_purchase_code and ebm_enforce_purchase_code.

New fields added in this release:
  - res_company.ebm_enforce_purchase_code  (BOOLEAN, default TRUE)
  - account_move.ebm_purchase_code         (VARCHAR)
  - pos_order.ebm_purchase_code            (VARCHAR)

Odoo's ORM will add columns automatically on module upgrade, but we
explicitly set the boolean default here to ensure existing companies
are covered without requiring a manual settings change.
"""
import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Backfill ebm_enforce_purchase_code = TRUE for existing companies."""
    # Odoo may not yet have added the column (pre-ORM migration run),
    # so we use ADD COLUMN IF NOT EXISTS to be safe.
    cr.execute("""
        ALTER TABLE res_company
        ADD COLUMN IF NOT EXISTS ebm_enforce_purchase_code BOOLEAN DEFAULT TRUE
    """)
    cr.execute("""
        UPDATE res_company
        SET    ebm_enforce_purchase_code = TRUE
        WHERE  ebm_enforce_purchase_code IS NULL
    """)
    cr.execute("""
        ALTER TABLE account_move
        ADD COLUMN IF NOT EXISTS ebm_purchase_code VARCHAR
    """)
    cr.execute("""
        ALTER TABLE pos_order
        ADD COLUMN IF NOT EXISTS ebm_purchase_code VARCHAR
    """)
    _logger.info(
        "EBM migration 3.0.2: added ebm_purchase_code columns and "
        "backfilled ebm_enforce_purchase_code for %d company row(s).",
        cr.rowcount,
    )
