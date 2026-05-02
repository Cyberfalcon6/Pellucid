# -*- coding: utf-8 -*-
from . import models
from . import wizard
from . import controllers


def _backfill_cis_version(env):
    """Backfill ebm_cis_version default on existing res_company rows.

    Odoo's ORM only applies field defaults to *new* records.  When this
    column is first added (or when the module is upgraded) any pre-existing
    rows will have NULL.  This hook sets them to '3.0.0' so receipts and
    reports always print a valid version string.
    """
    env.cr.execute(
        "UPDATE res_company SET ebm_cis_version = '3.0.0' "
        "WHERE ebm_cis_version IS NULL OR ebm_cis_version = ''"
    )


def post_migrate(env):
    """post_init_hook / post_migrate: seed existing company rows on install or upgrade."""
    _backfill_cis_version(env)
