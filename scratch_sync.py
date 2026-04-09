import os
import sys

# Setup Odoo environment
import odoo
from odoo import api, SUPERUSER_ID

registry = odoo.registry('Terrassa_Holdings')
with registry.cursor() as cr:
    env = api.Environment(cr, SUPERUSER_ID, {})
    company = env['res.company'].search([('ebm_enabled', '=', True)], limit=1)
    if company:
        print(f"Syncing for company: {company.name} (TIN: {company.ebm_tin})")
        result = company.action_sync_codes()
        print(f"Result: {result}")
    else:
        print("No EBM-enabled company found.")
