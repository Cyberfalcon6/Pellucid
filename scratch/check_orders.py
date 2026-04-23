import sys
sys.path.append('/usr/lib/python3/dist-packages')
import odoo
from odoo import api, SUPERUSER_ID, tools
from odoo.modules.registry import Registry

db_name = 'Terrassa_Holdings'
tools.config.parse_config(['-c', '/etc/odoo/odoo.conf', '-d', db_name])
registry = Registry(db_name)

with registry.cursor() as cr:
    env = api.Environment(cr, SUPERUSER_ID, {})
    orders = env['pos.order'].search([], limit=10, order='id desc')
    for o in orders:
        print(f"Order: {o.name}, Total: {o.amount_total}, EBM Status: {o.ebm_status}, RC: {o.ebm_rcpt_no}")
