import sys
sys.path.append('/usr/lib/python3/dist-packages')
import odoo
from odoo import api, SUPERUSER_ID, tools
from odoo.modules.registry import Registry

db_name = 'Terrassa_Holdings'
tools.config.parse_config(['-c', '/etc/odoo/odoo.conf', '-d', db_name])
registry = Registry(db_name)

fields_to_check = [
    ('ebm_vsdc_status', 'varchar'),
    ('ebm_vsdc_last_ping', 'timestamp'),
    ('ebm_opening_deposit', 'numeric'),
]

with registry.cursor() as cr:
    for field_name, field_type in fields_to_check:
        cr.execute(f"SELECT column_name FROM information_schema.columns WHERE table_name = 'res_company' AND column_name = '{field_name}'")
        if not cr.fetchone():
            print(f"Column {field_name} missing. Adding it...")
            cr.execute(f"ALTER TABLE res_company ADD COLUMN {field_name} {field_type}")
            cr.commit()
            print(f"Column {field_name} added successfully.")
        else:
            print(f"Column {field_name} already exists.")
