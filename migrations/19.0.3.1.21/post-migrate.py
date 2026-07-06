# -*- coding: utf-8 -*-
"""Migration 19.0.3.1.21 — Seed ebm.product.company from product.template.

Before this release, ebm_rsd_qty / ebm_rsd_initialized / ebm_stock_master_sent
were stored directly on product.template (shared across companies).  The new
ebm.product.company table holds these values per (product, company) so each
company's RRA-confirmed stock picture is independent.

This script seeds junction rows from existing template values for every
EBM-initialised company, so no previously-approved stock data is lost.
Products shared across companies each get a row per company initialised with
the same template value — imprecise for true multi-company sharing, but correct
for the single-company (most common) case, and far better than starting at 0.
"""
import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    cr.execute("""
        INSERT INTO ebm_product_company
            (product_tmpl_id, company_id,
             ebm_rsd_qty, ebm_rsd_initialized, ebm_stock_master_sent,
             create_uid, write_uid, create_date, write_date)
        SELECT
            pt.id,
            rc.id,
            COALESCE(pt.ebm_rsd_qty, 0.0),
            COALESCE(pt.ebm_rsd_initialized, FALSE),
            COALESCE(pt.ebm_stock_master_sent, FALSE),
            1, 1, NOW(), NOW()
        FROM product_template pt
        CROSS JOIN res_company rc
        WHERE rc.ebm_initialized = TRUE
          AND (pt.ebm_rsd_initialized = TRUE OR pt.ebm_stock_master_sent = TRUE)
          AND NOT EXISTS (
              SELECT 1 FROM ebm_product_company x
              WHERE x.product_tmpl_id = pt.id AND x.company_id = rc.id
          )
    """)
    _logger.info(
        'EBM migration 3.1.21: seeded %d ebm_product_company rows from product_template.',
        cr.rowcount,
    )
