# -*- coding: utf-8 -*-
"""Migration 19.0.3.1.27 — correct ebm_cis_version 3.0.3 → 3.0.0.

The res.company field default (and two payload fallbacks) carried '3.0.3',
so companies created after the original 3.0.1 backfill were stamped with a
version RRA never certified. The certified CIS version printed on receipts
is '3.0.0'.
"""
import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    cr.execute("""
        UPDATE res_company
        SET    ebm_cis_version = '3.0.0'
        WHERE  ebm_cis_version = '3.0.3'
    """)
    _logger.info(
        'EBM migration 3.1.27: corrected ebm_cis_version 3.0.3 -> 3.0.0 for %d company row(s).',
        cr.rowcount,
    )
