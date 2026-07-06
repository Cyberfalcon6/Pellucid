# -*- coding: utf-8 -*-
"""Migration 19.0.3.1.22 — Backfill ebm_lock_date for already-initialized companies.

ebm_lock_date is stamped automatically going forward (see res_company._ebm_stamp_lock_date,
called from ebm_do_initialize / action_ebm_manual_initialize / action_force_mark_initialized).
Companies that were already EBM-initialized before this release never had that field set, so
without this migration the new Pre-EBM Backfill gate would simply never apply to them.

We reconstruct the original go-live moment from the ebm.log initialization-success trail
(logged since the very first release) rather than defaulting to NOW() at upgrade time —
that would retroactively lock out any historical-invoice backfill the company still needs
to do, which is exactly the workflow this feature exists to support.
"""
import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    cr.execute("""
        UPDATE res_company rc
        SET ebm_lock_date = sub.first_init
        FROM (
            SELECT company_id, MIN(create_date) AS first_init
            FROM ebm_log
            WHERE operation = 'initialization' AND status = 'success'
            GROUP BY company_id
        ) sub
        WHERE rc.id = sub.company_id
          AND rc.ebm_initialized = TRUE
          AND rc.ebm_lock_date IS NULL
    """)
    _logger.info(
        'EBM migration 3.1.22: backfilled ebm_lock_date for %d already-initialized companies '
        'from their ebm.log initialization history.',
        cr.rowcount,
    )

    # Any initialized company with no initialization log at all (e.g. seeded directly in
    # the DB, or force-marked before ebm.log existed) falls back to NOW() — this only
    # denies backdated backfills for such a company from this point forward; it never
    # applies retroactively to documents already posted.
    cr.execute("""
        UPDATE res_company
        SET ebm_lock_date = NOW()
        WHERE ebm_initialized = TRUE AND ebm_lock_date IS NULL
    """)
    _logger.info(
        'EBM migration 3.1.22: defaulted ebm_lock_date to NOW() for %d initialized '
        'companies with no initialization log.',
        cr.rowcount,
    )
