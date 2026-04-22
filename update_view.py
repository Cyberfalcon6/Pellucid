import sys
sys.path.append('/usr/lib/python3/dist-packages')
import odoo
from odoo import tools
from odoo import api, SUPERUSER_ID
from odoo.modules.registry import Registry

tools.config.parse_config(['-c', '/etc/odoo/odoo.conf', '-d', 'Terrassa_Holdings'])
registry = Registry('Terrassa_Holdings')
with registry.cursor() as cr:
    env = api.Environment(cr, SUPERUSER_ID, {})
    view = env.ref('rra_ebm_connector.OrderReceipt')
    if view:
        with open('/mnt/extra-addons/rra_ebm_connector/static/src/xml/pos_receipt.xml', 'r') as f:
            content = f.read()
        view.write({'arch_base': content})
        env.cr.commit()
        print("SUCCESS_VIEW_UPDATED")
    else:
        print("VIEW_NOT_FOUND")
