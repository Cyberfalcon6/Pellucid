# -*- coding: utf-8 -*-
import psycopg2


def reraise_db_error(exc):
    """Re-raise database errors instead of letting a broad ``except Exception`` swallow them.

    After any PostgreSQL error the transaction is aborted: every later query fails with
    "current transaction is aborted", so carrying on (log + continue) turns one error into a
    confusing second one and loses the whole request. Re-raising also lets Odoo's request retry
    handle concurrency errors (serialization failure, lock timeout, deadlock), which replays the
    request on a fresh snapshot - e.g. a POS sale that bumped the EBM invoice counter at the same
    moment the VSDC heartbeat updated the company row.
    """
    if isinstance(exc, psycopg2.Error):
        raise exc
