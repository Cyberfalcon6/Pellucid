/** @odoo-module **/

// In Odoo 19, the properties loaded from python via _load_pos_data_fields natively map to the PosOrder proxy.
// We handle dynamic QR code parsing purely in the QWeb XML template. No prototypical JS overrides are required here anymore.